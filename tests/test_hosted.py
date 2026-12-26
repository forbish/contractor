"""Real Git transport with a disposable local remote, no GitHub credentials."""

import hashlib
import json
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from hosted import complete as writer

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Hosted Action runs on Linux")
REPO = "example/consumer"
BRANCH = "renovate/tools"
MANIFEST = writer.MANIFEST
ROOT = Path(__file__).resolve().parents[1]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def vendor():
    return {
        "id": "tools",
        "depName": "example/tools",
        "datasource": "github-tags",
        "versioning": "semver",
        "currentValue": "v1",
        "fetch": {"type": "github-tagged-files", "repo": "example/tools"},
        "files": [
            {
                "source": "run",
                "target": name,
                "digest": digest(b"old"),
                "digestSource": "https://raw.githubusercontent.com/example/tools/v1/run",
                "executable": name.startswith("bin/"),
            }
            for name in ["bin/tool", "docs/file with spaces"]
        ],
    }


class Pilot:
    def __init__(self, root, old, new, files):
        self.root = root
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "test@example.invalid")
        git(root, "config", "user.name", "Local fixture")
        git(root, "config", "commit.gpgsign", "false")
        for path, (data, mode) in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)
        (root / MANIFEST).parent.mkdir(exist_ok=True)
        (root / MANIFEST).write_bytes(old)
        git(root, "add", ".")
        git(root, "commit", "-qm", "base")
        self.base = git(root, "rev-parse", "HEAD")
        git(root, "switch", "-qc", BRANCH)
        (root / MANIFEST).write_bytes(new)
        git(root, "commit", "-qam", "pin")
        self.head = git(root, "rev-parse", "HEAD")
        git(root, "switch", "-q", "main")
        repo = {"id": 1, "full_name": REPO, "default_branch": "main"}
        self.pr = {
            "user": {"id": writer.BOT},
            "state": "open",
            "draft": False,
            "head": {"repo": dict(repo), "ref": BRANCH, "sha": self.head},
            "base": {"repo": repo, "ref": "main", "sha": self.base},
            "commits": 1,
            "changed_files": 1,
        }
        self.commit = {
            "sha": self.head,
            "parents": [{"sha": self.base}],
            "author": {"id": writer.BOT},
            "committer": {"login": "web-flow"},
            "commit": {"verification": {"verified": True}},
        }
        self.calls = []

    def api(self, path):
        if path == "commits/HEAD":
            return {"sha": git(self.root, "rev-parse", "main")}
        return self.pr if path == "pulls/1" else self.commit

    def download(self, url):
        self.calls.append(url)
        return BytesIO(b"new")

    def run(self):
        writer.complete(
            {"number": 1, "pull_request": self.pr},
            REPO,
            "",
            self.api,
            self.root.as_uri(),
            self.download,
        )

    def tip(self):
        return git(self.root, "rev-parse", BRANCH)


@pytest.fixture
def pilot(tmp_path):
    old = json.dumps({"vendors": [vendor()]}).encode()
    return Pilot(
        tmp_path,
        old,
        old.replace(b'"v1"', b'"v2"'),
        {
            "bin/tool": (b"old", 0o755),
            "docs/file with spaces": (b"old", 0o644),
            "docs/neighbour": (b"untouched", 0o644),
        },
    )


