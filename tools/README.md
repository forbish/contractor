# tools/

| File               | Purpose                                                                                                                                       |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `sync-vendored.py` | Fetches the files declared in [`../.github/contractor.json5`](../.github/contractor.json5) at their pinned versions. See the [root README](../README.md) for usage. |
| `verify-release-artifacts.sh` | Verifies release `checksums.txt` via cosign keyless signature, checks archive hashes, and optionally verifies GitHub attestation. |
