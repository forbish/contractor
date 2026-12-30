"""Reconcile green main commits, tag verified release PRs, and promote published pins."""

import argparse
import json
import os
import re
import runpy
import subprocess
from pathlib import Path


REPO = "forbish/contractor"
ROOT = Path(__file__).resolve().parents[1]
TAG = r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
MAIN = f"repos/{REPO}"
ACTION_APP_ID = 15368
CHANGELOG = "CHANGELOG.md"
CLI = "tools/sync-vendored.py"
REQUIRED_CHECKS = ["test", "lint", "build-archives", "codeql", "pip-audit"]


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


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], encoding="utf-8")


def checkout_file(path):
    return (ROOT / path).read_text(encoding="utf-8")


def release_helper(name):
    return runpy.run_path(str(ROOT / ".github/scripts" / name))


def put_pr(branch, title, description, files, app, automerge=False):
    if not files:
        print("No change required.")
        return
    writer = release_helper("open-pages-pin-pr.py")
    writer["open_generated_pr"](
        REPO, "main", checkout_sha(), app.removesuffix("[bot]"), branch,
        title, description, files, automerge,
    )


def version_tuple(tag):
    if not re.fullmatch(TAG, tag):
        raise ValueError(f"expected a stable release tag, got {tag!r}")
    return tuple(map(int, tag[1:].split(".")))


def cli_version(source):
    versions = re.findall(r'^__version__ = "(.*)"$', source, re.M)
    if len(versions) != 1:
        raise ValueError("expected one CLI version declaration")
    tag = f"v{versions[0]}"
    version_tuple(tag)
    return tag


def latest_release():
    release = api(f"{MAIN}/releases/latest")
    tag = release["tag_name"]
    version_tuple(tag)
    if release["draft"] or release["prerelease"] or not release["immutable"]:
        raise ValueError("expected the latest immutable stable release")
    return tag


def release_files(tag, previous, sha):
    cli = checkout_file(CLI)
    current = cli_version(cli)
    if version_tuple(tag) < version_tuple(current):
        raise ValueError("refusing to prepare a CLI version downgrade")
    contract = release_helper("release-changelog.py")
    changelog = checkout_file(CHANGELOG)
    review = f"https://github.com/{REPO}/compare/{previous}...{sha}"
    pending = f"- Include the changes through [{sha[:7]}]({review})."
    if current == tag:
        contract["check"](changelog, tag[1:])
        return {CHANGELOG: refresh_notes(changelog, tag, sha, contract, pending)}
    notes = api(f"{MAIN}/releases/generate-notes", {
        "tag_name": tag, "target_commitish": sha, "previous_tag_name": previous,
        "configuration_file_path": ".github/release.yml",
    })["body"]
    prepared = contract["prepare"](changelog, tag, previous, REPO, f"{pending}\n\n{notes}")
    heading = next(h for h in contract["sections"](prepared) if h[1] == tag[1:])
    marker = source_marker(sha)
    if note := os.environ.get("PARSER_NOTE"):
        marker += "\n\n" + note
    prepared = prepared[:heading.end()] + f"\n\n{marker}" + prepared[heading.end():]
    new_cli = re.sub(r'^__version__ = ".*"$', f'__version__ = "{tag[1:]}"', cli, count=1, flags=re.M)
    return {CHANGELOG: prepared, CLI: new_cli}


def source_marker(sha):
    return f"<!-- vendored-release-source: {sha} -->"


def refresh_notes(changelog, tag, sha, contract, pending):
    headings = contract["sections"](changelog)
    index = next(i for i, heading in enumerate(headings) if heading[1] == tag[1:])
    start = headings[index].end()
    end = headings[index + 1].start() if index + 1 < len(headings) else len(changelog)
    body = changelog[start:end]
    markers = re.findall(r"(?m)^<!-- vendored-release-source: ([a-f0-9]{40}) -->$", body)
    if len(markers) > 1:
        raise ValueError("ambiguous release notes source")
    if markers:
        marker = source_marker(markers[0])
        search = f"-S{marker}"
        body = body.replace(marker, "", 1)
    else:
        search = "-G^## " + re.escape(f"[{tag[1:]}]")
    introduced = git("log", "-1", "--first-parent", search, "--format=%H", sha, "--", CHANGELOG).strip()
    if not re.fullmatch(r"[a-f0-9]{40}", introduced):
        raise ValueError("could not identify the commit that prepared the numbered changelog")
    entries = git("log", "--first-parent", "--reverse", "--format=%H%x09%s", f"{introduced}..{sha}").splitlines()
    changes = [
        f"- {subject} ([{commit[:7]}](https://github.com/{REPO}/commit/{commit}))."
        for commit, _, subject in (entry.partition("\t") for entry in entries)
    ]
    additions = "\n".join([source_marker(sha), pending, *changes])
    return f"{changelog[:start]}\n\n{additions}\n\n{body.strip()}\n\n{changelog[end:]}"



