#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import http.client
import json
from io import StringIO
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Protocol, cast

__version__ = "1.0.32"
MANIFEST_PATH = Path(".github/contractor.json5")
LEGACY_MANIFEST_PATH = Path("vendored.json")
EXECUTABLE_BITS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
DEFAULT_REF_TEMPLATE = "{{version}}"
DEFAULT_CHECK_BYTES = 25 * 1024 * 1024
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_TAR_BYTES = 128 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000
MAX_FETCH_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 1.0


class SyncError(Exception):
    pass


class SizeLimitExceeded(SyncError):
    """An optional remote check exceeded its download budget."""


class DriftError(SyncError):
    pass


class SelectionError(SyncError):
    pass


class ReadableResponse(Protocol):
    def __enter__(self) -> ReadableResponse: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool | None: ...

    def read(self, size: int = -1) -> bytes: ...


UrlOpen = Callable[[str], ReadableResponse]

# HTTPS hosts eligible for GitHub authentication. Cross-origin redirects, such
# as release asset redirects to presigned URLs, do not carry the token.
GITHUB_AUTH_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "raw.githubusercontent.com",
        "codeload.github.com",
    }
)


def github_token() -> str | None:
    for name in ("GITHUB_TOKEN", "RENOVATE_TOKEN", "GH_TOKEN"):
        token = os.environ.get(name)
        if token:
            return token
    return None


def _github_auth_host(url: str) -> str | None:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme == "https"
        and parsed.hostname in GITHUB_AUTH_HOSTS
        and parsed.port in (None, 443)
    ):
        return parsed.hostname
    return None


def build_request(url: str, token: str | None = None) -> urllib.request.Request:
    request = urllib.request.Request(url)
    if token is None:
        token = github_token()
    if token and _github_auth_host(url):
        request.add_header("Authorization", f"Bearer {token}")
    return request


class _AuthStrippingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keep credentials on same-origin GitHub HTTPS redirects only."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = _github_auth_host(req.full_url)
            if not old_host or old_host != _github_auth_host(newurl):
                new_req.headers.pop("Authorization", None)
                new_req.unredirected_hdrs.pop("Authorization", None)
        return new_req


def _build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_AuthStrippingRedirectHandler())


def default_urlopen(url: str) -> ReadableResponse:
    return cast(ReadableResponse, _build_opener().open(build_request(url), timeout=30))


@dataclass(frozen=True)
class VendorFile:
    target: Path
    source: str | None = None
    url: str | None = None
    digest: str | None = None
    digest_source: str | None = None
    executable: bool = False
    max_check_bytes: int = DEFAULT_CHECK_BYTES
    checksum_url: str | None = None
    archive_member: str | None = None
    archive_digest: str | None = None


@dataclass(frozen=True)
class FetchConfig:
    type: str
    repo: str | None = None
    ref_template: str = DEFAULT_REF_TEMPLATE
    asset: str | None = None

    def ref_for_version(self, version: str) -> str:
        return self.ref_template.replace("{{version}}", version)


@dataclass(frozen=True)
class Vendor:
    id: str
    fetch: FetchConfig
    files: tuple[VendorFile, ...]
    datasource: str | None = None
    dep_name: str | None = None
    package_name: str | None = None
    versioning: str | None = None
    current_value: str | None = None
    current_digest: str | None = None
    extract_version: str | None = None


@dataclass(frozen=True)
class SyncPlanItem:
    url: str
    target: Path
    executable: bool = False
    digest: str | None = None
    digest_source: str | None = None
    archive_member: str | None = None

    @property
    def provenance(self) -> str:
        if self.archive_member:
            return self.url + "#member=" + urllib.parse.quote(self.archive_member)
        return self.url


@dataclass(frozen=True)
class Manifest:
    vendors: tuple[Vendor, ...]

    def vendor(self, vendor_id: str) -> Vendor:
        for vendor in self.vendors:
            if vendor.id == vendor_id:
                return vendor
        raise SelectionError(f"unknown vendor id: {vendor_id}")

    def _matches(self, vendor: Vendor, selector: str) -> bool:
        return selector in (vendor.id, vendor.dep_name, vendor.package_name)

    def select(
        self, vendor_ids: list[str] | None = None, fetch_types: list[str] | None = None
    ) -> tuple[Vendor, ...]:
        vendors = self.vendors
        if vendor_ids:
            selected: list[Vendor] = []
            seen: set[str] = set()
            for selector in vendor_ids:
                matches = [v for v in self.vendors if self._matches(v, selector)]
                if not matches:
                    raise SelectionError(f"unknown vendor id: {selector}")
                for vendor in matches:
                    if vendor.id not in seen:
                        seen.add(vendor.id)
                        selected.append(vendor)
            vendors = tuple(selected)
        if fetch_types:
            filtered = tuple(v for v in vendors if v.fetch.type in fetch_types)
            if vendor_ids:
                surviving = {v.id for v in filtered}
                for selector in vendor_ids:
                    matched_ids = {
                        v.id for v in self.vendors if self._matches(v, selector)
                    }
                    if not (matched_ids & surviving):
                        raise SelectionError(
                            f"vendor {selector!r} exists but does not match fetch type(s) {fetch_types!r}"
                        )
            vendors = filtered
        return vendors


def require_string(payload: object, field: str) -> str:
    if not isinstance(payload, str) or not payload:
        raise ValueError(f"{field} must be a non-empty string")
    return payload


def optional_string(payload: object, field: str) -> str | None:
    if payload is None:
        return None
    return require_string(payload, field)


def require_object(payload: object, field: str) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise ValueError(f"{field} must be an object")
    return payload


def require_list(payload: object, field: str) -> list[object]:
    if not isinstance(payload, list):
        raise ValueError(f"{field} must be an array")
    return payload


def require_relative_target(raw_target: object, field: str) -> Path:
    target = Path(require_string(raw_target, field))
    if target.is_absolute() or ".." in target.parts:
        raise ValueError(f"{field} must be a relative path inside the repository")
    return target


def require_relative_source(raw_source: object, field: str) -> str:
    source = require_string(raw_source, field)
    source_path = PurePosixPath(source)
    if source_path.is_absolute() or ".." in source_path.parts:
        raise ValueError(f"{field} must be a relative upstream path")
    return source


def github_raw_url(repo: str, ref: str, source: str) -> str:
    quoted_source = "/".join(
        urllib.parse.quote(part, safe="") for part in PurePosixPath(source).parts
    )
    quoted_ref = urllib.parse.quote(ref, safe="/")
    return f"https://raw.githubusercontent.com/{repo}/{quoted_ref}/{quoted_source}"


