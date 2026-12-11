"""A bundle's root carried document counts as data for ``--keep`` unless it is empty.

``tag-grants-carried.json`` is written into every bundle that selects the component,
even when the host has no custom grants. ``_bundle_carries_data`` skips it only when its
``grants`` object is provably empty; one that carries grants, or cannot be read, is data,
so the prune never discards older bundles on the word of one that holds a grant.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from kiro_crew import snapshot as snap

_DOC = snap._CARRIED_DOCUMENT_COMPONENTS["tag-grants"]


def _bundle(tmp_path: Path, body: bytes) -> Path:
    path = tmp_path / "kirocrew-snapshot-20260101T000000Z.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        for name, data in (("MANIFEST.json", b"{}"), (_DOC, body)):
            info = tarfile.TarInfo(f"kirocrew-snapshot-20260101T000000Z/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.parametrize(
    ("body", "carries"),
    [
        (json.dumps({"version": 1, "grants": {}}).encode(), False),
        (json.dumps({"version": 1, "grants": {"t1": "agents_may_write"}}).encode(), True),
        (b"not json", True),
    ],
    ids=["empty", "with-grants", "unreadable"],
)
def test_the_carried_document_is_data_unless_its_grants_are_empty(tmp_path, body, carries):
    with tarfile.open(_bundle(tmp_path, body)) as tf:
        assert snap._bundle_carries_data(tf) is carries
