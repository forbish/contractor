---
title: Sources and manifests
slug: /sources
sidebar_position: 2
---

## File sources {#sources}

### `github-release-asset`

Downloads a named attachment from a GitHub release. Renovate can track the published release version.

### `github-tagged-files`

Copies exact paths from the source tree at a tag. The manifest can track Git tags or published GitHub releases. Contractor fetches the source tree in either case.

### `github-ref-files`

Copies exact paths at a pinned commit SHA. Renovate can follow a named ref and propose a new commit SHA.

### `url-files`

Copies a file from an explicit URL and records its SHA-256. Run sync to refresh a file whose URL stays the same, or edit the URL to select a different download.

See the [manifest schema](https://github.com/forbish/contractor/blob/main/schemas/contractor.schema.json) for the supported fields. Use repository paths without symlinks for destinations. To authenticate GitHub downloads, set `GITHUB_TOKEN`, `RENOVATE_TOKEN`, or `GH_TOKEN`. Use a POSIX filesystem for executable targets. On Windows, run sync and Git from a WSL checkout on the Linux filesystem.

## Where Contractor looks for the manifest {#locations}

Use one manifest per repository. New projects use `.github/contractor.json5` alongside `.github/renovate.json5`. Contractor checks `contractor.json`, `contractor.jsonc` and `contractor.json5` at the root, then in `.github/` and `.gitlab/`. It next checks `.contractorrc` and the same three extensions at the root. The first match wins. Legacy `contractor.yml` and `vendored.json` are CLI fallbacks.

The Renovate preset matches every supported Contractor path. When moving a manifest, remove the old copy and update any self-hosted `matchFileNames` and `fileFilters`. File targets remain relative to the repository root. The wizard marks tag formats that it cannot track for manual updates.