def test_complete_then_replay_and_rebase(pilot):
    for version in ("v2", "v3"):
        pilot.run()
        root = pilot.root
        assert git(root, "rev-parse", BRANCH + "^") == pilot.head
        assert git(root, "rev-parse", "main") == pilot.base
        assert git(root, "diff", "--name-only", pilot.head, BRANCH).splitlines() == [
            str(MANIFEST),
            "bin/tool",
            "docs/file with spaces",
        ]
        assert git(root, "ls-tree", BRANCH, "bin/tool").startswith("100755")
        assert git(root, "ls-tree", BRANCH, "docs/file with spaces").startswith("100644")
        entry = json.loads(git(root, "show", f"{BRANCH}:{MANIFEST}"))["vendors"][0]
        assert entry["currentValue"] == version
        assert all(
            f["digest"] == digest(b"new") and f["digestSource"].endswith(f"/{version}/run")
            for f in entry["files"]
        )
        assert pilot.calls == [f"https://raw.githubusercontent.com/example/tools/{version}/run"]
        result = pilot.tip()
        with pytest.raises(ValueError, match="Stale PR"):
            pilot.run()
        assert pilot.tip() == result
        if version == "v2":
            # Simulate Renovate recreating its pin commit after a base update.
            git(root, "commit", "--allow-empty", "-qm", "advance main")
            pilot.base = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-qC", BRANCH)
            path = root / MANIFEST
            path.write_text(path.read_text().replace('"v1"', '"v3"'))
            git(root, "commit", "-qam", "refreshed pin")
            pilot.head = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "main")
            pilot.pr["base"]["sha"] = pilot.commit["parents"][0]["sha"] = pilot.base
            pilot.pr["head"]["sha"] = pilot.commit["sha"] = pilot.head
            pilot.calls.clear()


@pytest.mark.parametrize("case", ["fork", "draft", "base", "unsigned", "human", "mixed", "extra"])
def test_reject_before_download(pilot, case):
    if case == "fork":
        pilot.pr["head"]["repo"]["id"] = 2
    if case == "draft":
        pilot.pr["draft"] = True
    if case == "base":
        pilot.commit["parents"][0]["sha"] = "1" * 40
    if case == "unsigned":
        pilot.commit["commit"]["verification"]["verified"] = False
    if case == "human":
        pilot.commit["author"]["id"] = 123
    if case == "mixed":
        pilot.pr["changed_files"] += 1
    if case == "extra":
        pilot.pr["commits"] += 1
    with pytest.raises(ValueError):
        pilot.run()
    assert not pilot.calls and pilot.tip() == pilot.head


@pytest.mark.parametrize("case", ["revoked", "rewound", "closed", "advanced"])
def test_no_write_after_change(pilot, case):
    def download(url):
        if case == "revoked":
            git(pilot.root, "config", "receive.denyCurrentBranch", "refuse")
            git(pilot.root, "switch", "-q", BRANCH)
        elif case == "advanced":
            git(pilot.root, "commit", "--allow-empty", "-qm", "new base")
        elif case == "rewound":
            git(pilot.root, "update-ref", "refs/heads/" + BRANCH, pilot.base, pilot.head)
        else:
            pilot.pr["state"] = "closed"
        return BytesIO(b"new")

    pilot.download = download
    with pytest.raises(
        ValueError, match="Git push failed|current same-repository|Default branch moved"
    ):
        pilot.run()
    assert pilot.tip() == (pilot.base if case == "rewound" else pilot.head)


@pytest.mark.parametrize("matches", [True, False])
def test_legacy_tagged_executable(tmp_path, matches):
    entry = vendor()
    entry["files"] = [{"source": "run", "target": "tools/helper", "executable": True}]
    old = json.dumps({"vendors": [entry]}).encode()
    pilot = Pilot(tmp_path, old, old.replace(b'"v1"', b'"v2"'), {"tools/helper": (b"old", 0o755)})

    def download(url):
        pilot.calls.append(url)
        return BytesIO(b"old" if matches and "/v1/" in url else b"new")

    pilot.download = download
    if matches:
        pilot.run()
        assert git(tmp_path, "ls-tree", BRANCH, "tools/helper").startswith("100755")
        assert len(pilot.calls) == 2
    else:
        with pytest.raises(writer.cli.DriftError):
            pilot.run()
        assert pilot.tip() == pilot.head and len(pilot.calls) == 1


