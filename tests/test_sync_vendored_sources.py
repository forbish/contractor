import base64
import email.message
import hashlib
import http.client
import importlib.util
import io
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "tools" / "sync-vendored.py"
spec = importlib.util.spec_from_file_location("sync_vendored", MODULE_PATH)
assert spec is not None
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = module
spec.loader.exec_module(module)

DriftError = module.DriftError
SelectionError = module.SelectionError
SyncError = module.SyncError
SyncPlanItem = module.SyncPlanItem
build_parser = module.build_parser
build_request = module.build_request
github_token = module.github_token
is_executable = module.is_executable
load_manifest = module.load_manifest
main = module.main
plan_vendor_sync = module.plan_vendor_sync
sync_vendor = module.sync_vendor


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self._offset = 0

    def read(self, size: int = -1) -> bytes:
        if size == -1:
            chunk = self.payload[self._offset :]
            self._offset = len(self.payload)
        else:
            chunk = self.payload[self._offset : self._offset + size]
            self._offset += len(chunk)
        return chunk

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def touch(path: Path, content: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def url_vendor(target: str) -> dict:
    return {
        "id": target,
        "fetch": {"type": "url-files"},
        "files": [{
            "target": target,
            "url": "https://example.com/original",
            "digest": "sha256:" + hashlib.sha256(b"original").hexdigest(),
        }],
    }


def test_validate_is_offline_and_requires_no_files(tmp_path):
    path = tmp_path / "contractor.json"
    entry = url_vendor("nested/file")
    write_json(path, {"vendors": [entry]})
    def offline(_):
        pytest.fail("validation must not download")
    before = path.read_bytes()
    assert main(["--validate"], repo_root=tmp_path, urlopen=offline) == 0
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == before
    for field, value in [
        ("url", "invalid"), ("url", "https://example.com:bad/file"), ("digest", "sha256:bad")
    ]:
        invalid = dict(entry["files"][0], **{field: value})
        write_json(path, {"vendors": [url_vendor("other"), dict(entry, files=[invalid])]})
        with pytest.raises(ValueError):
            main(["--validate"], repo_root=tmp_path, urlopen=offline)


@pytest.mark.parametrize("other", ["--bootstrap", "--wire", "--strict", "--plan", "--check"])
def test_validate_rejects_combined_operations(other):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--validate", other])


def test_plan_and_strict_sync_are_safe_for_multiple_destinations(tmp_path, capsys):
    entry = url_vendor("one.sh")
    entry["files"].insert(0, dict(entry["files"][0], target="nested/two", executable=True,
                                  digest="sha256:" + hashlib.sha256(b"changed").hexdigest()))
    path = tmp_path / "contractor.json"
    write_json(path, {"vendors": [entry]})
    before = path.read_bytes()
    calls = []
    def download(url):
        calls.append(url)
        return FakeResponse(b"changed")
    assert main(["--plan", "--id", "one.sh"], repo_root=tmp_path, urlopen=download) == 0
    out = capsys.readouterr().out
    assert "nested/two: create, make executable" in out and "strict sync blocked" in out
    assert len(calls) == 1 and list(tmp_path.iterdir()) == [path]
    with pytest.raises(SyncError, match="verify the new checksum"):
        main(["--strict"], repo_root=tmp_path, urlopen=download)
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]
    assert main([], repo_root=tmp_path, urlopen=download) == 0
    assert (tmp_path / "nested/two").read_bytes() == b"changed"
    assert main(["--strict"], repo_root=tmp_path, urlopen=download) == 0


def test_strict_sync_rejects_linked_manifest(tmp_path):
    outside = tmp_path / "outside.json"
    write_json(outside, {"vendors": [url_vendor("local")]})
    root = tmp_path / "repo"
    root.mkdir()
    try:
        (root / "contractor.json").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError, match="symlink"):
        main(["--strict"], repo_root=root)


def test_strict_github_refresh_requires_new_pin(tmp_path):
    entry = dict(id="scripts", datasource="github-tags", depName="example/scripts",
                 versioning="semver", currentValue="v1.0.0",
                 fetch=dict(type="github-tagged-files", repo="example/scripts"),
                 files=[dict(source="a", target="local")])
    path = tmp_path / "contractor.json"
    write_json(path, {"vendors": [entry]})
    def refresh(payload):
        return main(["--strict"], repo_root=tmp_path, urlopen=lambda _: FakeResponse(payload))
    assert refresh(b"one") == 0
    with pytest.raises(SyncError):
        refresh(b"two")
    assert (tmp_path / "local").read_bytes() == b"one"
    path.write_text(path.read_text().replace('"v1.0.0"', '"v1.0.1"'))
    assert refresh(b"two") == 0
    assert (tmp_path / "local").read_bytes() == b"two"


@pytest.mark.parametrize("other", ["./out", "out/sub"])
def test_sync_rejects_overlapping_targets_before_downloading(tmp_path, other):
    write_json(tmp_path / "contractor.json", {"vendors": [url_vendor("out"), url_vendor(other)]})
    with pytest.raises(ValueError, match="overlaps"):
        main([], repo_root=tmp_path, urlopen=lambda _: pytest.fail("unexpected download"))


@pytest.mark.skipif(os.name == "nt", reason="requires permission to create a symlink")
@pytest.mark.parametrize("link_target", ["original", "out"])
def test_sync_rejects_an_in_repository_symlink_destination(tmp_path, link_target):
    write_json(tmp_path / "contractor.json", {"vendors": [url_vendor("out")]})
    original = tmp_path / "original"
    original.write_bytes(b"original")
    (tmp_path / "out").symlink_to(link_target)
    with pytest.raises(ValueError, match="symlink"):
        main([], repo_root=tmp_path, urlopen=lambda _: pytest.fail("unexpected download"))
    assert original.read_bytes() == b"original"


def test_sync_records_digest_for_normalized_target(tmp_path):
    write_json(tmp_path / "contractor.json", {"vendors": [url_vendor("./out")]})
    assert main([], repo_root=tmp_path, urlopen=lambda _: FakeResponse(b"updated")) == 0
    assert main(["--check"], repo_root=tmp_path) == 0


def test_sync_rejects_directory_destination_before_downloading(tmp_path):
    write_json(tmp_path / "contractor.json", {"vendors": [url_vendor("out")]})
    (tmp_path / "out").mkdir()
    with pytest.raises(ValueError, match="regular file"):
        main([], repo_root=tmp_path, urlopen=lambda _: pytest.fail("unexpected download"))


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX access permissions")
def test_sync_preserves_permissions_when_replacing_file_content(tmp_path):
    write_json(tmp_path / "contractor.json", {"vendors": [url_vendor("out")]})
    target = tmp_path / "out"
    target.write_bytes(b"original")
    target.chmod(0o600)

    assert main([], repo_root=tmp_path, urlopen=lambda _: FakeResponse(b"updated")) == 0
    assert target.read_bytes() == b"updated"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("status", "length", "message"),
    [(b"200 OK", b"12", "incomplete response"), (b"206 Partial Content", b"5", "partial response")],
)
def test_sync_rejects_partial_http_response(tmp_path, monkeypatch, status, length, message):
    manifest = tmp_path / "contractor.json"
    target = tmp_path / "out"
    write_json(manifest, {"vendors": [url_vendor("out")]})
    target.write_bytes(b"original")
    previous = manifest.read_bytes()
    monkeypatch.setattr(module, "RETRY_BACKOFF_SECONDS", 0)

    class Connection:
        def makefile(self, _mode):
            return io.BytesIO(b"HTTP/1.1 " + status + b"\r\nContent-Length: " + length + b"\r\n\r\nshort")

    def response(_url):
        result = http.client.HTTPResponse(Connection())
        result.begin()
        return result

    with pytest.raises(SyncError, match=message):
        main([], repo_root=tmp_path, urlopen=response)
    assert target.read_bytes() == b"original"
    assert manifest.read_bytes() == previous


