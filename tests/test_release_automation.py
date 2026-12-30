import runpy
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
AUTOMATION = runpy.run_path(str(ROOT / "tools/release-automation.py"))
SHA = "a" * 40
BOT = "forbish-vendored-release-pr-bot[bot]"
REPO = "forbish/contractor"


@pytest.fixture
def release_pr():
    return {
        "number": 99,
        "merge_commit_sha": SHA,
        "merged_at": "2026-12-13T00:00:00Z",
        "user": {"login": BOT},
        "head": {"ref": "release/v1.1.0", "repo": {"full_name": REPO}},
        "base": {"ref": "main"},
    }


def test_candidate_is_bound_to_app_source_and_merge(release_pr):
    candidate = AUTOMATION["candidate"]
    assert candidate(release_pr, SHA, BOT) == "v1.1.0"
    assert candidate(release_pr, "b" * 40, BOT) is None
    assert candidate(release_pr, SHA, "other-bot[bot]") is None
    release_pr["head"]["repo"]["full_name"] = "other/vendored"
    assert candidate(release_pr, SHA, BOT) is None


PREVIOUS = "v1.0.1"
CLI = "tools/sync-vendored.py"


@pytest.fixture
def context(monkeypatch):
    context = AUTOMATION["plan_release"].__globals__
    files = {CLI: '__version__ = "1.0.1"\n', "CHANGELOG.md": "notes"}
    for name, value in {
        "api": lambda path: [],
        "checkout_sha": lambda: SHA,
        "main_sha": lambda: SHA,
        "latest_release": lambda: PREVIOUS,
        "checkout_file": files.__getitem__,
        "has_release_changes": lambda *_: True,
        "existing_tag": lambda _: False,
        "release_helper": lambda _: {"require_checks": lambda *_: None, "check": lambda *_: None},
        "pr_files": lambda _: {"CHANGELOG.md", CLI},
    }.items():
        monkeypatch.setitem(context, name, value)
    return context, files


def test_checked_ordinary_merge_prepares_next_patch(context):
    assert AUTOMATION["plan_release"](BOT, SHA) == ("prepare", "v1.0.2")


def test_skips_a_main_tip_without_release_changes(context, monkeypatch):
    state, _ = context
    monkeypatch.setitem(state, "has_release_changes", lambda *_: False)
    assert AUTOMATION["plan_release"](BOT, SHA) is None


def test_waits_for_exact_app_bound_main_checks(context, monkeypatch):
    state, _ = context

    def pending(repo, sha, checks, app_id):
        assert (repo, sha, app_id) == (REPO, SHA, 15368)
        assert set(checks) == {"test", "lint", "build-archives", "codeql", "pip-audit"}
        raise ValueError("checks pending")

    monkeypatch.setitem(state, "release_helper", lambda _: {"require_checks": pending})
    assert AUTOMATION["plan_release"](BOT, SHA) is None


def test_stale_observed_commit_cannot_prepare_or_tag(context, monkeypatch):
    state, _ = context
    monkeypatch.setitem(state, "main_sha", lambda: "b" * 40)
    assert AUTOMATION["plan_release"](BOT, SHA) is None
    with pytest.raises(ValueError, match="no longer current main"):
        AUTOMATION["publish_tag"]("v1.0.2", SHA)


def test_fresh_release_merge_tags_without_preparing_a_successor(context, release_pr, monkeypatch):
    state, files = context
    files[CLI] = '__version__ = "1.1.0"\n'
    release_pr["head"]["ref"] = "release-auto/v1.1.0/" + "c" * 40
    monkeypatch.setitem(state, "api", lambda _: [release_pr])
    assert AUTOMATION["plan_release"](BOT, SHA) == ("tag", "v1.1.0")


def test_ordinary_change_after_release_intent_refreshes_same_version(context):
    _, files = context
    files[CLI] = '__version__ = "1.0.2"\n'
    assert AUTOMATION["plan_release"](BOT, SHA) == ("prepare", "v1.0.2")


def test_unpublished_reserved_tag_blocks_new_preparation(context, monkeypatch):
    state, files = context
    files[CLI] = '__version__ = "1.0.2"\n'
    monkeypatch.setitem(state, "existing_tag", lambda tag: tag == "v1.0.2")
    assert AUTOMATION["plan_release"](BOT, SHA) is None


