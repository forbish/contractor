"""Read-only evidence for a direct dependency merge or a verified replacement."""

import re
import subprocess


RENOVATE = 29139614
ACTIONS = 15368


class Blocked(ValueError):
    """A concrete release condition has not been met."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def revision(sha):
    require(isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha), "Expected a full commit SHA")
    return sha


def same_project(pr, repo_id, branch):
    require(pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"] == repo_id and pr["base"]["ref"] == branch,
            "Unexpected repository or base branch")
    return revision(pr["head"]["sha"])


def verified_job(api, repo_id, pr, workflow, name):
    head = pr["head"]["sha"]
    checks = api(f"commits/{head}/check-runs?app_id={ACTIONS}&filter=latest&per_page=100")
    require(checks["total_count"] == len(checks["check_runs"]), "Incomplete check list")
    candidates = [row for row in checks["check_runs"] if row["name"] == name and row["app"]["id"] == ACTIONS]
    require(len(candidates) == 1, "Expected one matching Actions check")
    check = candidates[0]
    job = api(f"actions/jobs/{check['id']}")
    run = api(f"actions/runs/{job['run_id']}")
    require(all(row["head_sha"] == head and row["status"] == "completed" and row["conclusion"] == "success"
                for row in (check, job, run)), "Expected successful checks on the exact final head")
    require(job["name"] == name and job["id"] == check["id"] and run["id"] == job["run_id"]
            and run["check_suite_id"] == check["check_suite"]["id"] and job["run_attempt"] == run["run_attempt"]
            and type(run["run_attempt"]) is int and run["run_attempt"] > 0
            and run["event"] == "pull_request" and run["path"] == workflow
            and run["repository"]["id"] == run["head_repository"]["id"] == repo_id
            and run["head_branch"] == pr["head"]["ref"], "Wrong qualification workflow, branch or attempt")
    # GitHub can clear run.pull_requests once a PR merges. The tested head and tree remain available.
    if run["pull_requests"]:
        require(any(row["number"] == pr["number"] and row["head"]["sha"] == head
                    and row["base"]["sha"] == pr["base"]["sha"] for row in run["pull_requests"]),
                "Workflow run refers to another PR or base")
    before, after = (api(f"contents/{workflow}?ref={pr[side]['sha']}") for side in ("base", "head"))
    require(before["type"] == after["type"] == "file" and before["path"] == after["path"] == workflow
            and revision(before["sha"]) == after["sha"], "Qualification workflow changed in the candidate")
    return dict(path=workflow, blob=before["sha"], app=ACTIONS, job=job["id"], run=run["id"],
                attempt=run["run_attempt"])


def changes(delta, start, end):
    """Normalize the project's complete comparison without losing target-specific updates."""
    rows = delta(start, end)
    require(isinstance(rows, list), "Missing project impact assessment")
    result = []
    seen = set()
    for row in rows:
        require(isinstance(row, (list, tuple)) and len(row) == 4 and all(
            isinstance(item, str) and item.strip() == item and item for item in row
        ), "Expected scope, package, old and new version")
        scope, package, before, after = row
        require(before != after and (scope, package) not in seen, "Duplicate or unchanged dependency")
        seen.add((scope, package))
        result.append(list(row))
    return sorted(result)


def tooling_files(record):
    """Match the actual tooling update when neither change has a shipping delta."""
    files = record.get("files")
    require(isinstance(files, list) and 0 < len(files) < 300, "Incomplete tooling comparison")
    require(all(f["filename"] and f["status"] in ("added", "modified") for f in files),
            "Reconcile renamed or removed tooling inputs")
    return sorted([f["filename"], f["status"], revision(f["sha"])] for f in files)


def assess(*, api, repo_id, branch, source, previous, workflow, job, delta, repair_authors=()):
    """Return a JSON-compatible decision. api reads one repository. delta reads two immutable revisions."""
    receipt = dict(verdict="blocked", repository=repo_id, source=source, previous=previous)
    try:
        revision(source)
        revision(previous)
        require(type(repo_id) is int and repo_id > 0 and branch and job and
                re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", workflow), "Invalid project policy")
        require(previous != source, "Already at the published commit")
        common = api(f"compare/{previous}...{source}?per_page=1")["merge_base_commit"]
        require(common["sha"] == previous, "Published commit is outside the source history")
        merged = api(f"commits/{source}")
        require(merged["sha"] == source and merged["commit"]["verification"]["verified"] is True
                and len(merged["parents"]) == 1, "Expected a signed squash merge")
        base = revision(merged["parents"][0]["sha"])
        tree = revision(merged["commit"]["tree"]["sha"])
        receipt.update(base=base, tree=tree)
        prs = api(f"commits/{source}/pulls?per_page=100")
        matches = [pr for pr in prs if pr["merged_at"] and pr["merge_commit_sha"] == source]
        require(len(prs) < 100 and len(matches) == 1, "Ambiguous merged PR")
        pr = matches[0]
        head = same_project(pr, repo_id, branch)
        receipt.update(pr=pr["number"], head=head)
        tested = api(f"commits/{head}")
        require(pr["base"]["sha"] == base and tested["sha"] == head and tested["commit"]["tree"]["sha"] == tree,
                "Tested base or tree differs from the merge")
        receipt["workflow"] = verified_job(api, repo_id, pr, workflow, job)
        original = pr
        if pr["user"]["id"] != RENOVATE:
            link = re.fullmatch(r"pr-repair/([1-9]\d*)", pr["head"]["ref"])
            require(link and pr["user"]["id"] in repair_authors, "Unverified repair author or original PR")
            original = api("pulls/" + link[1])
            require(original["number"] == int(link[1]) and original["user"]["id"] == RENOVATE
                    and not original["merged_at"], "Unexpected original Renovate PR")
        upstream = same_project(original, repo_id, branch)
        receipt.update(original=original["number"], original_head=upstream)
        landed = changes(delta, base, source)
        require(changes(delta, previous, source) == landed, "Reconcile other unpublished changes")
        if original is not pr:
            tip = api(f"commits/{upstream}")
            require(tip["sha"] == upstream and tip["author"]["id"] == RENOVATE
                    and tip["commit"]["verification"]["verified"] is True, "Unverified original update")
            start = revision(original["base"]["sha"])
            comparison = api(f"compare/{start}...{upstream}?per_page=1")
            ancestor = revision(comparison["merge_base_commit"]["sha"])
            require(changes(delta, ancestor, upstream) == landed,
                    "Replacement does not reproduce the original dependency update")
            if not landed:
                tooling = tooling_files(merged)
                require(tooling == tooling_files(comparison), "Replacement differs from the original tooling update")
                receipt["tooling"] = tooling
        if landed:
            return dict(receipt, verdict="qualified", reason="Verified shipping dependency change", delta=landed)
        return dict(receipt, verdict="non-shipping", reason="Verified no product impact", delta=[])
    except Blocked as error:
        return dict(receipt, reason=str(error))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return dict(receipt, reason="Incomplete GitHub evidence or unsupported project change")
