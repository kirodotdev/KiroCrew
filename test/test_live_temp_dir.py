"""A temp dir deleted under the running gateway is re-resolved at the entry points.

``tempfile`` caches its default directory once per process. These tests plant the state
the issue describes: the env keys and the cache both name a directory, which is then
deleted. ``TEMP`` stays on a live directory under ``tmp_path``, so the re-resolve lands
there and never reaches the host's shared temp dir.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from kiro_crew.messaging import attachments


def live_temp_dir() -> str:
    # Imported per call, so the entry-point test below still collects without the helper.
    from kiro_crew.live_temp_dir import live_temp_dir as resolve

    return resolve()


@pytest.fixture
def live_tempdir(tmp_path) -> Path:
    live = tmp_path / "live-temp"
    live.mkdir()
    return live


@pytest.fixture
def vanished_tempdir(tmp_path, monkeypatch, live_tempdir) -> Path:
    gone = tmp_path / "gone-temp"
    gone.mkdir()
    monkeypatch.setenv("TMPDIR", str(gone))
    monkeypatch.setenv("TMP", str(gone))
    monkeypatch.setenv("TEMP", str(live_tempdir))
    monkeypatch.setattr(tempfile, "tempdir", str(gone))
    assert tempfile.gettempdir() == str(gone)
    shutil.rmtree(gone)
    return gone


def test_a_live_default_is_kept(live_tempdir, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(live_tempdir))
    assert live_temp_dir() == str(live_tempdir)


def test_a_vanished_default_moves_to_the_next_live_candidate(vanished_tempdir, live_tempdir):
    assert live_temp_dir() == str(live_tempdir)


def test_the_vanished_default_is_not_recreated(vanished_tempdir):
    live_temp_dir()
    assert not vanished_tempdir.exists()


def test_every_present_temp_key_names_the_new_default(vanished_tempdir, live_tempdir):
    live_temp_dir()
    assert {k: os.environ[k] for k in ("TMPDIR", "TMP", "TEMP")} == dict.fromkeys(
        ("TMPDIR", "TMP", "TEMP"), str(live_tempdir)
    )


def test_an_absent_temp_key_stays_absent(vanished_tempdir, monkeypatch):
    monkeypatch.delenv("TMP")
    live_temp_dir()
    assert "TMP" not in os.environ


def test_an_attachment_temp_file_is_made_after_the_temp_dir_vanished(
    vanished_tempdir, live_tempdir
):
    try:
        made_in: Path | None = Path(attachments._make_temp(".png")).parent
    except FileNotFoundError:
        made_in = None
    assert made_in == live_tempdir
