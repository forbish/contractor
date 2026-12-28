# Issue tracker

Use GitHub Issues in [forbish/contractor](https://github.com/forbish/contractor/issues). Pass `--repo forbish/contractor` to `gh issue` commands to select the correct repository.

**PRs as a request surface: no.**

- Use `gh issue list` and `gh issue view <number> --comments` to find and read issues.
- Use `gh issue create --title "..." --body-file <file>` to publish a ticket or spec.
- Use GitHub sub-issues to group work and native issue dependencies to record blockers. Start a ticket after all its blockers are closed.
- Apply the [triage labels](triage-labels.md) with `gh issue edit`. Record the reason before closing an issue.
