---
title: Renovate and manual updates
slug: /updates
sidebar_position: 3
---

## Update modes {#renovate}

### Hosted Renovate {#hosted-renovate}

Install the [Mend Renovate app](https://github.com/apps/renovate) and add `"github>forbish/contractor"` to the repository Renovate config’s `extends` array. When Renovate opens a pin PR, use the optional writer below or check out the PR branch, run sync and commit the refreshed files and digests. Remove Contractor’s `postUpgradeTasks` rule if you are migrating from self-hosted Renovate. See [Mend’s hosted command policy](https://docs.renovatebot.com/mend-hosted/faq/#how-can-i-run-arbitrary-commands-through-postupgradetasks).

### Complete a hosted PR automatically {#hosted-writer}

On a public GitHub repository, open **Settings → Actions → Policies** and create an active policy. Include the exact workflow path `.github/workflows/contractor-complete.yml`, enable **Restrict events** and allow `pull_request_target`. GitHub blocks that event by default on public repositories. Keep this policy scoped to the completion workflow. [GitHub’s event policy](https://gh.io/securely-using-pull_request_target#default-policy-for-pull_request_target)

Renovate updates the pin. The optional writer adds the files and SHA-256 values in one more commit on the same PR. Keep drift checks and require CI on the new head.

1.  Start with a synced `.github/contractor.json5` on the default branch. Track public GitHub release assets, tagged files or commit pins. Keep unrelated dependencies out of the same Renovate group. Fixed URLs and entries with `trackUpdates: false` stay under their existing owner.
2.  Install a dedicated GitHub App on this repository only. Grant **Contents read and write** and **Pull requests read**. Keep branch protection in force. Store its client ID as the Actions variable `CONTRACTOR_APP_CLIENT_ID` and its private key as the secret `CONTRACTOR_APP_PRIVATE_KEY`. Only use this option where workflow authors can be trusted with the key.
3.  Select Hosted Renovate and enable automatic completion in the wizard. The option appears once the pinned release includes the writer. Review `.github/workflows/contractor-complete.yml` before merging it. Keep the Action pinned to a reviewed commit. Never check out PR code or execute consumer scripts in this privileged workflow.

The writer requires one verified Renovate commit on the current default branch tip, a same-repository `renovate/` branch and only pin changes in the manifest. It updates existing regular files outside `.github/` and preserves Git modes. A legacy file without a checksum must first match its old upstream source. Use manual or self-hosted sync for private sources, workflow files or branches requiring signed commits. The completion commit is unsigned.

A second commit can prevent [automatic Renovate rebases](https://docs.renovatebot.com/updating-rebasing/). If the base changes, save any human edits before asking Renovate to rebase. A fresh pin commit can trigger completion again. If access was revoked, restore it only after review and rerun the failed job while the pin is still current.

### Self-hosted Renovate {#self-hosted-renovate}

Use one Renovate instance for the repository. The generated workflow mounts a commit-pinned CLI read-only at `/opt/contractor/sync-vendored`. If you operate the runner separately, install the pinned CLI at that path in the runner environment.

1.  Merge the generated repository and runner configs. Replace any old Contractor task that selects by `depName` with the generated rule. The wizard gives a tracked entry a distinct ID when its existing ID also matches another entry. When using the [examples](https://github.com/forbish/contractor/tree/main/examples) directly, make each tracked entry’s ID distinct from every other entry’s ID, dependency name, and package name. Add exact targets outside `vendor/` to `fileFilters` and replace `VENDORED_CLI_REF` with the Contractor Action’s pinned commit.
2.  Set `RENOVATE_TOKEN` as an Actions secret with a bot credential scoped to the repository. Give it permission to read issues, write branches, and open PRs. If your repository requires signed commits, use the [GitHub App setup](https://github.com/renovatebot/github-action#example-with-github-app) with `platformCommit` enabled.
3.  Run Renovate and check that the PR includes the updated pin, digests, and refreshed files.

For regular local sync, the wizard can also track `vendor/vendored/sync-vendored.py` as a file from a published Contractor release. Selecting that option migrates an imported CLI entry that tracked `main` to release tags. Run sync before committing the migrated manifest.

```sh
python3 vendor/vendored/sync-vendored.py --root .
```

### Manual {#manual-sync}

Edit the GitHub pin or select a direct URL, run sync, and review the resulting file and manifest changes. For a fixed URL, running sync fetches the current contents and refreshes the stored digest. Review the change before committing it.
