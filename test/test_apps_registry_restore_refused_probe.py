"""A refused stat while a moved-aside checkout is put back names the copy.

A refused stat of the copy or of the slot must not raise out of
``_restore_moved_aside`` or the cancel undo in ``_move_checkout_aside``, and must not
read as "no copy": the copy stays at ``.stale-*``, so a line has to name it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.apps.registry_pipeline import recovery
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

_BOUND = FALLBACK_TIMEOUT_SECS


def _refuse_stat(monkeypatch, refused: Path) -> None:
    real_stat = os.stat
    target = os.fspath(refused)

    def stat(path, *args, **kwargs):
        if os.fspath(path) == target:
            raise PermissionError(13, "stat refused", target)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)


def _slot_and_copy(tmp_path: Path) -> tuple[Path, Path]:
    slot = tmp_path / "demo"
    slot.mkdir()
    (slot / "replacement.txt").write_text("new", encoding="utf-8")
    copy = tmp_path / "demo.stale-abcd1234"
    copy.mkdir()
    (copy / "my-work.txt").write_text("important", encoding="utf-8")
    return slot, copy


@pytest.mark.parametrize("refused", ["copy", "slot"])
def test_a_refused_probe_names_the_copy_and_moves_nothing(tmp_path, monkeypatch, caplog, refused):
    slot, copy = _slot_and_copy(tmp_path)
    log_lines: list[str] = []

    with monkeypatch.context() as patched:
        _refuse_stat(patched, copy if refused == "copy" else slot)
        with caplog.at_level(logging.WARNING, logger=recovery.logger.name):
            recovery._restore_moved_aside(copy, slot, log_lines, "a failed install")

    assert (copy / "my-work.txt").read_text(encoding="utf-8") == "important"
    assert (slot / "replacement.txt").read_text(encoding="utf-8") == "new"
    assert any(str(copy) in line for line in log_lines)
    assert any(str(copy) in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_a_cancel_puts_the_copy_back_when_its_stat_is_refused(tmp_path, monkeypatch):
    from kiro_crew.apps import registry as reg

    dest = tmp_path / "testapp"
    dest.mkdir()
    (dest / "marker.txt").write_text("original", encoding="utf-8")
    renamed = threading.Event()
    release = threading.Event()
    seen: list[Path] = []
    real_impl = reg._rename_and_refresh_mtime

    def gated(d, a):
        real_impl(d, a)
        if Path(d) != dest:
            return  # another checkout's move: only this test's is gated
        seen.append(Path(a))
        renamed.set()
        released = release.wait(_BOUND)  # flake-ok: bounded gate the test releases
        assert released, "worker was never released"

    log_lines: list[str] = []
    loop = asyncio.get_running_loop()
    with (
        patch.object(reg, "_rename_and_refresh_mtime", side_effect=gated),
        monkeypatch.context() as patched,
    ):
        try:
            task = asyncio.ensure_future(reg._move_checkout_aside(dest, log_lines))
            await loop.run_in_executor(None, renamed.wait, _BOUND)  # flake-ok: bounded wait
            _refuse_stat(patched, seen[0])
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await await_until(task, what="the cancelled move-aside to settle")
        finally:
            release.set()

    assert (dest / "marker.txt").read_text(encoding="utf-8") == "original"
    assert not list(tmp_path.glob("testapp.stale-*"))