def test_sync_aborts_if_manifest_changes_while_fetching(tmp_path):
    manifest = tmp_path / "contractor.json"
    vendor = url_vendor("out")
    write_json(manifest, {"vendors": [vendor]})

    def edit_during_fetch(_url):
        vendor["files"][0]["url"] = "https://example.com/new"
        write_json(manifest, {"vendors": [vendor]})
        return FakeResponse(b"updated")

    with pytest.raises(SyncError, match="manifest changed"):
        main([], repo_root=tmp_path, urlopen=edit_during_fetch)
    assert not (tmp_path / "out").exists()
    assert json.loads(manifest.read_text()) == {"vendors": [vendor]}


def test_build_request_adds_token_for_github_hosts() -> None:
    request = build_request(
        "https://raw.githubusercontent.com/owner/repo/v1/file", token="secret"
    )
    assert request.get_header("Authorization") == "Bearer secret"


@pytest.mark.parametrize("url", [
    "https://example.com/file",
    "http://github.com/owner/repo",
    "https://github.com:8443/owner/repo",
])
def test_build_request_skips_token_outside_github_https_origins(url) -> None:
    request = build_request(url, token="test-token")
    assert request.get_header("Authorization") is None


def test_build_request_no_token_no_header() -> None:
    request = build_request(
        "https://github.com/owner/repo/releases/download/v1/asset", token=None
    )
    assert request.get_header("Authorization") is None


def test_github_token_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("RENOVATE_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert github_token() is None
    monkeypatch.setenv("GH_TOKEN", "from-gh")
    assert github_token() == "from-gh"
    monkeypatch.setenv("GITHUB_TOKEN", "from-github")
    assert github_token() == "from-github"


def test_load_manifest_parses_supported_entries(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "$schema": "./.vscode/schemas/vendored-schema.json",
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                    "updateGroup": "komodo",
                },
                {
                    "id": "sh-helpers",
                    "datasource": "github-releases",
                    "depName": "forbish/sh-helpers",
                    "versioning": "semver",
                    "currentValue": "v1.0.0",
                    "fetch": {
                        "type": "github-release-asset",
                        "repo": "forbish/sh-helpers",
                        "asset": "sh-helpers",
                    },
                    "files": [{"target": "tools/sh-helpers", "executable": True}],
                },
                {
                    "id": "compose-spec-schema",
                    "datasource": "git-refs",
                    "depName": "compose-spec/compose-spec",
                    "packageName": "https://github.com/compose-spec/compose-spec",
                    "versioning": "git",
                    "currentValue": "main",
                    "currentDigest": "14a4f1c4c8bfc195aa365bdd329bc2f33204d733",
                    "fetch": {
                        "type": "github-ref-files",
                        "repo": "compose-spec/compose-spec",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "schema/compose-spec.json",
                            "target": ".vscode/schemas/compose-spec.json",
                        }
                    ],
                },
                {
                    "id": "authentik-blueprint-schema",
                    "datasource": "github-releases",
                    "depName": "goauthentik/authentik",
                    "versioning": "semver",
                    "currentValue": "2026.2.2",
                    "extractVersion": "^version/(?<version>.*)$",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "goauthentik/authentik",
                        "refTemplate": "version/{{version}}",
                    },
                    "files": [
                        {
                            "source": "blueprints/schema.json",
                            "target": ".vscode/schemas/authentik-schema.json",
                        }
                    ],
                },
            ],
        },
    )

    manifest = load_manifest(manifest_path)

    assert [vendor.id for vendor in manifest.vendors] == [
        "komodo",
        "sh-helpers",
        "compose-spec-schema",
        "authentik-blueprint-schema",
    ]
    assert manifest.vendor("komodo").fetch.ref_for_version("v2.1.1") == "v2.1.1"
    assert manifest.vendor("sh-helpers").files[0].executable is True
    assert (
        manifest.vendor("compose-spec-schema").package_name
        == "https://github.com/compose-spec/compose-spec"
    )
    assert (
        manifest.vendor("compose-spec-schema").current_digest
        == "14a4f1c4c8bfc195aa365bdd329bc2f33204d733"
    )
    assert (
        manifest.vendor("authentik-blueprint-schema").extract_version
        == "^version/(?<version>.*)$"
    )


def test_load_manifest_rejects_invalid_tagged_file_entry(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [
                        {
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml"
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="source"):
        load_manifest(manifest_path)


def test_load_manifest_rejects_target_paths_outside_repo(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "../outside.toml",
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="inside the repository"):
        load_manifest(manifest_path)


@pytest.mark.parametrize("target", [".git/missing", "submodule/.GIT/missing"])
def test_resolve_target_rejects_git_metadata(tmp_path: Path, target: str) -> None:
    with pytest.raises(ValueError, match="Git metadata"):
        module.resolve_target(tmp_path, Path(target))


def test_load_manifest_rejects_source_paths_outside_upstream_ref(
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [
                        {
                            "source": "../config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="relative upstream path"):
        load_manifest(manifest_path)


def test_load_manifest_requires_versioning(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="versioning"):
        load_manifest(manifest_path)


def test_load_manifest_requires_current_digest_for_ref_files(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "compose-spec-schema",
                    "datasource": "git-refs",
                    "depName": "compose-spec/compose-spec",
                    "packageName": "https://github.com/compose-spec/compose-spec",
                    "versioning": "git",
                    "currentValue": "main",
                    "fetch": {
                        "type": "github-ref-files",
                        "repo": "compose-spec/compose-spec",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "schema/compose-spec.json",
                            "target": ".vscode/schemas/compose-spec.json",
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="currentDigest"):
        load_manifest(manifest_path)


def test_plan_vendor_sync_builds_tagged_file_downloads(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        },
                        {
                            "source": "config/periphery.config.toml",
                            "target": "stacks/compute/devops/config/periphery/periphery.config.example.toml",
                        },
                    ],
                }
            ]
        },
    )

    manifest = load_manifest(manifest_path)

    assert plan_vendor_sync(manifest.vendor("komodo")) == [
        SyncPlanItem(
            url="https://raw.githubusercontent.com/moghtech/komodo/v2.1.1/config/core.config.toml",
            target=Path(
                "stacks/compute/devops/config/komodo-core/core.config.example.toml"
            ),
            executable=False,
        ),
        SyncPlanItem(
            url="https://raw.githubusercontent.com/moghtech/komodo/v2.1.1/config/periphery.config.toml",
            target=Path(
                "stacks/compute/devops/config/periphery/periphery.config.example.toml"
            ),
            executable=False,
        ),
    ]


def test_plan_vendor_sync_quotes_raw_github_url_path_parts(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "sample",
                    "datasource": "github-releases",
                    "depName": "owner/repo",
                    "versioning": "semver",
                    "currentValue": "v1.0.0",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "owner/repo",
                        "refTemplate": "release/{{version}}",
                    },
                    "files": [
                        {
                            "source": "config files/example #1.toml",
                            "target": "stacks/example/config.toml",
                        }
                    ],
                }
            ]
        },
    )

    manifest = load_manifest(manifest_path)

    assert plan_vendor_sync(manifest.vendor("sample")) == [
        SyncPlanItem(
            url=(
                "https://raw.githubusercontent.com/owner/repo/release/v1.0.0/"
                "config%20files/example%20%231.toml"
            ),
            target=Path("stacks/example/config.toml"),
            executable=False,
        )
    ]


