# Developing Contractor

## Working on issues

Use [GitHub Issues](docs/agents/issue-tracker.md) and the [triage labels](docs/agents/triage-labels.md)
to track work. Read [AGENTS.md](AGENTS.md) and the [domain guidance](docs/agents/domain.md)
before starting work with the engineering skills.

## Project layout

| Path                                                                | Purpose                                                  |
| ------------------------------------------------------------------- | -------------------------------------------------------- |
| [`tools/sync-vendored.py`](tools/sync-vendored.py)                  | Python CLI, manifest validation, sync and drift checks   |
| [`schemas/contractor.schema.json`](schemas/contractor.schema.json)      | Published manifest schema                                |
| [`default.json`](default.json) and [`examples/`](examples/)         | Renovate preset and workflow templates                  |
| [`hosted/`](hosted/)                                              | Optional GitHub App writer for hosted Renovate PRs       |
| [`site/Wizard.jsx`](site/Wizard.jsx), [`site/setup.mjs`](site/setup.mjs) and [`tools/build-pages.py`](tools/build-pages.py) | Setup wizard UI, configuration logic and release-pinned templates |
| [`site/manual/`](site/manual/) | Docusaurus user manual |
| [`assets/`](assets/) | Shared logo and GitHub App avatar |

## Logo

Edit [the SVG](assets/contractor.svg) and regenerate [the transparent PNG](assets/contractor.png) from the repository root with ImageMagick 7.1.2-29. Use the full square for every GitHub App. The wizard and favicon still use the SVG at `/contractor/contractor.svg`.

```sh
magick -background none -size 2048x2048 assets/contractor.svg -resize 1024x1024 -strip -define png:exclude-chunks=date,time PNG32:assets/contractor.png
```

## Fixed URL pilot

The Monday 04:37 UTC job in [check-urls.yml](.github/workflows/check-urls.yml) runs on main.
It polls the Renovate schema in runner temporary storage. Only a validated change requests
a repository-scoped token from the existing main-only PR writer. The signed proposal updates
the schema and its digest together. Check the upstream version and review both files before merging.
An open proposal is left alone. Inspect any abandoned branch before retrying.

## Hosted PR completion

The [workflow template](examples/hosted-workflow.yml.in) runs on the trusted base. Never check out the PR or run scripts from the consumer in this job. The writer reads Git blobs, verifies the old files and syncs selected pins in scratch space. It creates a direct child of the reviewed head. The explicit Git lease rejects a changed, deleted or rewound branch. The base check is separate from the push, so keep strict up-to-date checks on the protected default branch.

Run `python3 -m pytest tests/test_hosted.py` on Linux for local Git transport tests. They simulate GitHub API responses. For live acceptance, use a protected test consumer with one public tracked dependency, a repository-scoped installation and no second writer. Check the original PR number, parent SHA, exact paths, digests, file modes and fresh CI on the second commit. Verify a Renovate rebase creates a fresh pin and a single replacement completion. Confirm there is no follow-up push from the writer itself.

## Release workflow dependencies

Renovate opens separate PRs for action updates in `release.yml` and `release-automation.yml`. The shared repo-template operator verifies the old and new release versions, source provenance and protected CI before merging eligible minor and patch updates. Renovate shows automerge as disabled because the operator performs the merge. Major upgrades, ambiguous pins and workflow logic changes need review.

## Run checks locally

Use Python 3.10 or newer with pytest, Node.js, and ShellCheck. Install the manifest dependencies before running the checks. Run the Python tests on a POSIX filesystem to exercise the executable-bit behavior.

