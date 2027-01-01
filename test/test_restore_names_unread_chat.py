"""A foldered or pinned chat whose read raises at restore is named in the default log,
once, by both recent-session drivers; a chat that reads, and a build that fails, log as before."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state as _booting_state
from test_chat_trust_restart_notice import KEY, _cfg, _new_process, home  # noqa: F401

from kiro_crew import transcript_count
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import await_until

GOOD = [f"chat-{n}-177000000{n}" for n in (1, 2, 3, 5)]
BAD = "chat-4-1770000004"
BAD_KEY = f"dashboard_{BAD}"
ROW_TEXT = "private-row"
LOGGER = "kiro_crew.dashboard.chat_persistence"
NAMED = "The start goes on without saved chat"
Damage = Callable[[Path, pytest.MonkeyPatch], None]


def _write(base: Path, name: str, text: str = "message", **meta: object) -> Path:
    head = {"_type": "metadata", "title": name, "tab_id": f"tab-{name}", "folder_id": "f1"}
    head.update({"created_at": "2026-03-23T10:00:00+00:00"} | meta)
    lines = [json.dumps({k: v for k, v in head.items() if v is not None})]
    for i in range(40):
        ts = f"2026-03-23T10:00:{i:02d}+00:00"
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


async def _restore(state: DashboardState, driver: str, *, recent: bool = False) -> int:
    """The foldered chats; with *recent*, also each chat of the last half hour."""
    window = {"window_minutes": 30 if recent else 0, "folders_only": not recent}
    if driver == "async":
        return await cp.restore_recent_sessions_async(state, **window)
    return cp.restore_recent_sessions(state, **window)


def _named(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER and r.getMessage().startswith(NAMED)]


def _bad_first_line(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path.write_bytes(path.read_bytes().replace(b'"title": "', b'"title": "\xff', 1))


def _bad_byte_in_a_row(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = f'{ROW_TEXT} 4"'.encode()
    path.write_bytes(path.read_bytes().replace(old, old.replace(b" ", b" \xff"), 1))


def _read_raises(error: Exception) -> Damage:
    def damage(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        real = cp._prefetch_recent_session

        def read(conv_log: ConversationLog, key: str, *args: object, **kwargs: object):
            if key == BAD_KEY:
                raise error
            return real(conv_log, key, *args, **kwargs)

        monkeypatch.setattr(cp, "_prefetch_recent_session", read)

    return damage


def _first_row_time_raises(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = transcript_count.message_row

    def message_row(line: str) -> dict | None:
        if f"{ROW_TEXT} 0" in line:
            raise RuntimeError(f"bad {ROW_TEXT} 0")
        return real(line)

    monkeypatch.setattr(transcript_count, "message_row", message_row)


def _build_raises(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = cp._apply_recent_session

    def apply(state: DashboardState, key: str, *args: object, **kwargs: object):
        if key == BAD_KEY:
            raise RuntimeError("the build failed")
        return real(state, key, *args, **kwargs)

    monkeypatch.setattr(cp, "_apply_recent_session", apply)


# (metadata, damage, the error type the line names; "" for a chat the line must not name,
# whether the chat is restored).
CASES: dict[str, tuple[dict, Damage, str, bool]] = {
    "read-raises-eio": ({}, _read_raises(OSError(errno.EIO, "I/O error")), "OSError", False),
    # Its text quotes a row: only the type is named.
    "error-quotes-a-row": ({}, _read_raises(ValueError(f"bad {ROW_TEXT} 4")), "ValueError", False),
    # With its first line gone nothing says the chat is in a folder: its age says to build it.
    "bad-first-line": ({}, _bad_first_line, "OSError", False),
    # Only the async driver reads the first row's time, for a line with no ``created_at``.
    "first-row-time-raises": ({"created_at": None}, _first_row_time_raises, "RuntimeError", False),
    # Not a read that raises: these log as before.
    "bad-byte-in-a-row": ({}, _bad_byte_in_a_row, "", True),
    "build-raises": ({}, _build_raises, "", False),
    "healthy": ({}, lambda path, monkeypatch: None, "", True),
}
RUNS = [
    (c, d) for c in CASES for d in ("async", "sync") if (c, d) != ("first-row-time-raises", "sync")
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("case", "driver"), RUNS, ids=[f"{c}-{d}" for c, d in RUNS])
async def test_a_chat_whose_read_raises_is_named_once_in_the_default_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
    driver: str,
) -> None:
    state = _make_state(tmp_path, monkeypatch)
    meta, damage, error_type, restored = CASES[case]
    path = _write(tmp_path, BAD, ROW_TEXT, **meta)
    damage(path, monkeypatch)
    before = path.read_bytes()

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        built = await _restore(state, driver, recent=case == "bad-first-line")

    assert built == len(GOOD) + restored
    assert [name for name in GOOD if name not in state._slots] == []
    assert (BAD in state._slots) is restored
    assert path.read_bytes() == before, "the chat's transcript was written"
    if not error_type:
        assert _named(caplog) == []
        return
    named = _named(caplog)
    assert len(named) == 1, "the chat is not named once at the default level"
    record = named[0]
    assert record.levelno == logging.WARNING and not record.exc_info and not record.exc_text
    assert record.args == (BAD, path.name, error_type)
    message = record.getMessage()
    assert str(tmp_path) not in message and ROW_TEXT not in message


@pytest.mark.asyncio
async def test_a_file_that_does_not_answer_keeps_its_own_line_and_gets_no_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    state = _make_state(tmp_path, monkeypatch)
    path = _write(tmp_path, BAD, ROW_TEXT)
    _read_raises(cp.NoAnswer("did not answer in time", str(path)))(path, monkeypatch)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert await _restore(state, "async") == len(GOOD)

    named = [record.getMessage() for record in _named(caplog)]
    assert len(named) == 1 and "could not be read" not in named[0]


@pytest.mark.asyncio
async def test_a_chat_the_open_tab_restore_told_of_gets_no_second_line(
    home: Path, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    """Through the function the start awaits: an open tab with a damaged first line is named
    by the open-tab restore, and the recent-session restore, which reads it again, adds none."""
    path = next(p for p in (home / "sessions").glob("*.jsonl") if KEY in p.name)
    path.write_bytes(path.read_bytes().replace(b"{", b"{\xff", 1))
    _new_process()
    state = _booting_state(home / "sessions")

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        restore = asyncio.ensure_future(srv._restore_dashboard_sessions(state, _cfg()))
        await await_until(restore, what="dashboard restore")

    assert state.get_slot(KEY) is None
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER and KEY in r.getMessage()]
    assert len(lines) == 1 and "metadata unreadable" in lines[0]