def test_plan_vendor_sync_builds_ref_file_downloads_from_current_digest(
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "compose-spec-schema",
                    "datasource": "git-refs",
                    "depName": "compose-spec/compose-spec",
                    "packageName": "https://github.com/compose-spec/compose-spec",
                    "versioning": "git",
                    "currentValue": "main",
                    "currentDigest": "14a4f1c4c8bfc195aa365bdd329bc2f33204d733",
                    "fetch": {
                        "type": "github-ref-files",
                        "repo": "compose-spec/compose-spec",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "schema/compose-spec.json",
                            "target": ".vscode/schemas/compose-spec.json",
                        }
                    ],
                }
            ]
        },
    )

    manifest = load_manifest(manifest_path)

    assert plan_vendor_sync(manifest.vendor("compose-spec-schema")) == [
        SyncPlanItem(
            url=(
                "https://raw.githubusercontent.com/compose-spec/compose-spec/"
                "14a4f1c4c8bfc195aa365bdd329bc2f33204d733/schema/compose-spec.json"
            ),
            target=Path(".vscode/schemas/compose-spec.json"),
            executable=False,
        )
    ]


def test_sync_vendor_writes_tagged_files_as_exact_bytes(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                }
            ]
        },
    )
    manifest = load_manifest(manifest_path)
    payload = b"exact upstream bytes\nwith spacing preserved\n"
    seen_urls: list[str] = []
    touch(
        repo_root / "stacks/compute/devops/config/komodo-core/core.config.example.toml",
        b"old\n",
    )

    def fake_urlopen(url: str) -> FakeResponse:
        seen_urls.append(url)
        return FakeResponse(payload)

    sync_vendor(repo_root, manifest.vendor("komodo"), check=False, urlopen=fake_urlopen)

    assert seen_urls == [
        "https://raw.githubusercontent.com/moghtech/komodo/v2.1.1/config/core.config.toml"
    ]
    assert (
        repo_root / "stacks/compute/devops/config/komodo-core/core.config.example.toml"
    ).read_bytes() == payload


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable bits")
@pytest.mark.parametrize("first_copy_current", [False, True])
def test_sync_vendor_writes_release_asset_and_sets_executable_bit(
    tmp_path: Path, first_copy_current: bool,
) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "sh-helpers",
                    "datasource": "github-releases",
                    "depName": "forbish/sh-helpers",
                    "versioning": "semver",
                    "currentValue": "v1.0.0",
                    "fetch": {
                        "type": "github-release-asset",
                        "repo": "forbish/sh-helpers",
                        "asset": "sh-helpers",
                    },
                    "files": [
                        {"target": "tools/sh-helpers", "executable": True},
                        {"target": "examples/sh-helpers"},
                    ],
                }
            ]
        },
    )
    manifest = load_manifest(manifest_path)
    payload = b"#!/bin/sh\nprintf 'hello\\n'\n"
    target = repo_root / "tools/sh-helpers"
    touch(target, payload if first_copy_current else b"#!/bin/sh\n")
    if first_copy_current:
        target.chmod(0o755)
    requests = []

    def fake_urlopen(url: str) -> FakeResponse:
        requests.append(url)
        assert (
            url
            == "https://github.com/forbish/sh-helpers/releases/download/v1.0.0/sh-helpers"
        )
        return FakeResponse(payload)

    sync_vendor(
        repo_root, manifest.vendor("sh-helpers"), check=False, urlopen=fake_urlopen
    )

    assert target.read_bytes() == payload
    assert target.stat().st_mode & stat.S_IXUSR
    example = repo_root / "examples/sh-helpers"
    assert example.read_bytes() == payload
    assert not is_executable(example)
    assert len(requests) == 1


@pytest.mark.parametrize("check", [False, True])
def test_sync_vendor_handles_missing_declared_target(tmp_path: Path, check: bool) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                }
            ]
        },
    )
    manifest = load_manifest(manifest_path)
    called = False

    def fake_urlopen(url: str) -> FakeResponse:
        nonlocal called
        called = True
        return FakeResponse(b"fresh\n")

    target = repo_root / "stacks/compute/devops/config/komodo-core/core.config.example.toml"
    if check:
        with pytest.raises(DriftError, match="drift detected, missing"):
            sync_vendor(repo_root, manifest.vendor("komodo"), check=True, urlopen=fake_urlopen)
        assert not called
        assert not target.parent.exists()
    else:
        sync_vendor(
            repo_root, manifest.vendor("komodo"), check=False, urlopen=fake_urlopen
        )
        assert target.read_bytes() == b"fresh\n"
        assert load_manifest(manifest_path).vendor("komodo").files[0].digest_source


def test_sync_vendor_check_detects_content_drift(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                }
            ]
        },
    )
    manifest = load_manifest(manifest_path)
    target = (
        repo_root / "stacks/compute/devops/config/komodo-core/core.config.example.toml"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"stale\n")

    with pytest.raises(DriftError, match="drift"):
        sync_vendor(
            repo_root,
            manifest.vendor("komodo"),
            check=True,
            urlopen=lambda url: FakeResponse(b"fresh\n"),
        )


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable bits")
def test_sync_vendor_check_detects_missing_executable_bit(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "sh-helpers",
                    "datasource": "github-releases",
                    "depName": "forbish/sh-helpers",
                    "versioning": "semver",
                    "currentValue": "v1.0.0",
                    "fetch": {
                        "type": "github-release-asset",
                        "repo": "forbish/sh-helpers",
                        "asset": "sh-helpers",
                    },
                    "files": [{"target": "tools/sh-helpers", "executable": True}],
                }
            ]
        },
    )
    manifest = load_manifest(manifest_path)
    target = repo_root / "tools/sh-helpers"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"#!/bin/sh\n")
    target.chmod(0o644)

    with pytest.raises(DriftError, match="executable"):
        sync_vendor(
            repo_root,
            manifest.vendor("sh-helpers"),
            check=True,
            urlopen=lambda url: FakeResponse(b"#!/bin/sh\n"),
        )


def test_manifest_vendor_selection_rejects_unknown_ids(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [
                        {
                            "source": "config/core.config.toml",
                            "target": "stacks/compute/devops/config/komodo-core/core.config.example.toml",
                        }
                    ],
                }
            ]
        },
    )

    manifest = load_manifest(manifest_path)

    with pytest.raises(SelectionError, match="unknown vendor id"):
        manifest.select(["sh-helpers"])


RENOVATE_URL_VENDOR = {
    "id": "renovate-schema",
    "fetch": {
        "type": "url-files",
    },
    "files": [
        {
            "url": "https://docs.renovatebot.com/renovate-schema.json",
            "target": ".vscode/schemas/renovate-schema.json",
            "digest": "sha256:" + hashlib.sha256(b"schema-content\n").hexdigest(),
        },
        {
            "url": "https://docs.renovatebot.com/renovate-global-schema.json",
            "target": ".vscode/schemas/renovate-global-schema.json",
            "digest": "sha256:" + hashlib.sha256(b"global-content\n").hexdigest(),
        },
    ],
}


def test_load_manifest_parses_url_files_entry(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})

    manifest = load_manifest(manifest_path)

    vendor = manifest.vendor("renovate-schema")
    assert vendor.fetch.type == "url-files"
    assert vendor.fetch.repo is None
    assert vendor.datasource is None
    assert vendor.dep_name is None
    assert vendor.versioning is None
    assert vendor.current_value is None
    assert len(vendor.files) == 2
    assert vendor.files[0].url == "https://docs.renovatebot.com/renovate-schema.json"
    assert (
        vendor.files[1].url
        == "https://docs.renovatebot.com/renovate-global-schema.json"
    )
    assert vendor.files[0].digest is not None
    assert vendor.files[0].digest.startswith("sha256:")


