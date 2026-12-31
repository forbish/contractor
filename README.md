<p align="center">
  <img src="assets/readme-banner.jpg" width="320" alt="">
</p>

# Contractor

[![CI](https://github.com/forbish/contractor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/forbish/contractor/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/forbish/contractor)](https://github.com/forbish/contractor/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Renovate tracks the versions. Contractor delivers the files.**

Contractor is a Renovate extension for keeping files from third-party vendors up to date in your repository. Use it when you need a single script, schema or configuration file and would otherwise copy it by hand.

[Setup wizard](https://forbish.github.io/contractor/setup/) · [User manual](https://forbish.github.io/contractor/) · [Developer guide](DEVELOPERS.md)

## What can I bring in?

| What you need                 | What Renovate tracks         | What Contractor copies                 |
| ----------------------------- | ---------------------------- | -------------------------------------- |
| A file from a GitHub release  | Release version              | A named release attachment             |
| Files inside a ZIP, tar or tar.gz | The enclosing source's pin | Only the named members, each at its own destination |
| A file in a GitHub repository | Git tag or published release | A path in the source tree at that tag  |
| A file from a moving branch   | Commit SHA of a Git ref      | A path at the pinned commit            |
| A file at a fixed URL         | Optional scheduled SHA-256 check | Review changed bytes before syncing |

## Give Contractor its first job

1. Open the [setup wizard](https://forbish.github.io/contractor/setup/). Choose a source and a destination for each file, or import an existing manifest.
2. Save the manifest and CI workflow. For automatic updates, merge the generated Renovate settings into your existing config and make sure Renovate is running.
3. Run the first sync from your repository root. Review and commit the files, their checksums in the manifest and the configuration together.

The manifest is your contract. It records where each file comes from, where it belongs and what version or checksum to expect. Keep one per repository, usually at `.github/contractor.json5`. [See an example](https://forbish.github.io/contractor/getting-started/#manual-setup) · [Manifest schema](schemas/contractor.schema.json)

## GitHub Action

After checkout, choose an operation with the [Contractor File Sync Action](action.yml).
The default is `check`. Only `sync` writes to the working tree. It never commits, pushes or opens a PR.

| Operation | What it does |
| --- | --- |
| `validate` | Check manifest settings and target paths before downloading any files. |
| `check` | Detect missing or modified files and missing executable bits. |
| `plan` | Download upstream content and show proposed changes, including SHA-256 values, without writing files. |
| `sync` | Apply changes to a trusted checkout. Reject changed checksums unless the GitHub source changed. |

[Choose an operation and review checksum changes](https://forbish.github.io/contractor/operations/#operations)

### Copy selected files from an archive

Use a CLI and Actions revision that includes archive support. Versions through 1.0.19 do not understand member selection. An older client can copy the entire download to a member's destination.

```json
{
  "vendors": [{
    "id": "tools",
    "depName": "example/tools",
    "datasource": "github-releases",
    "versioning": "semver",
    "currentValue": "v1.2.3",
    "fetch": {"type": "github-release-asset", "repo": "example/tools", "asset": "tools.tar.gz"},
    "files": [
      {"archiveMember": "dist/run", "target": "bin/run", "executable": true},
      {"archiveMember": "dist/schema.json", "target": "schemas/tools.json"}
    ]
  }]
}
```

Each `archiveMember` names one regular file. Use exact paths with forward slashes. Contractor downloads the archive once per vendor URL, records its `archiveDigest` and checks each output against its own `digest`. For a fixed URL, supply the verified `archiveDigest` before the first sync. Use `--plan` to review changes and `--strict` to apply them. See the [archive rules and limits](site/manual/operations.md#archives).

## How updates flow

Review the pin, files and checksums in one pull request.

- **Hosted Renovate** opens the pin PR. The optional [completion workflow](examples/hosted-workflow.yml.in) adds the files and checksums in a second commit. It needs a dedicated GitHub App and a release that includes [the hosted Action](hosted/action.yml). You can also sync the PR branch yourself.
- **[Self-hosted Renovate](https://forbish.github.io/contractor/updates/#self-hosted-renovate)** runs Contractor before opening the PR.

The [CI check](https://forbish.github.io/contractor/operations/#drift) catches missing or modified copies. For fixed URLs it checks the committed file against its recorded SHA-256. Schedule `check-urls` separately to detect upstream changes without writing files. Downloads over 25 MiB are skipped by default.

<details>
<summary>Show the update diagram</summary>

```mermaid
flowchart TB
    accTitle: How Contractor tracks and syncs upstream files
    accDescr: Renovate updates pins for GitHub sources. Contractor completes a hosted Renovate PR, or the self-hosted runner syncs before opening it. An optional scheduled check compares fixed URLs before explicit refresh. Contractor records checksums and checks the committed copies for drift.

    subgraph Sources["Sources in the Contractor manifest"]
        direction LR
        Asset["Release asset<br/>Track release version"]
        Tag["Repository file at a tag<br/>Track Git tag"]
        Ref["Repository file on a Git ref<br/>Track commit SHA"]
        URL["Fixed URL<br/>Optional SHA-256 check"]
    end

    subgraph Renovate["Renovate"]
        Pin["Find an update and change the pin"]
        Pin --> Hosted["Hosted<br/>Open a PR with the new pin"]
        Pin --> Runner["Self-hosted<br/>Run Contractor before opening the PR"]
    end

    subgraph Contractor["Contractor"]
        Sync["Copy files and record SHA-256 digests"]
        Sync --> PR["Review the files, digests, and any new pin in one PR"]
        PR --> Drift["CI action checks committed files for drift"]
    end

    Asset --> Pin
    Tag --> Pin
    Ref --> Pin
    Hosted -->|Complete the same PR| Sync
    Runner --> Sync
    URL -.->|Review then refresh| Sync
```

</details>
