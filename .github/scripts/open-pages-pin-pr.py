"""Open or reuse a checked Pages pin PR from a verified promotion plan."""

import argparse
import base64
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


def open_generated_pr(repo, default_branch, base, slug, branch, title, body, files, automerge):
    prefix = f"repos/{repo}"
    src = f"{repo.split('/')[0]}:{branch}"
    bot = f"{slug}[bot]"
    if api(f"{prefix}/branches/{quote(default_branch, safe='')}")["commit"]["sha"] != base:
        raise ValueError("the default branch advanced; dispatch again")

    def check_files(sha):
        for path, value in files.items():
            blob = api(f"{prefix}/contents/{quote(path)}?ref={sha}")
            if base64.b64decode(blob["content"]).decode("utf-8") != value:
                raise ValueError(f"unexpected contents in {path}; review the generated branch")

    filters = urlencode({"state": "open", "base": default_branch, "head": src})
    matches = api(f"{prefix}/pulls?{filters}")
    if matches:
        if len(matches) != 1 or matches[0]["user"]["login"] != bot:
            raise ValueError("unexpected open generated PR")
        pr = matches[0]
        changed = api(f"{prefix}/pulls/{pr['number']}/files?per_page=100")
        if {file["filename"] for file in changed} != files.keys():
            raise ValueError("unexpected file list on the existing generated PR")
        check_files(pr["head"]["sha"])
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
            if not result.get("data", {}).get("createCommitOnBranch"):
                raise ValueError("GitHub did not create the generated commit")
        else:
            commit = api(f"{prefix}/commits/{existing}")
            if (
                [parent["sha"] for parent in commit["parents"]] != [base]
                or (commit.get("author") or {}).get("login") != bot
                or not commit["commit"]["verification"]["verified"]
                or {file["filename"] for file in commit["files"]} != files.keys()
            ):
                raise ValueError("unexpected work on generated branch; review before retrying")
            check_files(existing)
        pr = api(f"{prefix}/pulls", {"title": title, "body": body, "base": default_branch, "head": branch})
    if automerge:
        gh("pr", "merge", str(pr["number"]), "-R", repo, "--auto", "--squash", "--match-head-commit", pr["head"]["sha"])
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
