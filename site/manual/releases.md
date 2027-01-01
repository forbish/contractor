---
title: Verify releases
slug: /releases
sidebar_position: 5
---

## Verify a Contractor release {#verify-release}

Download all assets from the [release page](https://github.com/forbish/contractor/releases) into one directory. With Cosign and GitHub CLI installed, run the verifier from the Contractor checkout.

```
tools/verify-release-artifacts.sh --dir <download-dir> --tag vX.Y.Z
```

The verifier checks the signature and provenance of the checksum manifest, then matches it against both archives and the SBOM.
