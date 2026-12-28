"""The local record of the app's own Slack posts (``kiro_crew.slack.sent_log``).

The invariant: every post Slack accepts through :class:`RealSlackClient` writes
exactly one row carrying the ts (or, for an upload, the file id) Slack returned, a
post Slack refused or the Stop fence dropped writes none, and no row holds message
text. The route tests drive ``POST /api/send-message`` the way a script cron's
``ctx.notify()`` and the ``send_message`` tool reach it, with a real client over a
fake Slack, so the sender each caller is recorded under is checked end to end.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import stat
import subprocess
import sys
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron_service.claims import RUN_CLAIM
from kiro_crew.dashboard.handlers import api_send_message
from kiro_crew.slack import sent_log
from kiro_crew.slack.agent_sessions import fence
from kiro_crew.slack.client import RealSlackClient
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, wait_until

_SECRET_TEXT = "the quarterly numbers are 42"


@pytest.fixture(autouse=True)
def _fixed_day(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold sent_log's clock on one instant, so a write and a read never straddle midnight.

    Also lift the append deadline every row assertion rides on, so a stalled writer
    thread on a loaded runner cannot drop a row.
    """
    from kiro_crew import platform_log_append

    instant = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    _floor_monkeypatch.setattr(sent_log, "_now", lambda: instant)
    _floor_monkeypatch.setattr(
        platform_log_append, "_APPEND_TIMEOUT_SECONDS", FALLBACK_TIMEOUT_SECS
    )
    # Built up front, so a read right after a post can drain the writer queue; the
    # first post's off-loop build has its own test.
    sent_log._write_pool()


class _FakeSlack:
    """The Web API surface the client's post paths call, answering like Slack."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._next = 0

    def _ts(self) -> str:
        self._next += 1
        return f"1712793600.{self._next:06d}"

    def _maybe_fail(self) -> None:
        if self.fail:
            raise RuntimeError("channel_not_found")

    async def chat_postMessage(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat.postMessage", kwargs))
        self._maybe_fail()
        # As Slack does: a user id asked for answers with the DM conversation's id.
        channel = str(kwargs.get("channel") or "")
        answered = "D" + channel[1:] if channel.startswith("U") else channel
        return {"ok": True, "ts": self._ts(), "channel": answered}

    async def chat_update(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat.update", kwargs))
        return {"ok": True}

    async def chat_delete(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat.delete", kwargs))
        return {"ok": True}

    async def api_call(self, method: str, json: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, json))
        self._maybe_fail()
        return {"ok": True, "ts": self._ts()}

    async def files_upload_v2(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("files.upload", kwargs))
        self._maybe_fail()
        return {"ok": True, "files": [{"id": "F0123"}]}

    async def conversations_open(self, users: list[str]) -> dict[str, Any]:
        return {"channel": {"id": "D_OWNER"}}


def _client(web_api: _FakeSlack) -> RealSlackClient:
    client = RealSlackClient.__new__(RealSlackClient)
    client._web = web_api
    # A known home team, so start_stream resolves nothing over the network.
    client._channel_team = {"C1": "T1", "D_OWNER": "T1"}
    return client


def _drain_writes() -> None:
    """Wait until no row is pending, the first post's off-loop build included."""
    assert sent_log.drain_for_shutdown(timeout=FALLBACK_TIMEOUT_SECS), sent_log._pending


def _wait_for_the_writer() -> None:
    """Wait until the writer thread has finished every job queued so far.

    The drain returns once the pending count is zero, which the writer sets before
    it logs the drained backlog's summary; one job queued behind them runs only
    after that log call.
    """
    sent_log._write_pool().submit(lambda: None).result(timeout=FALLBACK_TIMEOUT_SECS)


def _rows() -> list[dict[str, Any]]:
    _drain_writes()
    return sent_log.read_rows(1)


def _log_bytes() -> bytes:
    _drain_writes()
    path = sent_log.log_path()
    return path.read_bytes() if path.exists() else b""


@pytest.mark.asyncio
async def test_post_message_records_the_ts_slack_returned_and_no_text() -> None:
    client = _client(_FakeSlack())
    ts = await client.post_message("C1", _SECRET_TEXT, thread_ts="1712790000.000001")
    rows = _rows()
    assert len(rows) == 1
    row = rows[0]
    assert (row["kind"], row["channel"], row["ts"], row["thread_ts"]) == (
        "message",
        "C1",
        ts,
        "1712790000.000001",
    )
    assert row["time"]
    assert b"quarterly" not in _log_bytes()


@pytest.mark.asyncio
async def test_each_post_writes_exactly_one_row() -> None:
    client = _client(_FakeSlack())
    first = await client.post_message("C1", "one")
    second = await client.post_blocks(
        "C1", [{"type": "section"}], "two", thread_ts=first, reply_broadcast=True
    )
    assert [(r["ts"], r["thread_ts"]) for r in _rows()] == [(first, ""), (second, first)]


@pytest.mark.asyncio
async def test_a_refused_post_writes_no_row() -> None:
    client = _client(_FakeSlack(fail=True))
    with pytest.raises(RuntimeError):
        await client.post_message("C1", "hi")
    with pytest.raises(RuntimeError):
        await client.post_blocks("C1", [{"type": "section"}], "hi")
    assert await client.start_stream("C1", "1712790000.000001") is None
    with pytest.raises(RuntimeError):
        await client.upload_file("C1", "1712790000.000001", b"x", "a.txt", "a.txt")
    assert _rows() == []


@pytest.mark.asyncio
async def test_a_post_the_stop_fence_drops_writes_no_row() -> None:
    web_api = _FakeSlack()
    client = _client(web_api)
    reset = fence.enter_turn("C1", "1712790000.000001")
    try:
        fence.mute_turns("C1", "1712790000.000001")
        assert await client.post_message("C1", "late", thread_ts="1712790000.000001") == ""
    finally:
        fence.exit_turn(reset)
    assert web_api.calls == []
    assert _rows() == []