def parse_fetch_config(raw_vendor: dict[str, object], index: int) -> FetchConfig:
    raw_fetch = require_object(raw_vendor.get("fetch"), f"vendors[{index}].fetch")
    fetch_type = require_string(raw_fetch.get("type"), f"vendors[{index}].fetch.type")

    if fetch_type in {"github-tagged-files", "github-ref-files"}:
        repo = require_string(raw_fetch.get("repo"), f"vendors[{index}].fetch.repo")
        ref_template = raw_fetch.get("refTemplate", DEFAULT_REF_TEMPLATE)
        return FetchConfig(
            type=fetch_type,
            repo=repo,
            ref_template=require_string(
                ref_template, f"vendors[{index}].fetch.refTemplate"
            ),
        )
    if fetch_type == "github-release-asset":
        repo = require_string(raw_fetch.get("repo"), f"vendors[{index}].fetch.repo")
        return FetchConfig(
            type=fetch_type,
            repo=repo,
            asset=require_string(
                raw_fetch.get("asset"), f"vendors[{index}].fetch.asset"
            ),
        )
    if fetch_type == "url-files":
        return FetchConfig(type=fetch_type)
    raise ValueError(f"vendors[{index}].fetch.type is unsupported: {fetch_type}")


def parse_vendor_files(
    raw_vendor: dict[str, object], index: int, fetch: FetchConfig
) -> tuple[VendorFile, ...]:
    raw_files = require_list(raw_vendor.get("files"), f"vendors[{index}].files")
    if not raw_files:
        raise ValueError(f"vendors[{index}].files must not be empty")

    files: list[VendorFile] = []
    for file_index, raw_file in enumerate(raw_files):
        file_object = require_object(raw_file, f"vendors[{index}].files[{file_index}]")
        target = require_relative_target(
            file_object.get("target"),
            f"vendors[{index}].files[{file_index}].target",
        )
        executable = file_object.get("executable", False)
        if not isinstance(executable, bool):
            raise ValueError(
                f"vendors[{index}].files[{file_index}].executable must be a boolean"
            )

        source = file_object.get("source")
        if fetch.type in {"github-tagged-files", "github-ref-files"}:
            source = require_relative_source(
                source, f"vendors[{index}].files[{file_index}].source"
            )
        elif source is not None and not isinstance(source, str):
            raise ValueError(
                f"vendors[{index}].files[{file_index}].source must be a string when provided"
            )

        checksum = None
        if "checksumUrl" in file_object:
            checksum = require_string(file_object["checksumUrl"], "checksumUrl")
            parsed = urllib.parse.urlsplit(checksum)
            if (fetch.type != "url-files" or parsed.scheme != "https" or not parsed.hostname
                    or parsed.username is not None or parsed.port == 0 or re.search(r"\s", checksum)):
                raise ValueError("checksumUrl requires a fixed URL file and an HTTPS checksum URL")
        limit = file_object.get("maxCheckBytes", DEFAULT_CHECK_BYTES)
        if "maxCheckBytes" in file_object and fetch.type != "url-files":
            raise ValueError("maxCheckBytes applies only to fixed URLs")
        if type(limit) is not int or limit < 1:
            raise ValueError("maxCheckBytes must be a positive integer")
        member = None
        if "archiveMember" in file_object:
            member = require_string(file_object["archiveMember"], "archiveMember")
            if (re.search(r"[\\:*?\[\]\x00-\x1f]", member)
                    or any(part in ("", ".", "..") for part in member.split("/"))):
                raise ValueError("archiveMember must be an exact relative POSIX file path")
        archive_digest = None
        if "archiveDigest" in file_object or (member and fetch.type == "url-files"):
            archive_digest = require_string(file_object.get("archiveDigest"), "archiveDigest")
            if not member or not re.fullmatch(r"sha256:[0-9a-f]{64}", archive_digest):
                raise ValueError("archiveDigest requires archiveMember and a SHA-256 digest")
        file_url: str | None = None
        file_digest: str | None = None
        if fetch.type == "url-files":
            file_url = require_string(
                file_object.get("url"),
                f"vendors[{index}].files[{file_index}].url",
            )
            file_digest = (optional_string if member else require_string)(
                file_object.get("digest"),
                f"vendors[{index}].files[{file_index}].digest",
            )
        else:
            file_digest = optional_string(
                file_object.get("digest"),
                f"vendors[{index}].files[{file_index}].digest",
            )

        files.append(
            VendorFile(
                target=target,
                source=source,
                url=file_url,
                digest=file_digest,
                digest_source=optional_string(
                    file_object.get("digestSource"),
                    f"vendors[{index}].files[{file_index}].digestSource",
                ),
                executable=executable,
                max_check_bytes=limit,
                checksum_url=checksum,
                archive_member=member,
                archive_digest=archive_digest,
            )
        )
    return tuple(files)