def test_load_manifest_rejects_url_files_entry_without_url(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    **RENOVATE_URL_VENDOR,
                    "files": [
                        {
                            "target": ".vscode/schemas/renovate-schema.json",
                            "digest": "sha256:" + "a" * 64,
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="url"):
        load_manifest(manifest_path)


def test_load_manifest_rejects_url_files_entry_without_digest(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    **RENOVATE_URL_VENDOR,
                    "files": [
                        {
                            "url": "https://docs.renovatebot.com/renovate-schema.json",
                            "target": ".vscode/schemas/renovate-schema.json",
                        }
                    ],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="digest"):
        load_manifest(manifest_path)


def test_sync_vendor_url_files_writes_changed_content(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})
    manifest = load_manifest(manifest_path)

    upstream_schema = b'{"$schema": "http://json-schema.org/draft-07/schema#"}\n'
    upstream_global = (
        b'{"$schema": "http://json-schema.org/draft-07/schema#", "global": true}\n'
    )
    url_responses = {
        "https://docs.renovatebot.com/renovate-schema.json": upstream_schema,
        "https://docs.renovatebot.com/renovate-global-schema.json": upstream_global,
    }
    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )

    sync_vendor(
        repo_root,
        manifest.vendor("renovate-schema"),
        check=False,
        urlopen=lambda url: FakeResponse(url_responses[url]),
    )

    assert (
        repo_root / ".vscode/schemas/renovate-schema.json"
    ).read_bytes() == upstream_schema
    assert (
        repo_root / ".vscode/schemas/renovate-global-schema.json"
    ).read_bytes() == upstream_global

    updated_manifest = json.loads((repo_root / "contractor.json").read_text())
    files = updated_manifest["vendors"][0]["files"]
    import hashlib as _hashlib

    assert (
        files[0]["digest"] == "sha256:" + _hashlib.sha256(upstream_schema).hexdigest()
    )
    assert (
        files[1]["digest"] == "sha256:" + _hashlib.sha256(upstream_global).hexdigest()
    )


def test_sync_vendor_url_files_no_op_when_content_unchanged(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})
    manifest = load_manifest(manifest_path)

    # Return content whose digest matches the stored digest
    url_responses = {
        "https://docs.renovatebot.com/renovate-schema.json": b"schema-content\n",
        "https://docs.renovatebot.com/renovate-global-schema.json": b"global-content\n",
    }
    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )
    original_manifest = (repo_root / "contractor.json").read_bytes()

    sync_vendor(
        repo_root,
        manifest.vendor("renovate-schema"),
        check=False,
        urlopen=lambda url: FakeResponse(url_responses[url]),
    )

    # Manifest should be untouched when nothing changed
    assert (repo_root / "contractor.json").read_bytes() == original_manifest


def test_sync_vendor_url_files_restores_local_content_when_upstream_is_unchanged(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})
    manifest = load_manifest(manifest_path)

    url_responses = {
        "https://docs.renovatebot.com/renovate-schema.json": b"schema-content\n",
        "https://docs.renovatebot.com/renovate-global-schema.json": b"global-content\n",
    }
    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"tampered\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )
    original_manifest = manifest_path.read_bytes()

    updated = sync_vendor(
        repo_root,
        manifest.vendor("renovate-schema"),
        check=False,
        urlopen=lambda url: FakeResponse(url_responses[url]),
    )

    assert (
        repo_root / ".vscode/schemas/renovate-schema.json"
    ).read_bytes() == b"schema-content\n"
    assert (
        repo_root / ".vscode/schemas/renovate-global-schema.json"
    ).read_bytes() == b"global-content\n"
    assert manifest_path.read_bytes() == original_manifest
    assert updated == [repo_root / ".vscode/schemas/renovate-schema.json"]


def test_sync_vendor_url_files_check_is_local_only(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})
    manifest = load_manifest(manifest_path)

    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )

    fetch_called = False

    def should_not_fetch(url: str) -> FakeResponse:
        nonlocal fetch_called
        fetch_called = True
        return FakeResponse(b"")

    sync_vendor(
        repo_root,
        manifest.vendor("renovate-schema"),
        check=True,
        urlopen=should_not_fetch,
    )

    assert not fetch_called


def test_sync_vendor_url_files_check_detects_content_drift(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})
    manifest = load_manifest(manifest_path)

    # Local file has different content than what the stored digest represents
    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"tampered\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )

    with pytest.raises(DriftError, match="drift"):
        sync_vendor(
            repo_root,
            manifest.vendor("renovate-schema"),
            check=True,
            urlopen=lambda url: FakeResponse(b""),
        )


def test_sync_vendor_url_files_updates_only_changed_file(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})
    manifest = load_manifest(manifest_path)

    new_schema = b'{"$schema": "updated"}\n'
    unchanged_global = b"global-content\n"
    url_responses = {
        "https://docs.renovatebot.com/renovate-schema.json": new_schema,
        "https://docs.renovatebot.com/renovate-global-schema.json": unchanged_global,
    }
    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(repo_root / ".vscode/schemas/renovate-global-schema.json", unchanged_global)

    updated = sync_vendor(
        repo_root,
        manifest.vendor("renovate-schema"),
        check=False,
        urlopen=lambda url: FakeResponse(url_responses[url]),
    )

    assert (
        repo_root / ".vscode/schemas/renovate-schema.json"
    ).read_bytes() == new_schema
    assert (
        repo_root / ".vscode/schemas/renovate-global-schema.json"
    ).read_bytes() == unchanged_global

    updated_manifest = json.loads(manifest_path.read_text())
    files = updated_manifest["vendors"][0]["files"]
    assert files[0]["digest"] == "sha256:" + hashlib.sha256(new_schema).hexdigest()
    assert (
        files[1]["digest"] == "sha256:" + hashlib.sha256(unchanged_global).hexdigest()
    )

    assert repo_root / ".vscode/schemas/renovate-schema.json" in updated
    assert repo_root / ".vscode/schemas/renovate-global-schema.json" not in updated


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable bits")
def test_sync_vendor_url_files_sets_executable_bit(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    payload_old = b"#!/bin/sh\nold\n"
    payload_new = b"#!/bin/sh\nnew\n"
    vendor = {
        "id": "exec-script",
        "fetch": {"type": "url-files"},
        "files": [
            {
                "url": "https://example.com/script.sh",
                "target": "tools/script.sh",
                "digest": "sha256:" + hashlib.sha256(payload_old).hexdigest(),
                "executable": True,
            }
        ],
    }
    write_json(manifest_path, {"vendors": [vendor]})
    manifest = load_manifest(manifest_path)
    touch(repo_root / "tools/script.sh", payload_old)

    sync_vendor(
        repo_root,
        manifest.vendor("exec-script"),
        check=False,
        urlopen=lambda url: FakeResponse(payload_new),
    )

    target = repo_root / "tools/script.sh"
    assert target.read_bytes() == payload_new
    assert is_executable(target)


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable bits")
def test_sync_vendor_url_files_check_detects_missing_executable_bit(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    payload = b"#!/bin/sh\nold\n"
    vendor = {
        "id": "exec-script",
        "fetch": {"type": "url-files"},
        "files": [
            {
                "url": "https://example.com/script.sh",
                "target": "tools/script.sh",
                "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
                "executable": True,
            }
        ],
    }
    write_json(manifest_path, {"vendors": [vendor]})
    manifest = load_manifest(manifest_path)
    target = repo_root / "tools/script.sh"
    touch(target, payload)
    target.chmod(0o644)

    with pytest.raises(DriftError, match="executable"):
        sync_vendor(
            repo_root,
            manifest.vendor("exec-script"),
            check=True,
            urlopen=lambda url: FakeResponse(b""),
        )


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable bits")
def test_sync_vendor_url_files_restores_executable_bit_when_content_is_unchanged(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    payload = b"#!/bin/sh\nold\n"
    vendor = {
        "id": "exec-script",
        "fetch": {"type": "url-files"},
        "files": [
            {
                "url": "https://example.com/script.sh",
                "target": "tools/script.sh",
                "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
                "executable": True,
            }
        ],
    }
    write_json(manifest_path, {"vendors": [vendor]})
    manifest = load_manifest(manifest_path)
    target = repo_root / "tools/script.sh"
    touch(target, payload)
    target.chmod(0o644)
    original_manifest = manifest_path.read_bytes()

    updated = sync_vendor(
        repo_root,
        manifest.vendor("exec-script"),
        check=False,
        urlopen=lambda url: FakeResponse(payload),
    )

    assert target.read_bytes() == payload
    assert is_executable(target)
    assert manifest_path.read_bytes() == original_manifest
    assert updated == [target]


def test_select_raises_when_id_filtered_by_fetch_type(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                        "refTemplate": "{{version}}",
                    },
                    "files": [{"source": "cfg.toml", "target": "stacks/cfg.toml"}],
                },
                RENOVATE_URL_VENDOR,
            ]
        },
    )
    manifest = load_manifest(manifest_path)

    with pytest.raises(SelectionError, match="komodo"):
        manifest.select(["komodo"], ["url-files"])

    result = manifest.select(["renovate-schema"], ["url-files"])
    assert len(result) == 1 and result[0].id == "renovate-schema"