@pytest.mark.asyncio
async def test_edits_and_deletes_are_not_new_posts() -> None:
    client = _client(_FakeSlack())
    ts = await client.post_message("C1", "hi")
    await client.update_message("C1", ts, "edited")
    await client.delete_message("C1", ts)
    assert len(_rows()) == 1


@pytest.mark.asyncio
async def test_a_stream_and_an_upload_are_recorded() -> None:
    client = _client(_FakeSlack())
    stream_ts = await client.start_stream("C1", "1712790000.000001", initial_text=_SECRET_TEXT)
    with sent_log.posted_by("dashboard:chat-7-1"):
        await client.upload_file("C1", "1712790000.000001", b"x", "a.txt", "a.txt")
    stream, upload = _rows()
    assert (stream["kind"], stream["ts"]) == ("stream", stream_ts)
    assert (upload["kind"], upload["ts"], upload["file"], upload["sender"]) == (
        "file",
        "",
        "F0123",
        "dashboard:chat-7-1",
    )
    assert b"quarterly" not in _log_bytes()


@pytest.mark.asyncio
async def test_sender_comes_from_the_caller_the_cron_run_or_the_slack_turn() -> None:
    client = _client(_FakeSlack())
    with sent_log.posted_by("cron:job1"):
        await client.post_message("C1", "named")
    previous = RUN_CLAIM.get()
    RUN_CLAIM.set(("job2", MagicMock()))
    try:
        await client.post_message("C1", "in a cron run")
    finally:
        RUN_CLAIM.set(previous)
    reset = fence.enter_turn("C1", "1712790000.000001")
    try:
        await client.post_message("C1", "a reply", thread_ts="1712790000.000001")
    finally:
        fence.exit_turn(reset)
    await client.post_message("C1", "nobody")
    assert [r["sender"] for r in _rows()] == ["cron:job1", "cron:job2", "slack-turn", ""]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
@pytest.mark.asyncio
async def test_the_log_is_owner_only() -> None:
    await _client(_FakeSlack()).post_message("C1", "hi")
    _drain_writes()
    assert stat.S_IMODE(os.stat(sent_log.log_dir()).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(sent_log.log_path()).st_mode) == 0o600


@pytest.mark.asyncio
async def test_a_full_day_file_drops_the_row_but_not_the_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(_FakeSlack())
    await client.post_message("C1", "first")
    _drain_writes()
    monkeypatch.setattr(sent_log, "MAX_FILE_BYTES", sent_log.log_path().stat().st_size + 10)
    assert await client.post_message("C1", "second")
    assert len(_rows()) == 1


def test_the_sweep_deletes_only_expired_day_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sent_log, "_swept_on", None)
    today = date(2026, 12, 24)
    directory = sent_log.log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    old = sent_log.log_path(today - timedelta(days=sent_log.RETENTION_DAYS + 1))
    kept = sent_log.log_path(today - timedelta(days=sent_log.RETENTION_DAYS))
    stranger = directory / "notes.jsonl"
    for path in (old, kept, stranger):
        path.write_text("{}\n")
    assert sent_log.sweep_expired(today) == 1
    assert not old.exists() and kept.exists() and stranger.exists()


@pytest.mark.asyncio
async def test_the_cli_lists_and_filters(capsys: pytest.CaptureFixture[str]) -> None:
    client = _client(_FakeSlack())
    with sent_log.posted_by("cron:job1"):
        ts = await client.post_message("C1", "a")
    await client.post_message("D_OWNER", "b")
    _drain_writes()
    sent_log.run_command(days=1, sender="cron:", as_json=True)
    listed = json.loads(capsys.readouterr().out)
    assert [(r["channel"], r["ts"]) for r in listed] == [("C1", ts)]
    sent_log.run_command(days=1, channel="D_OWNER")
    table = capsys.readouterr().out.splitlines()
    assert table[0].split()[:3] == ["time", "channel", "ts"]
    assert len(table) == 2 and "D_OWNER" in table[1]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links stand in for a junction")
def test_the_windows_sweep_stays_in_the_folder_its_pin_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from kiro_crew import platform_compat, platform_log_append

    expired = "posts-20200101.jsonl"
    homes = [tmp_path / "first", tmp_path / "second"]
    for home in homes:
        (home / "slack-posts").mkdir(parents=True)
        (home / "slack-posts" / expired).write_text("{}\n")
    link = tmp_path / "home"
    link.symlink_to(homes[0], target_is_directory=True)

    @contextmanager
    def pin_then_retarget(directory: Path) -> Any:
        # Windows pins with held handles and yields no descriptor; the data home's
        # link is retargeted while that pin is held.
        link.unlink()
        link.symlink_to(homes[1], target_is_directory=True)
        yield None

    monkeypatch.setattr(sent_log, "log_dir", lambda: link / "slack-posts")
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_log_append, "pinned_log_dir", pin_then_retarget)
    monkeypatch.setattr(sent_log, "_swept_on", None)
    assert sent_log.sweep_expired(date(2026, 12, 24)) == 1
    assert not (homes[0] / "slack-posts" / expired).exists()
    assert (homes[1] / "slack-posts" / expired).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")
def test_a_linked_day_file_or_folder_is_never_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"secret": "outside the log"}\n')
    sent_log.log_dir().mkdir(parents=True, exist_ok=True)
    sent_log.log_path().symlink_to(outside)
    assert sent_log.read_rows(1) == []
    sent_log.log_path().unlink()
    sent_log.log_dir().rmdir()
    sent_log.log_dir().symlink_to(tmp_path)
    with pytest.raises(SystemExit):
        sent_log.run_command(days=1, as_json=True)
    captured = capsys.readouterr()
    assert "outside the log" not in captured.out
    assert "cannot read" in captured.err


