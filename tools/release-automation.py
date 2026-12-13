"""Open approved release PRs, tag verified merges, and promote published pins."""

import argparse
import base64
import json
import os
import re
import runpy
import subprocess
from pathlib import Path
from urllib.parse import quote


REPO = "forbish/vendored"
ROOT = Path(__file__).resolve().parents[1]
TAG = r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
MAIN = f"repos/{REPO}"
ACTION_APP_ID = 15368
CHANGELOG = "CHANGELOG.md"


def gh(*args, payload=None):
    return subprocess.check_output(
        ["gh", *args], input=json.dumps(payload) if payload is not None else None, encoding="utf-8"
    )


def api(path, payload=None):
    args = ["api", path]
    if payload is not None:
        args.extend(["--method", "POST", "--input", "-"])
    return json.loads(gh(*args, payload=payload))


def checkout_sha():
    return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], encoding="utf-8").strip()


def main_sha():
    return api(f"{MAIN}/branches/main")["commit"]["sha"]


def pr_files(number):
    return {item["filename"] for item in api(f"{MAIN}/pulls/{number}/files?per_page=100")}


def put_pr(branch, title, description, files, app, automerge=False):
    if not files:
        print("No change required.")
        return
    base = checkout_sha()
    if main_sha() != base:
        raise ValueError("main advanced after checkout; use a fresh dispatch")
    existing = api(f"{MAIN}/pulls?state=open&base=main&head={quote('forbish:' + branch)}")
    if existing:
        if len(existing) != 1 or existing[0]["user"]["login"] != app or pr_files(existing[0]["number"]) != files.keys():
            raise ValueError(f"unexpected existing PR for {branch}")
        number = existing[0]["number"]
        for path, expected in files.items():
            blob = api(f"{MAIN}/contents/{path}?ref={existing[0]['head']['sha']}")
            if base64.b64decode(blob["content"]).decode() != expected:
                raise ValueError(f"existing PR #{number} needs review before regeneration")
    else:
        refs = api(f"{MAIN}/git/matching-refs/heads/{branch}")
        match = next((item for item in refs if item["ref"] == f"refs/heads/{branch}"), None)
        if match and match["object"]["sha"] != base:
            raise ValueError(f"branch {branch} contains work without an open PR; review it before retrying")
        if not match:
            api(f"{MAIN}/git/refs", {"ref": f"refs/heads/{branch}", "sha": base})
        additions = [
            {"path": path, "contents": base64.b64encode(text.encode()).decode()}
            for path, text in files.items()
        ]
        query = "mutation($input:CreateCommitOnBranchInput!){createCommitOnBranch(input:$input){commit{oid}}}"
        change = {
            "branch": {"repositoryNameWithOwner": REPO, "branchName": branch},
            "expectedHeadOid": base,
            "message": {"headline": title},
            "fileChanges": {"additions": additions},
        }
        result = api("graphql", {"query": query, "variables": {"input": change}})
        if not result.get("data", {}).get("createCommitOnBranch"):
            raise ValueError("GitHub did not create the proposed commit")
        created = api(f"{MAIN}/pulls", {"title": title, "body": description, "head": branch, "base": "main"})
        number = created["number"]

    if automerge:
        current = api(f"{MAIN}/pulls/{number}")
        if current["user"]["login"] != app or pr_files(number) != files.keys():
            raise ValueError("refusing to automate a changed promotion PR")
        gh("pr", "merge", str(number), "-R", REPO, "--auto", "--squash", "--match-head-commit", current["head"]["sha"])
    print(f"https://github.com/{REPO}/pull/{number}")


def prepare(tag, app):
    contract = runpy.run_path(str(ROOT / "scripts/release-changelog.py"))
    previous = api(f"{MAIN}/releases/latest")["tag_name"]
    sha = checkout_sha()
    notes = api(f"{MAIN}/releases/generate-notes", {
        "tag_name": tag, "target_commitish": sha, "previous_tag_name": previous,
        "configuration_file_path": ".github/release.yml",
    })["body"]
    changelog = (ROOT / CHANGELOG).read_text(encoding="utf-8")
    prepared = contract["prepare"](changelog, tag, previous, REPO, notes)
    put_pr(f"release/{tag}", f"Prepare Vendored {tag}",
           "Review the numbered changelog. The tested merge can create the protected tag when release automation is enabled.",
           {CHANGELOG: prepared} if prepared != changelog else {}, app)