def test_select_resolves_dep_name_and_package_name(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [{"source": "cfg.toml", "target": "stacks/cfg.toml"}],
                },
                {
                    "id": "compose-spec-schema",
                    "datasource": "github-tags",
                    "depName": "compose-spec/compose-spec",
                    "packageName": "https://github.com/compose-spec/compose-spec",
                    "versioning": "semver",
                    "currentValue": "v1.0.0",
                    "fetch": {
                        "type": "github-ref-files",
                        "repo": "compose-spec/compose-spec",
                        "refTemplate": "master",
                    },
                    "currentDigest": "0" * 40,
                    "files": [{"source": "schema.json", "target": "schema.json"}],
                },
            ]
        },
    )
    manifest = load_manifest(manifest_path)

    # depName resolves to the vendor (the postUpgradeTask `--id {{{depName}}}` path).
    by_dep_name = manifest.select(["moghtech/komodo"])
    assert len(by_dep_name) == 1 and by_dep_name[0].id == "komodo"

    # packageName also resolves.
    by_package = manifest.select(["https://github.com/compose-spec/compose-spec"])
    assert len(by_package) == 1 and by_package[0].id == "compose-spec-schema"

    # id still resolves.
    by_id = manifest.select(["komodo"])
    assert len(by_id) == 1 and by_id[0].id == "komodo"


def test_select_dep_name_matching_multiple_vendors(tmp_path: Path) -> None:
    manifest_path = tmp_path / "contractor.json"
    write_json(
        manifest_path,
        {
            "vendors": [
                {
                    "id": "komodo-core",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [{"source": "core.toml", "target": "core.toml"}],
                },
                {
                    "id": "komodo-periphery",
                    "datasource": "github-releases",
                    "depName": "moghtech/komodo",
                    "versioning": "semver",
                    "currentValue": "v2.1.1",
                    "fetch": {
                        "type": "github-tagged-files",
                        "repo": "moghtech/komodo",
                    },
                    "files": [{"source": "periphery.toml", "target": "periphery.toml"}],
                },
            ]
        },
    )
    manifest = load_manifest(manifest_path)

    # A shared depName that Renovate bumps together must re-sync every vendor.
    result = manifest.select(["moghtech/komodo"])
    assert {v.id for v in result} == {"komodo-core", "komodo-periphery"}


def test_main_prints_no_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo_root = tmp_path
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})

    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )

    url_responses = {
        "https://docs.renovatebot.com/renovate-schema.json": b"schema-content\n",
        "https://docs.renovatebot.com/renovate-global-schema.json": b"global-content\n",
    }

    rc = main(
        ["--fetch-type", "url-files"],
        repo_root=repo_root,
        urlopen=lambda url: FakeResponse(url_responses[url]),
    )

    assert rc == 0
    out = capsys.readouterr().out
    assert "renovate-schema: no changes" in out


def test_main_prints_updated_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo_root = tmp_path
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})

    touch(repo_root / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(
        repo_root / ".vscode/schemas/renovate-global-schema.json", b"global-content\n"
    )

    new_content = b'{"updated": true}\n'
    url_responses = {
        "https://docs.renovatebot.com/renovate-schema.json": new_content,
        "https://docs.renovatebot.com/renovate-global-schema.json": b"global-content\n",
    }

    rc = main(
        ["--fetch-type", "url-files"],
        repo_root=repo_root,
        urlopen=lambda url: FakeResponse(url_responses[url]),
    )

    assert rc == 0
    out = capsys.readouterr().out
    assert "renovate-schema: updated .vscode/schemas/renovate-schema.json" in out


def test_main_with_unknown_id_raises_selection_error(tmp_path: Path) -> None:
    repo_root = tmp_path
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [RENOVATE_URL_VENDOR]})

    with pytest.raises(SelectionError, match="unknown vendor id"):
        main(["--id", "does-not-exist"], repo_root=repo_root)


GITHUB_VENDOR = {
    "id": "komodo",
    "datasource": "github-releases",
    "depName": "moghtech/komodo",
    "versioning": "semver",
    "currentValue": "v2.1.1",
    "fetch": {
        "type": "github-tagged-files",
        "repo": "moghtech/komodo",
        "refTemplate": "{{version}}",
    },
    "files": [{"source": "cfg.toml", "target": "stacks/cfg.toml"}],
}
GITHUB_URL = "https://raw.githubusercontent.com/moghtech/komodo/v2.1.1/cfg.toml"


def _github_manifest_with_digest(content: bytes) -> dict:
    vendor = json.loads(json.dumps(GITHUB_VENDOR))
    vendor["files"][0]["digest"] = "sha256:" + hashlib.sha256(content).hexdigest()
    vendor["files"][0]["digestSource"] = GITHUB_URL
    return {"vendors": [vendor]}


@pytest.mark.parametrize("legacy", [False, True])
def test_check_validates_new_pin_against_upstream(tmp_path: Path, legacy: bool) -> None:
    old = b"previous version\n"
    payload = _github_manifest_with_digest(old)
    vendor = payload["vendors"][0]
    vendor["currentValue"] = "v2.2.0"
    if legacy:
        del vendor["files"][0]["digestSource"]
    path = tmp_path / "contractor.json"
    write_json(path, payload)
    target = tmp_path / "stacks/cfg.toml"
    touch(target, old)

    def upstream(url: str) -> FakeResponse:
        assert "/v2.2.0/" in url
        return FakeResponse(b"new version\n")

    with pytest.raises(DriftError, match="drift"):
        sync_vendor(tmp_path, load_manifest(path).vendor("komodo"), check=True, urlopen=upstream)
    assert target.read_bytes() == old