def _plant(text: bytes) -> None:
    sent_log.log_dir().mkdir(parents=True, exist_ok=True)
    sent_log.log_path().write_bytes(text)


def test_shaped_rows_come_back_as_known_short_strings() -> None:
    long = "y" * 5000
    _plant(
        b"\n".join(
            [
                b"[" * 100_000,  # deep enough to raise RecursionError in json
                b'["not", "a", "row"]',
                json.dumps({"ts": {"a": 1}, "channel": ["x"]}).encode(),  # no str ts: no post
                json.dumps({"ts": "1.1", "channel": 7, "extra": "x", "sender": long}).encode(),
                '{"ts": "2.2", "channel": "C1", "sender": "a\u2028b"}'.encode(),
                b'{"ts": "3.3", "channel": "C\xff"}',
                b"",
            ]
        )
    )
    rows = sent_log.read_rows(1)
    assert [r["ts"] for r in rows] == ["1.1", "2.2", "3.3"]
    assert rows[0] == {"ts": "1.1", "sender": "y" * sent_log._MAX_SENDER_CHARS}
    assert rows[1]["sender"] == "a\u2028b"
    assert rows[2]["channel"] == "C\ufffd"


def test_a_day_file_past_the_cap_is_read_up_to_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    line = b'{"ts": "1.1", "channel": "C1"}\n'
    monkeypatch.setattr(sent_log, "MAX_FILE_BYTES", len(line) * 3)
    _plant(line * 10)
    asked: list[Any] = []
    real_fdopen = os.fdopen

    class _Watched:
        def __init__(self, handle: Any) -> None:
            self._handle = handle

        def __enter__(self) -> "_Watched":
            return self

        def __exit__(self, *exc: object) -> None:
            self._handle.close()

        def fileno(self) -> int:
            return int(self._handle.fileno())

        def read(self, size: int = -1) -> bytes:
            data = bytes(self._handle.read(size))
            asked.append(len(data))
            return data

    def _fdopen(fd: int, mode: str) -> Any:
        return _Watched(real_fdopen(fd, mode))

    # On the module's own ``os`` binding only: the stdlib's ``os.fdopen`` stays
    # untouched for every other thread in the worker.
    monkeypatch.setattr(sent_log, "os", SimpleNamespace(**{**vars(os), "fdopen": _fdopen}))
    assert len(sent_log.read_rows(1)) == 3
    assert "is over" in capsys.readouterr().err
    # No more than the cap and one byte is ever read into memory.
    assert asked and sum(asked) <= len(line) * 3 + 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file kinds")
def test_a_fifo_or_hard_link_under_the_name_is_not_read(tmp_path: Path) -> None:
    sent_log.log_dir().mkdir(parents=True, exist_ok=True)
    os.mkfifo(sent_log.log_path())
    assert sent_log.read_rows(1) == []  # returns at once: no writer is waited for
    sent_log.log_path().unlink()
    other = tmp_path / "other.jsonl"
    other.write_text('{"ts": "9.9", "channel": "C9"}\n')
    os.link(other, sent_log.log_path())
    assert sent_log.read_rows(1) == []


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes; root reads anything"
)
def test_an_unreadable_day_file_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    _plant(b'{"ts": "1.1", "channel": "C1"}\n')
    os.chmod(sent_log.log_path(), 0)
    try:
        with pytest.raises(SystemExit):
            sent_log.run_command(days=1)
    finally:
        os.chmod(sent_log.log_path(), 0o600)
    assert "cannot read" in capsys.readouterr().err


def test_the_rows_held_are_capped_to_the_newest(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sent_log, "MAX_LISTED_ROWS", 3)
    _plant(b"".join(b'{"ts": "%d"}\n' % n for n in range(10)))
    assert [r["ts"] for r in sent_log.read_rows(1)] == ["7", "8", "9"]
    assert "10 matching posts" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_a_restart_or_exit_writes_the_rows_still_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import pre_exec_stops

    release = threading.Event()
    real_record = sent_log.record

    def _slow(*args: Any, **kwargs: Any) -> bool:
        release.wait(FALLBACK_TIMEOUT_SECS)
        return real_record(*args, **kwargs)

    monkeypatch.setattr(sent_log, "record", _slow)
    # Lift the exit drain's own bound, a fixed default argument, so a slow runner
    # cannot end the drain before the row it waits for is written; and mark its
    # entry, so the writer is released only once the exit path is inside it.
    real_drain = sent_log.drain_for_shutdown_async
    entered = asyncio.Event()

    async def _entered_drain(timeout: float = FALLBACK_TIMEOUT_SECS) -> bool:
        entered.set()
        return await real_drain(timeout)

    monkeypatch.setattr(sent_log, "drain_for_shutdown_async", _entered_drain)
    ts = await _client(_FakeSlack()).post_message("C1", "hi")
    assert sent_log._pending == 1
    # What the exit and restart paths await before an exec or os._exit.
    drain = asyncio.ensure_future(pre_exec_stops.drain_queued_writes(occasion="exit"))
    await asyncio.wait_for(entered.wait(), FALLBACK_TIMEOUT_SECS)
    assert not drain.done()
    release.set()
    await asyncio.wait_for(drain, FALLBACK_TIMEOUT_SECS)
    assert sent_log._pending == 0
    assert [r["ts"] for r in sent_log.read_rows(1)] == [ts]


@pytest.mark.asyncio
async def test_a_queued_row_keeps_nothing_of_the_posting_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    monkeypatch.setattr(sent_log, "record", lambda *_a, **_k: release.wait(FALLBACK_TIMEOUT_SECS))
    holder: ContextVar[object] = ContextVar("probe_run_objects")

    class _Run:
        """Stands in for what a cron run's context carries (its job and task)."""

    run = _Run()
    gone = weakref.ref(run)
    posting = copy_context()
    posting.run(holder.set, run)
    posting.run(sent_log.record_off_loop, "message", "C1", "1.0")
    del posting, run
    gc.collect()
    try:
        # The write is still queued behind the stalled writer, and the run it was
        # posted from has finished: nothing the run held may still be alive.
        assert sent_log._pending == 1
        assert gone() is None
    finally:
        release.set()
        _drain_writes()


