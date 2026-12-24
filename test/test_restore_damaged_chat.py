"""One chat whose transcript cannot be read does not stop the recent-session restore:
both drivers skip it with a warning naming its key and file, and write nothing to it."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import transcript_count
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import chat_trust_restart
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog
from kiro_crew.history_metadata_line import METADATA_LINE_TRANSIENT
from kiro_crew.log_redaction import install_log_redaction, uninstall_log_redaction

GOOD = [f"chat-{n}-177000000{n}" for n in (1, 2, 3, 5)]
BAD = "chat-4-1770000004"
BAD_KEY = f"dashboard_{BAD}"
ROW_TEXT = "private-row"
#: The time of the damaged chat's first row in the first-row-time case; no other row has it.
FIRST_ROW_TS = "2026-03-23T09:59:59+00:00"
LOGGER = "kiro_crew.dashboard.chat_persistence"
#: The keys whose prefetch came back, in the first-row-time case.
PREFETCHED: list[str] = []
Damage = Callable[[Path, pytest.MonkeyPatch], None]


def _write(base: Path, name: str, rows: int = 40, text: str = "message", **meta: object) -> Path:
    head = {"_type": "metadata", "title": name, "tab_id": f"tab-{name}", "folder_id": "f1"}
    head.update({"created_at": "2026-03-23T10:00:00+00:00"} | meta)
    lines = [json.dumps({k: v for k, v in head.items() if v is not None})]
    for i in range(rows):
        ts = f"2026-03-23T10:{i // 60:02d}:{i % 60:02d}+00:00"
        role = "user" if i % 2 == 0 else "assistant"
        lines.append(json.dumps({"role": role, "content": f"{text} {i}", "ts": ts}))
    path = base / f"dashboard_{name}.jsonl"
    path.write_bytes(("\n".join(lines) + "\n").encode())
    return path


def _make_state(base: Path, monkeypatch: pytest.MonkeyPatch) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: base)
    monkeypatch.setattr(cp, "live_loop_slot_keys", lambda: set())
    for name in GOOD:
        _write(base, name)
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.remove = AsyncMock()
    return DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=base),
    )


def _skip_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER and BAD_KEY in r.getMessage()]


async def _restore(state: DashboardState, driver: str) -> int:
    if driver == "async":
        return await cp.restore_recent_sessions_async(state, window_minutes=0, folders_only=True)
    return cp.restore_recent_sessions(state, window_minutes=0, folders_only=True)


def _bad_byte(row: int) -> Damage:
    def damage(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        old = f'{ROW_TEXT} {row}"'.encode()
        assert old in path.read_bytes()
        path.write_bytes(path.read_bytes().replace(old, old.replace(b" ", b" \xff"), 1))

    return damage


def _bad_first_line(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path.write_bytes(path.read_bytes().replace(b'"title": "', b'"title": "\xff', 1))


def _first_line_read_error(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every read of the first line fails with an error that may pass (a lock, an I/O error)."""
    real = ConversationLog._read_metadata_state

    def state(log: ConversationLog, key: str) -> tuple[dict, str]:
        return ({}, METADATA_LINE_TRANSIENT) if key == BAD_KEY else real(log, key)

    monkeypatch.setattr(ConversationLog, "_read_metadata_state", state)


def _overwrite(data: bytes) -> Damage:
    return lambda path, monkeypatch: path.write_bytes(data)


