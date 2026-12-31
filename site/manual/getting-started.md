---
title: Getting started
slug: /getting-started
sidebar_position: 1
---

## Keep Renovate’s schema in your repository

When VS Code can’t reach [Renovate’s JSON schema](https://docs.renovatebot.com/json-schema/), completions and validation for `renovate.json` can stop working. Keep a checked-in copy at `.github/schemas/renovate-schema.json` so everyone on the project can use the same schema, even when the remote endpoint is unavailable.

Contractor’s manifest records the download URL, destination and SHA-256 of the bytes you want to keep. Download the schema once and print its checksum for the manifest.

```sh
(
  set -eu
  schema=$(mktemp)
  trap 'rm -f "$schema"' EXIT
  curl -fsSL https://docs.renovatebot.com/renovate-schema.json -o "$schema"
  sha256sum "$schema"
)
```

On macOS, use `shasum -a 256 "$schema"` in place of `sha256sum "$schema"`. Use the 64-character hash at the start of the output.

After syncing with the wizard or terminal below, set `$schema` in your existing repository-root `renovate.json`:

```json
{
  "$schema": "./.github/schemas/renovate-schema.json"
}
```

Commit the schema, manifest and updated config together. For a `renovate.json` inside `.github/`, use `./schemas/renovate-schema.json` instead. To detect upstream schema changes, add [scheduled URL checks](operations.md#check-urls). Review a change before updating the pinned checksum and syncing again.

## First sync with the wizard {#setup}

1.  Open the [setup wizard](setup.mdx). Import your existing manifest if you have one.
2.  Choose **Direct URL**. Enter `https://docs.renovatebot.com/renovate-schema.json`, the SHA-256 above and `.github/schemas/renovate-schema.json` as the destination. Choose **Add file**, then **Choose updates**.
3.  Choose **Manual sync** for this fixed URL and set your default branch. Save the manifest and drift workflow at the paths shown. Review imported files for lost comments before saving.
4.  In the generated command, add `--strict` to the sync invocation (the one without `--check`) to require the pinned SHA-256. Run the command from the repository root with Python 3.12, curl and a POSIX shell.
5.  Review `git status` and the file contents. Point VS Code at the local schema using the `$schema` setting above.

### Python compatibility

Python 3.12 is the recommended runtime. It is the [default in Ubuntu 24.04 LTS](https://ubuntu.com/developers/docs/reference/availability/python/), which Contractor uses as its runtime baseline. The CLI still supports Python 3.10 for users on Ubuntu 22.04 LTS while they upgrade. Python.org ended support for 3.10 in October 2026, so use an interpreter that continues to receive security updates from your operating system vendor, or upgrade to a maintained Python version.

## Set up from the terminal {#manual-setup}

Run the installer from your repository root with Python 3.10 or newer.

```sh
curl -fsSL https://raw.githubusercontent.com/forbish/contractor/main/install.sh | sh
```

It installs `tools/sync-vendored.py`, creates a starter manifest and drift workflow, and adds the Renovate preset when it can safely edit the configuration. Set the workflow’s push filter to your default branch if it differs from `main`. To replace an installed copy, set `VENDORED_REPLACE=1` for `sh`. Set `VENDORED_REF` to install an explicit ref.

Install the pinned manifest dependencies in a Python virtual environment using the command printed by the installer.

Add this entry to `.github/contractor.json5` and replace `<sha256>` with the hash above. Keep any existing vendor entries.

```json
{
  "vendors": [
    {
      "id": "renovate-schema",
      "fetch": {
        "type": "url-files"
      },
      "files": [
        {
          "url": "https://docs.renovatebot.com/renovate-schema.json",
          "target": ".github/schemas/renovate-schema.json",
          "digest": "sha256:<sha256>"
        }
      ]
    }
  ]
}
```

```sh
python3 tools/sync-vendored.py --strict --id renovate-schema
python3 tools/sync-vendored.py --check --id renovate-schema
```
