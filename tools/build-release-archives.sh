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
git show HEAD:tools/sync-vendored.py | cmp - <(tar -xOzf "$output/$archive.tar.gz" "${prefix}tools/sync-vendored.py")
python3 -m zipfile --test "$output/$archive.zip"
