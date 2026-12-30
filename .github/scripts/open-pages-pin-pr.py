"""Open or reuse a checked Pages pin PR from a verified promotion plan."""

import argparse
import base64
import hashlib
import json
import re
import runpy
import subprocess
from pathlib import Path
from urllib.parse import quote, urlencode


def gh(*args, payload=None):
    return subprocess.check_output(
        ["gh", *args], input=json.dumps(payload) if payload is not None else None, encoding="utf-8"
    )


def api(endpoint, payload=None):
    args = ["api", endpoint]
    if payload is not None:
        args += ["--method", "POST", "--input", "-"]
    return json.loads(gh(*args, payload=payload))


def file_tree(prefix, oid):
    result = api(f"{prefix}/git/trees/{oid}?recursive=1")
    if result["truncated"] or result["sha"] != oid:
        raise ValueError("need the complete generated tree")
    return {entry["path"]: (entry["mode"], entry["sha"])
            for entry in result["tree"] if entry["type"] != "tree"}


def check_generated_commit(prefix, sha, base, bot, files):
    commit = api(f"{prefix}/commits/{sha}")
    if (commit["sha"] != sha or [parent["sha"] for parent in commit["parents"]] != [base]
            or (commit.get("author") or {}).get("login") != bot
            or commit["commit"]["verification"]["verified"] is not True):
        raise ValueError("unexpected work on generated branch; review before retrying")
    expected = file_tree(prefix, api(f"{prefix}/git/commits/{base}")["tree"]["sha"])
    # Git blob IDs cover the exact UTF-8 bytes even above the Contents API's inline limit.
    for path, text in files.items():
        mode, old = expected.get(path, ("100644", None))
        content = text.encode()
        oid = hashlib.sha1(f"blob {len(content)}\0".encode() + content, usedforsecurity=False).hexdigest()
        if mode not in ("100644", "100755") or old == oid:
            raise ValueError(f"unexpected generated target {path}")
        expected[path] = mode, oid
    if file_tree(prefix, commit["commit"]["tree"]["sha"]) != expected:
        raise ValueError("generated tree differs from expected files or modes")


def open_generated_pr(repo, default_branch, base, slug, branch, title, body, files, automerge, *, before_queue=None):
    prefix = f"repos/{repo}"
    src = f"{repo.split('/')[0]}:{branch}"
    bot = f"{slug}[bot]"
    if api(f"{prefix}/branches/{quote(default_branch, safe='')}")["commit"]["sha"] != base:
        raise ValueError("the default branch advanced; dispatch again")

    filters = urlencode({"state": "open", "base": default_branch, "head": src})
    matches = api(f"{prefix}/pulls?{filters}")
    if matches:
        if len(matches) != 1 or matches[0]["user"]["login"] != bot:
            raise ValueError("unexpected open generated PR")
        pr = matches[0]
    else:
        ref = f"refs/heads/{branch}"
        refs = api(f"{prefix}/git/matching-refs/heads/{branch}")
        existing = next((item["object"]["sha"] for item in refs if item["ref"] == ref), None)
        if existing is None:
            api(f"{prefix}/git/refs", {"ref": ref, "sha": base})
        if existing is None or existing == base:
            query = "mutation($input:CreateCommitOnBranchInput!){createCommitOnBranch(input:$input){commit{oid}}}"
            additions = [{"path": path, "contents": base64.b64encode(text.encode()).decode()} for path, text in files.items()]
            change = {
                "branch": {"repositoryNameWithOwner": repo, "branchName": branch},
                "expectedHeadOid": base,
                "message": {"headline": title},
                "fileChanges": {"additions": additions},
            }
            result = api("graphql", {"query": query, "variables": {"input": change}})
            created = result.get("data", {}).get("createCommitOnBranch")
            if not created or not re.fullmatch("[0-9a-f]{40}", created["commit"]["oid"]):
                raise ValueError("GitHub did not create the generated commit")
            existing = created["commit"]["oid"]
        check_generated_commit(prefix, existing, base, bot, files)
        pr = api(f"{prefix}/pulls", {"title": title, "body": body, "base": default_branch, "head": branch})
        if pr["head"]["sha"] != existing:
            raise ValueError("generated branch changed before the PR opened")
    number, head = pr["number"], pr["head"]["sha"]

    def check_pr(row):
        if (row["number"] != number or row["state"] != "open" or row["user"]["login"] != bot
                or row["base"]["repo"]["full_name"] != repo or row["base"]["ref"] != default_branch
                or row["head"]["repo"]["full_name"] != repo or row["head"]["ref"] != branch
                or row["head"]["sha"] != head or (automerge and row["draft"])):
            raise ValueError("unexpected generated PR identity, state or head")

    check_pr(pr)
    check_generated_commit(prefix, head, base, bot, files)
    if automerge:
        if before_queue:
            before_queue()
        if api(f"{prefix}/branches/{quote(default_branch, safe='')}")["commit"]["sha"] != base:
            raise ValueError("the default branch advanced before automerge")
        check_pr(api(f"{prefix}/pulls/{number}"))
        gh("pr", "merge", str(number), "-R", repo, "--auto", "--squash", "--match-head-commit", head)
    print(pr["html_url"])


def open_pin_pr(repo, default_branch, base, slug, plan, automerge):
    tag = plan["tag"]
    if api(f"repos/{repo}/releases/latest")["tag_name"] != tag:
        raise ValueError("a newer release was published after promotion was planned")
    open_generated_pr(
        repo, default_branch, base, slug, f"promote/pages/{tag}",
        f"Promote Pages pins to {tag}", f"Use the verified immutable release {tag} at `{plan['commit']}`.",
        plan["files"], automerge,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--app-slug", required=True)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--automerge", action="store_true")
    args = parser.parse_args()
    contract = runpy.run_path(str(Path(__file__).with_name("release-changelog.py")))
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        if (
            not contract["REPOSITORY"].fullmatch(args.repo)
            or not re.fullmatch("[0-9a-f]{40}", args.base)
            or not re.fullmatch("[a-z0-9-]+", args.app_slug)
            or plan["tag"] != f"v{contract['version_from_tag'](plan['tag'])}"
            or not re.fullmatch("[0-9a-f]{40}", plan["commit"])
            or not plan["files"]
        ):
            raise ValueError("invalid branch, App or promotion plan")
        open_pin_pr(args.repo, args.branch, args.base, args.app_slug, plan, args.automerge)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Pages promotion PR: {error}\n")


if __name__ == "__main__":
    main()
