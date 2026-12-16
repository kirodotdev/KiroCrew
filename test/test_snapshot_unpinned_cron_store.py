"""A snapshot staged by name (no directory descriptors) still carries the cron store.

The store sits in its own directory in the data home, so the by-name copy has to create
that directory in the staging tree before it copies the file, as the pinned branch does.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest
from test_snapshot import _make_snapshot, _setup_fake_kirocrew

from kiro_crew import pinned_fs
from kiro_crew.cron_service.store import _CRONS_FILE


def test_an_unpinned_snapshot_of_a_home_with_crons_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    store = home / _CRONS_FILE
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"jobs": [{"id": "j1", "name": "daily"}]}), encoding="utf-8")
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)

    tarball = _make_snapshot(home, tmp_path / "out")

    with tarfile.open(tarball) as tf:
        names = tf.getnames()
        member = next(n for n in names if n.endswith("/crons.json"))
        extracted = tf.extractfile(member)
        assert extracted is not None
        assert json.loads(extracted.read())["jobs"][0]["id"] == "j1"