def read_manifest(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SyncError(f"manifest not found: {path}") from exc


def yaml_manifest():
    try:
        from ruamel.yaml import YAML
    except ImportError as exc:
        raise SyncError("YAML manifests require ruamel.yaml. Install the Contractor requirements first.") from exc
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def decode_manifest(path: Path, text: str):
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        if path.suffix.lower() not in (".yml", ".yaml"):
            try:
                import json5
                from json5.loader import DefaultLoader, ModelLoader
            except ImportError as error:
                raise SyncError("Extended JSON requires the Contractor requirements") from error
            try:
                model = json5.loads(text, loader=ModelLoader())
                return DefaultLoader().load(model), model
            except ValueError as error:
                raise SyncError(f"invalid JSON in {path}: {error}") from exc
    yaml = yaml_manifest()
    from ruamel.yaml.error import YAMLError

    try:
        return yaml.load(text), yaml
    except YAMLError as exc:
        raise SyncError(f"invalid YAML in {path}: {exc}") from exc


def default_manifest(root: Path) -> Path:
    return next((root / name for name in MANIFEST_LOCATIONS if (root / name).exists()), root / MANIFEST_PATH)


def load_manifest(path: Path, *, text: str | None = None) -> Manifest:
    if text is None:
        text = read_manifest(path)
    payload, _ = decode_manifest(path, text)
    root = require_object(payload, "manifest")
    raw_vendors = require_list(root.get("vendors"), "vendors")

    vendors: list[Vendor] = []
    seen_ids: set[str] = set()
    for index, raw_vendor in enumerate(raw_vendors):
        vendor_object = require_object(raw_vendor, f"vendors[{index}]")
        vendor_id = require_string(vendor_object.get("id"), f"vendors[{index}].id")
        if vendor_id in seen_ids:
            raise ValueError(f"duplicate vendor id: {vendor_id}")
        seen_ids.add(vendor_id)

        fetch = parse_fetch_config(vendor_object, index)

        if fetch.type == "url-files":
            datasource = optional_string(
                vendor_object.get("datasource"), f"vendors[{index}].datasource"
            )
            dep_name = optional_string(
                vendor_object.get("depName"), f"vendors[{index}].depName"
            )
            versioning = optional_string(
                vendor_object.get("versioning"), f"vendors[{index}].versioning"
            )
            current_value = optional_string(
                vendor_object.get("currentValue"), f"vendors[{index}].currentValue"
            )
        else:
            datasource = require_string(
                vendor_object.get("datasource"), f"vendors[{index}].datasource"
            )
            dep_name = require_string(
                vendor_object.get("depName"), f"vendors[{index}].depName"
            )
            versioning = require_string(
                vendor_object.get("versioning"), f"vendors[{index}].versioning"
            )
            current_value = require_string(
                vendor_object.get("currentValue"), f"vendors[{index}].currentValue"
            )

        package_name = optional_string(
            vendor_object.get("packageName"), f"vendors[{index}].packageName"
        )
        current_digest = optional_string(
            vendor_object.get("currentDigest"), f"vendors[{index}].currentDigest"
        )
        extract_version = optional_string(
            vendor_object.get("extractVersion"), f"vendors[{index}].extractVersion"
        )
        if fetch.type == "github-ref-files" and current_digest is None:
            raise ValueError(
                f"vendors[{index}].currentDigest is required for github-ref-files"
            )
        vendor = Vendor(
            id=vendor_id,
            datasource=datasource,
            dep_name=dep_name,
            package_name=package_name,
            versioning=versioning,
            current_value=current_value,
            current_digest=current_digest,
            fetch=fetch,
            files=parse_vendor_files(vendor_object, index, fetch),
            extract_version=extract_version,
        )
        vendors.append(vendor)

    return Manifest(vendors=tuple(vendors))


def plan_vendor_sync(vendor: Vendor) -> list[SyncPlanItem]:
    if vendor.fetch.type in {"github-tagged-files", "github-ref-files"}:
        ref = vendor.current_digest if vendor.fetch.type == "github-ref-files" else None
        if not ref:
            ref = vendor.fetch.ref_for_version(
                require_string(vendor.current_value, "currentValue")
            )
        repo = require_string(vendor.fetch.repo, "repo")
        urls = [
            github_raw_url(repo, ref, require_string(file.source, "source"))
            for file in vendor.files
        ]
    elif vendor.fetch.type == "github-release-asset":
        url = (
            f"https://github.com/{vendor.fetch.repo}/releases/download/"
            f"{vendor.current_value}/{vendor.fetch.asset}"
        )
        urls = [url] * len(vendor.files)
    elif vendor.fetch.type == "url-files":
        urls = [require_string(file.url, "url") for file in vendor.files]
    else:
        raise ValueError(f"unsupported fetch type: {vendor.fetch.type}")

    return [
        SyncPlanItem(url, file.target, file.executable, file.digest, file.digest_source, file.archive_member)
        for url, file in zip(urls, vendor.files, strict=True)
    ]


def resolve_target(repo_root: Path, relative_target: Path) -> Path:
    if relative_target.is_absolute():
        raise ValueError(f"target must be relative: {relative_target}")
    resolved_root = repo_root.resolve()
    candidate = resolved_root
    for part in relative_target.parts:
        candidate /= part
        if candidate.is_symlink():
            raise ValueError(f"target must not go through a symlink: {relative_target}")
    resolved_target = candidate.resolve()
    try:
        resolved_relative = resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"target escapes repository: {relative_target}") from exc
    if any(part.casefold() == ".git" for part in (*relative_target.parts, *resolved_relative.parts)):
        raise ValueError(f"target must stay outside Git metadata: {relative_target}")
    if not resolved_relative.parts:
        raise ValueError(f"target must be a file inside the repository: {relative_target}")
    if resolved_target != candidate:
        raise ValueError(f"target must not go through a symlink: {relative_target}")
    if resolved_target.exists() and not resolved_target.is_file():
        raise ValueError(f"target must be a regular file: {relative_target}")
    return resolved_target


def validate_targets(repo_root: Path, manifest_path: Path, manifest: Manifest) -> None:
    seen: dict[str, Path] = {manifest_path.resolve().as_posix().casefold(): manifest_path}
    for name in MANIFEST_LOCATIONS:
        reserved = repo_root / name
        seen[reserved.as_posix().casefold()] = reserved
    for vendor in manifest.vendors:
        for file in vendor.files:
            target = resolve_target(repo_root, file.target)
            key = target.as_posix().casefold()
            for other, path in seen.items():
                if key == other or key.startswith(other + "/") or other.startswith(key + "/"):
                    raise ValueError(f"{vendor.id}: target {file.target} overlaps {path}")
            seen[key] = file.target


def is_executable(path: Path) -> bool:
    return path.stat().st_mode & EXECUTABLE_BITS == EXECUTABLE_BITS


def apply_executable_mode(path: Path) -> None:
    current_mode = path.stat().st_mode
    path.chmod(current_mode | EXECUTABLE_BITS)