def _read_raises(error: BaseException) -> Damage:

    def damage(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        real = cp._prefetch_recent_session

        def read(conv_log: ConversationLog, key: str, *args: object, **kwargs: object):
            if key == BAD_KEY:
                raise error
            return real(conv_log, key, *args, **kwargs)

        monkeypatch.setattr(cp, "_prefetch_recent_session", read)

    return damage


def _first_row_time_raises(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = b'"ts": "2026-03-23T10:00:00+00:00"'
    assert old in path.read_bytes()
    path.write_bytes(path.read_bytes().replace(old, f'"ts": "{FIRST_ROW_TS}"'.encode(), 1))
    real = transcript_count.message_row

    def message_row(line: str) -> dict | None:
        if FIRST_ROW_TS in line:
            raise RuntimeError("first row")
        return real(line)

    monkeypatch.setattr(transcript_count, "message_row", message_row)
    read = cp._prefetch_recent_session

    def prefetch(conv_log: ConversationLog, key: str, *args: object, **kwargs: object):
        answer = read(conv_log, key, *args, **kwargs)
        PREFETCHED.append(key)
        return answer

    monkeypatch.setattr(cp, "_prefetch_recent_session", prefetch)


DECODE_ERROR = r"'utf-8' codec can't decode byte 0xff in position \d+: invalid start byte"
# (rows, metadata, damage, what the warning says of the error). A person's own chat
# under 100 rows and a chat whose whole window is read take different reads in the
# async driver. An error that is neither a decode nor an I/O error may quote a row
# in its text, so only its type is named.
CASES: dict[str, tuple[int, dict, Damage, str]] = {
    "own-chat-bad-byte": (40, {}, _bad_byte(4), DECODE_ERROR),
    "own-chat-bad-byte-in-last-row": (40, {}, _bad_byte(39), DECODE_ERROR),
    "cron-chat-bad-byte": (300, {"origin": "cron"}, _bad_byte(4), DECODE_ERROR),
    "own-chat-bad-first-line": (40, {}, _bad_first_line, "its first line cannot be read"),
    "cron-chat-bad-first-line": (
        300,
        {"origin": "cron"},
        _bad_first_line,
        "its first line cannot be read",
    ),
    "read-raises-eio": (
        40,
        {},
        _read_raises(OSError(errno.EIO, "I/O error")),
        r"\[Errno 5\] I/O error",
    ),
    "error-quotes-a-row": (40, {}, _read_raises(ValueError(f"bad {ROW_TEXT} 4")), "ValueError"),
    # Only the async driver reads the first row's time before the build, and only
    # for a metadata line with no ``created_at``.
    "first-row-time-raises": (40, {"created_at": None}, _first_row_time_raises, "RuntimeError"),
    # No metadata for a plain reason (no error text): nothing to build from, no damage.
    "empty-file": (40, {}, _overwrite(b""), ""),
    "blank-lines": (40, {}, _overwrite(b"\n\n"), ""),
    # Not damage either: main reads it as no metadata, and so does this.
    "first-line-read-error": (40, {}, _first_line_read_error, ""),
    "rows-with-no-metadata-line": (40, {}, _overwrite(b'{"role": "user", "content": "m"}\n'), ""),
}


# The sync driver has no first-row-time read of its own.
RUNS = [
    (c, d) for c in CASES for d in ("async", "sync") if (c, d) != ("first-row-time-raises", "sync")
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("case", "driver"), RUNS, ids=[f"{c}-{d}" for c, d in RUNS])
async def test_one_damaged_chat_is_skipped_and_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
    driver: str,
) -> None:
    state = _make_state(tmp_path, monkeypatch)
    rows, meta, damage, error_text = CASES[case]
    path = _write(tmp_path, BAD, rows, ROW_TEXT, **meta)
    damage(path, monkeypatch)
    before = path.read_bytes()

    PREFETCHED.clear()
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert await _restore(state, driver) == len(GOOD)

    assert [name for name in GOOD if name not in state._slots] == []
    assert BAD not in state._slots
    assert path.read_bytes() == before, "the skipped chat's transcript was written"
    assert state.restoring_open_slots is False
    if not error_text:
        assert _skip_records(caplog) == []
        assert BAD not in getattr(state, chat_trust_restart._SKIPPED_ATTR, ())
        return
    (record,) = _skip_records(caplog)
    assert record.levelno == logging.WARNING and not record.exc_info and not record.exc_text
    assert record.args is not None and record.args[:2] == (BAD_KEY, str(path))
    assert re.search(rf"could not be read \({error_text}\)$", record.getMessage())
    assert ROW_TEXT not in record.getMessage()
    assert BAD in getattr(state, chat_trust_restart._SKIPPED_ATTR)
    if case == "first-row-time-raises":
        assert BAD_KEY in PREFETCHED


@pytest.mark.asyncio
@pytest.mark.parametrize(("damaged", "driver"), [(3, "async"), (300, "async"), (300, "sync")])
async def test_chats_skipped_past_the_count_are_named_in_one_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    damaged: int,
    driver: str,
) -> None:
    state = _make_state(tmp_path, monkeypatch)
    for n in range(damaged):
        (tmp_path / f"dashboard_chat-9-{n:03d}.jsonl").write_bytes(b"\xff\n")

    with caplog.at_level(logging.WARNING, logger=chat_trust_restart.logger.name):
        assert await _restore(state, driver) == len(GOOD)
        await chat_trust_restart.restore_or_report(state, ())

    left = max(0, damaged - chat_trust_restart._SKIPPED_CAP)
    warned = [r.args for r in caplog.records if "keep no entry" in r.getMessage()]
    assert warned == ([(left,)] if left else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("driver", ["async", "sync"])
@pytest.mark.parametrize("swap", ["healthy-to-damaged", "damaged-to-healthy"])
async def test_a_file_swapped_between_two_reads_of_its_first_line_gives_one_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    swap: str,
    driver: str,
) -> None:
    """A sync tool swaps the file for a damaged copy, or a damaged file for a healthy one,
    right after the prefetch's read of its first line. That one read decides: no later read
    of the line may answer "nothing to build" and leave the chat out in silence."""
    state = _make_state(tmp_path, monkeypatch)
    path = _write(tmp_path, BAD, text=ROW_TEXT)
    good = path.read_bytes()
    if swap == "damaged-to-healthy":
        _bad_first_line(path, monkeypatch)
    log = state.conversation_log
    real = log._read_metadata_state  # every read of a first line goes through this
    prefetch = cp._prefetch_recent_session
    reading: list[str] = []  # the chat whose prefetch runs; "swapped" once the swap is done

    def read(conv_log: ConversationLog, key: str, *args: object, **kwargs: object):
        reading[:] = [key] if "swapped" not in reading else reading
        return prefetch(conv_log, key, *args, **kwargs)

    def status(key: str) -> tuple[dict, str]:
        answer = real(key)
        if reading == [BAD_KEY] and key == BAD_KEY:
            reading.append("swapped")
            path.write_bytes(good) if swap == "damaged-to-healthy" else _bad_first_line(path, None)
        return answer

    monkeypatch.setattr(cp, "_prefetch_recent_session", read)
    monkeypatch.setattr(log, "_read_metadata_state", status)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        restored = await _restore(state, driver)

    assert "swapped" in reading, "the swap did not happen"
    # Damaged at that read: skipped by name. Healthy at it: the sync driver reads every row
    # next, meets the damaged line and skips the chat by name; the async one builds a row
    # from the tail, with the line as it was read.
    skipped = BAD in getattr(state, chat_trust_restart._SKIPPED_ATTR, ())
    assert skipped is (swap == "damaged-to-healthy" or driver == "sync")
    assert (BAD in state._slots) is not skipped
    assert (restored, len(_skip_records(caplog))) == (len(GOOD) + (not skipped), int(skipped))


