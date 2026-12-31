---
title: Sync and verification
slug: /operations
sidebar_position: 4
---

## Choose a GitHub Action operation {#operations}

Check out your repository first. Set `operation` on the Contractor step in the generated workflow. Use a release commit that includes these operations. Omit the input for the usual read-only `check`. The optional `root` input selects a repository directory and defaults to `.`.

    with:
      operation: plan

- `validate` checks the manifest, selectors and destination paths without requesting vendor files. The target files need not exist. Action setup still installs Python dependencies.
- `check` verifies the existing copies as described below.
- `check-urls` polls fixed URLs against recorded checksums without writing files.
- `plan` downloads each distinct URL per vendor to compare its hash with local files and recorded checksums. It reports proposed writes and executable changes without applying them.
- `sync` writes the files and manifest in the workspace. Use it only with a trusted manifest and review the diff before committing. It does not push changes.

The CLI equivalents are `--validate`, `--check`, `--check-urls`, `--plan` and `--strict`. Add `--id example` to focus on one vendor. Strict sync accepts a first GitHub download or a changed GitHub source URL. If the bytes change at a fixed URL or at the same tag, the sync stops before publishing that vendor. Earlier vendors may already have synced.

To accept a replacement, verify the new SHA-256 independently, update the file’s `digest` in the manifest and repeat strict sync. A preview cannot guarantee that the next download is identical. Running the CLI without flags retains its original behaviour and refreshes checksums automatically.

## Select files from an archive {#archives}

Use an archive-aware CLI and Action together. Versions through 1.0.19 may copy the whole download to the destination. Upgrade every writer and drift check before adding `archiveMember`. Leave the field out to keep an archive intact.

For a release attachment, repository file or direct URL, enter a path such as `dist/tool` in the optional archive field. Add one entry per destination. Match exact, case-sensitive paths with forward slashes. A leading `./` on an archive entry is ignored. Directories, links, wildcard selectors, missing members and duplicate matches cannot be selected. Only the declared targets are published. Set `executable` explicitly for scripts.

    "files": [
      {"archiveMember": "dist/tool", "target": "bin/tool", "executable": true},
      {"archiveMember": "docs/schema.json", "target": "schemas/tool.json"}
    ]

The SHA-256 of the whole download is `archiveDigest`. For a fixed URL, supply this value with the `sha256:` prefix on each selected file. The wizard uses the download checksum for this field. Polling and publisher checks compare the archive. The first sync records a separate `digest` for the extracted bytes. Later drift checks use that digest offline.

Strict sync rejects a changed archive at the same source even if the selected files are identical. Review `--plan`, independently verify the replacement archive and member hashes, then update the affected pins together. A changed GitHub version can refresh both hashes. Hosted completion still requires a pin-only PR and targets outside `.github`.

Supported formats are stored or deflated ZIP, tar and gzip-compressed tar. Each archive is limited to 64 MiB downloaded, 10,000 entries, 32 MiB per selected file and 128 MiB of selected data. A decompressed tar stream is limited to 128 MiB including skipped files. Scheduled URL checks retain their separate download limit.

## Watch fixed URLs {#check-urls}

On a trusted default branch, schedule a separate read-only job with `operation: check-urls`. Use a Contractor revision that includes this operation. The local equivalent is `python3 tools/sync-vendored.py --check-urls`. Add `--id example` to check a single vendor.

A changed SHA-256 or a failed request fails the job. A different hash says the file changed, not which version is newer. Review the source before running an explicit sync. This check leaves both the manifest and local files untouched.

Contractor uses a SHA-256 Content-Digest header when available. Otherwise it hashes the response as it downloads. A file over 25 MiB is skipped with a warning, even without a Content-Length header. A skipped file has not been verified. Set `"maxCheckBytes": 52428800` on an individual URL file to allow 50 MiB. This limit applies only to polling. Plan and sync can download the entire file.

To reuse strong ETags, pass `--etag-cache DIR` or the Action input `etag-cache`. Persist that directory between runs of the trusted branch. A validator applies only to the exact URL and SHA-256. A matching HTTP 304 saves the download. Weak validators and redirects fall back to checking the content.

If the publisher provides checksums, add `"checksumUrl": "https://example.org/SHA256SUMS"` to the file entry. Polling reads just this HTTPS file (up to 64 KiB). Supply a bare SHA-256 or one matching sha256sum entry for the download filename. Explicit sync verifies the bytes against that checksum before replacing files. A checksum from the same publisher detects inconsistencies but provides no independent authentication.

Contractor’s own weekly workflow uses a separate writer to propose only the Renovate schema and its recorded hash. The generic check never opens pull requests.

## How drift checks work {#drift}

Sync copies the upstream bytes and records their SHA-256. Keeping that checksum beside the file lets CI catch local edits and missing files. A fixed URL is checked against the recorded digest locally. For GitHub sources, Contractor checks upstream when the recorded digest predates the current pin or has no recorded source URL.

If Git normalizes line endings, add an exact path rule such as `vendor/checkout-LICENSE -text` to `.gitattributes` for each affected file. Stage the rule and the synced file together. For an already tracked file, use `git add --renormalize -- vendor/checkout-LICENSE` to stage its exact bytes again.

A changed checksum shows that bytes differ. Use the upstream version or changelog to judge release order when that matters.
