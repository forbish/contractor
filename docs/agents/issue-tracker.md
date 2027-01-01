# Issue tracker

Use GitHub Issues in [forbish/contractor](https://github.com/forbish/contractor/issues). Pass `--repo forbish/contractor` to `gh issue` commands to select the correct repository.

**PRs as a request surface: no.**

- Use `gh issue list` and `gh issue view <number> --comments` to find and read issues.
- Use `gh issue create --title "..." --body-file <file>` to publish a ticket or spec.
- Use GitHub sub-issues to group work and native issue dependencies to record blockers. Start a ticket after all its blockers are closed.
- Apply the [triage labels](triage-labels.md) with `gh issue edit`. Record the reason before closing an issue.

## Local work

Keep private notes and one-off reports in `.scratch/<feature>/`. Use `spec.md` and numbered `issues/NN-slug.md` tickets with a Status line, acceptance examples, checks and blockers. Keep secrets out.

Before writing in each clone, locate the local exclusion file with `git rev-parse --path-format=absolute --git-path info/exclude`. Preserve its entries and add `/.scratch/` once. Linked worktrees share this file. Stop if `git ls-files -- ':(icase,literal).scratch'` lists anything or `git check-ignore -v .scratch/probe` fails to confirm the local rule. Keep personal paths out of shared `.gitignore`. Ignored notes need a separate backup.
