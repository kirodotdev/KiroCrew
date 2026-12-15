"""An in-place restart, and a cut exit, still write the recorder's ``gateway_stop`` row.

Both skip the cleanup hook that stops the recorder and run ``run_pre_exec_stops``; these
tests boot the real recorder on a temp data home and read its rows as ``debug_snapshots``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

import kiro_crew.dashboard.server as server
from kiro_crew import pre_exec_stops
from kiro_crew.diag import recorder as rec
from kiro_crew.testing.wait import async_wait_until

_REAL_RECORDER = rec.Recorder
_START = rec.EVENT_GATEWAY_START
_STOP = rec.EVENT_GATEWAY_STOP
_STATE = types.SimpleNamespace(sessions=types.SimpleNamespace(count=0), subagents=None)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def _recorder(**kwargs: Any) -> rec.Recorder:
        return _REAL_RECORDER(**{"config_dir": tmp_path, "env": {}, **kwargs})

    monkeypatch.setattr(rec, "Recorder", _recorder)
    # The sampler's posture warm-up reads the host's config; not what is counted here.
    monkeypatch.setattr(rec, "_read_posture", lambda: {})
    monkeypatch.delenv("KIROCREW_DIAG_RECORDER", raising=False)
    return tmp_path


def _gateway_rows(home: Path) -> list[tuple[str, int]]:
    out = _REAL_RECORDER(config_dir=home, env={}).query(
        since=0, until=time.time() + 3600, events_only=True
    )
    return [(e["kind"], e["pid"]) for e in out["events"] if e["kind"] in (_START, _STOP)]


async def _boot() -> rec.Recorder:
    """One image's boot: start the recorder and wait for its start row."""
    server._start_diag_recorder(_STATE)
    recorder = rec.get_recorder()
    assert recorder is not None
    await asyncio.gather(*list(recorder._tasks))
    return recorder


async def _stopped(recorder: rec.Recorder) -> None:
    pending = recorder.stop()
    if pending is not None:
        await pending


@pytest.mark.asyncio
async def test_each_in_place_restart_and_a_cut_exit_close_their_image(home: Path) -> None:
    # Each image boots its own recorder and registers its stop again, as the fresh
    # import after an exec does; the last ends in a cut exit. Every row names this
    # test's pid: a real exec keeps it on POSIX and gives a new one through a
    # child-running launcher or on Windows, and the rows' order depends on neither.
    recorders: list[rec.Recorder] = []
    try:
        for occasion in ("restart", "restart", "restart", "exit"):
            recorders.append(await _boot())
            await pre_exec_stops.run_pre_exec_stops(occasion=occasion)
            assert recorders[-1].health()["running"] is False
        assert _gateway_rows(home) == [(_START, os.getpid()), (_STOP, os.getpid())] * 4
    finally:
        for recorder in recorders:
            await _stopped(recorder)


@pytest.mark.asyncio
async def test_an_orderly_stop_then_the_exit_seam_writes_one_gateway_stop(home: Path) -> None:
    # The exit path runs the seam after a cleanup hook that DID stop the recorder.
    app = web.Application()
    server._register_diag_recorder_shutdown(app)
    recorder = await _boot()
    try:
        await app.on_cleanup[-1](app)
        await pre_exec_stops.run_pre_exec_stops(occasion="exit")
        assert _gateway_rows(home) == [(_START, os.getpid()), (_STOP, os.getpid())]
    finally:
        await _stopped(recorder)


@pytest.mark.asyncio
async def test_a_hung_closing_write_holds_the_seam_only_for_the_stops_bound(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = await _boot()
    release = threading.Event()
    real_append, real_stop = recorder._append, recorder.stop
    finishes: list[asyncio.Task[None]] = []

    def _append(row: dict[str, Any]) -> None:
        if row.get("kind") == _STOP:
            release.wait()  # a disk that does not answer until the test lets go
        real_append(row)

    def _stop() -> asyncio.Task[None] | None:
        task = real_stop()
        finishes.extend([task] if task is not None else [])
        return task

    monkeypatch.setattr(recorder, "_append", _append)
    monkeypatch.setattr(recorder, "stop", _stop)
    caplog.set_level(logging.WARNING, logger=rec.__name__)
    caplog.set_level(logging.WARNING, logger=pre_exec_stops.__name__)
    seam = asyncio.ensure_future(pre_exec_stops.run_pre_exec_stops(occasion="restart"))
    try:
        await async_wait_until(seam.done, describe=lambda: "the seam waited on the hung write")
        await seam
        assert len(finishes) == 1 and not finishes[0].done()
        assert _gateway_rows(home) == [(_START, os.getpid())]
        # The stop's own 2 s bound returned it, not the seam's ceiling ("did not finish").
        assert "closing row not written" in caplog.text
        assert "did not finish" not in caplog.text
    finally:
        release.set()
        await asyncio.gather(*finishes)
        await seam
    # Shielded, the finish the bound gave up on still lands once the disk answers.
    assert _gateway_rows(home) == [(_START, os.getpid()), (_STOP, os.getpid())]


@pytest.mark.asyncio
async def test_a_restart_before_the_start_row_writes_no_stop_row(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held, release = threading.Event(), threading.Event()
    prepare = _REAL_RECORDER._prepare_directory

    def _held(self: rec.Recorder) -> bool:
        held.set()
        release.wait()  # a data home that answers only once the seam has run
        return prepare(self)

    monkeypatch.setattr(_REAL_RECORDER, "_prepare_directory", _held)
    server._start_diag_recorder(_STATE)
    try:
        await async_wait_until(held.is_set, describe=lambda: "the boot's directory setup")
        await pre_exec_stops.run_pre_exec_stops(occasion="restart")
    finally:
        release.set()
    assert _gateway_rows(home) == []


@pytest.mark.asyncio
async def test_a_recorder_that_failed_to_start_writes_no_stop_row(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(**kwargs: Any) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr("kiro_crew.diag.threads.start_probe", _refuse)
    with pytest.raises(RuntimeError):
        await _boot()  # the boot's activation raises after the stop registered
    await pre_exec_stops.run_pre_exec_stops(occasion="restart")
    assert _gateway_rows(home) == []