def test_release_archive_completion_and_refusal(tmp_path):
    def bundle(data):
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("dist/tool", data)
            archive.writestr("unselected", b"extra")
        return stream.getvalue()

    source = vendor()
    source["datasource"] = "github-releases"
    source["fetch"] = dict(type="github-release-asset", repo="example/tools", asset="tools.zip")
    member = dict(target="bin/tool", archiveMember="dist/tool", executable=True,
                  archiveDigest=digest(bundle(b"old")), digest=digest(b"old"),
                  digestSource="https://github.com/example/tools/releases/download/v1/tools.zip#member=dist/tool")
    source["files"] = [member]
    old = json.dumps({"vendors": [source]}).encode()
    pilot = Pilot(tmp_path, old, old.replace(b'"v1"', b'"v2"'),
                  {"bin/tool": (b"old", 0o755), "bin/local": (b"keep", 0o644)})
    pilot.download = lambda _: BytesIO(b"bad archive")
    with pytest.raises(writer.cli.SyncError, match="archive"):
        pilot.run()
    assert pilot.tip() == pilot.head
    new = bundle(b"new")
    pilot.download = lambda _: BytesIO(new)
    pilot.run()
    assert git(tmp_path, "diff", "--name-only", pilot.head, BRANCH).splitlines() == [str(MANIFEST), "bin/tool"]
    assert git(tmp_path, "show", BRANCH + ":bin/tool") == "new"
    assert git(tmp_path, "ls-tree", BRANCH, "bin/tool").startswith("100755")
    updated = json.loads(git(tmp_path, "show", f"{BRANCH}:{MANIFEST}"))["vendors"][0]["files"][0]
    assert updated["digest"] == digest(b"new") and updated["archiveDigest"] == digest(new)
    assert updated["digestSource"].endswith("/v2/tools.zip#member=dist/tool")


def test_grouped_pins_and_excluded_entries(tmp_path):
    first = vendor()
    second = dict(
        first,
        id="schema",
        currentDigest="1" * 40,
        currentValue="main",
        datasource="git-refs",
        versioning="git",
        fetch={"type": "github-ref-files", "repo": "example/config"},
        files=[
            {
                "source": "config",
                "target": "schema",
                "digest": digest(b"old"),
                "digestSource": "https://raw.githubusercontent.com/example/config/"
                + "1" * 40
                + "/config",
            }
        ],
    )
    held = dict(
        first,
        id="held",
        trackUpdates=False,
        files=[{"source": "other", "target": ".github/workflows/other.yml"}],
    )
    old = json.dumps({"vendors": [first, second, held]}).encode()
    first["currentValue"] = "v2"
    second["currentDigest"] = "2" * 40
    new = json.dumps({"vendors": [first, second, held]}).encode()
    pilot = Pilot(
        tmp_path,
        old,
        new,
        {
            "bin/tool": (b"old", 0o755),
            "docs/file with spaces": (b"old", 0o644),
            "schema": (b"old", 0o644),
        },
    )
    pilot.run()
    assert len(pilot.calls) == 2
    entries = json.loads(git(tmp_path, "show", f"{BRANCH}:{MANIFEST}"))["vendors"]
    assert entries[-1] == held
    assert all(f["digest"] == digest(b"new") for e in entries[:2] for f in e["files"])
    assert git(tmp_path, "rev-parse", BRANCH + "^") == pilot.head


def test_pin_policy():
    old = vendor()
    new = dict(old, currentValue="v2")
    for bad in [
        dict(new, files=[]),
        dict(new, currentValue="../other"),
        dict(new, trackUpdates=True),
    ]:
        with pytest.raises(ValueError):
            writer.changed_vendors({"vendors": [old]}, {"vendors": [bad]})
    with pytest.raises(ValueError):
        writer.changed_vendors(
            {"vendors": [dict(old, trackUpdates=False)]},
            {"vendors": [dict(new, trackUpdates=False)]},
        )


def test_workflow_permissions():
    workflow = YAML(typ="safe").load((ROOT / "examples/hosted-workflow.yml.in").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["on"]) == {"pull_request_target"}
    mint, complete = workflow["jobs"]["complete"]["steps"]
    assert mint["with"]["permission-contents"] == "write"
    assert mint["with"]["permission-pull-requests"] == "read"
    assert complete["uses"] == "forbish/contractor/hosted@CONTRACTOR_REF"
    action = YAML(typ="safe").load((ROOT / "hosted/action.yml").read_text())
    setup, install, run = action["runs"]["steps"]
    assert setup["uses"].startswith("actions/setup-python@")
    assert "inputs.token" not in str(install)
    assert run["env"]["CONTRACTOR_APP_TOKEN"] == "${{ inputs.token }}"
    assert "complete.py" in run["run"]