def candidate(pr, sha, app):
    match = re.fullmatch(rf"release/({TAG})", pr["head"]["ref"])
    source = pr["head"].get("repo") or {}
    if (
        match and pr["merge_commit_sha"] == sha and pr.get("merged_at")
        and pr["user"]["login"] == app and source.get("full_name") == REPO
        and pr["base"]["ref"] == "main"
    ):
        return match[1]
    return None


def verify_release_merge(app, event_sha):
    sha = checkout_sha()
    if sha != event_sha or sha != main_sha():
        print("The verified commit is no longer current main.")
        return

    commits = api(f"{MAIN}/commits/{sha}/pulls?per_page=100")
    releases = [(pr, candidate(pr, sha, app)) for pr in commits]
    eligible = [(pr, tag) for pr, tag in releases if tag]
    if not eligible:
        print("No release preparation PR merged at this commit.")
        return
    if len(eligible) != 1 or pr_files(eligible[0][0]["number"]) != {CHANGELOG}:
        raise ValueError("ambiguous release PR or unexpected file changes")
    tag = eligible[0][1]

    checks = api(f"{MAIN}/commits/{sha}/check-runs?per_page=100&filter=latest")["check_runs"]
    expected = {"test", "lint", "codeql", "pip-audit"}
    passed = {item["name"] for item in checks if item["app"]["id"] == ACTION_APP_ID and item["conclusion"] == "success"}
    if not expected <= passed:
        print("Still waiting for successful CI and security checks on this commit.")
        return

    contract = runpy.run_path(str(ROOT / "scripts/release-changelog.py"))
    contract["check"]((ROOT / CHANGELOG).read_text(encoding="utf-8"), contract["version_from_tag"](tag))
    return tag


def publish_tag(tag, sha):
    if checkout_sha() != sha or main_sha() != sha:
        raise ValueError("verified commit is no longer current main")
    refs = api(f"{MAIN}/git/matching-refs/tags/{tag}")
    if any(ref["ref"] == f"refs/tags/{tag}" for ref in refs):
        if api(f"{MAIN}/commits/refs/tags/{tag}")["sha"] != sha:
            raise ValueError(f"{tag} already points to a different commit")
        print(f"{tag} already points to the tested commit.")
        return
    if main_sha() != sha:
        raise ValueError("main advanced immediately before tagging")
    api(f"{MAIN}/git/refs", {"ref": f"refs/tags/{tag}", "sha": sha})
    if api(f"{MAIN}/commits/refs/tags/{tag}")["sha"] != sha:
        raise ValueError("tag read-back did not match the tested commit")
    print(f"Created {tag} at {sha}.")


def promote(tag, app):
    plan = json.loads(subprocess.check_output(
        ["python3", str(ROOT / "tools/promote-release.py"), tag, "--json"], encoding="utf-8"
    ))
    if plan["tag"] != tag or set(plan["files"]) not in (set(), {"install.sh", "tools/sync-vendored.py"}):
        raise ValueError("unexpected installer and Pages promotion plan")
    put_pr(f"promote/{tag}", f"Promote Vendored {tag} setup defaults",
           f"Promote the installer and Pages pins to the verified immutable {tag} release at {plan['commit']}.",
           plan["files"], app, automerge=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "verify", "tag", "promote"))
    parser.add_argument("tag", nargs="?")
    args = parser.parse_args()
    if args.operation != "verify" and not re.fullmatch(TAG, args.tag or ""):
        parser.error("a stable vX.Y.Z tag is required")
    try:
        if args.operation == "tag":
            publish_tag(args.tag, os.environ["RELEASE_EVENT_SHA"])
            return
        slug = os.environ["RELEASE_PR_APP_SLUG"]
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            parser.error("expected the release PR App slug")
        app = f"{slug}[bot]"
        if args.operation == "verify":
            tag = verify_release_merge(app, os.environ["RELEASE_EVENT_SHA"])
            if tag:
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                    output.write(f"tag={tag}\n")
        else:
            (prepare if args.operation == "prepare" else promote)(args.tag, app)
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"release automation: {error}\n")


if __name__ == "__main__":
    main()
