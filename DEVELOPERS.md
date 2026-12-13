# Developing Vendored

## Project layout

| Path                                                                | Purpose                                                  |
| ------------------------------------------------------------------- | -------------------------------------------------------- |
| [`tools/sync-vendored.py`](tools/sync-vendored.py)                  | Python CLI, manifest validation, sync and drift checks   |
| [`schemas/vendored.schema.json`](schemas/vendored.schema.json)      | Published manifest schema                                |
| [`default.json`](default.json) and [`examples/`](examples/)         | Consumer-facing Renovate preset and self-hosted examples |
| [`site/`](site/) and [`tools/build-pages.py`](tools/build-pages.py) | Wizard and user manual on GitHub Pages                   |
| [`docs/sync-paths.mmd`](docs/sync-paths.mmd)                        | Mermaid source for the README diagram                    |

## Run checks locally

Use Python 3.10 or newer with pytest, Node.js, and ShellCheck. Run the Python tests on a POSIX filesystem to exercise the executable-bit behavior.

The managed Python runtime follows the default Python shipped by our chosen Ubuntu LTS baseline. It is Python 3.12 from Ubuntu 24.04 LTS today. The composite Action and project workflows select the minor version so `setup-python` can use a current patch. Renovate allows patch releases within the selected minor for each job. CI also tests Python 3.10 during the Ubuntu 22.04 LTS transition. Announce any increase to the CLI minimum before updating the compatibility job, and review the 3.10 floor when Ubuntu 22.04 standard support ends on 31 May 2027. [Ubuntu Python versions](https://ubuntu.com/developers/docs/reference/availability/python/) · [Ubuntu 22.04 support lifecycle](https://ubuntu.com/22-04)

```sh
python3 -m pytest tests/ -q
node --test tests/test_setup_wizard.mjs
shellcheck install.sh tools/verify-release-artifacts.sh
```

The repository’s own `vendored.json` tracks the Renovate schema. Run `python3 tools/sync-vendored.py --check` to check the copy, or run sync explicitly to refresh it.

Trunk is available for local linting. CI validates the Renovate configs with the version pinned in the CI workflow.

## Preview the wizard and manual

```sh
python3 tools/build-pages.py /tmp/vendored-pages
python3 -m http.server --directory /tmp/vendored-pages 8000
```

Open `http://localhost:8000/` for the wizard or `/guide.html` for the manual. The build uses the same stylesheet for both pages and bundles the wizard’s templates and JavaScript into its page.

Edit the Mermaid source to change the README diagram. The [publish workflow](.github/workflows/diagram.yml) renders it on changes to that file on `main` and publishes the SVG to `diagram-assets`.

## Release maintenance

Cut releases from tested `main` commits. The [release workflow](.github/workflows/release.yml) builds both archives and the SBOM, signs and attests the checksums, verifies them, then publishes the assets. See the [user manual](https://forbish.github.io/vendored/guide.html#verify-release) for verification of public downloads.

Before creating the tag, move the applicable Unreleased entries into the numbered changelog section and confirm CI and security checks passed on the exact commit. Preview the generated GitHub notes against the previous tag. Review publishing workflow updates separately.

After publication, verify the immutable release and exact asset list with `gh release verify`. Compare the downloaded archives and SBOM with the signed checksum manifest before promoting the release as the setup default. Update the release tag and pinned commit in `tools/sync-vendored.py` and `install.sh` in a follow-up PR. Keep the expected values in the Pages and installer tests in sync.