def test_promotion_only_diff_does_not_hide_other_merged_changes(monkeypatch):
    promotion = runpy.run_path(str(ROOT / "tools/promote-release.py"))
    baseline = {
        "install.sh": 'RELEASE_TAG="v1.0.0"\nRELEASE_REF="' + "0" * 40 + '"\n',
        CLI: 'VENDORED_RELEASE_TAG = "v1.0.0"\nVENDORED_ACTION_REF = "' + "0" * 40 + '"\n',
    }
    actual = promotion["promotion"](PREVIOUS, SHA, baseline)
    diff = list(baseline)

    def git(*args):
        if args[0] == "show":
            return (actual if args[1].startswith(SHA) else baseline)[args[1].split(":", 1)[1]]
        if args[0] == "rev-list":
            return SHA
        assert args == ("diff", "--name-only", f"{PREVIOUS}..{SHA}")
        return "\n".join(diff)

    state = AUTOMATION["has_release_changes"].__globals__
    monkeypatch.setitem(state, "git", git)
    monkeypatch.setitem(state, "checkout_file", actual.__getitem__)
    assert not AUTOMATION["has_release_changes"](PREVIOUS, SHA)
    actual[CLI] += "# An ordinary CLI edit\n"
    assert AUTOMATION["has_release_changes"](PREVIOUS, SHA)
    diff.append("README.md")
    assert AUTOMATION["has_release_changes"](PREVIOUS, SHA)


def test_release_tag_never_replaces_an_existing_reservation(context, monkeypatch):
    state, _ = context
    requested = []

    def api(path, payload=None):
        requested.append((path, payload))
        return {"sha": "b" * 40}

    monkeypatch.setitem(state, "existing_tag", lambda _: True)
    monkeypatch.setitem(state, "api", api)
    with pytest.raises(ValueError, match="already points"):
        AUTOMATION["publish_tag"]("v1.0.2", SHA)
    assert all(payload is None for _, payload in requested)


@pytest.mark.parametrize("pending", ["", "- Curated release notes"])
def test_patch_preparation_sets_version_and_checks_numbered_notes(context, monkeypatch, pending):
    state, files = context
    files["CHANGELOG.md"] = f"# Changelog\n\n## [Unreleased]\n\n{pending}\n\n## [1.0.1]\n\n- Initial fix\n"
    monkeypatch.setitem(state, "release_helper", lambda name: runpy.run_path(str(ROOT / ".github/scripts" / name)))
    monkeypatch.setitem(state, "api", lambda _path, _payload: {"body": "## What's Changed\n- An ordinary fix"})
    monkeypatch.setenv("PARSER_NOTE", "- Update json-five 1.1.1 to 1.1.2 (#123).")
    proposed = AUTOMATION["release_files"]("v1.0.2", PREVIOUS, SHA)
    assert set(proposed) == {"CHANGELOG.md", CLI}
    assert AUTOMATION["cli_version"](proposed[CLI]) == "v1.0.2"
    assert proposed["CHANGELOG.md"].count("json-five 1.1.1 to 1.1.2 (#123)") == 1
    if not pending:
        assert f"...{SHA}" in proposed["CHANGELOG.md"]
    expected = pending or "- An ordinary fix"
    assert expected in proposed["CHANGELOG.md"]

    files.update(proposed)
    next_sha = "b" * 40
    intent = "c" * 40

    def history(*args):
        if args[1] == "-1":
            assert args[3] == f"-S{AUTOMATION['source_marker'](SHA)}"
            return intent
        assert args[-1] == f"{intent}..{next_sha}"
        return f"{next_sha}\tFix installer when the destination has spaces\n"

    monkeypatch.setitem(state, "git", history)
    refreshed = AUTOMATION["release_files"]("v1.0.2", PREVIOUS, next_sha)
    assert set(refreshed) == {"CHANGELOG.md"}
    assert refreshed["CHANGELOG.md"].count("## [1.0.2]") == 1
    assert f"...{next_sha}" in refreshed["CHANGELOG.md"]
    assert expected in refreshed["CHANGELOG.md"]
    assert "Fix installer when the destination has spaces" in refreshed["CHANGELOG.md"]
    assert AUTOMATION["source_marker"](SHA) not in refreshed["CHANGELOG.md"]