@pytest.mark.parametrize("failure", ["download", "replace"])
@pytest.mark.parametrize("existing_target", [False, True])
def test_failed_multi_file_sync_restores_targets_and_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, existing_target: bool
) -> None:
    old = b"old\n"
    payload = _github_manifest_with_digest(old)
    files = payload["vendors"][0]["files"]
    files.append({**files[0], "source": "other.toml", "target": "new/sub/other.toml"})
    path = tmp_path / "contractor.json"
    write_json(path, payload)
    before = path.read_bytes()
    first, second = (tmp_path / file["target"] for file in files)
    touch(first, old)
    if existing_target:
        touch(second, old)

    def upstream(url: str) -> FakeResponse:
        if failure == "download" and url.endswith("/other.toml"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return FakeResponse(b"new\n")

    if failure == "replace":
        original_replace = Path.replace

        def fail_manifest_replace(source: Path, target: Path) -> Path:
            if target == path:
                raise PermissionError("manifest is locked")
            return original_replace(source, target)

        monkeypatch.setattr(Path, "replace", fail_manifest_replace)

    error, message = (
        (SyncError, "failed to fetch") if failure == "download" else (PermissionError, "manifest is locked")
    )
    with pytest.raises(error, match=message):
        sync_vendor(tmp_path, load_manifest(path).vendor("komodo"), check=False, urlopen=upstream)
    assert first.read_bytes() == old
    if existing_target:
        assert second.read_bytes() == old
        assert sorted(p.name for p in second.parent.iterdir()) == ["other.toml"]
    else:
        assert not (tmp_path / "new").exists()
    assert path.read_bytes() == before
    assert {p.name for p in tmp_path.iterdir()} == (
        {"new", "stacks", "contractor.json"} if existing_target else {"stacks", "contractor.json"}
    )
    assert sorted(p.name for p in first.parent.iterdir()) == ["cfg.toml"]


def test_fetch_retries_on_transient_url_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module.time, "sleep", lambda *_: None)
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [GITHUB_VENDOR]})
    manifest = load_manifest(manifest_path)
    content = b"komodo config\n"
    touch(repo_root / "stacks/cfg.toml", b"old\n")

    calls = {"n": 0}

    def flaky(url: str) -> FakeResponse:
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.URLError("transient")
        return FakeResponse(content)

    sync_vendor(repo_root, manifest.vendor("komodo"), check=False, urlopen=flaky)

    assert calls["n"] == 3
    assert (repo_root / "stacks/cfg.toml").read_bytes() == content


def test_fetch_gives_up_after_max_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module.time, "sleep", lambda *_: None)
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [GITHUB_VENDOR]})
    manifest = load_manifest(manifest_path)
    touch(repo_root / "stacks/cfg.toml", b"old\n")

    calls = {"n": 0}

    def always_fail(url: str) -> FakeResponse:
        calls["n"] += 1
        raise urllib.error.URLError("down")

    with pytest.raises(SyncError, match="failed to fetch"):
        sync_vendor(
            repo_root, manifest.vendor("komodo"), check=False, urlopen=always_fail
        )

    assert calls["n"] == module.MAX_FETCH_ATTEMPTS


def test_fetch_does_not_retry_client_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module.time, "sleep", lambda *_: None)
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [GITHUB_VENDOR]})
    manifest = load_manifest(manifest_path)
    touch(repo_root / "stacks/cfg.toml", b"old\n")

    calls = {"n": 0}

    def not_found(url: str) -> FakeResponse:
        calls["n"] += 1
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]

    with pytest.raises(SyncError):
        sync_vendor(
            repo_root, manifest.vendor("komodo"), check=False, urlopen=not_found
        )

    assert calls["n"] == 1


def test_sync_vendor_github_check_is_offline_when_digest_stored(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    content = b"komodo config\n"
    write_json(manifest_path, _github_manifest_with_digest(content))
    manifest = load_manifest(manifest_path)
    touch(repo_root / "stacks/cfg.toml", content)

    def boom(url: str) -> FakeResponse:
        raise AssertionError("network should not be used when a digest is stored")

    sync_vendor(repo_root, manifest.vendor("komodo"), check=True, urlopen=boom)


def test_sync_vendor_github_check_detects_drift_offline(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, _github_manifest_with_digest(b"komodo config\n"))
    manifest = load_manifest(manifest_path)
    touch(repo_root / "stacks/cfg.toml", b"tampered\n")

    with pytest.raises(DriftError, match="drift"):
        sync_vendor(
            repo_root,
            manifest.vendor("komodo"),
            check=True,
            urlopen=lambda url: FakeResponse(b""),
        )


def test_sync_vendor_github_stores_digest_on_write(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    manifest_path = repo_root / "contractor.json"
    write_json(manifest_path, {"vendors": [GITHUB_VENDOR]})
    manifest = load_manifest(manifest_path)
    content = b"komodo config\n"
    touch(repo_root / "stacks/cfg.toml", b"old\n")

    updated = sync_vendor(
        repo_root,
        manifest.vendor("komodo"),
        check=False,
        urlopen=lambda url: FakeResponse(content),
    )

    assert (repo_root / "stacks/cfg.toml").read_bytes() == content
    stored = json.loads(manifest_path.read_text())
    digest = stored["vendors"][0]["files"][0]["digest"]
    assert digest == "sha256:" + hashlib.sha256(content).hexdigest()
    assert stored["vendors"][0]["files"][0]["digestSource"] == GITHUB_URL
    assert manifest_path in updated


def test_load_manifest_raises_on_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "vendored.json"
    path.write_text("{ not valid json")

    with pytest.raises(SyncError, match="invalid JSON"):
        load_manifest(path)


def test_load_manifest_raises_when_missing(tmp_path: Path) -> None:
    with pytest.raises(SyncError, match="manifest not found"):
        load_manifest(tmp_path / "missing.json")


def test_main_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])

    assert exc.value.code == 0
    assert module.__version__ in capsys.readouterr().out


def test_main_manifest_override(tmp_path: Path) -> None:
    custom = tmp_path / "nested" / "manifest.json"
    write_json(custom, {"vendors": [RENOVATE_URL_VENDOR]})
    touch(tmp_path / "nested/.vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(
        tmp_path / "nested/.vscode/schemas/renovate-global-schema.json",
        b"global-content\n",
    )

    rc = main(
        ["--manifest", str(custom), "--check"],
        urlopen=lambda url: FakeResponse(b""),
    )

    assert rc == 0


def test_main_sync_reports_updated_manifest_outside_root(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"vendors": [RENOVATE_URL_VENDOR]})
    for file in RENOVATE_URL_VENDOR["files"]:
        touch(root / file["target"], b"old")

    assert main(
        ["--root", str(root), "--manifest", str(manifest)],
        urlopen=lambda url: FakeResponse(b"new"),
    ) == 0
    assert manifest.as_posix() in capsys.readouterr().out


def test_main_root_override(tmp_path: Path) -> None:
    write_json(tmp_path / "contractor.json", {"vendors": [RENOVATE_URL_VENDOR]})
    touch(tmp_path / ".vscode/schemas/renovate-schema.json", b"schema-content\n")
    touch(tmp_path / ".vscode/schemas/renovate-global-schema.json", b"global-content\n")

    rc = main(
        ["--root", str(tmp_path), "--check"],
        urlopen=lambda url: FakeResponse(b""),
    )

    assert rc == 0