@pytest.mark.asyncio
async def test_the_exit_drain_needs_no_teardown_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import executors, pre_exec_stops

    # Every teardown worker busy, as when blocked subprocess stops fill the pool.
    busy = ThreadPoolExecutor(max_workers=1)
    blocker = threading.Event()
    busy.submit(blocker.wait, FALLBACK_TIMEOUT_SECS)  # flake-ok: the held pool is the test
    monkeypatch.setattr(executors, "subprocess_executor", lambda: busy)
    monkeypatch.setattr(pre_exec_stops, "QUEUED_WRITE_DRAIN_DEADLINE_SECS", FALLBACK_TIMEOUT_SECS)
    real_bounded = pre_exec_stops._bounded_drain

    async def _others_done(drain: Callable[[], bool]) -> bool:
        # The other logs' drains are not under test; only a sent_log drain may run.
        if getattr(drain, "__module__", "") == sent_log.__name__:
            return await real_bounded(drain)
        return True

    monkeypatch.setattr(pre_exec_stops, "_bounded_drain", _others_done)
    try:
        assert sent_log._pending == 0
        await asyncio.wait_for(
            pre_exec_stops.drain_queued_writes(occasion="exit"),
            timeout=sent_log.SHUTDOWN_DRAIN_SECONDS * 2,
        )
    finally:
        blocker.set()
        busy.shutdown(wait=False)


@pytest.mark.asyncio
async def test_the_async_drain_answers_at_once_or_gives_up_at_its_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert sent_log._pending == 0
    assert await sent_log.drain_for_shutdown_async(timeout=0) is True
    # Held by hand rather than monkeypatched, so the count is back at zero before
    # the fixture's own drain check runs at teardown.
    sent_log._pending = 1
    try:
        with caplog.at_level("WARNING", logger=sent_log.logger.name):
            assert await sent_log.drain_for_shutdown_async(timeout=0) is False
    finally:
        sent_log._pending = 0
    assert "1 row(s) were not written before exit" in caplog.text


def test_the_shutdown_drain_gives_up_at_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sent_log, "_pending", 1)
    assert sent_log.drain_for_shutdown(timeout=0) is False
    monkeypatch.setattr(sent_log, "_pending", 0)
    assert sent_log.drain_for_shutdown(timeout=0) is True


def test_the_filters_apply_before_the_cap(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sent_log, "MAX_LISTED_ROWS", 3)
    wanted = b'{"ts": "1.0", "channel": "C9", "sender": "cron:quiet"}\n'
    noise = b"".join(
        b'{"ts": "2.%d", "channel": "C1", "sender": "cron:noisy"}\n' % n for n in range(10)
    )
    _plant(wanted + noise)
    assert [r["ts"] for r in sent_log.read_rows(1, sender="cron:quiet")] == ["1.0"]
    assert [r["ts"] for r in sent_log.read_rows(1, channel="C9")] == ["1.0"]
    sent_log.run_command(days=1, sender="cron:quiet", as_json=True)
    assert [r["ts"] for r in json.loads(capsys.readouterr().out)] == ["1.0"]


def test_a_queued_row_keeps_the_time_slack_accepted_it(monkeypatch: pytest.MonkeyPatch) -> None:
    accepted = datetime(2026, 12, 24, 23, 59, 59, tzinfo=timezone.utc)
    later = accepted + timedelta(seconds=5)
    assert sent_log.record("message", "C1", "1.1", at=accepted)
    monkeypatch.setattr(sent_log, "_now", lambda: later)
    assert sent_log.record("message", "C1", "1.2")
    stamps = {r["ts"]: r["time"] for r in sent_log.read_rows(2, today=later.date())}
    assert stamps == {"1.1": accepted.isoformat(), "1.2": later.isoformat()}
    assert sent_log.log_path(accepted.date()).exists()


@pytest.mark.asyncio
async def test_record_off_loop_times_the_row_before_it_queues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accepted = datetime(2026, 12, 24, 23, 59, 59, tzinfo=timezone.utc)
    seen: list[Any] = []
    monkeypatch.setattr(sent_log, "_now", lambda: accepted)

    def _record(*_args: Any, at: Any = None, **_kwargs: Any) -> bool:
        seen.append(at)
        return True

    monkeypatch.setattr(sent_log, "record", _record)
    sent_log.record_off_loop("message", "C1", "1.1")
    # The clock moves on before the writer runs; the row keeps the queued time.
    monkeypatch.setattr(sent_log, "_now", lambda: accepted + timedelta(seconds=5))
    _drain_writes()
    await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
    assert seen == [accepted]


def test_days_is_clamped_to_the_retention_window() -> None:
    _plant(b'{"ts": "1.1", "channel": "C1"}\n')
    assert len(sent_log.read_rows(10**9)) == 1
    assert len(sent_log.read_rows(0)) == 1


def test_the_empty_message_names_the_window_actually_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent_log.run_command(days=365)
    window = sent_log.RETENTION_DAYS + 1
    assert capsys.readouterr().out.strip() == (
        f"No Slack posts recorded in the last {window} days."
    )