The managed Python runtime follows the default Python shipped by our chosen Ubuntu LTS baseline. It is Python 3.12 from Ubuntu 24.04 LTS today. The composite Action and project workflows select the minor version so `setup-python` can use a current patch. Renovate allows patch releases within the selected minor for each job. CI also tests Python 3.10 during the Ubuntu 22.04 LTS transition. Announce any increase to the CLI minimum before updating the compatibility job, and review the 3.10 floor when Ubuntu 22.04 standard support ends on 31 May 2027. [Ubuntu Python versions](https://ubuntu.com/developers/docs/reference/availability/python/) · [Ubuntu 22.04 support lifecycle](https://ubuntu.com/22-04)

```sh
python3 -m pip install -r requirements.txt pytest
npm ci --ignore-scripts
python3 -m pytest tests/ -q
node --test tests/test_setup_wizard.mjs
shellcheck install.sh tools/verify-release-artifacts.sh
```

The repository’s own `.github/contractor.json5` tracks the Renovate schema and the release contract copied from `repo-template`. Run `python3 tools/sync-vendored.py --check` to verify the copies. Review changes to the release contract and update its source pin and copies together.

Trunk is available for local linting. CI validates the Renovate configs with the version pinned in the CI workflow.

## Preview the wizard and manual

```sh
npm ci --ignore-scripts
npm run build:manual -- --out-dir /tmp/vendored-pages/contractor
python3 -m http.server --directory /tmp/vendored-pages 8000
```

Open `http://localhost:8000/contractor/` for the manual or append `setup/` for the wizard. The Docusaurus build runs the Python template generator before assembling the site. Edit the manual in `site/manual/`.

Edit the Mermaid block under [How updates flow](README.md#how-updates-flow) to change the diagram. Run [Export sync diagram](.github/workflows/diagram.yml) when you need a standalone SVG. The workflow uploads the SVG and Mermaid source together as a downloadable artifact.

## Release maintenance

The read-only plan checks isolated Renovate updates to the runtime parsers in
`requirements.txt` against the signed merge, exact PR test run and previous
immutable release. It repeats the check on the version commit’s parent before
tagging. A replacement PR must use `pr-repair/<original-number>` and an author
whose numeric GitHub ID is in the space-separated `REPAIR_AUTHORS` variable.
Missing evidence stops that automatic patch. Human changes and batches keep
the ordinary release path. A changed CLI pin alone is excluded only when it
exactly matches the generated installer and Action promotion.

The publisher compares both archives with Git before signing and downloads
the published assets for a byte comparison before requesting promotion.
A failed readback needs reconciliation of the existing release. Never move
the tag to retry. Pages checks the live wizard against the deployed build.


Routine Renovate digest, patch, and minor updates can auto-merge through the normal protected PR checks. Major dependency updates go through regular review. Every green merge to `main` builds and verifies the source archives.

The release reconciler processes the current green `main` commit after CI and security. It prepares a patch release for reviewed manual changes and Renovate merges. The Release PR Bot updates the CLI version and numbered changelog in one signed PR with native auto-merge. Include user-facing notes under `Unreleased` when practical. To propose a larger product version explicitly, run **Release automation** with **prepare** and the intended stable tag, then review and merge the generated PR.

The scoped Publisher App creates the protected tag from the release PR merge after the exact `test`, `lint`, `build-archives`, `codeql`, and `pip-audit` checks succeed. If main advances first, the reconciler prepares refreshed numbered notes for the same version and checks the new candidate. An existing unpublished tag is reserved for its original commit. The tag API cannot reserve a tag and check the main tip atomically. Automatic publication stops if the tag is stale at workflow admission. For interrupted publication or a tag without a run, review the reserved SHA and dispatch the release workflow on that same tag with `gh workflow run release.yml --ref TAG`. Recovery still verifies reviewed history, the required checks, the version and the release assets.

The [release workflow](.github/workflows/release.yml) validates the numbered changelog and CLI version before packaging. It builds the archives and SBOM, signs and attests the checksums, verifies them, then publishes the assets. The promotion PR updates the installer and wizard pins together after verifying the immutable release. A pin-only promotion still runs normal CI and the archive build. It does not start another release. See the [user manual](https://forbish.github.io/contractor/releases/#verify-release) for public verification.

### Repository setup and recovery

Keep `RELEASE_AUTOMATION_ENABLED` set to `true` for continuous delivery. Set it to `false` to pause the publisher while CI continues. Use **Release automation → reconcile** to reconsider the current checked `main` after a pause or transient failure.

Use two private Apps installed only on Contractor. The main-only `release-pr` environment holds `RELEASE_PR_APP_CLIENT_ID` and `RELEASE_PR_APP_PRIVATE_KEY` for the Release PR Bot. It has Contents and Pull requests read/write and no ruleset bypass. The main-only `release-tag` environment holds `RELEASE_TAG_APP_CLIENT_ID` and `RELEASE_TAG_APP_PRIVATE_KEY` for the Publisher, which has Contents read/write and bypasses only release-tag creation. Set `RELEASE_PR_APP_SLUG` in `release-tag` to the installed PR App slug without `[bot]`. The workflow's built-in token reads the required check results before either App receives a write token.
