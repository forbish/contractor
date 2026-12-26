"""Append a single fast-forward commit to a verified hosted Renovate pin PR."""

import base64
import copy
import json
import os
import re
import runpy
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

cli = SimpleNamespace(
    **runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/sync-vendored.py"))
)
MANIFEST = cli.MANIFEST_PATH
BOT = 29139614
PIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def changed_vendors(old, new):
    expected = copy.deepcopy(old)
    selected = []
    for before, after in zip(expected["vendors"], new["vendors"], strict=True):
        if before == after:
            continue
        kind = before["fetch"]["type"]
        require(
            before.get("trackUpdates", True) is True
            and kind in {"github-ref-files", "github-tagged-files", "github-release-asset"},
            "This vendor is not tracked by Renovate",
        )
        key = "currentDigest" if kind == "github-ref-files" else "currentValue"
        value = after[key]
        pattern = re.compile("[0-9a-f]{40}") if key == "currentDigest" else PIN
        require(pattern.fullmatch(value) and value != before[key], "Expected a new GitHub pin")
        before[key] = value
        selected.append(before["id"])
    require(
        selected and json.dumps(expected, sort_keys=True) == json.dumps(new, sort_keys=True),
        "Only pin changes are permitted",
    )
    return selected


def check_pr(pr, repo, head, base, branch):
    require(
        pr["state"] == "open"
        and not pr["draft"]
        and pr["user"]["id"] == BOT
        and pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] == repo
        and pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"]
        and pr["base"]["ref"] == pr["base"]["repo"]["default_branch"]
        and pr["base"]["sha"] == base
        and pr["head"]["sha"] == head
        and pr["head"]["ref"] == branch
        and branch.startswith("renovate/")
        and pr["base"]["ref"] != branch
        and pr["commits"] == 1
        and pr["changed_files"] == 1,
        "Expected a current same-repository Renovate pin PR",
    )


def check_commit(commit, head, base):
    require(
        commit["sha"] == head
        and [p["sha"] for p in commit["parents"]] == [base]
        and commit["author"]["id"] == BOT
        and commit["committer"]["login"] == "web-flow"
        and commit["commit"]["verification"]["verified"] is True,
        "Expected one verified Renovate commit directly on the current base",
    )