def test_the_start_path_loads_neither_the_record_nor_its_file_append_code() -> None:
    # One child for both checks: the dashboard files facade, on the gateway's start
    # path, must not load the record, and importing the record itself must not
    # load the file-append code it uses only once a post is recorded or listed.
    probe = (
        "import sys, kiro_crew.dashboard.handlers.files; "
        "print('kiro_crew.slack.sent_log' in sys.modules); "
        "append = ('kiro_crew.platform_log_append', 'kiro_crew.bounded_read', "
        "'kiro_crew.pinned_fs'); "
        "before = {m for m in append if m in sys.modules}; "
        "import kiro_crew.slack.sent_log; "
        "print(sorted(m for m in append if m in sys.modules and m not in before))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        cwd=Path(__file__).resolve().parent,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "[]"]


def test_the_table_shows_a_forged_control_character_as_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent_log.append(
        sent_log.build_row("message", "C1", "1.1", sender="x\x1b]0;owned\x07\nfake\trow")
    )
    sent_log.run_command(days=1)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert "\x1b" not in lines[1] and "\x07" not in lines[1] and "\t" not in lines[1]
    assert "\\x0afake\\x09row" in lines[1]


@pytest.mark.asyncio
async def test_a_stalled_write_does_not_hold_the_post(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    released: list[bool] = []

    def _stalled(*_args: Any, **_kwargs: Any) -> bool:
        released.append(release.wait(FALLBACK_TIMEOUT_SECS))
        return False

    monkeypatch.setattr(sent_log, "record", _stalled)
    try:
        # The post returns while the write is still parked; a hang fails by name.
        ts = await asyncio.wait_for(
            _client(_FakeSlack()).post_message("C1", "hi"), FALLBACK_TIMEOUT_SECS
        )
    finally:
        release.set()
        # Drained on every exit path, so no write outlives this test's data home.
        await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
    assert ts
    # The write was let go by the release, not by its own wait running out.
    assert released == [True]


@pytest.mark.asyncio
async def test_a_write_still_queued_after_the_post_returns_is_written_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    busy = threading.Event()
    # The record's one thread is taken, so the row's write waits in its queue.
    blocker = loop.run_in_executor(  # flake-ok: the parked worker is the queue the test needs; set in the finally below
        sent_log._write_pool(), busy.wait, FALLBACK_TIMEOUT_SECS
    )
    try:
        ts = await _client(_FakeSlack()).post_message("C1", "hi")
        # Read without the drain: the queue is parked behind the blocker.
        assert sent_log.read_rows(1) == []
    finally:
        busy.set()
        # Drained on every exit path, so no write outlives this test's data home.
        released = await blocker
        await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
    # The worker was let go by the release, not by its own wait running out.
    assert released is True
    assert [r["ts"] for r in _rows()] == [ts]


@pytest.mark.asyncio
async def test_stalled_writes_are_capped_and_leave_the_shared_executor_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    started: list[str] = []

    def _stalled(kind: str, *_args: Any, **_kwargs: Any) -> bool:
        started.append(kind)
        return release.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(sent_log, "record", _stalled)
    monkeypatch.setattr(sent_log, "MAX_PENDING_WRITES", 3)
    try:
        for _ in range(5):
            sent_log.record_off_loop("message", "C1", "1.0")
        # Three held (one running, two queued), two dropped, all on the record's thread.
        assert sent_log._pending == 3
        await async_wait_until(lambda: started == ["message"], describe=lambda: started)
        # The default executor that DNS and to_thread callers share still runs work.
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), FALLBACK_TIMEOUT_SECS)
    finally:
        release.set()
        await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
    assert started == ["message"] * 3
    # Its submit takes no process-wide lock, and a stuck write never holds up exit.
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    pool = sent_log._write_pool()
    assert isinstance(pool, EnqueueOnlyThreadPoolExecutor)
    assert pool._join_at_exit is False