def sha256_digest_path(path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def publisher_digest(response: http.client.HTTPResponse) -> str | None:
    # Accept only an unambiguous, complete SHA-256 Content-Digest (RFC 9530).
    value = response.getheader("Content-Digest", "")
    match = re.fullmatch(r"sha-256=:([A-Za-z0-9+/]{43}=):", value.strip())
    if match and response.status == 200 and not response.getheader("Content-Encoding"):
        return "sha256:" + base64.b64decode(match[1], validate=True).hex()
    return None


def _fetch_digest(
    url: str, urlopen: UrlOpen, output: Path | None = None, *, limit: int | None = None
) -> str:
    last_exc: Exception | None = None
    for attempt in range(MAX_FETCH_ATTEMPTS):
        try:
            h = hashlib.sha256()
            with urlopen(url) as response, (
                output.open("wb") if output is not None else nullcontext()
            ) as f:
                length = None
                published = None
                if isinstance(response, http.client.HTTPResponse):
                    if response.status == 206:
                        raise SyncError(f"failed to fetch {url}: received a partial response")
                    # HTTPResponse.read(size) can return EOF before Content-Length.
                    if limit is not None:
                        if response.status != 200:
                            raise SyncError(f"unexpected HTTP status {response.status}")
                        published = publisher_digest(response)
                        if published and output is None:
                            return published
                    length = response.length
                if limit is not None and length is not None and length > limit:
                    raise SizeLimitExceeded
                received = 0
                while True:
                    # One lookahead byte distinguishes exact-limit EOF from overflow.
                    size = 65536 if limit is None else min(65536, limit - received + 1)
                    chunk = response.read(size)
                    if not chunk:
                        break
                    received += len(chunk)
                    if limit is not None and received > limit:
                        raise SizeLimitExceeded
                    h.update(chunk)
                    if f is not None:
                        f.write(chunk)
                if length is not None and received != length:
                    raise urllib.error.URLError(
                        f"incomplete response: expected {length} bytes, received {received}"
                    )
                digest = "sha256:" + h.hexdigest()
                if published and published != digest:
                    raise SyncError("Content-Digest does not match the downloaded file")
            return digest
        except (urllib.error.URLError, http.client.IncompleteRead, TimeoutError, ConnectionError) as exc:
            last_exc = exc
            client_error = (
                isinstance(exc, urllib.error.HTTPError)
                and 400 <= exc.code < 500
                and exc.code != 429
            )
            if limit is not None or client_error or attempt + 1 >= MAX_FETCH_ATTEMPTS:
                raise SyncError(f"failed to fetch {url}: {exc}") from exc
            time.sleep(RETRY_BACKOFF_SECONDS * (2**attempt))
    raise SyncError(f"failed to fetch {url}: {last_exc}")


def _stage_file(target: Path, staging: ExitStack) -> Path:
    parent = next(parent for parent in target.parents if parent.is_dir())
    directory = Path(tempfile.mkdtemp(prefix=".vendored-", dir=parent))
    staging.callback(shutil.rmtree, directory)
    return directory / "new"


def update_json_model(model, payload) -> str:
    """Patch only digest fields so comments and existing JSON5 syntax survive sync."""
    import json5
    from json5.dumper import ModelDumper
    from json5.loader import DefaultLoader
    from json5.model import DoubleQuotedString

    loader = DefaultLoader()

    def keys(obj):
        return [loader.load(key) for key in obj.keys]

    def field(obj, name):
        return obj.values[keys(obj).index(name)]

    def string(value):
        return DoubleQuotedString(value, raw_value=json.dumps(value, ensure_ascii=False))

    for vendor, entry in zip(field(model.value, "vendors").values, payload["vendors"], strict=True):
        for obj, item in zip(field(vendor, "files").values, entry["files"], strict=True):
            for name in ("digest", "digestSource", "archiveDigest"):
                if name not in item:
                    continue
                if name in keys(obj):
                    current = field(obj, name)
                    if loader.load(current) != item[name]:
                        current.raw_value = json.dumps(item[name], ensure_ascii=False)
                else:
                    obj.keys.append(string(name))
                    obj.values.append(string(item[name]))
    rendered = json5.dumps(model, dumper=ModelDumper())
    if json5.loads(rendered) != payload:
        raise SyncError("Could not preserve manifest during checksum update")
    return rendered


def manifest_with_digests(
    snapshot: str,
    vendor_id: str,
    digest_updates: dict[Path, tuple[str, str | None]],
    path: Path,
    archive_digests: dict[Path, str] | None = None,
) -> str:
    raw, writer = decode_manifest(path, snapshot)
    for vendor_entry in raw["vendors"]:
        if vendor_entry["id"] == vendor_id:
            for file_entry in vendor_entry["files"]:
                target = Path(file_entry["target"])
                if target in digest_updates:
                    digest, source = digest_updates[target]
                    file_entry["digest"] = digest
                    if archive_digests and target in archive_digests:
                        file_entry["archiveDigest"] = archive_digests[target]
                    if source is not None:
                        file_entry["digestSource"] = source
            break
    if writer is None:
        return json.dumps(raw, indent=2) + "\n"
    if path.suffix.lower() not in (".yml", ".yaml"):
        return update_json_model(writer, raw)
    output = StringIO()
    writer.dump(raw, output)
    return output.getvalue()


@dataclass
class ManifestSnapshot:
    path: Path
    text: str

    def verify(self) -> None:
        if not self.path.is_file() or read_manifest(self.path) != self.text:
            raise SyncError(f"manifest changed during sync: {self.path}")


def _publish_files(replacements: dict[Path, Path], staging: ExitStack) -> None:
    backups: dict[Path, Path] = {}
    for target, replacement in replacements.items():
        if not target.exists():
            continue
        backup = replacement.with_name("original")
        try:
            os.link(target, backup)
        except OSError:
            shutil.copy2(target, backup)
        backups[target] = backup

    applied: list[Path] = []
    created_dirs: list[Path] = []
    try:
        for target, replacement in replacements.items():
            for directory in reversed(target.parents):
                if not directory.exists():
                    directory.mkdir()
                    created_dirs.append(directory)
            replacement.replace(target)
            applied.append(target)
    except BaseException as exc:
        failures = []
        for target in reversed(applied):
            backup = backups.get(target)
            try:
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    backup.replace(target)
            except OSError as restore_error:
                failures.append(f"{target}: {restore_error} (backup: {backup})")
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError as restore_error:
                failures.append(f"{directory}: {restore_error}")
        if failures:
            staging.pop_all()
            raise SyncError(f"{exc}; rollback failed: " + "; ".join(failures)) from exc
        raise


def _check_target(target: Path, item: SyncPlanItem, vendor_id: str, digest: str) -> None:
    if sha256_digest_path(target) != digest:
        raise DriftError(f"{vendor_id}: drift detected for {item.target.as_posix()}")
    if item.executable and not is_executable(target):
        raise DriftError(
            f"{vendor_id}: executable drift detected for {item.target.as_posix()}"
        )


def validate_sources(vendor: Vendor) -> None:
    if vendor.fetch.type == "github-ref-files" and not re.fullmatch(
        r"[0-9a-fA-F]{40}", vendor.current_digest or ""
    ):
        raise ValueError(f"{vendor.id}: expected a full Git commit SHA")
    if vendor.fetch.repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", vendor.fetch.repo):
        raise ValueError(f"{vendor.id}: expected owner/repository")
    for item in plan_vendor_sync(vendor):
        url = urllib.parse.urlsplit(item.url)
        if (
            url.scheme not in ("https", "http")
            or not url.hostname
            or url.port == 0
            or any(char.isspace() for char in item.url)
        ):
            raise ValueError(f"{vendor.id}: expected an HTTP(S) URL for {item.target}")
        if item.digest is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", item.digest):
            raise ValueError(f"{vendor.id}: invalid SHA-256 for {item.target}")


def needs_approval(item: SyncPlanItem, source: str | None, digest: str) -> bool:
    # A new GitHub pin has a new source URL. Missing provenance proves no such change.
    return (item.digest is not None and item.digest != digest
            and (source is None or not item.digest_source or item.digest_source == source))


def _bounded_copy(reader, dest, limit: int) -> None:
    while chunk := reader.read(min(65536, limit + 1)):
        limit -= len(chunk)
        if limit < 0:
            raise SyncError("expanded archive exceeds size limit")
        dest.write(chunk)


def _select_members(path: Path, names: set[str]) -> dict[str, Path]:
    """Never use archive paths as destinations. Scan to the end to reject duplicates."""
    found: dict[str, Path] = {}
    remaining = MAX_TAR_BYTES

    def select(index, name, regular, size, open_member):
        nonlocal remaining
        if index >= MAX_ARCHIVE_ENTRIES:
            raise SyncError("too many archive entries")
        while name.startswith("./"):
            name = name[2:]
        if name not in names:
            return
        if name in found:
            raise SyncError(f"duplicate archive member: {name}")
        if not regular or not 0 <= size <= min(remaining, MAX_MEMBER_BYTES):
            raise SyncError(f"expected a regular archive member within size limits: {name}")
        remaining -= size
        output = path.with_name(f"member-{index}")
        with open_member() as reader, output.open("xb") as dest:
            _bounded_copy(reader, dest, size)
            if dest.tell() != size:
                raise SyncError(f"incomplete archive member: {name}")
        found[name] = output

    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                for index, info in enumerate(archive.infolist()):
                    kind = stat.S_IFMT(info.external_attr >> 16)
                    regular = (not info.is_dir() and kind in (0, stat.S_IFREG)
                               and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
                    select(index, info.orig_filename, regular, info.file_size,
                           lambda info=info: archive.open(info))
        else:
            # Bound the entire tar stream, including skipped files and metadata.
            with path.open("rb") as src:
                compressed = src.read(2) == b"\x1f\x8b"
            if compressed:
                tar_path = path.with_name("expanded.tar")
                with gzip.open(path, "rb") as src, tar_path.open("xb") as dest:
                    _bounded_copy(src, dest, MAX_TAR_BYTES)
                path = tar_path
            with tarfile.open(path, "r:") as tar:
                for index, info in enumerate(tar):
                    select(index, info.name, info.isfile() and not info.issparse(), info.size,
                           lambda info=info: tar.extractfile(info))
    except (OSError, ValueError, EOFError, RuntimeError, tarfile.TarError,
            zipfile.BadZipFile, zlib.error) as exc:
        raise SyncError(f"cannot read archive: {exc}") from exc
    if names - found.keys():
        raise SyncError(f"missing archive member: {sorted(names - found.keys())[0]}")
    return found


@dataclass
class Archive:
    path: Path
    digest: str
    members: dict[str, Path]


def _archives(
    plan: list[SyncPlanItem], vendor: Vendor, urlopen: UrlOpen, staging: ExitStack,
    *, check: bool = False, strict: bool = False, preview: bool = False,
) -> dict[str, Archive]:
    """Fetch each archive once per vendor. Resolved drift checks stay offline."""
    fixed = vendor.fetch.type == "url-files"
    groups: dict[str, list[tuple[SyncPlanItem, VendorFile]]] = {}
    for item, file in zip(plan, vendor.files, strict=True):
        if not item.archive_member:
            continue
        if check and item.digest and (fixed or item.digest_source == item.provenance):
            continue
        groups.setdefault(item.url, []).append((item, file))
    results = {}
    for url, entries in groups.items():
        path = Path(staging.enter_context(tempfile.TemporaryDirectory())) / "archive"
        try:
            digest = _fetch_digest(url, urlopen, path, limit=MAX_ARCHIVE_BYTES)
        except SizeLimitExceeded as exc:
            raise SyncError(f"{vendor.id}: archive exceeds 64 MiB") from exc
        names = set()
        for item, file in entries:
            names.add(require_string(item.archive_member, "archiveMember"))
            if file.checksum_url and checksum_digest(file, urlopen) != digest:
                raise SyncError(f"{vendor.id}: publisher archive checksum mismatch")
            unchanged = fixed or not item.digest_source or item.digest_source.partition("#")[0] == url
            if file.archive_digest and file.archive_digest != digest and unchanged:
                if preview:
                    print(f"{vendor.id}: strict sync blocked, archive {file.archive_digest} -> {digest}")
                elif fixed or strict or check:
                    raise SyncError(f"{vendor.id}: archive checksum mismatch for {item.target} "
                                    f"(recorded {file.archive_digest}, upstream {digest})")
        results[url] = Archive(path, digest, _select_members(path, names))
    return results


def preview_vendor(repo_root: Path, vendor: Vendor, urlopen: UrlOpen) -> None:
    with ExitStack() as staging:
        plan = plan_vendor_sync(vendor)
        archives = _archives(plan, vendor, urlopen, staging, preview=True)
        _preview_files(repo_root, vendor, urlopen, plan, archives)


def _preview_files(
    repo_root: Path, vendor: Vendor, urlopen: UrlOpen,
    plan: list[SyncPlanItem], archives: dict[str, Archive],
) -> None:
    revision = vendor.current_digest if vendor.fetch.type == "github-ref-files" else vendor.current_value
    digests = {url: archive.digest for url, archive in archives.items()}
    for item, file in zip(plan, vendor.files, strict=True):
        target = resolve_target(repo_root, item.target)
        if item.url not in digests:
            digests[item.url] = _fetch_digest(item.url, urlopen)
        digest = digests[item.url]
        source = item.provenance if vendor.fetch.type != "url-files" else None
        changes = []
        if item.archive_member:
            print(f"{vendor.id}: archive {digest}, member {item.archive_member}")
            if file.archive_digest != digest:
                changes.append("update archive digest")
            digest = sha256_digest_path(archives[item.url].members[item.archive_member])
        local = sha256_digest_path(target) if target.exists() else None
        if local is None:
            changes.append("create")
        elif local != digest:
            changes.append("replace")
        if item.executable and (local is None or not is_executable(target)):
            changes.append("make executable")
        if item.digest != digest or (source and source != item.digest_source):
            changes.append("update manifest")
        if needs_approval(item, source, digest):
            changes.append("strict sync blocked")
        print(
            f"{vendor.id} @ {revision or 'fixed URL'}: {item.target.as_posix()}: "
            f"{', '.join(changes) or 'unchanged'} "
            f"(local {local or 'missing'}, recorded {item.digest or 'none'}, upstream {digest})"
        )


def sync_vendor(
    repo_root: Path,
    vendor: Vendor,
    *,
    check: bool,
    strict: bool = False,
    urlopen: UrlOpen = default_urlopen,
    manifest_path: Path | None = None,
    snapshot: ManifestSnapshot | None = None,
) -> list[Path]:
    manifest_path = (manifest_path or default_manifest(repo_root)).resolve()
    if snapshot is None and not check:
        snapshot = ManifestSnapshot(manifest_path, read_manifest(manifest_path))
    replacements: dict[Path, Path] = {}
    digest_updates: dict[Path, tuple[str, str | None]] = {}
    plan = plan_vendor_sync(vendor)
    with ExitStack() as staging:
        archives = _archives(plan, vendor, urlopen, staging, check=check, strict=strict)
        archive_digests = {}
        url_counts = Counter(item.url for item in plan)
        downloads: dict[str, tuple[Path, str]] = {}
        upstream_digests: dict[str, str] = {}
        for item, file in zip(plan, vendor.files, strict=True):
            target = resolve_target(repo_root, item.target)
            source = item.provenance if vendor.fetch.type != "url-files" else None
            if check:
                if not target.exists():
                    raise DriftError(
                        f"{vendor.id}: drift detected, missing {item.target.as_posix()}"
                    )
                expected_digest = item.digest
                if expected_digest is None or (
                    source is not None and source != item.digest_source
                ):
                    if item.archive_member:
                        expected_digest = sha256_digest_path(archives[item.url].members[item.archive_member])
                    else:
                        if item.url not in upstream_digests:
                            upstream_digests[item.url] = (archives[item.url].digest if item.url in archives
                                                          else _fetch_digest(item.url, urlopen))
                        expected_digest = upstream_digests[item.url]
                    if item.digest is not None and item.digest != expected_digest:
                        raise DriftError(f"{vendor.id}: digest drift for {item.target.as_posix()}")
                _check_target(target, item, vendor.id, expected_digest)
                continue
            if target == manifest_path:
                raise SyncError(f"{vendor.id}: target is the manifest: {item.target}")

            cached = downloads.get(item.url)
            if item.url in archives:
                archive = archives[item.url]
                if item.archive_member:
                    member = archive.members[item.archive_member]
                    cached = member, sha256_digest_path(member)
                    archive_digests[item.target] = archive.digest
                else:
                    cached = archive.path, archive.digest
            if cached is None:
                fetched_tmp = _stage_file(target, staging)
                fetched_digest = _fetch_digest(item.url, urlopen, fetched_tmp)
                if url_counts[item.url] > 1:
                    downloads[item.url] = fetched_tmp, fetched_digest
            else:
                fetched_digest = cached[1]
            if file.checksum_url and not item.archive_member and checksum_digest(file, urlopen) != fetched_digest:
                raise SyncError(f"{vendor.id}: publisher checksum mismatch for {item.target}")
            if strict and needs_approval(item, source, fetched_digest):
                raise SyncError(
                    f"{vendor.id}: verify the new checksum for {item.target.as_posix()} "
                    f"before syncing (recorded {item.digest}, upstream {fetched_digest})"
                )
            content_changed = not target.exists() or sha256_digest_path(target) != fetched_digest
            mode_changed = item.executable and not content_changed and not is_executable(target)
            if content_changed or mode_changed:
                if cached is not None:
                    fetched_tmp = _stage_file(target, staging)
                    shutil.copyfile(cached[0], fetched_tmp)
                if not content_changed:
                    shutil.copystat(target, fetched_tmp)
                elif target.exists():
                    fetched_tmp.chmod(stat.S_IMODE(target.stat().st_mode) & 0o777)
                if item.executable:
                    apply_executable_mode(fetched_tmp)
                replacements[target] = fetched_tmp
            elif cached is None and url_counts[item.url] == 1:
                fetched_tmp.unlink()
            if fetched_digest != item.digest or file.archive_digest != archive_digests.get(item.target) or (
                source is not None and source != item.digest_source
            ):
                digest_updates[item.target] = (fetched_digest, source)

        if snapshot is not None:
            updated = snapshot.text
            if digest_updates:
                updated = manifest_with_digests(
                    snapshot.text, vendor.id, digest_updates, manifest_path, archive_digests
                )
                tmp = _stage_file(manifest_path, staging)
                tmp.write_text(updated, encoding="utf-8")
                shutil.copymode(manifest_path, tmp)
                replacements[manifest_path] = tmp
            snapshot.verify()
            _publish_files(replacements, staging)
            snapshot.text = updated
    return list(replacements)


MANIFEST_SCHEMA = "https://raw.githubusercontent.com/forbish/contractor/main/schemas/contractor.schema.json"
STARTER_MANIFEST = json.dumps({"$schema": MANIFEST_SCHEMA, "vendors": []}, indent=2) + "\n"


BOOTSTRAP_RENOVATE = """// Detect version updates. See the Contractor README for automatic refresh.
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["github>forbish/contractor"]
}
"""

# The Renovate preset consumers extend to pull in the custom manager + presets.
RENOVATE_PRESET = "github>forbish/contractor"

# Locations Renovate searches for a repository config, relative to repo root.
RENOVATE_CONFIG_LOCATIONS = (
    "renovate.json",
    "renovate.jsonc",
    "renovate.json5",
    ".github/renovate.json",
    ".github/renovate.jsonc",
    ".github/renovate.json5",
    ".gitlab/renovate.json",
    ".gitlab/renovate.jsonc",
    ".gitlab/renovate.json5",
    ".renovaterc",
    ".renovaterc.json",
    ".renovaterc.jsonc",
    ".renovaterc.json5",
)

MANIFEST_LOCATIONS = tuple(
    Path(name.replace("renovate", "contractor")) for name in RENOVATE_CONFIG_LOCATIONS
) + (Path("contractor.yml"), LEGACY_MANIFEST_PATH)

VENDORED_RELEASE_TAG = "v1.0.32"
VENDORED_ACTION_REF = "7b7a3fa9efe82f750bad372a3d6b3ac1e6dc7d0b"
BOOTSTRAP_WORKFLOW = """name: vendored-sync-check

on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read

jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - name: Verify vendored sources are in sync
        env:
          GITHUB_TOKEN: ${{ github.token }}
        uses: forbish/contractor@ACTION_REF
""".replace("ACTION_REF", VENDORED_ACTION_REF)


def find_renovate_config(root: Path) -> Path | None:
    for rel in RENOVATE_CONFIG_LOCATIONS:
        candidate = root / rel
        if candidate.is_file():
            return candidate
    package_json = root / "package.json"
    if package_json.is_file():
        try:
            data = json.loads(package_json.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            data = None
        if isinstance(data, dict) and "renovate" in data:
            return package_json
    return None


def ensure_renovate_preset(root: Path) -> tuple[Path | None, str]:
    """Ensure an existing Renovate config extends the shared preset.

    Returns ``(config, action)`` where action is one of ``none`` (no config),
    ``unchanged`` (already wired), ``updated`` (preset inserted into plain
    JSON), or ``manual`` (a richer format that needs a hand edit to stay safe).
    """
    cfg = find_renovate_config(root)
    if cfg is None:
        return None, "none"

    try:
        text = cfg.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return cfg, "manual"
    # Edit plain JSON only. Other formats may contain comments or unrelated keys.
    if cfg.suffix == ".json" and cfg.name != "package.json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return cfg, "manual"
        if not isinstance(data, dict):
            return cfg, "manual"
        extends = data.get("extends")
        if extends == RENOVATE_PRESET or (
            isinstance(extends, list) and RENOVATE_PRESET in extends
        ):
            return cfg, "unchanged"
        if extends is None:
            data["extends"] = [RENOVATE_PRESET]
        elif isinstance(extends, list):
            data["extends"] = [*extends, RENOVATE_PRESET]
        else:
            data["extends"] = [extends, RENOVATE_PRESET]
        target = cfg.resolve()
        with ExitStack() as staging:
            staged = _stage_file(target, staging)
            staged.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            shutil.copymode(target, staged)
            staged.replace(target)
        return cfg, "updated"

    if text == BOOTSTRAP_RENOVATE:
        return cfg, "unchanged"
    return cfg, "manual"


def write_bootstrap(root: Path) -> list[tuple[Path, str]]:
    """Idempotently scaffold the consumer-side files under ``root``.

    Existing files are never overwritten so the command is safe to re-run.
    A Renovate config is only written when the repo has none, to avoid
    creating a second, conflicting configuration.
    """
    actions: list[tuple[Path, str]] = []

    def ensure(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            stream = path.open("x", encoding="utf-8")
        except FileExistsError:
            actions.append((path, "skipped"))
            return
        try:
            with stream:
                stream.write(content)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        actions.append((path, "wrote"))

    if default_manifest(root) == root / MANIFEST_PATH:
        ensure(root / MANIFEST_PATH, STARTER_MANIFEST)
    workflow = BOOTSTRAP_WORKFLOW
    if VENDORED_RELEASE_TAG == "v1.0.0" and default_manifest(root) == root / MANIFEST_PATH:
        # The first released Action only discovers the old filename. This
        # compatibility step runs in the disposable checkout until promotion.
        verify = "      - name: Verify vendored sources are in sync"
        workflow = workflow.replace(verify, "      - run: cp --no-clobber .github/contractor.json5 contractor.yml\n" + verify)
    ensure(root / ".github" / "workflows" / "vendored-sync.yml", workflow)

    existing = find_renovate_config(root)
    if existing is None:
        ensure(root / ".github" / "renovate.json5", BOOTSTRAP_RENOVATE)
    else:
        actions.append((existing, "skipped"))
    return actions


def checksum_digest(file: VendorFile, urlopen: UrlOpen) -> str:
    """Read a bare SHA-256 or exactly one matching GNU sha256sum entry."""
    name = urllib.parse.unquote(urllib.parse.urlsplit(file.url).path.rsplit("/", 1)[-1])
    try:
        with urlopen(require_string(file.checksum_url, "checksumUrl")) as response:
            if isinstance(response, http.client.HTTPResponse):
                if (response.status != 200 or (response.length or 0) > 65536
                        or not response.geturl().startswith("https://")):
                    raise SyncError("Invalid checksum response")
                length = response.length
            else:
                length = None
            data = response.read(65537)
        if len(data) > 65536 or (length is not None and len(data) != length):
            raise SyncError("Oversized or incomplete checksum file")
        text = data.decode("utf-8").rstrip("\r\n")
    except (OSError, UnicodeError, http.client.HTTPException) as exc:
        raise SyncError("Unable to read checksum file") from exc
    if re.fullmatch(r"[a-fA-F0-9]{64}", text):
        return "sha256:" + text.lower()
    matches = re.findall(r"^([a-fA-F0-9]{64}) [ *]" + re.escape(name) + r"\r?$", text, re.M)
    if not name or len(matches) != 1:
        raise SyncError("Expected one matching SHA-256 checksum")
    return "sha256:" + matches[0].lower()


STRONG_ETAG = re.compile(r'"[!#-~]{0,512}"')


class NotModified(Exception):
    """A conditional request matched a previously hashed representation."""


def poll_url(file: VendorFile, urlopen: UrlOpen, cache: Path | None = None,
             output: Path | None = None) -> str:
    url = require_string(file.url, "url")
    expected = checksum_digest(file, urlopen) if file.checksum_url else None
    recorded = file.archive_digest or file.digest
    if expected and (output is None or expected == recorded):
        return expected

    def entry(digest):
        return cache / hashlib.sha256((url + "\n" + digest).encode()).hexdigest()

    tag = None
    if cache and recorded and urlopen is default_urlopen and not expected:
        try:
            with entry(recorded).open("rb") as stream:
                candidate = stream.read(515).decode("ascii")
            if STRONG_ETAG.fullmatch(candidate):
                tag = candidate
        except (FileNotFoundError, UnicodeError):
            pass

    received_tag = None

    def request(address):
        nonlocal received_tag
        if tag:
            req = build_request(address)
            req.add_unredirected_header("If-None-Match", tag)
            try:
                response = _build_opener().open(req, timeout=30)
            except urllib.error.HTTPError as exc:
                if exc.code == 304 and exc.geturl() == address and exc.headers.get("ETag") == tag:
                    exc.close()
                    raise NotModified from None
                if exc.code != 304:
                    raise
                exc.close()
                response = urlopen(address)
        else:
            response = urlopen(address)
        if isinstance(response, http.client.HTTPResponse) and response.geturl() == address:
            received_tag = response.getheader("ETag")
        return response

    try:
        digest = _fetch_digest(url, request, output, limit=file.max_check_bytes)
    except NotModified:
        return require_string(recorded, "digest")
    if expected and digest != expected:
        raise SyncError("Download does not match the publisher checksum")
    if cache and received_tag and STRONG_ETAG.fullmatch(received_tag):
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
            tmp.write(received_tag.encode("ascii"))
        Path(tmp.name).replace(entry(digest))
    return digest


def check_urls(selected: tuple[Vendor, ...], urlopen: UrlOpen, cache: Path | None = None) -> int:
    failed = False
    for vendor in selected:
        if vendor.fetch.type != "url-files":
            continue
        validate_sources(vendor)
        for file in vendor.files:
            label = f"{vendor.id}: {file.target.as_posix()}"
            try:
                digest = poll_url(file, urlopen, cache)
            except SizeLimitExceeded:
                warning = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
                print(f"{warning}{label}: skipped (exceeds {file.max_check_bytes} bytes)", file=sys.stderr)
                continue
            except SyncError:
                # The request URL can include sensitive query parameters.
                print(f"{label}: upstream check failed", file=sys.stderr)
                failed = True
                continue
            if digest != (file.archive_digest or file.digest):
                print(f"{label}: changed upstream ({digest})")
                failed = True
            else:
                print(f"{label}: unchanged")
    return int(failed)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync exact-copy vendored sources from upstream."
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--id",
        dest="vendor_ids",
        action="append",
        help=(
            "Only sync vendors matching the given selector, compared against "
            "each vendor's id, depName, or packageName. Repeatable."
        ),
    )
    parser.add_argument(
        "--fetch-type",
        dest="fetch_types",
        action="append",
        help="Only sync vendors with the specified fetch type.",
    )
    parser.add_argument(
        "--root",
        help="Repository root containing the manifest (default: parent of tools/).",
    )
    parser.add_argument(
        "--manifest",
        help="Path to the manifest file (default for new projects: .github/contractor.json5).",
    )
    parser.add_argument("--etag-cache", type=Path, help="Trusted cache directory for fixed URL checks.")
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument(
        "--bootstrap",
        metavar="DIR",
        nargs="?",
        const=".",
        help=(
            "Idempotently scaffold a starter manifest, Renovate config, and "
            "sync workflow into DIR (default: current directory), then exit."
        ),
    )
    operations.add_argument(
        "--wire",
        metavar="DIR",
        nargs="?",
        const=".",
        help=(
            "Ensure an existing Renovate config in DIR (default: current "
            "directory) extends the shared preset, then exit. Plain JSON is "
            "edited in place; richer formats print guidance instead."
        ),
    )
    operations.add_argument(
        "--check",
        action="store_true",
        help=(
            "Check for vendored drift without rewriting files. "
            "Checks stored digests offline for URL files and unchanged GitHub "
            "pins. Verifies legacy or changed GitHub pins upstream."
        ),
    )
    operations.add_argument("--check-urls", action="store_true",
                            help="Compare fixed URLs with recorded digests without writing (25 MiB default).")
    operations.add_argument("--validate", action="store_true",
                            help="Validate the manifest and targets without fetching or writing.")
    operations.add_argument("--plan", action="store_true",
                            help="Fetch upstream hashes and preview file changes without writing.")
    operations.add_argument("--strict", action="store_true",
                            help="Sync but reject a changed recorded checksum without a new GitHub source.")
    return parser


def main(
    argv: list[str] | None = None,
    repo_root: Path | None = None,
    urlopen: UrlOpen | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.etag_cache and not args.check_urls:
        parser.error("--etag-cache requires --check-urls")
    if args.bootstrap is not None:
        for path, action in write_bootstrap(Path(args.bootstrap)):
            print(f"bootstrap: {action} {path.as_posix()}")
        return 0
    if args.wire is not None:
        cfg, action = ensure_renovate_preset(Path(args.wire))
        if action == "none":
            print("wire: no existing Renovate config found")
        elif action == "manual":
            assert cfg is not None
            print(
                f'wire: add "{RENOVATE_PRESET}" to the extends array in {cfg.as_posix()},'
            )
            print("  See the Contractor README for hosted and self-hosted Renovate setup.")
        else:
            assert cfg is not None
            print(f"wire: {action} {cfg.as_posix()}")
        return 0
    if repo_root is None:
        if args.root:
            repo_root = Path(args.root).resolve()
        elif args.manifest:
            explicit = Path(args.manifest).resolve()
            repo_root = explicit.parent
            if Path(*explicit.parts[-2:]) in MANIFEST_LOCATIONS:
                repo_root = repo_root.parent
        else:
            repo_root = Path(__file__).resolve().parent.parent
    if urlopen is None:
        urlopen = default_urlopen
    manifest_path = (
        Path(args.manifest).resolve() if args.manifest else default_manifest(repo_root)
    )
    if not args.manifest and (args.strict or args.plan or args.validate or args.check_urls):
        resolve_target(repo_root, manifest_path.relative_to(repo_root))
    manifest_path = manifest_path.resolve()
    with ExitStack() as locks:
        if not (args.check or args.plan or args.validate or args.check_urls):
            lock = manifest_path.with_name(manifest_path.name + ".sync-lock")
            try:
                lock.mkdir()
            except FileExistsError as exc:
                raise SyncError(f"another sync holds {lock}") from exc
            except FileNotFoundError as exc:
                raise SyncError(f"manifest not found: {manifest_path}") from exc
            locks.callback(lock.rmdir)

        text = read_manifest(manifest_path)
        manifest = load_manifest(manifest_path, text=text)
        validate_targets(repo_root, manifest_path, manifest)
        selected = manifest.select(args.vendor_ids, args.fetch_types)
        if args.check_urls:
            return check_urls(selected, urlopen, args.etag_cache)
        if args.validate or args.plan or args.strict:
            for vendor in selected:
                validate_sources(vendor)
            if args.validate:
                print(f"Valid manifest: {len(selected)} vendors")
                return 0
            if args.plan:
                for vendor in selected:
                    preview_vendor(repo_root, vendor, urlopen)
                return 0
        snapshot = None if args.check else ManifestSnapshot(manifest_path, text)
        for vendor in selected:
            updated = sync_vendor(
                repo_root,
                vendor,
                check=args.check,
                strict=args.strict,
                urlopen=urlopen,
                manifest_path=manifest_path,
                snapshot=snapshot,
            )
            if args.check:
                print(f"{vendor.id}: ok")
            elif updated:
                for path in updated:
                    display_path = path.relative_to(repo_root) if path.is_relative_to(repo_root) else path
                    print(f"{vendor.id}: updated {display_path.as_posix()}")
            else:
                print(f"{vendor.id}: no changes")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (SyncError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