class Repository:
    """Use a fresh bare repository. Never check out PR files or run consumer hooks."""

    def __init__(self, directory, remote, token):
        self.directory = directory
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(directory),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LITERAL_PATHSPECS": "1",
        }
        if token:
            auth = base64.b64encode(("x-access-token:" + token).encode()).decode()
            self.env.update(
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                GIT_CONFIG_VALUE_0="Authorization: Basic " + auth,
            )
        self.git("init", "--bare", "--quiet")
        self.git("remote", "add", "origin", remote)

    def git(self, *args, data=None):
        result = subprocess.run(
            ["git", *args],
            cwd=self.directory,
            env=self.env,
            input=data,
            check=False,
            capture_output=True,
            timeout=90,
        )
        require(
            result.returncode == 0, f"Git {args[0]} failed. Check the branch, permissions and logs."
        )
        return result.stdout

    def read(self, revision, path):
        record = self.git("ls-tree", "-z", revision, "--", str(path))
        require(record, "Expected a tracked file. Run an initial sync on the default branch.")
        mode, _, oid = record.split(b"\t", 1)[0].split()
        require(mode in (b"100644", b"100755"), "Expected an existing regular file")
        return mode.decode(), self.git("cat-file", "blob", oid.decode())

    def prepare(self, head, base, branch, workspace, download):
        self.git("check-ref-format", "refs/heads/" + branch)
        self.git(
            "fetch",
            "--no-tags",
            "--depth=2",
            "--filter=blob:none",
            "origin",
            "refs/heads/" + branch,
        )
        require(
            self.git("rev-parse", "FETCH_HEAD").decode().strip() == head
            and self.git("rev-parse", head + "^").decode().strip() == base,
            "Stale PR",
        )
        require(
            self.git("diff-tree", "-r", "-z", "--name-only", base, head) == bytes(MANIFEST) + b"\0",
            "Expected only the Contractor manifest",
        )
        mode, before = self.read(base, MANIFEST)
        new_mode, after = self.read(head, MANIFEST)
        require(mode == new_mode == "100644", "Unexpected manifest mode")
        ids = changed_vendors(
            *(cli.decode_manifest(MANIFEST, data.decode())[0] for data in (before, after))
        )
        manifest = workspace / MANIFEST
        manifest.parent.mkdir()
        manifest.write_bytes(after)
        previous = cli.load_manifest(manifest, text=before.decode())
        current = cli.load_manifest(manifest)
        cli.validate_targets(workspace, manifest, current)
        files = {MANIFEST: mode}
        for key in ids:
            old, new = previous.vendor(key), current.vendor(key)
            cli.validate_sources(new)
            for item, updated in zip(
                cli.plan_vendor_sync(old), cli.plan_vendor_sync(new), strict=True
            ):
                path = item.target
                require(
                    path.parts[0].lower() != ".github" and item.url != updated.url,
                    "Expected a file outside .github with a new source",
                )
                require(
                    (item.digest is None and not item.digest_source)
                    or (item.digest and item.digest_source == item.provenance),
                    "Stale base provenance",
                )
                mode, content = self.read(base, path)
                target = workspace / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                target.chmod(int(mode, 8))
                files[path] = mode
            # Legacy copies without a digest must match the old upstream bytes first.
            cli.sync_vendor(workspace, old, check=True, urlopen=download)
        # Finish every vendor in scratch space before constructing a commit.
        for key in ids:
            cli.sync_vendor(
                workspace,
                current.vendor(key),
                check=False,
                strict=True,
                urlopen=download,
                manifest_path=manifest,
            )
        self.git("read-tree", head)
        for path, mode in files.items():
            oid = self.git("hash-object", "-w", "--stdin", data=(workspace / path).read_bytes())
            self.git("update-index", "--cacheinfo", mode, oid.strip().decode(), str(path))
        tree = self.git("write-tree").strip().decode()
        self.env.update(
            GIT_AUTHOR_NAME="Contractor",
            GIT_COMMITTER_NAME="Contractor",
            GIT_AUTHOR_EMAIL="sync@contractor.invalid",
            GIT_COMMITTER_EMAIL="sync@contractor.invalid",
        )
        return (
            self.git(
                "commit-tree", tree, "-p", head, "-m", "Sync files and checksums for Renovate pins"
            )
            .strip()
            .decode()
        )

    def publish(self, branch, head, commit):
        ref = "refs/heads/" + branch
        require(
            self.git("rev-list", "--parents", "-1", commit).decode().split() == [commit, head],
            "Refusing a non-fast-forward update",
        )
        # The explicit lease also rejects a deleted or rewound branch.
        self.git("push", "--force-with-lease=" + ref + ":" + head, "origin", commit + ":" + ref)
        require(
            self.git("ls-remote", "--refs", "origin", ref).split()
            == [commit.encode(), ref.encode()],
            "Branch moved after push. Inspect the PR before retrying.",
        )


def complete(event, repo, token, api, remote, download):
    pr = event["pull_request"]
    head, base, branch = pr["head"]["sha"], pr["base"]["sha"], pr["head"]["ref"]
    require(
        re.fullmatch("[0-9a-f]{40}", head) and re.fullmatch("[0-9a-f]{40}", base),
        "Invalid commit ID",
    )
    path = f"pulls/{int(event['number'])}"
    check_pr(api(path), repo, head, base, branch)
    check_commit(api("commits/" + head), head, base)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bare = root / "git"
        bare.mkdir()
        workspace = root / "files"
        workspace.mkdir()
        store = Repository(bare, remote, token)
        commit = store.prepare(head, base, branch, workspace, download)
        check_pr(api(path), repo, head, base, branch)
        require(api("commits/HEAD")["sha"] == base, "Default branch moved. Rebase the pin PR.")
        store.publish(branch, head, commit)
        print(f"Updated PR #{event['number']} at {commit}")


def main():
    require(
        os.environ["GITHUB_EVENT_NAME"] == "pull_request_target"
        and os.environ["GITHUB_SERVER_URL"] == "https://github.com",
        "Expected GitHub.com PR event",
    )
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ.pop("CONTRACTOR_APP_TOKEN")
    require(token, "Missing installation token")

    def api(path):
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/{path}"],
            timeout=30,
            env={"GH_TOKEN": token, "PATH": os.environ["PATH"], "HOME": os.environ["HOME"]},
            capture_output=True,
            check=True,
        )
        return json.loads(result.stdout)

    # Upstream downloads must never inherit credentials intended for the consumer.
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "RENOVATE_TOKEN"):
        os.environ.pop(name, None)
    complete(event, repo, token, api, f"https://github.com/{repo}.git", cli.default_urlopen)


if __name__ == "__main__":
    main()
