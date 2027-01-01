"""A sessions folder that cannot be looked into never costs a session-map row.

``SessionMap.get`` and ``SessionMap.prune`` drop a kiro-cli row whose session file is gone.
A ``stat`` that fails for any other reason does not say the file is gone, so the row and
its ``sid`` stay. The failure is planted in ``os.stat``, so it is the same for root and on
every Python version.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from kiro_crew.session_map import SessionMap

_KEY = "dashboard:alice"
_FLAGGED = "slack:1.2"


@pytest.fixture()
def sessions_dir(tmp_path, monkeypatch):
    folder = tmp_path / "kiro-sessions"
    folder.mkdir()
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map._KIRO_SESSIONS_DIR", folder)
    return folder


def _write_session(folder: pathlib.Path, sid: str) -> None:
    (folder / f"{sid}.json").write_text("{}", encoding="utf-8")
    (folder / f"{sid}.jsonl").write_text('{"x":1}\n{"y":2}\n', encoding="utf-8")


def _on_disk(folder: pathlib.Path) -> dict:
    return json.loads((folder.parent / "session_map.json").read_text(encoding="utf-8"))


def _refuse_stat(patched: pytest.MonkeyPatch, folder: pathlib.Path, suffixes: set[str]) -> None:
    """Fail every ``stat`` of a session file in *folder* with one of *suffixes*."""
    real = os.stat

    def refused(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)):
            named = pathlib.Path(path)
            if named.parent == folder and named.suffix in suffixes:
                raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    patched.setattr(os, "stat", refused)


@pytest.mark.parametrize("suffixes", [{".json", ".jsonl"}, {".jsonl"}], ids=["folder", "jsonl"])
def test_get_hands_out_a_sid_it_cannot_check_and_keeps_the_row(
    sessions_dir, monkeypatch, suffixes
) -> None:
    _write_session(sessions_dir, "sid-ALICE")
    sm = SessionMap()
    sm.set(_KEY, "sid-ALICE")
    before = _on_disk(sessions_dir)

    with monkeypatch.context() as patched:
        _refuse_stat(patched, sessions_dir, suffixes)
        assert sm.get(_KEY) == "sid-ALICE"

    assert _on_disk(sessions_dir) == before
    assert sm.get(_KEY) == "sid-ALICE"


def test_get_still_drops_a_row_whose_session_file_is_gone(sessions_dir) -> None:
    sm = SessionMap()
    sm.set(_KEY, "sid-GONE")

    assert sm.get(_KEY) is None
    assert _on_disk(sessions_dir) == {}


def test_prune_keeps_every_row_it_cannot_check(sessions_dir, monkeypatch) -> None:
    """The flagged row would survive a prune without its ``sid``; here it keeps that too."""
    for sid in ("sid-ALICE", "sid-FLAGGED"):
        _write_session(sessions_dir, sid)
    sm = SessionMap()
    sm.set(_KEY, "sid-ALICE")
    sm.set(_FLAGGED, "sid-FLAGGED")
    sm.set_flag(_FLAGGED, "temporary", True)
    before = _on_disk(sessions_dir)

    with monkeypatch.context() as patched:
        _refuse_stat(patched, sessions_dir, {".json", ".jsonl"})
        assert sm.prune() == 0

    assert _on_disk(sessions_dir) == before
    assert before[_FLAGGED]["sid"] == "sid-FLAGGED"


def test_prune_still_drops_only_the_rows_whose_session_file_is_gone(sessions_dir) -> None:
    _write_session(sessions_dir, "sid-ALICE")
    sm = SessionMap()
    sm.set(_KEY, "sid-ALICE")
    sm.set("dashboard:bob", "sid-GONE")

    assert sm.prune() == 1
    assert list(_on_disk(sessions_dir)) == [_KEY]
