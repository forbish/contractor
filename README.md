# Vendored

A Renovate extension that keeps files from third-party vendors up to date in your repository. Renovate finds new versions, and Vendored copies the pinned files into Git and checks them for drift.

[![CI](https://github.com/forbish/vendored/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/forbish/vendored/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/forbish/vendored)](https://github.com/forbish/vendored/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Setup wizard](https://forbish.github.io/vendored/) · [User manual](https://forbish.github.io/vendored/guide.html) · [Developer guide](DEVELOPERS.md)

## Supported scenarios

| Scenario                                                     | How it works                                                                                                                         |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| Track a named GitHub release asset without a package manager | Renovate tracks the release version. Vendored copies the named asset.                                                                |
| Track a file in GitHub source code                           | Vendored copies the exact repository path at a tag or a pinned commit. Renovate can track the tag or follow a Git ref by commit SHA. |
| Refresh a file at a fixed URL                                | Run sync to fetch the file and record its SHA-256. The CI drift check compares your local copy with the stored digest.               |

## Quick start

1. Open the [setup wizard](https://forbish.github.io/vendored/) and select what to copy, where it belongs, and how to handle updates.
2. Add the generated files to your repo. Import an existing `vendored.json` first, and merge generated Renovate settings into any existing config.
3. Run the wizard’s first-sync command, review the diff, and commit the manifest, vendored files, and drift workflow.

For a terminal-only setup, see the [manual setup guide](https://forbish.github.io/vendored/guide.html#manual-setup). The [manifest schema](schemas/vendored.schema.json) provides editor validation.

## Renovate

| Mode                                                                                       | Who refreshes the files                                                                           |
| ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------- |
| [Hosted Renovate](https://forbish.github.io/vendored/guide.html#hosted-renovate)           | Renovate opens a PR with the new pin. You run sync on that branch and commit the refreshed files. |
| [Self-hosted Renovate](https://forbish.github.io/vendored/guide.html#self-hosted-renovate) | Your runner syncs the files and digests into the same PR.                                         |
| [Manual](https://forbish.github.io/vendored/guide.html#manual-sync)                        | You choose when to update the pin or refresh the URL and run sync yourself.                       |

[![How tracked sources become vendored files in a Renovate pull request](https://raw.githubusercontent.com/forbish/vendored/diagram-assets/sync-paths.svg)](docs/sync-paths.mmd)

[Mermaid source](docs/sync-paths.mmd) · [Full-size SVG](https://raw.githubusercontent.com/forbish/vendored/diagram-assets/sync-paths.svg)
