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

Before preparing a release PR, set `__version__` in `tools/sync-vendored.py` to the release version and merge that change. Prepare the release PR with `python3 scripts/release-changelog.py prepare --repository forbish/vendored --tag TAG --previous-tag PREVIOUS`. Review and commit the generated changelog, then confirm CI and security checks passed on the exact commit before tagging. The publisher requires the CLI version and a non-empty changelog section to match the tag.

After publication, verify the immutable release and exact asset list with `gh release verify`. Compare the downloaded archives and SBOM with the signed checksum manifest before promoting the release as the setup default. Run `python3 tools/promote-release.py TAG` to preview the installer and Pages pin changes from the verified release, or use `--json` to supply the proposed files to a PR writer. Submit them together in a follow-up PR. The tests check that the installer and wizard agree on the tag and commit.

### Release automation

Run **Release automation** on main with operation **prepare** and the chosen stable tag. It opens one changelog PR. Review and merge that PR normally. When enabled, the automation accepts the exact merge of a release PR created by the scoped App and creates the protected tag only after both CI and security checks pass on that commit. The tag workflow publishes as usual. Its success dispatches verified promotion back on main, where an installer and Pages pin PR gets native auto-merge after CI.

Use two private Apps installed only on Vendored. The main-only `release-pr` environment holds `RELEASE_PR_APP_CLIENT_ID` and `RELEASE_PR_APP_PRIVATE_KEY` for the Release PR Bot. It has Contents and Pull requests read/write and no ruleset bypass. The main-only `release-tag` environment holds `RELEASE_TAG_APP_CLIENT_ID` and `RELEASE_TAG_APP_PRIVATE_KEY` for the Publisher, which has Contents read/write and bypasses only release-tag creation. Set `RELEASE_PR_APP_SLUG` in `release-tag` to the installed PR App slug without `[bot]`. The workflow's built-in token verifies the PR and checks before the job mints the Publisher token.

Keep `RELEASE_AUTOMATION_ENABLED` set to `false` until the owner confirms a release. Preparing a PR does not publish it. With the switch off, merging a PR does not produce a tag. Re-run CI or security on the release PR merge commit after turning it on if needed.
