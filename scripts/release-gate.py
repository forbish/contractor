"""Verify release metadata and existing checks without building or publishing."""

import argparse
import json
import re
import runpy
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode


def gh_json(*args):
    return json.loads(subprocess.check_output(["gh", "api", *args], encoding="utf-8"))


def check_node_version(version):
    package = json.loads(Path("package.json").read_text(encoding="utf-8"))
    lock = json.loads(Path("package-lock.json").read_text(encoding="utf-8"))
    versions = {
        "package.json": package.get("version"),
        "package-lock.json": lock.get("version"),
        "package-lock.json root package": lock.get("packages", {}).get("", {}).get("version"),
    }
    mismatches = [f"{name}={found!r}" for name, found in versions.items() if found != version]
    if mismatches:
        raise ValueError(f"expected version {version} in {', '.join(mismatches)}")


def validate_checks(names):
    if (not isinstance(names, list) or not names
            or not all(isinstance(name, str) and name.strip() == name and name for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("expected a nonempty JSON array of distinct check names")
    return names


def release_checks(value="@.github/release-checks.json"):
    """Read policy beside the trusted scripts, independent of the candidate worktree."""
    if value == "@.github/release-checks.json":
        root = Path(__file__).resolve().parents[1]
        policy = root / ".github" / "release-checks.json"
        if policy.resolve() != policy or not policy.is_file():
            raise ValueError("missing or redirected .github/release-checks.json")
        value = policy.read_text(encoding="utf-8")
    return validate_checks(json.loads(value))


def require_checks(repository, sha, names, app_id, wait_seconds=0):
    validate_checks(names)
    if type(app_id) is not int or app_id <= 0:
        raise ValueError("expected a positive App ID")
    deadline = time.monotonic() + wait_seconds
    pending = list(names)
    while pending:
        remaining = []
        for name in pending:
            query = urlencode({"check_name": name, "app_id": app_id, "filter": "latest", "per_page": 100})
            pages = gh_json("--paginate", "--slurp", f"repos/{repository}/commits/{sha}/check-runs?{query}")
            found = [
                check for page in pages for check in page["check_runs"]
                if check["head_sha"] == sha and check["name"] == name and check["app"]["id"] == app_id
            ]
            if any(check["status"] == "completed" and check["conclusion"] != "success" for check in found):
                raise ValueError(f"{name!r} from App {app_id} must succeed on {sha}")
            if not found or any(check["status"] != "completed" for check in found):
                remaining.append(name)
        if not remaining:
            return
        seconds_left = deadline - time.monotonic()
        if seconds_left <= 0:
            raise ValueError(f"{', '.join(remaining)!r} from App {app_id} must succeed on {sha}")
        pending = remaining
        time.sleep(min(10, seconds_left))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--profile", choices=("source", "node"), required=True)
    parser.add_argument("--repository")
    parser.add_argument("--sha")
    parser.add_argument("--checks", help="JSON check array or @.github/release-checks.json")
    parser.add_argument("--app-id", type=int, default=15368)
    parser.add_argument("--wait-seconds", type=int, choices=range(0, 241), default=0, metavar="0..240")
    parser.add_argument("--notes-file", type=Path)
    args = parser.parse_args()

    contract = runpy.run_path(str(Path(__file__).with_name("release-changelog.py")))
    try:
        version = contract["version_from_tag"](args.tag)
        changelog = Path("CHANGELOG.md").read_text(encoding="utf-8")
        contract["check"](changelog, version)
        if args.profile == "node":
            check_node_version(version)
        if args.checks is not None or args.repository is not None or args.sha is not None:
            if not args.repository or not contract["REPOSITORY"].fullmatch(args.repository):
                raise ValueError("expected repository OWNER/REPO")
            if not args.sha or not re.fullmatch("[0-9a-f]{40}", args.sha):
                raise ValueError("expected the full tested commit SHA")
            if args.checks is None:
                raise ValueError("expected required check names and a positive App ID")
            checkout = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
            if checkout != args.sha:
                raise ValueError(f"checkout {checkout} differs from the tested SHA {args.sha}")
            require_checks(args.repository, args.sha, release_checks(args.checks), args.app_id, args.wait_seconds)
        if args.notes_file:
            headings = contract["sections"](changelog)
            index = next(index for index, heading in enumerate(headings) if heading[1] == version)
            notes = contract["section_body"](changelog, headings, index)
            notes = re.sub(r"(?m)^\[[^\]]+\]:[^\n]*$", "", notes).rstrip()
            args.notes_file.write_text(notes + "\n", encoding="utf-8")
        print(f"Release gate passed for {args.tag}.")
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"release gate: {error}\n")


if __name__ == "__main__":
    main()
