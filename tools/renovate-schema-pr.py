"""Review-only fixed URL pilot. The only writable paths are the schema and its manifest."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
REPO = "forbish/contractor"
URL = "https://docs.renovatebot.com/renovate-schema.json"
MANIFEST = ".github/contractor.json5"
TARGET = ".github/renovate-schema.json"
BRANCH = "contractor/renovate-schema"
BOT = "contractor-release"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def source(root):
    text = (root / MANIFEST).read_bytes().decode()
    vendor, = [v for v in json.loads(text)["vendors"] if v["id"] == "renovate-schema"]
    file, = vendor["files"]
    require(vendor["fetch"] == {"type": "url-files"} and file["url"] == URL
            and file["target"] == TARGET and not file.get("executable")
            and not file.get("checksumUrl"), "Unexpected schema mapping")
    old = file["digest"]
    require(text.count(old) == 1 and digest((root / TARGET).read_bytes()) == old, "Stale schema")
    return text, old


def proposal(root, candidate):
    text, old = source(root)
    require(candidate.is_file() and not candidate.is_symlink()
            and candidate.stat().st_size <= 25 * 1024 * 1024, "Invalid download")
    data = candidate.read_bytes()
    schema = json.loads(data.decode())
    require(schema.get("$id") == URL and schema.get("type") == "object"
            and isinstance(schema.get("properties"), dict)
            and re.fullmatch(r"\d+\.\d+\.\d+", schema.get("x-renovate-version", "")),
            "Unexpected Renovate schema")
    new = digest(data)
    require(old != new, "No update needed")
    return {MANIFEST: text.replace(old, new), TARGET: data.decode()}


def prepare(folder):
    source(ROOT)
    cli = runpy.run_path(str(ROOT / "tools/sync-vendored.py"))
    manifest = cli["load_manifest"](ROOT / MANIFEST)
    vendor, = manifest.select(["renovate-schema"])
    file, = vendor.files
    require(file.max_check_bytes <= cli["DEFAULT_CHECK_BYTES"], "Unexpected pilot limit")
    candidate = folder / "schema.json"
    try:
        new = cli["poll_url"](file, cli["default_urlopen"], folder / "etags", candidate)
    except cli["SizeLimitExceeded"]:
        print("::warning::Skipping Renovate schema over the polling limit")
        return
    if new == file.digest:
        print("Renovate schema unchanged")
        return
    proposal(ROOT, candidate)
    print("Changed Renovate schema:", new)
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("changed=true", file=out)


def publish(writer, base, files):
    api = writer["api"]
    prefix = "repos/" + REPO
    main = api(prefix + "/branches/main")
    require(main["protected"] and main["commit"]["sha"] == base, "Stale or unprotected main")
    existing = api(f"{prefix}/pulls?state=open&head=forbish:{BRANCH}")
    if existing:
        pr, = existing
        require(pr["user"]["login"] == BOT + "[bot]" and pr["base"]["ref"] == "main"
                and pr["head"]["repo"]["full_name"] == REPO and not pr["auto_merge"],
                "Unexpected PR on pilot branch")
        print("Leaving existing PR for review:", pr["html_url"])
        return
    require(not api(f"{prefix}/git/matching-refs/heads/{BRANCH}"), "Review existing branch before retry")
    writer["open_generated_pr"](
        REPO, "main", base, BOT, BRANCH, "Refresh Renovate configuration schema",
        f"Review the new [publisher schema]({URL}) and its recorded SHA-256. "
        "The URL is unchanged. This check detects changed bytes, not version order.",
        files, False,
    )


if __name__ == "__main__":
    mode, path = sys.argv[1:]
    if mode == "prepare":
        prepare(Path(path))
    else:
        require(mode == "publish" and os.environ["APP_SLUG"] == BOT
                and os.environ["GITHUB_REPOSITORY"] == REPO
                and os.environ["GITHUB_REF"] == "refs/heads/main", "Unexpected writer")
        helper = runpy.run_path(str(ROOT / ".github/scripts/open-pages-pin-pr.py"))
        publish(helper, os.environ["GITHUB_SHA"], proposal(ROOT, Path(path) / "schema.json"))