@pytest.mark.parametrize("redirect", [
    "https://objects.githubusercontent.com/blob",
    "http://github.com/owner/other",
    "https://github.com:8443/owner/other",
])
def test_redirect_handler_strips_authorization_cross_origin(redirect) -> None:
    handler = module._AuthStrippingRedirectHandler()
    req = urllib.request.Request(
        "https://github.com/owner/repo", headers={"Authorization": "Bearer secret"}
    )

    cross = handler.redirect_request(
        req,
        None,
        302,
        "Found",
        email.message.Message(),
        redirect,
    )
    same = handler.redirect_request(
        req,
        None,
        302,
        "Found",
        email.message.Message(),
        "https://github.com:443/owner/other",
    )

    assert cross is not None and cross.get_header("Authorization") is None
    assert same is not None and same.get_header("Authorization") == "Bearer secret"


def test_write_bootstrap_creates_files(tmp_path: Path) -> None:
    actions = dict(module.write_bootstrap(tmp_path))

    manifest = tmp_path / ".github/contractor.json5"
    renovate = tmp_path / ".github" / "renovate.json5"
    workflow = tmp_path / ".github" / "workflows" / "vendored-sync.yml"
    assert actions[manifest] == "wrote"
    assert actions[renovate] == "wrote"
    assert actions[workflow] == "wrote"
    assert "github>forbish/contractor" in renovate.read_text()
    assert "postUpgradeTasks" not in renovate.read_text()
    workflow_text = workflow.read_text()
    assert "\n    timeout-minutes: 5\n" in workflow_text
    assert re.search(r"uses: forbish/contractor@[0-9a-f]{40}\b", workflow_text)
    assert "tools/sync-vendored.py" not in workflow_text


def test_write_bootstrap_seeds_valid_starter_manifest(tmp_path: Path) -> None:
    module.write_bootstrap(tmp_path)

    parsed = module.load_manifest(tmp_path / ".github/contractor.json5")
    assert not parsed.vendors
    assert main(["--root", str(tmp_path), "--check"]) == 0


def test_write_bootstrap_is_idempotent(tmp_path: Path) -> None:
    module.write_bootstrap(tmp_path)
    renovate = tmp_path / ".github" / "renovate.json5"
    renovate.write_text("// user edits\n{}\n")

    actions = dict(module.write_bootstrap(tmp_path))

    assert actions[tmp_path / ".github/contractor.json5"] == "skipped"
    assert actions[renovate] == "skipped"
    # The user's edits survive a re-run.
    assert renovate.read_text() == "// user edits\n{}\n"


def test_bootstrap_skips_a_manifest_created_during_setup(tmp_path, monkeypatch):
    manifest = tmp_path / ".github/contractor.json5"
    original = '{"vendors":[],"createdBy":"another process"}'
    open_path = Path.open

    def open_after_writing_manifest(path, mode="r", *args, **kwargs):
        if path == manifest and not path.exists():
            with open_path(path, "w", encoding="utf-8") as output:
                output.write(original)
        return open_path(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_after_writing_manifest)
    assert dict(module.write_bootstrap(tmp_path))[manifest] == "skipped"
    assert manifest.read_text(encoding="utf-8") == original


def test_write_bootstrap_skips_renovate_when_config_exists(tmp_path: Path) -> None:
    existing = tmp_path / "renovate.json"
    existing.write_text("{}\n")

    actions = dict(module.write_bootstrap(tmp_path))

    assert actions[existing] == "skipped"
    assert not (tmp_path / ".github" / "renovate.json5").exists()


def test_find_renovate_config_detects_locations(tmp_path: Path) -> None:
    assert module.find_renovate_config(tmp_path) is None

    cfg = tmp_path / ".github" / "renovate.json5"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{}\n")
    assert module.find_renovate_config(tmp_path) == cfg


def test_find_renovate_config_detects_package_json_key(tmp_path: Path) -> None:
    pkg = tmp_path / "package.json"
    pkg.write_text(json.dumps({"renovate": {"extends": []}}))
    assert module.find_renovate_config(tmp_path) == pkg


def test_ensure_renovate_preset_none(tmp_path: Path) -> None:
    cfg, action = module.ensure_renovate_preset(tmp_path)
    assert cfg is None
    assert action == "none"


def test_ensure_renovate_preset_inserts_into_plain_json(tmp_path: Path) -> None:
    cfg = tmp_path / "renovate.json"
    data = {"extends": ["config:recommended"], "labels": ["dépendances"]}
    cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    result, action = module.ensure_renovate_preset(tmp_path)

    assert result == cfg
    assert action == "updated"
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        **data, "extends": ["config:recommended", "github>forbish/contractor"],
    }


def test_wire_leaves_original_config_if_replacement_fails(tmp_path, monkeypatch):
    cfg = tmp_path / "renovate.json"
    original = b'{"labels":["deps"]}\n'
    cfg.write_bytes(original)

    def fail_to_replace(_staged, _target):
        raise OSError("could not publish config")

    monkeypatch.setattr(Path, "replace", fail_to_replace)
    with pytest.raises(OSError, match="could not publish config"):
        module.ensure_renovate_preset(tmp_path)
    assert cfg.read_bytes() == original
    assert not list(tmp_path.glob(".vendored-*"))


def test_ensure_renovate_preset_creates_extends_when_absent(tmp_path: Path) -> None:
    cfg = tmp_path / "renovate.json"
    cfg.write_text(json.dumps({"labels": ["deps"]}))

    _, action = module.ensure_renovate_preset(tmp_path)

    assert action == "updated"
    assert json.loads(cfg.read_text())["extends"] == ["github>forbish/contractor"]


def test_ensure_renovate_preset_unchanged_when_present(tmp_path: Path) -> None:
    cfg = tmp_path / "renovate.json"
    cfg.write_text(json.dumps({"extends": ["github>forbish/contractor"]}))

    _, action = module.ensure_renovate_preset(tmp_path)

    assert action == "unchanged"


def test_ensure_renovate_preset_manual_for_json5(tmp_path: Path) -> None:
    cfg = tmp_path / ".github" / "renovate.json5"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('// comment\n{ "extends": ["config:recommended"] }\n')

    result, action = module.ensure_renovate_preset(tmp_path)

    assert result == cfg
    assert action == "manual"
    # The file must be left untouched.
    assert "config:recommended" in cfg.read_text()
    assert "forbish/contractor" not in cfg.read_text()


@pytest.mark.parametrize("name", ["renovate.json", "renovate.jsonc"])
def test_wire_leaves_json_with_comments_for_manual_edit(tmp_path: Path, name: str) -> None:
    cfg = tmp_path / name
    content = '// github>forbish/contractor\n{}\n'
    cfg.write_text(content)

    assert module.ensure_renovate_preset(tmp_path) == (cfg, "manual")
    assert cfg.read_text() == content


def test_ensure_renovate_preset_manual_for_package_json(tmp_path: Path) -> None:
    cfg = tmp_path / "package.json"
    cfg.write_text(json.dumps({"renovate": {"extends": []}}))

    result, action = module.ensure_renovate_preset(tmp_path)

    assert result == cfg
    assert action == "manual"


def test_main_wire_updates_plain_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "renovate.json").write_text(json.dumps({"extends": []}))

    rc = main(["--wire"])

    assert rc == 0
    data = json.loads((tmp_path / "renovate.json").read_text())
    assert data["extends"] == ["github>forbish/contractor"]


