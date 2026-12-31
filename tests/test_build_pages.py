import json
import re
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("published_ref", [None, "a" * 40])
def test_wizard_templates_follow_release_pins(published_ref: str | None) -> None:
    builder = Path(__file__).resolve().parents[1] / "tools" / "build-pages.py"
    command = [sys.executable, str(builder)]
    if published_ref:
        command.extend(["--ref", published_ref])
    config = json.loads(subprocess.check_output(command, text=True))
    assert "branches: [main]" in config["drift"]
    action_pin = re.search(r"uses: forbish/contractor@([0-9a-f]{40})\b", config["drift"])
    assert action_pin is not None
    installer = (builder.parents[1] / "install.sh").read_text(encoding="utf-8")
    release_tag = re.search(r'^RELEASE_TAG="([^"]+)"$', installer, re.M)
    release_ref = re.search(r'^RELEASE_REF="([0-9a-f]{40})"$', installer, re.M)
    assert release_tag is not None and release_ref is not None
    assert action_pin[1] == (published_ref or release_ref[1])
    assert config["cliTag"] == release_tag[1]
    assert config["archiveSupport"] == bool(
        published_ref or tuple(map(int, release_tag[1][1:].split("."))) > (1, 0, 19)
    )
    if published_ref or tuple(map(int, release_tag[1][1:].split("."))) > (1, 0, 15):
        assert f"forbish/contractor/hosted@{action_pin[1]}" in config["hostedWorkflow"]
        assert "CONTRACTOR_REF" not in config["hostedWorkflow"]
    else:
        assert "hostedWorkflow" not in config
    legacy = release_tag[1] == "v1.0.0" and published_ref is None
    assert config["manifestPath"] == ("contractor.yml" if legacy else ".github/contractor.json5")
    assert "tools/sync-vendored.py" not in config["drift"]
    assert "\n    timeout-minutes: 5\n" in config["drift"]
    assert config["cliUrl"].endswith(f"/{action_pin[1]}/tools/sync-vendored.py")
    command = config["selfHosted"]["packageRules"][0]["postUpgradeTasks"]["commands"][0]
    assert command == "python3 /opt/contractor/sync-vendored --root . --id={{{depType}}}"
    allowed, = json.loads(config["runner"])["allowedCommands"]
    assert re.fullmatch(allowed, command.replace("{{{depType}}}", "vendored-forbish/contractor"))
    assert not re.fullmatch(allowed, "python3 tools/sync-vendored.py --id=forbish/contractor")
    assert config["cliUrl"] in config["renovateWorkflow"]
    assert ":/opt/contractor:ro" in config["renovateWorkflow"]
