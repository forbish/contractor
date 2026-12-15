"""Plan the Vendored installer and Pages promotion for a verified release."""

import argparse
import difflib
import json
import re
import subprocess
from pathlib import Path


REPO = "forbish/contractor"
ROOT = Path(__file__).resolve().parents[1]
PINS = {
    "install.sh": ("RELEASE_TAG", "RELEASE_REF"),
    "tools/sync-vendored.py": ("VENDORED_RELEASE_TAG", "VENDORED_ACTION_REF"),
}


def gh(*args):
    return json.loads(subprocess.check_output(["gh", *args], encoding="utf-8"))


def verified_commit(tag):
    if not re.fullmatch(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", tag):
        raise ValueError("expected a stable tag such as v1.2.3")

    release = gh("api", f"repos/{REPO}/releases/tags/{tag}")
    if release["draft"] or release["prerelease"] or not release["immutable"] or release["tag_name"] != tag:
        raise ValueError("promotion requires a published, immutable stable release")

    prefix = f"contractor-{tag}"
    expected = {f"{prefix}.tar.gz", f"{prefix}.zip", "checksums.txt", "checksums.txt.sigstore.json", "sbom.spdx.json"}
    assets = {asset["name"]: asset["digest"] for asset in release["assets"]}
    if assets.keys() != expected:
        raise ValueError("published assets do not match the release contract")

    verification = gh("release", "verify", tag, "-R", REPO, "--format", "json")
    statement = verification["verificationResult"]["statement"]
    ref = gh("api", f"repos/{REPO}/git/ref/tags/{tag}")["object"]["sha"]
    subjects = statement["subject"]
    predicate = statement["predicate"]
    if predicate["repository"] != REPO or predicate["tag"] != tag or not any(
        subject["digest"].get("sha1") == ref for subject in subjects
    ):
        raise ValueError("verified attestation does not match the release tag")
    digests = {subject["name"]: f'sha256:{subject["digest"]["sha256"]}' for subject in subjects if "name" in subject}
    if digests != assets:
        raise ValueError("verified attestation does not match the published asset digests")

    sha = gh("api", f"repos/{REPO}/commits/refs/tags/{tag}")["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("release tag did not resolve to a full commit SHA")
    return sha


def replace_pin(text, name, value, pattern):
    line = rf'^({name}[ \t]*=[ \t]*")({pattern})("$)'
    matches = list(re.finditer(line, text, re.M))
    if len(matches) != 1:
        raise ValueError(f"expected one {name} assignment")
    match = matches[0]
    return text[:match.start(2)] + value + text[match.end(2):], match[2]


def promotion(tag, sha, inputs):
    files = {}
    previous = set()
    for path, (tag_key, ref_key) in PINS.items():
        text, old_tag = replace_pin(inputs[path], tag_key, tag, r"v[0-9]+\.[0-9]+\.[0-9]+")
        text, old_ref = replace_pin(text, ref_key, sha, r"[0-9a-f]{40}")
        previous.add((old_tag, old_ref))
        if text != inputs[path]:
            files[path] = text

    if len(previous) != 1:
        raise ValueError("installer and Pages source pins disagree; reconcile them first")
    old_tag, old_ref = previous.pop()
    if tag == old_tag and sha != old_ref:
        raise ValueError("installed tag is already pinned to a different commit")
    if tuple(map(int, tag[1:].split("."))) < tuple(map(int, old_tag[1:].split("."))):
        raise ValueError("refusing to promote an older release")
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--json", action="store_true", help="Emit proposed file contents for a PR writer")
    args = parser.parse_args()
    try:
        sha = verified_commit(args.tag)
        inputs = {path: (ROOT / path).read_text(encoding="utf-8") for path in PINS}
        files = promotion(args.tag, sha, inputs)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"release promotion: {error}\n")

    if args.json:
        print(json.dumps({"tag": args.tag, "commit": sha, "files": files}))
    else:
        for path, updated in files.items():
            print("".join(difflib.unified_diff(
                inputs[path].splitlines(keepends=True), updated.splitlines(keepends=True),
                fromfile=path, tofile=path,
            )), end="")


if __name__ == "__main__":
    main()
