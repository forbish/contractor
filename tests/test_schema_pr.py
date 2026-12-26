import json
from pathlib import Path
import runpy
from unittest.mock import Mock

import pytest

pilot = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/renovate-schema-pr.py"))


def test_scoped_proposal(tmp_path):
    target = tmp_path / pilot["TARGET"]
    target.parent.mkdir()
    target.write_bytes(b"old")
    manifest = tmp_path / pilot["MANIFEST"]
    file = dict(target=pilot["TARGET"], url=pilot["URL"], digest=pilot["digest"](b"old"))
    vendor = dict(id="renovate-schema", fetch=dict(type="url-files"), files=[file])
    manifest.write_text(json.dumps(dict(vendors=[vendor])))
    candidate = tmp_path / "candidate"
    candidate.write_text("{}")
    with pytest.raises(ValueError):
        pilot["proposal"](tmp_path, candidate)
    candidate.write_text(json.dumps({"$id": pilot["URL"], "type": "object",
                                     "properties": {}, "x-renovate-version": "1.2.3"}))
    changes = pilot["proposal"](tmp_path, candidate)
    assert changes == {pilot["TARGET"]: candidate.read_text(),
                       pilot["MANIFEST"]: manifest.read_text().replace(
                           file["digest"], pilot["digest"](candidate.read_bytes()))}
    assert target.read_bytes() == b"old"
    target.write_bytes(b"edited")
    with pytest.raises(ValueError, match="Stale"):
        pilot["proposal"](tmp_path, candidate)


def test_writer_guards():
    main = dict(protected=True, commit=dict(sha="base"))
    pr = dict(user=dict(login="contractor-release[bot]"), base=dict(ref="main"),
              head=dict(repo=dict(full_name=pilot["REPO"])), auto_merge=None, html_url="example")
    create = Mock()
    writer = dict(api=Mock(side_effect=[main, main, [pr], main, [], ["orphan"], main, [], []]),
                  open_generated_pr=create)
    with pytest.raises(ValueError, match="Stale"):
        pilot["publish"](writer, "old", {})
    pilot["publish"](writer, "base", {})
    with pytest.raises(ValueError, match="branch"):
        pilot["publish"](writer, "base", {})
    create.assert_not_called()
    pilot["publish"](writer, "base", {})
    assert create.call_count == 1 and create.call_args.args[-1] is False
