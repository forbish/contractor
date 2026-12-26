import runpy
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = runpy.run_path(str(ROOT / ".github/scripts/release-changelog.py"))
PROMOTION = runpy.run_path(str(ROOT / "tools/promote-release.py"))


def test_prepare_is_repeatable_and_preserves_history():
    old = "# Changelog\n\n## [Unreleased]\n\n- Fix setup.\n\n## [1.0.0]\n\n- First release.\n"
    args = ("v1.1.0", "v1.0.0", "forbish/contractor")
    prepared = CHANGELOG["prepare"](old, *args)
    assert "## [1.1.0]\n\n- Fix setup." in prepared
    assert "## [1.0.0]\n\n- First release." in prepared
    assert CHANGELOG["prepare"](prepared, *args) == prepared
    CHANGELOG["check"](prepared, "1.1.0")


@pytest.mark.parametrize("body", ["", "## [1.1.0]\n\n<!-- pending -->\n", "## [1.0.1]\n\n- Wrong version."])
def test_changelog_gate_refuses_unprepared_release(body):
    with pytest.raises(ValueError):
        CHANGELOG["check"](body, "1.1.0")


def test_promotion_updates_both_pins_together():
    old_sha, new_sha = "a" * 40, "b" * 40
    inputs = {
        "install.sh": f'RELEASE_TAG="v1.0.0"\nRELEASE_REF="{old_sha}"\n',
        "tools/sync-vendored.py": f'VENDORED_RELEASE_TAG = "v1.0.0"\nVENDORED_ACTION_REF = "{old_sha}"\n',
    }
    updated = PROMOTION["promotion"]("v1.1.0", new_sha, inputs)
    assert updated.keys() == inputs.keys()
    assert all("v1.1.0" in text and new_sha in text for text in updated.values())
    assert not PROMOTION["promotion"]("v1.1.0", new_sha, updated)
    with pytest.raises(ValueError, match="older"):
        PROMOTION["promotion"]("v1.0.0", old_sha, updated)
    with pytest.raises(ValueError, match="disagree"):
        PROMOTION["promotion"]("v1.1.0", new_sha, {**inputs, "install.sh": updated["install.sh"]})