def test_the_rows_a_stall_dropped_are_counted_once_it_clears(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    release = threading.Event()
    monkeypatch.setattr(sent_log, "record", lambda *_a, **_k: release.wait(FALLBACK_TIMEOUT_SECS))
    monkeypatch.setattr(sent_log, "MAX_PENDING_WRITES", 3)
    # Seven posts at a cap of three drop four, a count no other test's stall
    # produces, so a summary another test's writer logs late is never counted here.
    summary = "4 posts were not recorded while"
    with caplog.at_level("WARNING", logger=sent_log.logger.name):
        try:
            for _ in range(7):
                sent_log.record_off_loop("message", "C1", "1.0")
            assert summary not in caplog.text
        finally:
            release.set()
            _drain_writes()
        _wait_for_the_writer()
        assert caplog.text.count(summary) == 1
        # The count starts over: a later post that is written reports nothing more.
        sent_log.record_off_loop("message", "C1", "1.0")
        _drain_writes()
        _wait_for_the_writer()
    assert caplog.text.count(summary) == 1


def test_a_backlog_that_only_shrinks_logs_nothing_until_it_drains(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    writes = threading.Semaphore(0)
    monkeypatch.setattr(
        sent_log, "record", lambda *_a, **_k: writes.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    )
    monkeypatch.setattr(sent_log, "MAX_PENDING_WRITES", 3)
    # Eight posts at a cap of three drop five; after one write finishes, two more
    # posts take the freed slot and drop a sixth. Counts no other test produces.
    with caplog.at_level("WARNING", logger=sent_log.logger.name):
        try:
            for _ in range(8):
                sent_log.record_off_loop("message", "C1", "1.0")
            writes.release()
            wait_until(lambda: sent_log._pending == 2, describe=lambda: sent_log._pending)
            for _ in range(2):
                sent_log.record_off_loop("message", "C1", "1.0")
        finally:
            writes.release(16)
            _drain_writes()
        _wait_for_the_writer()
    assert "5 posts were not recorded while" not in caplog.text
    assert caplog.text.count("6 posts were not recorded while") == 1


def test_a_row_that_cannot_be_built_takes_no_slot_and_does_not_fail_the_post(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sent_log, "MAX_PENDING_WRITES", 1)
    raised: Exception | None = None
    try:
        with caplog.at_level("WARNING", logger=sent_log.logger.name):
            sent_log.record_off_loop("message", 123, "1.0")  # type: ignore[arg-type]
    except Exception as exc:
        raised = exc
    finally:
        # A slot the post kept is handed back here, so it cannot hold every later
        # test's drain until its bound.
        leaked = sent_log._pending
        sent_log._pending = 0
    assert raised is None
    assert leaked == 0
    assert "could not build a message post's row" in caplog.text
    # The one slot is still free for the next post.
    sent_log.record_off_loop("message", "C1", "1712793600.000001")
    assert [r["ts"] for r in _rows()] == ["1712793600.000001"]


@pytest.mark.asyncio
async def test_a_post_to_a_user_id_records_the_dm_slack_answered_with() -> None:
    client = _client(_FakeSlack())
    ts = await client.post_message("U123", "hi")
    blocks_ts = await client.post_blocks("U123", [{"type": "divider"}], "hi")
    assert [(r["channel"], r["ts"]) for r in _rows()] == [("D123", ts), ("D123", blocks_ts)]


@pytest.mark.asyncio
async def test_a_drain_waits_for_a_row_whose_writer_is_still_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_build = sent_log._write_pool
    suite_pool = sent_log._pool
    release = threading.Event()

    def _slow_build() -> Any:
        release.wait(FALLBACK_TIMEOUT_SECS)
        return real_build()

    monkeypatch.setattr(sent_log, "_pool", None)
    monkeypatch.setattr(sent_log, "_write_pool", _slow_build)
    try:
        ts = await _client(_FakeSlack()).post_message("C1", "hi")
        threading.Timer(0, release.set).start()
        # The wait every test's teardown makes: the row has no writer yet.
        assert [r["ts"] for r in _rows()] == [ts]
    finally:
        release.set()
        built, sent_log._pool = sent_log._pool, suite_pool
        if built is not None and built is not suite_pool:
            built.shutdown(wait=True)


@pytest.mark.asyncio
async def test_a_queued_writer_build_keeps_nothing_of_the_posting_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import executors

    suite_pool = sent_log._pool
    # Every teardown worker busy, so the first post's writer build waits in its queue.
    busy = ThreadPoolExecutor(max_workers=1)
    blocker = threading.Event()
    busy.submit(blocker.wait, FALLBACK_TIMEOUT_SECS)  # flake-ok: the held pool is the test
    monkeypatch.setattr(executors, "subprocess_executor", lambda: busy)
    monkeypatch.setattr(sent_log, "_pool", None)
    holder: ContextVar[object] = ContextVar("probe_run_objects")

    class _Run:
        """Stands in for what a cron run's context carries (its job and task)."""

    run = _Run()
    gone = weakref.ref(run)
    posting = copy_context()
    posting.run(holder.set, run)
    posting.run(sent_log.record_off_loop, "message", "C1", "1.0")
    del posting, run
    gc.collect()
    try:
        assert sent_log._pending == 1
        assert gone() is None
    finally:
        blocker.set()
        busy.shutdown(wait=True)
        _drain_writes()
        built, sent_log._pool = sent_log._pool, suite_pool
        if built is not None and built is not suite_pool:
            built.shutdown(wait=True)


@pytest.mark.asyncio
async def test_the_first_posts_are_written_in_the_order_slack_accepted_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_build = sent_log._write_pool
    suite_pool = sent_log._pool
    published = threading.Event()
    release = threading.Event()

    def _build() -> Any:
        # The pool is visible to the next post before the build queues its own row.
        pool = real_build()
        published.set()
        release.wait(FALLBACK_TIMEOUT_SECS)
        return pool

    monkeypatch.setattr(sent_log, "_pool", None)
    monkeypatch.setattr(sent_log, "_write_pool", _build)
    try:
        sent_log.record_off_loop("message", "C1", "1.1")
        await async_wait_until(published.is_set, describe=lambda: "the build never ran")
        sent_log.record_off_loop("message", "C1", "1.2")
        release.set()
        await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
        assert [r["ts"] for r in sent_log.read_rows(1)] == ["1.1", "1.2"]
    finally:
        release.set()
        built, sent_log._pool = sent_log._pool, suite_pool
        if built is not None and built is not suite_pool:
            built.shutdown(wait=True)


@pytest.mark.asyncio
async def test_a_stop_after_slack_accepts_the_post_still_returns_its_ts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    started = threading.Event()

    def _stalled(*_args: Any, **_kwargs: Any) -> bool:
        started.set()
        return release.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(sent_log, "record", _stalled)
    try:
        post = asyncio.ensure_future(_client(_FakeSlack()).post_message("C1", "hi"))
        # Slack accepted the post once its row's write has started.
        await async_wait_until(started.is_set, describe=lambda: "row write never started")
        post.cancel()
        ts = await post
    finally:
        release.set()
        await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
    assert ts


@pytest.mark.asyncio
async def test_a_write_that_cannot_start_still_returns_the_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _refused() -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(sent_log, "_pool", None)
    monkeypatch.setattr(sent_log, "_write_pool", _refused)
    ts = await _client(_FakeSlack()).start_stream("C1", "1712790000.000001", initial_text="hi")
    assert ts
    await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)


@pytest.mark.asyncio
async def test_the_first_post_builds_the_writer_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_build = sent_log._write_pool
    suite_pool = sent_log._pool
    built_on: list[threading.Thread] = []

    def _build() -> Any:
        built_on.append(threading.current_thread())
        return real_build()

    monkeypatch.setattr(sent_log, "_pool", None)
    monkeypatch.setattr(sent_log, "_write_pool", _build)
    try:
        ts = await _client(_FakeSlack()).post_message("C1", "hi")
        await async_wait_until(lambda: sent_log._pending == 0, describe=lambda: sent_log._pending)
        assert built_on and built_on[0] is not threading.current_thread()
        # Not on the default executor, which a saturated gateway can hold.
        assert built_on[0].name.startswith("mc-subproc"), built_on[0].name
        assert [r["ts"] for r in sent_log.read_rows(1)] == [ts]
    finally:
        # The suite's pool goes back before this test's one stops, so the per-test
        # drain never meets a pool already shut down.
        built, sent_log._pool = sent_log._pool, suite_pool
        if built is not None and built is not suite_pool:
            built.shutdown(wait=True)


def test_a_row_written_across_midnight_lands_in_its_own_days_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = datetime(2026, 12, 24, 23, 59, 59, tzinfo=timezone.utc)
    row = sent_log.build_row("message", "C1", "1.1")
    monkeypatch.setattr(sent_log, "_now", lambda: before + timedelta(seconds=2))
    assert row["time"].startswith("2026-12-24")
    assert sent_log.append(row)
    assert sent_log.log_path(before.date()).exists()
    assert not sent_log.log_path(before.date() + timedelta(days=1)).exists()


@pytest.mark.asyncio
async def test_a_bot_channel_servers_relayed_post_is_recorded_under_the_bot(
    tmp_path: Path,
) -> None:
    import aiohttp

    from kiro_crew.channel_host.settings import BotSpec, ServerSpec
    from kiro_crew.channel_host.slack_relay import BotRelay

    class _Door:
        retry_handlers: list[Any] = []

        async def api_call(self, method: str, *, json: Any = None, data: Any = None) -> Any:
            # Slack's answer names the conversation it posted into.
            return SimpleNamespace(
                data={"ok": True, "ts": "9.9", "channel": "C0ANSWER"}, headers={}
            )

    spec = ServerSpec(
        "slack-momo",
        (sys.executable, "-P", "-m", "kirocrew_channel_slack"),
        {"CHANNEL_REAL": "1"},
        "slack-momo",
        (BotSpec("momo", "dashboard:momo", ("U0OWNER",), allow_conversations=("C0MOMO",)),),
        "slack",
    )
    relay = BotRelay([spec], tmp_path, client=lambda: _Door())
    await relay.start()
    try:
        auth = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            for method, body in (
                ("chat.postMessage", {"channel": "C0MOMO", "text": _SECRET_TEXT}),
                ("chat.update", {"channel": "C0MOMO", "ts": "9.9", "text": "edited"}),
                ("chat.startStream", {"channel": "C0MOMO", "thread_ts": "9.9"}),
            ):
                async with http.post(relay.url + method, json=body, headers=auth) as r:
                    assert (await r.json())["ok"] is True
    finally:
        await relay.stop()
    assert [(r["kind"], r["channel"], r["ts"], r["thread_ts"], r["sender"]) for r in _rows()] == [
        ("message", "C0ANSWER", "9.9", "", "bot:slack-momo"),
        ("stream", "C0ANSWER", "9.9", "9.9", "bot:slack-momo"),
    ]
    assert b"quarterly" not in _log_bytes()


# ── The route: what a script cron's notify() and the send_message tool reach ──


def _state(slack: RealSlackClient) -> MagicMock:
    state = MagicMock()
    state.slack_client = slack
    state.owner_id = "U_OWNER"
    state.get_slot = lambda name: SimpleNamespace(key=name)
    return state


def _app(state: MagicMock) -> web.Application:
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state
    return app


@pytest.fixture
def quiet_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield


@pytest.fixture
def attested():
    """The transport attests the declared key, as the peer check or session token does."""
    with patch("kiro_crew.member_memory_auth.session_key_is_attested", return_value=True):
        yield


@pytest.mark.asyncio
async def test_an_unattested_sender_is_recorded_as_unknown(quiet_sel) -> None:
    web_api = _FakeSlack()
    async with TestClient(TestServer(_app(_state(_client(web_api))))) as http:
        # A key the transport does not attest is the caller's own word.
        resp = await http.post(
            "/api/send-message",
            json={"text": "status", "session": "slack"},
            headers={"X-Session-Key": "dashboard:chat-7-1"},
        )
        assert resp.status == 200
    assert [r["sender"] for r in _rows()] == [""]


@pytest.mark.asyncio
async def test_a_script_crons_notify_is_recorded_under_its_job(quiet_sel, attested) -> None:
    web_api = _FakeSlack()
    async with TestClient(TestServer(_app(_state(_client(web_api))))) as http:
        # What ScriptContext.notify() sends: its attested cron key, here a stateless
        # run's, which the record names after the job.
        resp = await http.post(
            "/api/send-message",
            json={"text": _SECRET_TEXT, "caller_session": "cron:abc123:run7"},
            headers={"X-Session-Key": "cron:abc123:run7"},
        )
        assert resp.status == 200
        data = await resp.json()
    rows = _rows()
    assert len(rows) == 1
    assert (rows[0]["channel"], rows[0]["ts"], rows[0]["sender"]) == (
        "D_OWNER",
        data["ts"],
        "cron:abc123",
    )
    assert b"quarterly" not in _log_bytes()


@pytest.mark.asyncio
async def test_a_send_message_call_is_recorded_under_its_session(quiet_sel, attested) -> None:
    web_api = _FakeSlack()
    async with TestClient(TestServer(_app(_state(_client(web_api))))) as http:
        resp = await http.post(
            "/api/send-message",
            json={"text": "status", "session": "slack"},
            headers={"X-Session-Key": "dashboard:chat-7-1"},
        )
        assert resp.status == 200
        data = await resp.json()
    assert [(r["ts"], r["sender"]) for r in _rows()] == [(data["ts"], "dashboard:chat-7-1")]


@pytest.mark.asyncio
async def test_a_file_send_upload_is_recorded_under_its_session(tmp_path: Path, attested) -> None:
    from kiro_crew.dashboard import upload_destination
    from kiro_crew.dashboard.handlers.files import api_slack_upload_file

    outbox = tmp_path / "outbox"
    outbox.mkdir()
    (outbox / "report.txt").write_text("hello world", encoding="utf-8")
    state = MagicMock()
    state.slack_client = _client(_FakeSlack())
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/slack/upload-file", api_slack_upload_file)
    target = upload_destination.SlackTarget(channel="C1", thread_ts="1712790000.000001")
    with (
        patch("kiro_crew.config.loader.outbox_dir", return_value=outbox),
        patch("kiro_crew.config.loader.workspace_root", return_value=tmp_path),
        patch.object(upload_destination, "resolve_slack", AsyncMock(return_value=target)),
    ):
        async with TestClient(TestServer(app)) as http:
            resp = await http.post(
                "/api/slack/upload-file",
                json={"file_path": str(outbox / "report.txt"), "filename": "report.txt"},
                headers={"X-Session-Key": "dashboard:chat-7-1"},
            )
            assert resp.status == 200, await resp.text()
    assert [(r["kind"], r["file"], r["thread_ts"], r["sender"]) for r in _rows()] == [
        ("file", "F0123", "1712790000.000001", "dashboard:chat-7-1")
    ]


@pytest.mark.asyncio
async def test_a_send_slack_refuses_records_nothing(quiet_sel) -> None:
    async with TestClient(TestServer(_app(_state(_client(_FakeSlack(fail=True)))))) as http:
        await http.post("/api/send-message", json={"text": "hi", "caller_session": "cron:abc123"})
    assert _rows() == []
    assert not Path(sent_log.log_path()).exists() or _log_bytes() == b""


def test_a_post_is_dated_by_its_slack_ts_not_by_when_its_answer_arrived(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = datetime(2026, 12, 24, 23, 59, 59, tzinfo=timezone.utc)
    answered = posted + timedelta(seconds=2)
    ts = f"{posted.timestamp():.6f}"
    monkeypatch.setattr(sent_log, "_now", lambda: answered)
    sent_log.record_off_loop("message", "C1", ts)
    sent_log.record_off_loop("file", "C1", "", file_id="F1")
    # A ts far from the local clock does not date its row.
    sent_log.record_off_loop("message", "C1", "1.1")
    _drain_writes()
    assert [r["ts"] for r in sent_log.read_rows(1, today=posted.date())] == [ts]
    later = sent_log.read_rows(1, today=answered.date())
    assert [(r["ts"], r.get("file")) for r in later] == [("1.1", None), ("", "F1")]


def test_posts_whose_answers_arrived_out_of_order_list_in_ts_order() -> None:
    first, second = "1798113600.000100", "1798113600.000200"
    _plant(
        b"".join(
            b'{"time": "2026-12-24T12:00:00+00:00", "ts": "%s", "channel": "C1"}\n' % ts.encode()
            for ts in (second, first)
        )
    )
    assert [r["ts"] for r in sent_log.read_rows(1)] == [first, second]


def test_one_file_the_sweep_cannot_delete_does_not_stop_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sent_log, "_swept_on", None)
    today = date(2026, 12, 24)
    sent_log.log_dir().mkdir(parents=True, exist_ok=True)
    expired = [
        sent_log.log_path(today - timedelta(days=sent_log.RETENTION_DAYS + n)) for n in (1, 2)
    ]
    for path in expired:
        path.write_text("{}\n")
    refused: list[str] = []

    def held_open_once(path: Any, *args: Any, **kwargs: Any) -> None:
        # The first file is held open without delete sharing, as on Windows.
        if not refused:
            refused.append(os.fsdecode(path))
            raise PermissionError(13, "in use by another process")
        os.unlink(path, *args, **kwargs)

    # Only the sweep sees the stub: every other caller keeps the real os.unlink.
    monkeypatch.setattr(sent_log, "os", SimpleNamespace(**{**vars(os), "unlink": held_open_once}))
    assert sent_log.sweep_expired(today) == 1
    assert sorted(p.name for p in expired if p.exists()) == [Path(refused[0]).name]


def test_a_folder_under_a_day_files_name_is_skipped(capsys: pytest.CaptureFixture[str]) -> None:
    yesterday = sent_log._now().date() - timedelta(days=1)
    sent_log.log_dir().mkdir(parents=True, exist_ok=True)
    sent_log.log_path(yesterday).write_text('{"ts": "1.1", "channel": "C1"}\n')
    sent_log.log_path().mkdir()
    sent_log.run_command(days=2, as_json=True)
    assert [r["ts"] for r in json.loads(capsys.readouterr().out)] == ["1.1"]


def test_the_full_day_file_warning_names_only_the_row_it_skipped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert sent_log.record("message", "C1", "1.1")
    monkeypatch.setattr(sent_log, "MAX_FILE_BYTES", sent_log.log_path().stat().st_size + 10)
    with caplog.at_level("WARNING", logger=sent_log.logger.name):
        assert not sent_log.record("message", "C1", "1.2")
    assert "not recorded because its row would take" in caplog.text
    assert "later posts" not in caplog.text


def test_a_filter_that_matches_nothing_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    _plant(b'{"ts": "1.1", "channel": "C1", "sender": "cron:a"}\n')
    sent_log.run_command(days=1, channel="C2")
    assert capsys.readouterr().out.strip() == "No matching Slack posts in the last 1 day."
    sent_log.run_command(days=1, sender="cron:b")
    assert capsys.readouterr().out.strip() == "No matching Slack posts in the last 1 day."


def test_two_dashboard_sessions_never_share_a_sender() -> None:
    from kiro_crew.dashboard.slot_buffers import MAX_SLOT_KEY_CHARS

    longest = len("dashboard:") + MAX_SLOT_KEY_CHARS
    assert sent_log._MAX_SENDER_CHARS == longest
    stem = "dashboard:chat-1-" + "7" * (longest - len("dashboard:chat-1-") - 1)
    keys = [stem + "a", stem + "b"]
    for n, key in enumerate(keys):
        with sent_log.posted_by(key):
            assert sent_log.record("message", "C1", f"1.{n}")
    assert [r["sender"] for r in sent_log.read_rows(1)] == keys
