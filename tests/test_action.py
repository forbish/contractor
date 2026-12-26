"""Exercise the composite Action shell against an isolated consumer and HTTP source."""

import hashlib
from io import BytesIO
import json
import os
import subprocess
import sys
from zipfile import ZipFile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from ruamel.yaml import YAML


@pytest.mark.skipif(sys.platform != "linux", reason="composite Action uses bash on a Linux runner")
def test_action_operations(tmp_path):
    root = Path(__file__).resolve().parents[1]
    action = YAML(typ="safe").load((root / "action.yml").read_text())
    default = action["inputs"]["operation"]["default"]
    assert default == "check"
    script = action["runs"]["steps"][-1]["run"]
    consumer = tmp_path / "consumer with spaces"
    consumer.mkdir()
    manifest = consumer / "contractor.json"
    target = consumer / "tools/example"
    payload = b"release"
    requests = []

    class Source(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)

    def run(operation, expected=0):
        env = dict(
            os.environ,
            VENDORED_ACTION_PATH=str(root),
            VENDORED_CONSUMER_ROOT=str(consumer),
            CONTRACTOR_OPERATION=operation,
            PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
            PIP_NO_INDEX="1",
            NO_PROXY="127.0.0.1",
        )
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=tmp_path,
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == expected, result.stderr
        return result.stdout

    with ThreadingHTTPServer(("127.0.0.1", 0), Source) as server:
        url = f"http://127.0.0.1:{server.server_port}/file"
        file = {
            "target": "tools/example",
            "url": url,
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
        }
        vendor = {"id": "example", "fetch": {"type": "url-files"}, "files": [file]}
        manifest.write_text(json.dumps({"vendors": [vendor]}))
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            run("validate")
            run(default, 1)
            run("unknown", 2)
            assert not requests and not target.exists()
            assert "create" in run("plan")
            assert not target.exists()
            run("sync")
            assert target.read_bytes() == payload
            run(default)
            assert requests == ["/file", "/file"]
            assert "unchanged" in run("check-urls")
            payload = b"unexpected"
            assert "changed upstream" in run("check-urls", 1)
            run("sync", 1)
            assert target.read_bytes() == b"release"
            file["digest"] = "sha256:" + hashlib.sha256(payload).hexdigest()
            config = json.loads(manifest.read_text())
            config["vendors"][0]["files"][0] = file
            manifest.write_text(json.dumps(config))
            run("sync")
            assert target.read_bytes() == payload
            run(default)
            archive = BytesIO()
            with ZipFile(archive, "w") as zip_file:
                zip_file.writestr("dist/tool", b"extracted")
                zip_file.writestr("unwanted", b"skip")
            payload = archive.getvalue()
            file.pop("digest")
            file.update(archiveMember="dist/tool", archiveDigest="sha256:" + hashlib.sha256(payload).hexdigest())
            manifest.write_text(json.dumps({"vendors": [vendor]}))
            run("sync")
            assert target.read_bytes() == b"extracted" and not (consumer / "unwanted").exists()
            run(default)
        finally:
            server.shutdown()
            worker.join()
