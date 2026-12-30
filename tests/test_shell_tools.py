import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name == "nt", reason="requires a POSIX shell")


def fake_command(directory: Path, name: str, script: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\nset -eu\n" + script, encoding="utf-8")
    path.chmod(0o755)


def test_installer_requires_opt_in_to_replace_an_existing_script(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    existing = tools / "sync-vendored.py"
    existing.write_text("project script\n", encoding="utf-8")
    existing.chmod(0o600)
    fake_command(tools, "curl", """printf '#!/usr/bin/env python3\\nprint("Vendored")\\n'\n""")
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("VENDORED_REF", "fixture")
    monkeypatch.delenv("VENDORED_REPLACE", raising=False)
    command = ["sh", str(ROOT / "install.sh")]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1
    assert "VENDORED_REPLACE=1" in result.stderr
    assert existing.read_text(encoding="utf-8") == "project script\n"
    monkeypatch.setenv("VENDORED_REPLACE", "1")
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert existing.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3\n")
    assert existing.stat().st_mode & 0o166 == 0o100


def test_installer_preserves_existing_cli_when_replacement_is_invalid(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    existing = tools / "sync-vendored.py"
    original = b"#!/usr/bin/env python3\nprint('working')\n"
    existing.write_bytes(original)
    existing.chmod(0o755)
    fake_command(tools, "curl", "printf '#!/usr/bin/env python3\\ndef broken(\\n'\n")
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("VENDORED_REPLACE", "1")
    result = subprocess.run(["sh", str(published_installer(tmp_path))], cwd=tmp_path, capture_output=True)
    assert result.returncode != 0
    assert existing.read_bytes() == original
    assert existing.stat().st_mode & 0o111 == 0o111
    assert not list(tools.glob(".sync-vendored.*"))


def published_installer(tmp_path):
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    text = re.sub(r'^RELEASE_REF="0{40}"$', 'RELEASE_REF="' + "a" * 40 + '"', text, flags=re.M)
    installer = tmp_path / "installer.sh"
    installer.write_text(text, encoding="utf-8")
    return installer


def test_installer_does_not_overwrite_a_file_created_during_install(tmp_path, monkeypatch):
    commands = tmp_path / "bin"
    commands.mkdir()
    fake_command(commands, "curl", "printf '#!/usr/bin/env python3\\nprint(42)\\n'\n")
    fake_command(commands, "python3", 'printf "%s\\n" "created elsewhere" > tools/sync-vendored.py\nexec "$REAL_PYTHON" "$@"\n')
    monkeypatch.setenv("REAL_PYTHON", sys.executable)
    monkeypatch.setenv("PATH", str(commands) + os.pathsep + os.environ["PATH"])
    monkeypatch.delenv("VENDORED_REPLACE", raising=False)

    result = subprocess.run(["sh", str(published_installer(tmp_path))], cwd=tmp_path, capture_output=True)

    assert result.returncode == 1
    assert b"VENDORED_REPLACE=1" in result.stderr
    assert (tmp_path / "tools/sync-vendored.py").read_text() == "created elsewhere\n"
    assert not list((tmp_path / "tools").glob(".sync-vendored.*"))


def test_installer_can_retry_after_a_failed_write_without_hard_links(tmp_path, monkeypatch):
    commands = tmp_path / "bin"
    commands.mkdir()
    fake_command(commands, "curl", "printf '#!/usr/bin/env python3\\nprint(42)\\n'\n")
    (tmp_path / "sitecustomize.py").write_text(
        """import errno
import os
from contextlib import contextmanager

def unavailable(*args):
    raise OSError(errno.ENOTSUP, "hard links unavailable")

fdopen = os.fdopen

@contextmanager
def short_write(*args):
    with fdopen(*args) as stream:
        class FailedWrite:
            def write(self, content):
                stream.write(content[:5])
                raise OSError(errno.ENOSPC, "no space left")
        yield FailedWrite()

os.link = unavailable
os.fdopen = short_write
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PATH", str(commands) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("VENDORED_REF", "fixture")
    monkeypatch.delenv("VENDORED_REPLACE", raising=False)
    command = ["sh", str(ROOT / "install.sh")]

    failed = subprocess.run(command, cwd=tmp_path, capture_output=True)
    assert failed.returncode == 1
    assert b"no space left" in failed.stderr
    target = tmp_path / "tools/sync-vendored.py"
    assert not target.exists()

    monkeypatch.delenv("PYTHONPATH")
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert target.read_bytes() == b"#!/usr/bin/env python3\nprint(42)\n"


@pytest.mark.parametrize("ref_form", [None, "tag", "qualified"])
def test_installer_pins_release_cli_and_scaffolds_matching_action(tmp_path, monkeypatch, ref_form):
    installer_path = published_installer(tmp_path)
    installer = installer_path.read_text(encoding="utf-8")
    tag_match = re.search(r'^RELEASE_TAG="([^"]+)"$', installer, re.M)
    ref_match = re.search(r'^RELEASE_REF="([0-9a-f]{40})"$', installer, re.M)
    assert tag_match is not None and ref_match is not None
    release = ref_match[1]
    requested_ref = None
    if ref_form:
        requested_ref = tag_match[1] if ref_form == "tag" else f"refs/tags/{tag_match[1]}"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = (ROOT / "tools/sync-vendored.py").read_text(encoding="utf-8")
    (tmp_path / "release-cli").write_text(re.sub(
        r'^VENDORED_ACTION_REF = "[0-9a-f]{40}"$',
        'VENDORED_ACTION_REF = "ed140f4701cdd58eed93791c2e07ba3fe3d31efa"',
        cli,
        flags=re.MULTILINE,
    ), encoding="utf-8")
    fake_command(bin_dir, "curl", """printf '%s\\n' "$2" > requested-url\ncat release-cli\n""")
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    if requested_ref is None:
        monkeypatch.delenv("VENDORED_REF", raising=False)
    else:
        monkeypatch.setenv("VENDORED_REF", requested_ref)
    command = ["sh", str(installer_path)]
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert (tmp_path / "requested-url").read_text().strip() == (
        f"https://raw.githubusercontent.com/forbish/contractor/{release}/tools/sync-vendored.py"
    )
    workflow = tmp_path / ".github/workflows/vendored-sync.yml"
    assert f"uses: forbish/contractor@{release}" in workflow.read_text()
    workflow.write_text("existing workflow\n")
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert workflow.read_text() == "existing workflow\n"


@pytest.mark.parametrize("with_bundle", [False, True])
def test_release_verifier_uses_same_attestation_identity(tmp_path, monkeypatch, with_bundle):
    (tmp_path / "asset").write_bytes(b"vendored artifact")
    digest = hashlib.sha256(b"vendored artifact").hexdigest()
    (tmp_path / "checksums.txt").write_text(f"{digest}  asset\n", encoding="utf-8")
    (tmp_path / "checksums.txt.sigstore.json").touch()
    fake_command(tmp_path, "cosign", "exit 0\n")
    fake_command(tmp_path, "gh", """printf '%s\\n' "$@" > args\n""")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    command = ["sh", str(ROOT / "tools/verify-release-artifacts.sh"), "--tag", "v1.2.3"]
    extra = ["--attestation-bundle", "attestation.json"] if with_bundle else []
    subprocess.run(command + extra, cwd=tmp_path, capture_output=True, check=True)
    assert (tmp_path / "args").read_text(encoding="utf-8").splitlines() == [
        "attestation", "verify", "./checksums.txt", "--repo", "forbish/contractor",
        "--signer-workflow", "forbish/contractor/.github/workflows/release.yml",
        "--source-ref", "refs/tags/v1.2.3",
        *(["--bundle", "attestation.json"] if with_bundle else []),
    ]


def test_upgrade_preserves_working_cli_until_wire_succeeds(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_command(tools, "curl", "cat candidate\n")
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("VENDORED_REF", "fixture")
    monkeypatch.setenv("VENDORED_REPLACE", "1")
    installed = tools / "sync-vendored.py"
    released = os.environ.get("RELEASED_CLI")
    prior = Path(released).read_bytes() if released else b"#!/usr/bin/env python3\nprint('previous')\n"
    installed.write_bytes(prior)
    installed.chmod(0o755)
    version = subprocess.check_output([installed, "--version"], cwd=tmp_path)
    candidate = tmp_path / "candidate"
    candidate.write_bytes(b"#!/usr/bin/env python3\nimport sys\nsys.exit('--wire' in sys.argv)\n")
    command = ["sh", str(ROOT / "install.sh")]
    assert subprocess.run(command, cwd=tmp_path).returncode != 0
    assert installed.read_bytes() == prior
    assert subprocess.check_output([installed, "--version"], cwd=tmp_path) == version
    assert not list(tools.glob(".sync-vendored.*"))
    candidate.write_bytes((ROOT / "tools/sync-vendored.py").read_text(encoding="utf-8").encode())
    subprocess.run(command, cwd=tmp_path, check=True)
    assert installed.read_bytes() == candidate.read_bytes()
    subprocess.run([installed, "--version"], cwd=tmp_path, check=True)
