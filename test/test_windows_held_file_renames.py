"""A Mochi pack save survives a file another handle holds.

On Windows a rename fails with ``PermissionError`` while any other handle is open on
the file (an indexer, a viewer, an editor). ``open()`` shares read and write but not
delete, which is exactly the hold such a program takes, so each test holds the real
file that way and drives the real rename.

The hold ends inside the retry: the retry's first backoff sleep closes the handle, so
the first rename attempt always meets the hold and a later one does not. No timer
decides the outcome. The over-budget tests never close the handle until the call
returns, and pin what a lost rename leaves behind.
"""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import IO

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew.apps.builtins.mochi.appearance_store import (
    MANIFEST_FILE,
    appearances_dir,
    save_sprite_pack,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to rename a file another handle holds"
)

PNG = "data:image/png;base64," + base64.b64encode(b"fake-png-bytes").decode()


def _hold(path: Path) -> IO[bytes]:
    """Open *path* the way an indexer does: share read and write, not delete."""
    return open(path, "rb")  # noqa: SIM115 - the test closes it at a chosen moment


def _retry_clock(monkeypatch: pytest.MonkeyPatch, *, release: IO[bytes] | None) -> list[float]:
    """Route the retry's sleeps through a recorder that closes *release* on the first one.

    Returns the list of requested sleeps, so a test can show the first attempt really
    met the hold. With ``release=None`` nothing is closed and the sleeps are skipped, so
    the retry spends its whole attempt count at once.
    """
    sleeps: list[float] = []

    def _sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if release is not None:
            release.close()

    monkeypatch.setattr(aw, "time", SimpleNamespace(sleep=_sleep, monotonic=time.monotonic))
    return sleeps


def _pack(name: str, **over: object) -> dict[str, object]:
    return {"name": name, "frameWidth": 32, "frameHeight": 32, "assignments": {"idle": PNG}, **over}


def _manifest_name(pack_dir: Path) -> str:
    return json.loads((pack_dir / MANIFEST_FILE).read_text(encoding="utf-8"))["meta"]["name"]


def test_pack_save_over_a_held_pack_file_released_within_the_budget_lands(
    tmp_path, monkeypatch
) -> None:
    pack_id = save_sprite_pack(tmp_path, _pack("old"))
    pack_dir = appearances_dir(tmp_path) / pack_id
    handle = _hold(pack_dir / MANIFEST_FILE)
    try:
        sleeps = _retry_clock(monkeypatch, release=handle)
        assert save_sprite_pack(tmp_path, _pack("new", overwriteId=pack_id)) == pack_id
    finally:
        handle.close()
    assert sleeps, "the first rename did not meet the hold, so nothing was retried"
    assert _manifest_name(pack_dir) == "new"
    assert sorted(p.name for p in appearances_dir(tmp_path).iterdir()) == [pack_id]


def test_pack_save_held_past_the_budget_leaves_the_old_pack_live(tmp_path, monkeypatch) -> None:
    pack_id = save_sprite_pack(tmp_path, _pack("old"))
    pack_dir = appearances_dir(tmp_path) / pack_id
    handle = _hold(pack_dir / MANIFEST_FILE)
    try:
        sleeps = _retry_clock(monkeypatch, release=None)
        with pytest.raises(PermissionError):
            save_sprite_pack(tmp_path, _pack("new", overwriteId=pack_id))
    finally:
        handle.close()
    assert len(sleeps) == aw._REPLACE_MAX_ATTEMPTS - 1
    assert _manifest_name(pack_dir) == "old"
    assert sorted(p.name for p in appearances_dir(tmp_path).iterdir()) == [pack_id]