def prepare(tag, app, automated=False):
    sha = checkout_sha()
    previous = latest_release()
    if version_tuple(tag) <= version_tuple(previous):
        raise ValueError("release version must advance past the latest published tag")
    files = release_files(tag, previous, sha)
    if main_sha() != sha or latest_release() != previous or existing_tag(tag):
        raise ValueError("main or release state advanced while preparing the release")
    branch = f"release-auto/{tag}/{sha}" if automated else f"release/{tag}"
    put_pr(
        branch, f"Prepare Contractor {tag}",
        f"Prepare the numbered changelog and CLI version using checked main commit {sha}.",
        files, app, automerge=automated,
    )
    if automated:
        retire_preparations(tag, sha, app)


def qualified_pr(pr, sha, app):
    source = pr["head"].get("repo") or {}
    return (
        pr["merge_commit_sha"] == sha and pr.get("merged_at")
        and pr["user"]["login"] == app and source.get("full_name") == REPO
        and pr["base"]["ref"] == "main"
    )


def candidate(pr, sha, app):
    ref = pr["head"]["ref"]
    match = re.fullmatch(rf"release/({TAG})", ref) or re.fullmatch(rf"release-auto/({TAG})/[0-9a-f]{{40}}", ref)
    if match and qualified_pr(pr, sha, app):
        return match[1]
    return None


def retire_preparations(tag, sha, app):
    for pr in api(f"{MAIN}/pulls?state=open&base=main&per_page=100"):
        match = re.fullmatch(rf"release-auto/{re.escape(tag)}/([0-9a-f]{{40}})", pr["head"]["ref"])
        if not match or match[1] == sha or pr["user"]["login"] != app:
            continue
        if (pr["head"].get("repo") or {}).get("full_name") != REPO:
            continue
        head = api(f"{MAIN}/commits/{pr['head']['sha']}")
        if (
            (head.get("author") or {}).get("login") == app
            and head["commit"]["verification"]["verified"]
            and [parent["sha"] for parent in head["parents"]] == [match[1]]
            and pr_files(pr["number"]) in ({CHANGELOG}, {CHANGELOG, CLI})
        ):
            gh("pr", "close", str(pr["number"]), "-R", REPO)


def existing_tag(tag):
    ref = f"refs/tags/{tag}"
    refs = api(f"{MAIN}/git/matching-refs/tags/{tag}")
    return any(item["ref"] == ref for item in refs)


def has_release_changes(previous, sha):
    paths = set(git("diff", "--name-only", f"{previous}..{sha}").splitlines())
    if not paths:
        return False
    promotion = runpy.run_path(str(ROOT / "tools/promote-release.py"))
    if paths != promotion["PINS"].keys():
        return True
    old_pins = {path: git("show", f"{previous}:{path}") for path in paths}
    new_pins = promotion["promotion"](previous, git("rev-list", "-1", previous).strip(), old_pins)
    return any(git("show", f"{sha}:{path}") != new_pins.get(path) for path in paths)


def parser_versions(ref):
    versions = {}
    try:
        requirements = git("show", f"{ref}:requirements.txt")
    except subprocess.CalledProcessError:
        # A repaired PR's original Renovate commit may be outside the checkout.
        requirements = gh("api", "-H", "Accept: application/vnd.github.raw+json",
                          f"{MAIN}/contents/requirements.txt?ref={ref}")
    for line in requirements.splitlines():
        match = re.fullmatch(r"(ruamel\.yaml|json-five)==([0-9]+(?:\.[0-9]+){1,3})", line)
        if not match or match[1] in versions:
            raise ValueError("Review changes to the parser dependency format")
        versions[match[1]] = match[2]
    if versions.keys() != {"ruamel.yaml", "json-five"}:
        raise ValueError("Review changed parser dependency set")
    return versions


def parser_delta(start, end):
    before, after = parser_versions(start), parser_versions(end)
    return [("CLI", name, before[name], after[name]) for name in sorted(before) if before[name] != after[name]]


def dependency_note(source, previous):
    parent = git("rev-parse", source + "^").strip()
    paths = git("diff", "--name-only", parent, source).splitlines()
    if "requirements.txt" not in paths:
        return ""
    # A batch needs the normal full release notes, not a single-PR attribution.
    if has_release_changes(previous, parent):
        return ""
    reader = release_helper("dependency-evidence.py")
    prs = api(f"{MAIN}/commits/{source}/pulls?per_page=100")
    pr, = [p for p in prs if p["merged_at"] and p["merge_commit_sha"] == source]
    if pr["user"]["id"] != reader["RENOVATE"] and not pr["head"]["ref"].startswith("pr-repair/"):
        return ""
    if paths != ["requirements.txt"]:
        return ""  # Mixed product changes use the existing full release path.
    result = reader["assess"](
        api=lambda path: api(f"{MAIN}/{path}"), repo_id=1497851691, branch="main",
        source=source, previous=git("rev-list", "-1", previous).strip(),
        workflow=".github/workflows/ci.yml", job="test", delta=parser_delta,
        repair_authors=[int(v) for v in os.environ.get("REPAIR_AUTHORS", "").split()],
    )
    if result["verdict"] != "qualified":
        raise ValueError("Review parser update: " + result["reason"])
    print(json.dumps(result, sort_keys=True))
    changes = ", ".join(f"{name} {old} to {new}" for _, name, old, new in result["delta"])
    return f"- Update manifest parsers: {changes} (#{result['pr']})."