def test_main_bootstrap_defaults_to_cwd(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    rc = main(["--bootstrap"])

    assert rc == 0
    assert (tmp_path / ".github/contractor.json5").exists()
    assert (tmp_path / ".github" / "renovate.json5").exists()
    assert (tmp_path / ".github" / "workflows" / "vendored-sync.yml").exists()


def test_yaml_digest_update_preserves_comments(tmp_path: Path) -> None:
    path = tmp_path / "contractor.yml"
    snapshot = """# Keep this manifest note
vendors:
  - id: example
    fetch:
      type: url-files
    files:
      - url: https://example.com/example
        target: example.txt  # Keep this line note
"""
    digest = "sha256:" + "0" * 64
    updated = module.manifest_with_digests(snapshot, "example", {Path("example.txt"): (digest, None)}, path)
    assert "# Keep this manifest note" in updated
    assert "# Keep this line note" in updated
    assert digest in updated
    assert load_manifest(path, text=updated).vendors[0].files[0].digest == digest

@pytest.mark.parametrize("name", module.MANIFEST_LOCATIONS)
def test_manifest_discovery_and_bootstrap(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    write_json(path, {"vendors": [url_vendor("out")]})
    (tmp_path / "out").write_bytes(b"original")
    assert module.default_manifest(tmp_path) == path
    assert main(["--root", str(tmp_path), "--check"]) == 0
    assert main(["--manifest", str(path), "--check"]) == 0
    module.write_bootstrap(tmp_path)
    assert module.default_manifest(tmp_path) == path


def test_first_config_wins(tmp_path):
    for name in reversed(module.MANIFEST_LOCATIONS):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
        assert module.default_manifest(tmp_path) == path


@pytest.mark.parametrize("name", ["contractor.json", "contractor.jsonc", "contractor.json5", ".contractorrc"])
def test_json_comments_survive_digest_insert_and_replace(name):
    path = Path(name)
    snapshot = json.dumps({"vendors": [url_vendor("out")]}).replace('{"vendors"', '{/* keep */ "vendors"')
    if name.endswith("json5"):
        snapshot = snapshot.replace('"vendors"', "vendors").replace('"out"', "'out'")
    for value in ("1", "2"):
        digest = "sha256:" + value * 64
        snapshot = module.manifest_with_digests(snapshot, "out", {Path("out"): (digest, "https://example.com/out")}, path)
        assert "/* keep */" in snapshot
        assert "https://example.com/out" in snapshot
        assert module.decode_manifest(path, snapshot)[0]["vendors"][0]["files"][0]["digest"] == digest


@pytest.mark.parametrize("body, expected, message", [
    (b"same", 0, "unchanged"), (b"diff", 1, "changed upstream"), (b"extra", 0, "skipped"),
])
def test_check_urls_streaming(tmp_path, capsys, body, expected, message):
    manifest = tmp_path / "contractor.json"
    vendor = url_vendor("out")
    vendor["files"][0].update(digest="sha256:" + hashlib.sha256(b"same").hexdigest(), maxCheckBytes=4)
    write_json(manifest, {"vendors": [vendor]})
    previous = manifest.read_bytes()
    assert main(["--check-urls"], repo_root=tmp_path, urlopen=lambda _: io.BytesIO(body)) == expected
    output = capsys.readouterr()
    assert message in output.out + output.err
    assert manifest.read_bytes() == previous
    assert list(tmp_path.iterdir()) == [manifest]


def test_check_urls_uses_headers_before_body():
    limit = module.DEFAULT_CHECK_BYTES
    assert limit == 26214400
    digest = hashlib.sha256(b"data").digest()

    def response(extra):
        class Connection:
            def makefile(self, _mode):
                return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 26214401\r\n" + extra + b"\r\n")
        result = http.client.HTTPResponse(Connection())
        result.begin()
        result.read = lambda *_: pytest.fail("unexpected body read")
        return result

    with pytest.raises(module.SizeLimitExceeded):
        module._fetch_digest("url", lambda _: response(b""), limit=limit)
    header = b"Content-Digest: sha-256=:" + base64.b64encode(digest) + b":\r\n"
    assert module._fetch_digest("url", lambda _: response(header), limit=limit) == "sha256:" + digest.hex()


@pytest.mark.parametrize("limit", [True, 0, -1, 1.5, "5", None])
def test_invalid_url_check_limit(tmp_path, limit):
    vendor = url_vendor("out")
    vendor["files"][0]["maxCheckBytes"] = limit
    write_json(tmp_path / "contractor.json", {"vendors": [vendor]})
    with pytest.raises(ValueError, match="maxCheckBytes"):
        main(["--validate"], repo_root=tmp_path)


def test_check_urls_bounds_unknown_length_and_keeps_sync_unlimited(tmp_path):
    vendor = url_vendor("out")
    vendor["files"][0]["maxCheckBytes"] = 5
    write_json(tmp_path / "contractor.json", {"vendors": [vendor]})
    reads = []

    class Stream(io.BytesIO):
        def read(self, size=-1):
            chunk = super().read(size)
            reads.append(len(chunk))
            return chunk

    def download(_):
        return Stream(b"longer than five")

    assert main(["--check-urls"], repo_root=tmp_path, urlopen=download) == 0
    assert reads == [6]
    assert main([], repo_root=tmp_path, urlopen=download) == 0
    assert (tmp_path / "out").read_bytes() == b"longer than five"


def test_conditional_url_check(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    requests = []
    body = b"same"
    tag = '"first"'

    class Source(BaseHTTPRequestHandler):
        def do_GET(self):
            supplied = self.headers.get("If-None-Match")
            requests.append(supplied)
            self.send_response(304 if supplied == tag else 200)
            self.send_header("ETag", tag)
            self.end_headers()
            if supplied != tag:
                self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Source) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/file"
            recorded = "sha256:" + hashlib.sha256(body).hexdigest()

            def poll(address=url, digest=recorded):
                file = module.VendorFile(Path("out"), url=address, digest=digest)
                return module.poll_url(file, module.default_urlopen, tmp_path)

            assert poll() == poll() == recorded
            assert poll(url + "2") == recorded
            assert poll(digest="sha256:" + "f" * 64) == recorded
            tag = '"second"'
            body = b"different"
            assert poll() != recorded
            assert requests == [None, '"first"', None, None, '"first"']
            tag = 'W/"weak"'
            assert poll(url + "3") == poll(url + "3")
            assert requests[-2:] == [None, None]
        finally:
            server.shutdown()
            worker.join()


def test_publisher_checksum_and_sync(tmp_path):
    body = b"new"
    sha = hashlib.sha256(body).hexdigest()
    vendor = url_vendor("out")
    data = vendor["files"][0]
    data.update(url="https://example.org/a%20b", checksumUrl="https://example.org/SHA256SUMS")
    write_json(tmp_path / "contractor.json", {"vendors": [vendor]})
    urls = []
    listing = f"{sha}  other\n{sha.upper()} *a b\r\n".encode()

    def download(url):
        urls.append(url)
        return io.BytesIO(listing if url == data["checksumUrl"] else body)

    assert main(["--check-urls"], repo_root=tmp_path, urlopen=download) == 1
    assert urls == [data["checksumUrl"]]
    assert main([], repo_root=tmp_path, urlopen=download) == 0
    assert (tmp_path / "out").read_bytes() == body
    listing = sha.encode()
    assert main(["--check-urls"], repo_root=tmp_path, urlopen=download) == 0
    body = b"wrong"
    with pytest.raises(SyncError, match="publisher checksum"):
        main([], repo_root=tmp_path, urlopen=download)
    assert (tmp_path / "out").read_bytes() == b"new"
    for listing in [b"x" * 65537, f"{sha}  other".encode(), f"{sha}  a b\n{sha}  a b".encode()]:
        assert main(["--check-urls"], repo_root=tmp_path, urlopen=download) == 1
