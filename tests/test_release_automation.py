import runpy
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
AUTOMATION = runpy.run_path(str(ROOT / "tools/release-automation.py"))
SHA = "a" * 40
BOT = "forbish-vendored-release-pr-bot[bot]"
REPO = "forbish/vendored"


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


@pytest.mark.parametrize("security_ok", [True, False])
def test_requires_exact_app_bound_final_checks_before_tagging(monkeypatch, release_pr, security_ok):
    verify = AUTOMATION["verify_release_merge"]
    publish = AUTOMATION["publish_tag"]
    mutated = []
    checks = [
        {"name": name, "app": {"id": 15368}, "conclusion": "success"}
        for name in ("test", "lint", "pip-audit", "codeql")
    ]
    if not security_ok:
        checks[-1]["app"]["id"] = 0

    def fake_api(path, payload=None):
        if path.endswith("/pulls?per_page=100"):
            return [release_pr]
        if "/check-runs?" in path:
            return {"check_runs": checks}
        if "/git/matching-refs/" in path:
            return []
        if path.endswith("/git/refs") and payload:
            mutated.append(payload)
            return {}
        if path.endswith("/commits/refs/tags/v1.1.0"):
            return {"sha": SHA}
        raise AssertionError(path)

    ctx = verify.__globals__
    monkeypatch.setitem(ctx, "api", fake_api)
    monkeypatch.setitem(ctx, "checkout_sha", lambda: SHA)
    monkeypatch.setitem(ctx, "main_sha", lambda: SHA)
    monkeypatch.setitem(ctx, "pr_files", lambda _number: {"CHANGELOG.md"})
    monkeypatch.setattr(runpy, "run_path", lambda _path: {"check": lambda *_: None, "version_from_tag": lambda tag: tag[1:]})
    tag = verify(BOT, SHA)
    assert mutated == []
    assert tag == ("v1.1.0" if security_ok else None)
    if tag:
        publish(tag, SHA)
    assert mutated == ([{"ref": "refs/tags/v1.1.0", "sha": SHA}] if security_ok else [])
