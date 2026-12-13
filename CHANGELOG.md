# Changelog

## [Unreleased]

## [1.0.1]

- Hardened downloads, sync and bootstrap writes so interrupted operations can be retried. Sync rejects invalid destinations and preserves existing file permissions.
- Scoped self-hosted Renovate sync to the manifest entry being updated and kept generated branch filters literal.
- Standardized the managed runtime on Python 3.12, the Ubuntu 24.04 LTS default. Kept Python 3.10 compatibility for Ubuntu 22.04 users.
- Added a private security reporting guide, a checked-in changelog, and categorized GitHub release notes.

## [1.0.0]

- Released the CLI for fetching, pinning and checking third-party files against recorded SHA-256 digests.
- Added the GitHub Pages setup wizard, a manifest schema and an opt-in Renovate preset for tracking source updates.
- Published source archives alongside checksums, a Sigstore bundle and an SBOM.

[Unreleased]: https://github.com/forbish/vendored/compare/v1.0.1...HEAD
[1.0.1]: https://github.com/forbish/vendored/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/forbish/vendored/releases/tag/v1.0.0