def plan_release(app, sha):
    if sha != checkout_sha() or sha != main_sha():
        print("A newer main commit will be reconciled when its checks complete.")
        return None
    gate = release_helper("release-gate.py")
    try:
        gate["require_checks"](REPO, sha, REQUIRED_CHECKS, ACTION_APP_ID)
    except ValueError as error:
        print(f"Waiting for a green main commit: {error}")
        return None
    previous = latest_release()
    current = cli_version(checkout_file(CLI))
    if version_tuple(current) < version_tuple(previous):
        raise ValueError("CLI version is behind the latest published release")
    if version_tuple(current) > version_tuple(previous):
        if existing_tag(current):
            print(f"{current} is already reserved; finish publication at its original SHA.")
            return None
        contract = release_helper("release-changelog.py")
        contract["check"](checkout_file(CHANGELOG), current[1:])
        matches = [
            pr for pr in api(f"{MAIN}/commits/{sha}/pulls?per_page=100")
            if candidate(pr, sha, app) == current
        ]
        if len(matches) == 1 and pr_files(matches[0]["number"]) in ({CHANGELOG}, {CHANGELOG, CLI}):
            return "tag", current
        if matches:
            raise ValueError("ambiguous release PR or unexpected release PR changes")
        return "prepare", current
    if has_release_changes(previous, sha):
        major, minor, patch = version_tuple(previous)
        return "prepare", f"v{major}.{minor}.{patch + 1}"
    print("No release changes since the latest published tag.")
    return None


def publish_tag(tag, sha):
    if checkout_sha() != sha or main_sha() != sha:
        raise ValueError("verified commit is no longer current main")
    if existing_tag(tag):
        if api(f"{MAIN}/commits/refs/tags/{tag}")["sha"] != sha:
            raise ValueError(f"{tag} already points to a different commit")
        print(f"{tag} already points to the tested commit.")
        return
    if main_sha() != sha:
        raise ValueError("main advanced immediately before tagging")
    api(f"{MAIN}/git/refs", {"ref": f"refs/tags/{tag}", "sha": sha})
    if api(f"{MAIN}/commits/refs/tags/{tag}")["sha"] != sha:
        raise ValueError("tag read-back did not match the tested commit")
    if main_sha() != sha:
        raise ValueError(f"main advanced during reservation of {tag}; the tag stays at {sha}")
    print(f"Created {tag} at {sha}.")


def promote(tag, app):
    if latest_release() != tag:
        print(f"{tag} is no longer the latest release.")
        return
    plan = json.loads(subprocess.check_output(
        ["python3", str(ROOT / "tools/promote-release.py"), tag, "--json"], encoding="utf-8"
    ))
    if plan["tag"] != tag or set(plan["files"]) not in (set(), {"install.sh", "tools/sync-vendored.py"}):
        raise ValueError("unexpected installer and Pages promotion plan")
    put_pr(f"promote/{tag}", f"Promote Contractor {tag} setup defaults",
           f"Promote the installer and Pages pins to the verified immutable {tag} release at {plan['commit']}.",
           plan["files"], app, automerge=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "auto-prepare", "plan", "tag", "promote"))
    parser.add_argument("tag", nargs="?")
    args = parser.parse_args()
    if args.operation != "plan" and not re.fullmatch(TAG, args.tag or ""):
        parser.error("a stable vX.Y.Z tag is required")
    try:
        if args.operation == "tag":
            publish_tag(args.tag, os.environ["RELEASE_EVENT_SHA"])
            return
        slug = os.environ["RELEASE_PR_APP_SLUG"]
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            parser.error("expected the release PR App slug")
        app = f"{slug}[bot]"
        if args.operation == "plan":
            sha = os.environ["RELEASE_EVENT_SHA"]
            plan = plan_release(app, sha)
            if plan:
                operation, tag = plan
                source = git("rev-parse", sha + "^").strip() if operation == "tag" else sha
                note = dependency_note(source, latest_release())
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                    output.write(f"parser_note={note}\noperation={operation}\ntag={tag}\nsha={sha}\n")
        elif args.operation == "promote":
            promote(args.tag, app)
        else:
            if args.operation == "auto-prepare" and checkout_sha() != os.environ["RELEASE_EVENT_SHA"]:
                raise ValueError("release preparation checkout differs from the checked SHA")
            prepare(args.tag, app, automated=args.operation == "auto-prepare")
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"release automation: {error}\n")


if __name__ == "__main__":
    main()