class _Halt(BaseException):
    """Not an ``Exception``: what a stop of the process raises."""


@pytest.mark.asyncio
@pytest.mark.parametrize("driver", ["async", "sync"])
@pytest.mark.parametrize("error", [_Halt, asyncio.CancelledError])
async def test_a_stop_is_not_swallowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[BaseException],
    driver: str,
) -> None:
    state = _make_state(tmp_path, monkeypatch)
    _read_raises(error())(_write(tmp_path, BAD, text=ROW_TEXT), monkeypatch)

    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(error):
        await _restore(state, driver)

    assert _skip_records(caplog) == []
    assert state.restoring_open_slots is False


@pytest.mark.asyncio
@pytest.mark.parametrize("driver", ["async", "sync"])
async def test_the_warning_passes_the_log_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, driver: str
) -> None:
    """The path and the error text are masked by the gateway's log redaction, as the
    text of any other log line is."""
    secret = "vault-value-58299"
    base = tmp_path / secret
    base.mkdir()
    state = _make_state(base, monkeypatch)
    path = _write(base, BAD, text=ROW_TEXT)
    _read_raises(OSError(errno.EIO, f"{secret} is not readable"))(path, monkeypatch)

    install_log_redaction([secret])
    try:
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await _restore(state, driver)
    finally:
        uninstall_log_redaction()

    (message,) = [r.getMessage() for r in _skip_records(caplog)]
    assert secret not in message
    assert f"[REDACTED]{os.sep}{path.name}" in message
    assert "[REDACTED] is not readable" in message
