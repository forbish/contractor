# <img src="docs/contractor.svg" width="32" height="36" align="absmiddle" alt=""> Contractor

A Renovate extension that keeps files from third-party vendors up to date in your repository. Renovate finds new versions, and Contractor copies the pinned files into Git and checks them for drift.

[![CI](https://github.com/forbish/contractor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/forbish/contractor/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/forbish/contractor)](https://github.com/forbish/contractor/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Setup wizard](https://forbish.github.io/contractor/) · [User manual](https://forbish.github.io/contractor/guide.html) · [Developer guide](DEVELOPERS.md)

## Supported scenarios

| Scenario                                                     | How it works                                                                                                                         |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| Track a named GitHub release asset without a package manager | Renovate tracks the release version. Contractor copies the named asset.                                                                |
| Track a file in GitHub source code                           | Contractor copies the exact repository path at a tag or a pinned commit. Renovate can track the tag or follow a Git ref by commit SHA. |
| Refresh a file at a fixed URL                                | Run sync to fetch the file and record its SHA-256. The CI drift check compares your local copy with the stored digest.               |

## Quick start

1. Open the [setup wizard](https://forbish.github.io/contractor/) and select what to copy, where it belongs, and how to handle updates.
2. Add the generated files to your repo. Import an existing manifest first, and merge generated Renovate settings into any existing config.
3. Run the wizard’s first-sync command, review the diff, and commit the manifest, vendored files, and drift workflow.

Use one manifest per repository. New projects use `.github/contractor.json5` alongside `.github/renovate.json5`. Existing manifest paths remain supported. The [manual](https://forbish.github.io/contractor/guide.html#hosted-renovate) lists the search order and legacy filenames.

For a terminal-only setup, see the [manual setup guide](https://forbish.github.io/contractor/guide.html#manual-setup). The [manifest schema](schemas/contractor.schema.json) provides editor validation.

## Renovate

| Mode                                                                                       | Who refreshes the files                                                                           |
| ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------- |
| [Hosted Renovate](https://forbish.github.io/contractor/guide.html#hosted-renovate)           | Renovate opens a PR with the new pin. You run sync on that branch and commit the refreshed files. |
| [Self-hosted Renovate](https://forbish.github.io/contractor/guide.html#self-hosted-renovate) | Your runner syncs the files and digests into the same PR.                                         |
| [Manual](https://forbish.github.io/contractor/guide.html#manual-sync)                        | You choose when to update the pin or refresh the URL and run sync yourself.                       |

### How updates flow

```mermaid
flowchart TB
    accTitle: How Contractor tracks and syncs upstream files
    accDescr: Renovate updates pins for GitHub sources. A maintainer syncs a hosted Renovate PR, or the self-hosted runner syncs before opening it. A fixed URL is refreshed explicitly. Contractor records checksums and checks the committed copies for drift.

    subgraph Sources["Sources in the Contractor manifest"]
        direction LR
        Asset["Release asset<br/>Track release version"]
        Tag["Repository file at a tag<br/>Track Git tag"]
        Ref["Repository file on a Git ref<br/>Track commit SHA"]
        URL["Fixed URL<br/>Check SHA-256 on sync"]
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
    Hosted -->|Maintainer syncs the PR branch| Sync
    Runner --> Sync
    URL -.->|Explicit refresh| Sync
```
