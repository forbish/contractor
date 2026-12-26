"""No network. Exercise archive inputs through the same entry points as the Action."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import stat
import sys
import tarfile
from types import SimpleNamespace
import zipfile

import pytest

cli = SimpleNamespace(**runpy.run_path(str(Path(__file__).parents[1] / "tools/sync-vendored.py")))
MEMBERS = [("dist/run", b"script"), ("dist/config", b"{}"), ("extra", b"skip")]


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def bundle(kind="zip", members=MEMBERS):
    stream = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, content in members:
                entry = zipfile.ZipInfo(name)
                if content is None:
                    entry.external_attr = stat.S_IFLNK << 16
                z.writestr(entry, content or b"link", compress_type=zipfile.ZIP_DEFLATED)
    else:
        with tarfile.open(fileobj=stream, mode="w:" + kind) as tar:
            for name, content in members:
                entry = tarfile.TarInfo(name)
                if content is None:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "extra"
                entry.size = len(content or b"")
                tar.addfile(entry, io.BytesIO(content or b""))
    return stream.getvalue()


def release():
    return dict(id="tools", depName="example/tools", datasource="github-releases",
                currentValue="v1", versioning="semver",
                fetch=dict(type="github-release-asset", repo="example/tools", asset="tools.zip"),
                files=[dict(target="bin/run", archiveMember="dist/run", executable=sys.platform != "win32"),
                       dict(target="config/local.json", archiveMember="dist/config")])


def fixture(root, vendor):
    path = root / "contractor.json"
    path.write_text(json.dumps(dict(vendors=[vendor])))
    return path


@pytest.mark.parametrize("kind", ["zip", "", "gz"])
def test_archive_lifecycle(tmp_path, kind, capsys):
    data = bundle(kind)
    requests = []
    def fetch(url):
        requests.append(url)
        return io.BytesIO(data)
    def run(*args):
        return cli.main(list(args), repo_root=tmp_path, urlopen=fetch)
    path = fixture(tmp_path, release())
    original = path.read_bytes()
    assert run("--validate") == 0 and not requests
    assert run("--plan") == 0 and len(requests) == 1
    log = capsys.readouterr().out
    assert "dist/run" in log and digest(data) in log and digest(b"script") in log
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]
    assert run("--strict") == 0 and len(requests) == 2
    assert (tmp_path / "bin/run").read_bytes() == b"script"
    assert (tmp_path / "config/local.json").read_bytes() == b"{}"
    assert not (tmp_path / "extra").exists()
    if sys.platform != "win32":
        assert cli.is_executable(tmp_path / "bin/run")
    updated = path.read_bytes()
    file = json.loads(updated)["vendors"][0]["files"][0]
    assert file["digest"] == digest(b"script") and file["archiveDigest"] == digest(data)
    assert run("--check") == 0 and len(requests) == 2
    data = bundle(kind, MEMBERS + [("new", b"ignored")])
    with pytest.raises(cli.SyncError, match="archive"):
        run("--strict")
    assert path.read_bytes() == updated
    path.write_bytes(updated.replace(b'"v1"', b'"v2"'))
    assert run("--check") == 0 and len(requests) == 4
    assert run("--strict") == 0 and len(requests) == 5
    assert run("--check") == 0 and len(requests) == 5


@pytest.mark.parametrize("member", ["", "../evil", "/etc/a", "a/../b", "a\\b", "C:/a", "a/*", "a//b"])
def test_invalid_selector_is_offline(tmp_path, member):
    v = release()
    v["files"][0]["archiveMember"] = member
    fixture(tmp_path, v)
    with pytest.raises(ValueError, match="archiveMember"):
        cli.main(["--validate"], repo_root=tmp_path)


@pytest.mark.parametrize("kind", ["zip", "gz"])
@pytest.mark.parametrize("problem", ["duplicate", "missing", "link", "corrupt", "limit"])
def test_no_partial_publication(tmp_path, problem, kind, monkeypatch):
    members = [("dist/run", b"new")]
    if problem != "missing":
        members.append(("dist/config", None if problem == "link" else b"{}"))
    if problem == "duplicate":
        members.append(("./dist/config", b"duplicate"))
    if problem == "limit":
        monkeypatch.setitem(cli.main.__globals__, "MAX_MEMBER_BYTES", 1)
    data = b"invalid" if problem == "corrupt" else bundle(kind, members)
    path = fixture(tmp_path, release())
    before = path.read_bytes()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/run").write_bytes(b"old")
    with pytest.raises(cli.SyncError, match="archive"):
        cli.main(["--strict"], repo_root=tmp_path, urlopen=lambda _: io.BytesIO(data))
    assert path.read_bytes() == before and (tmp_path / "bin/run").read_bytes() == b"old"
    assert not (tmp_path / "config").exists()
    assert not list(tmp_path.rglob(".vendored-*"))


def test_url_archive_pin_poll_and_json5(tmp_path):
    data = bundle()
    file = dict(target="schema", url="https://example.org/dist.zip",
                archiveMember="dist/config", archiveDigest=digest(data))
    path = tmp_path / "contractor.json5"
    path.write_text("// keep\n" + json.dumps(dict(vendors=[dict(
        id="schema", fetch=dict(type="url-files"), files=[file])])))
    def run(flag):
        return cli.main([flag], repo_root=tmp_path, urlopen=lambda _: io.BytesIO(data))
    assert run("--strict") == run("--check-urls") == 0
    before = path.read_text()
    assert "// keep" in before and digest(b"{}") in before
    data = bundle("gz", [("dist/config", b"new")])
    assert run("--check-urls") == 1
    with pytest.raises(cli.SyncError, match="archive"):
        run("--strict")
    assert path.read_text() == before and (tmp_path / "schema").read_bytes() == b"{}"
    path.write_text(before.replace(file["archiveDigest"], digest(data)).replace(digest(b"{}"), digest(b"new")))
    assert run("--strict") == run("--check") == 0
    assert (tmp_path / "schema").read_bytes() == b"new"


def test_archive_and_raw_share_one_download_and_require_publisher_hash(tmp_path):
    data = bundle()
    v = release()
    v["files"].append({"target": "vendor/download.zip"})
    path = fixture(tmp_path, v)
    calls = []
    def fetch(url):
        calls.append(url)
        return io.BytesIO(data)
    assert cli.main(["--strict"], repo_root=tmp_path, urlopen=fetch) == 0
    assert len(calls) == 1 and (tmp_path / "vendor/download.zip").read_bytes() == data
    assert json.loads(path.read_bytes())["vendors"][0]["files"][2]["digest"] == digest(data)
    entry = dict(target="tool", url="https://example.org/dist.zip", archiveMember="dist/run",
                 archiveDigest=digest(data), checksumUrl="https://example.org/sha256.txt")
    fixture(tmp_path, dict(id="tool", fetch=dict(type="url-files"), files=[entry]))
    for checksum, error in [(b"a" * 64, True), (digest(data)[7:].encode(), False)]:
        def download(url):
            return io.BytesIO(checksum if url == entry["checksumUrl"] else data)
        if error:
            with pytest.raises(cli.SyncError, match="publisher archive checksum"):
                cli.main(["--strict"], repo_root=tmp_path, urlopen=download)
            assert not (tmp_path / "tool").exists()
        else:
            assert cli.main(["--strict"], repo_root=tmp_path, urlopen=download) == 0
            assert (tmp_path / "tool").read_bytes() == b"script"


def test_same_pin_rejects_changed_member_even_after_archive_approval(tmp_path):
    path = fixture(tmp_path, release())
    data = bundle()
    def run():
        return cli.main(["--strict"], repo_root=tmp_path, urlopen=lambda _: io.BytesIO(data))
    assert run() == 0
    changed = bundle("gz", [("dist/run", b"changed"), *MEMBERS[1:]])
    updated = path.read_text().replace(digest(data), digest(changed))
    path.write_text(updated)
    data = changed
    with pytest.raises(cli.SyncError, match="verify the new checksum"):
        run()
    assert path.read_text() == updated and (tmp_path / "bin/run").read_bytes() == b"script"


def test_fixed_archive_requires_the_download_digest(tmp_path):
    entry = dict(target="config", url="https://example.org/file.zip", archiveMember="config",
                 digest=digest(b"config"))
    fixture(tmp_path, dict(id="config", fetch=dict(type="url-files"), files=[entry]))
    with pytest.raises(ValueError, match="archiveDigest"):
        cli.main(["--validate"], repo_root=tmp_path)
