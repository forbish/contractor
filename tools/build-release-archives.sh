#!/usr/bin/env bash
set -euo pipefail

output=$1
ref=$2
[[ $ref =~ ^(v[0-9]+[.][0-9]+[.][0-9]+|[a-f0-9]{40})$ ]]
mkdir -p "$output"
archive="contractor-$ref"
prefix="contractor-${ref#v}/"
git archive --format=tar.gz --prefix="$prefix" -o "$output/$archive.tar.gz" HEAD
git archive --format=zip --prefix="$prefix" -o "$output/$archive.zip" HEAD
python3 - "$output/$archive" "$prefix" <<'PY'
import subprocess
import sys
import tarfile
import zipfile

archive, prefix = sys.argv[1:]
with tarfile.open(archive + ".tar.gz") as tar, zipfile.ZipFile(archive + ".zip") as zipped:
    if zipped.testzip() is not None:
        raise SystemExit("Invalid ZIP member")
    for path in ("tools/sync-vendored.py", "install.sh", "action.yml", "requirements.txt"):
        expected = subprocess.check_output(["git", "show", "HEAD:" + path])
        member = tar.getmember(prefix + path)
        if not member.isfile() or tar.extractfile(member).read() != expected or zipped.read(prefix + path) != expected:
            raise SystemExit(f"Packaged content differs from source: {path}")
PY