def test_release_preparation_only_accepts_bounded_bot_changes(context, release_pr, monkeypatch):
    state, files = context
    files[CLI] = '__version__ = "1.1.0"\n'
    monkeypatch.setitem(state, "api", lambda _: [release_pr])
    monkeypatch.setitem(state, "pr_files", lambda _: {"CHANGELOG.md", CLI, "action.yml"})
    with pytest.raises(ValueError, match="unexpected release PR changes"):
        AUTOMATION["plan_release"](BOT, SHA)


def test_manual_and_automatic_preparation_use_disjoint_refs(context, monkeypatch):
    state, _ = context
    branches = []
    monkeypatch.setitem(state, "release_files", lambda *_: {})
    monkeypatch.setitem(state, "retire_preparations", lambda *_: None)
    monkeypatch.setitem(state, "put_pr", lambda branch, *args, **kwargs: branches.append(branch))
    AUTOMATION["prepare"]("v1.0.2", BOT)
    AUTOMATION["prepare"]("v1.0.2", BOT, automated=True)
    assert branches == ["release/v1.0.2", f"release-auto/v1.0.2/{SHA}"]
    assert not branches[1].startswith(branches[0] + "/")


def test_tag_reservation_reports_a_racing_main_update(context, monkeypatch):
    state, _ = context
    tips = iter((SHA, SHA, "d" * 40))
    monkeypatch.setitem(state, "main_sha", lambda: next(tips))
    mutations = []

    def api(_path, payload=None):
        if payload:
            mutations.append(payload)
        return {"sha": SHA}

    monkeypatch.setitem(state, "api", api)
    with pytest.raises(ValueError, match="main advanced during reservation"):
        AUTOMATION["publish_tag"]("v1.0.2", SHA)
    assert mutations == [{"ref": "refs/tags/v1.0.2", "sha": SHA}]


def test_parser_evidence_only_for_isolated_updates(monkeypatch):
    note = AUTOMATION["dependency_note"]
    state = note.__globals__
    old = "b" * 40
    pr = dict(merged_at="today", merge_commit_sha=SHA, user=dict(id=29139614))
    monkeypatch.setitem(state, "api", lambda _: [pr])
    monkeypatch.setitem(state, "has_release_changes", lambda *_: False)
    versions = {old: "1.1.1", SHA: "1.1.2"}

    def git(command, *args):
        if command == "diff":
            return "requirements.txt\n"
        if command == "show":
            return f"ruamel.yaml==0.19.1\njson-five=={versions[args[0].split(':')[0]]}\n"
        return old

    def assess(**kwargs):
        assert kwargs["workflow"] == ".github/workflows/ci.yml" and kwargs["job"] == "test"
        return dict(verdict="qualified", pr=123, delta=kwargs["delta"](old, SHA))

    reader = dict(RENOVATE=29139614, assess=assess)
    monkeypatch.setitem(state, "git", git)
    monkeypatch.setitem(state, "release_helper", lambda _: reader)
    assert "json-five 1.1.1 to 1.1.2 (#123)" in note(SHA, PREVIOUS)
    def missing(*args):
        raise subprocess.CalledProcessError(128, args)

    monkeypatch.setitem(state, "git", missing)
    monkeypatch.setitem(state, "gh", lambda *args: git("show", args[-1].split("=")[1] + ":requirements.txt"))
    assert state["parser_delta"](old, SHA) == [("CLI", "json-five", "1.1.1", "1.1.2")]
    monkeypatch.setitem(state, "git", git)
    versions[SHA] = "1.1.2 --extra"
    with pytest.raises(ValueError, match="format"):
        note(SHA, PREVIOUS)
    reader["assess"] = lambda **_: dict(verdict="blocked", reason="missing check")
    with pytest.raises(ValueError, match="missing check"):
        note(SHA, PREVIOUS)
    pr.update(user=dict(id=42), head=dict(ref="human"))
    assert note(SHA, PREVIOUS) == ""
    pr["head"]["ref"] = "pr-repair/77"
    with pytest.raises(ValueError, match="missing check"):
        note(SHA, PREVIOUS)
    monkeypatch.setitem(state, "has_release_changes", lambda *_: True)
    assert note(SHA, PREVIOUS) == ""
