"""A bundle's root carried document counts as data for ``--keep`` only when it holds a grant.

``tag-grants-carried.json`` is written into every bundle that selects the component,
even when the host has no custom grants. ``_bundle_carries_data`` counts it as data only
when its ``grants`` object is readable and not empty. An empty one, or one it cannot
read, is not data, so on doubt the prune deletes no older bundle, the reading
``_bundle_lacks_all`` applies to the older bundles themselves.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from kiro_crew import snapshot as snap

_DOC = snap._CARRIED_DOCUMENT_COMPONENTS["tag-grants"]
_EMPTY = json.dumps({"version": 1, "grants": {}}).encode()
_GRANT = json.dumps({"version": 1, "grants": {"t1": "agents_may_write"}}).encode()


def _bundle(tmp_path: Path, *members: tuple[str, bytes]) -> Path:
    path = tmp_path / "kirocrew-snapshot-20260101T000000Z.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        for name, data in (("MANIFEST.json", b"{}"), *members):
            info = tarfile.TarInfo(f"kirocrew-snapshot-20260101T000000Z/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _carries(path: Path) -> bool:
    # As `snapshot_main` does: the header scan walks the archive first, then the check runs.
    with tarfile.open(path) as tf:
        tf.getmembers()
        return snap._bundle_carries_data(tf)


@pytest.mark.parametrize(
    ("body", "carries"),
    [
        (_EMPTY, False),
        (_GRANT, True),
        (b"not json", False),
        (json.dumps({"version": 1}).encode(), False),
        (json.dumps({"version": 1, "grants": []}).encode(), False),
        (b" " * (snap._MAX_CARRIED_BYTES + 1), False),
    ],
    ids=["empty", "with-grants", "unreadable", "no-grants-key", "grants-not-a-map", "oversized"],
)
def test_the_carried_document_is_data_only_when_it_holds_a_grant(tmp_path, body, carries):
    assert _carries(_bundle(tmp_path, (_DOC, body))) is carries


def test_an_empty_carried_document_beside_real_data_still_carries_data(tmp_path):
    assert _carries(_bundle(tmp_path, (_DOC, _EMPTY), ("workspace/notes.md", b"work\n"))) is True


def test_a_nested_file_with_the_carried_name_is_data(tmp_path):
    assert _carries(_bundle(tmp_path, (f"workspace/{_DOC}", _EMPTY))) is True
