"""A closed dashboard session a person replies to from a channel comes back to the main list."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import channel_slots, dashboard_session_reopen
from kiro_crew.dashboard.dashboard_session_reopen import channel_person_wrote_after

KEY = "dashboard:chat-7-1700000000"
NAME = "chat-7-1700000000"


@pytest.fixture
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    s = _make_state(tmp_path)
    s.sessions.channel_key_for_stem = lambda stem: ""
    return s


def _closed_session(state: Any, *later_rows: dict[str, Any]) -> None:
    log = state.conversation_log
    log.append(KEY, "user", "hello", source_user="dashboard")
    log.append(KEY, "assistant", "hi there")
    # Closed an hour before the rows below land.
    closed_at = time.time() - 3600  # flake-ok: rows are stamped live; an hour of margin
    log.update_metadata(KEY, {"closed": True, "closed_at": closed_at})
    for row in later_rows:
        log.append(KEY, row.get("role", "user"), "later", **row.get("kw", {}))


def _clock_at(instant: float) -> SimpleNamespace:
    """The ``time`` module with only ``time()`` pinned; every other name delegates."""
    fake = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    fake.time = lambda: instant
    return fake


@pytest.mark.asyncio
async def test_a_slack_reply_after_the_close_reopens_the_session(state: Any) -> None:
    await asyncio.to_thread(
        _closed_session, state, {"kw": {"source_user": "U0SLACK", "source_thread": KEY}}
    )

    await channel_slots.reconcile_channel_slots(state, 30)

    assert NAME in state._slots
    assert not state.conversation_log.get_metadata(KEY).get("closed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        {"kw": {"source_user": "autonudge"}},
        {"kw": {"source_user": "subagent"}},
        {"kw": {"source_user": "dashboard"}},
        {"kw": {}},
        {"role": "assistant", "kw": {"source_user": "U0SLACK"}},
    ],
    ids=["auto-nudge", "sub-agent", "dashboard", "cron-no-source", "assistant-row"],
)
async def test_automated_activity_leaves_the_session_closed(state: Any, row: dict) -> None:
    await asyncio.to_thread(_closed_session, state, row)

    await channel_slots.reconcile_channel_slots(state, 30)

    assert NAME not in state._slots
    assert state.conversation_log.get_metadata(KEY).get("closed") is True


def _count_reads(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    real = state.conversation_log.read_messages
    monkeypatch.setattr(
        state.conversation_log, "read_messages", lambda k: reads.append(k) or real(k)
    )
    return reads


@pytest.mark.asyncio
async def test_a_settled_judgement_is_not_reread(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "autonudge"}})
    later = time.time() + 10  # flake-ok: the file's own mtime, read live, is the base
    monkeypatch.setattr(dashboard_session_reopen, "time", _clock_at(later))
    reads = _count_reads(state, monkeypatch)

    await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30)
    await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30)

    assert len(reads) == 1


@pytest.mark.asyncio
async def test_a_judgement_inside_the_mtime_tick_is_made_again(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "autonudge"}})
    written = state.conversation_log.list_sessions_indexed()[0]["modified"]
    monkeypatch.setattr(dashboard_session_reopen, "time", _clock_at(written))
    reads = _count_reads(state, monkeypatch)

    await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30)
    await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30)

    assert len(reads) == 2


@pytest.mark.asyncio
async def test_a_reply_inside_the_close_mtime_tick_still_reopens(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "U0SLACK"}})
    log = state.conversation_log
    closed_at = log.get_metadata(KEY)["closed_at"]
    # A coarse file clock rounds the reply's mtime down to before the close.
    listing = [dict(s, modified=closed_at - 1) for s in log.list_sessions_indexed()]
    monkeypatch.setattr(log, "list_sessions_indexed", lambda *a, **k: listing)

    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 0) == 1


@pytest.mark.asyncio
async def test_a_refused_reopen_is_retried_without_a_new_write(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_handlers as resume

    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "U0SLACK"}})
    later = time.time() + 10  # flake-ok: the file's own mtime, read live, is the base
    monkeypatch.setattr(dashboard_session_reopen, "time", _clock_at(later))
    real = resume.resume_slot_from_history
    refused = SimpleNamespace(refusal="busy", slot=None)

    async def _refuse(*_args: Any, **_kwargs: Any) -> Any:
        return refused

    monkeypatch.setattr(resume, "resume_slot_from_history", _refuse)
    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30) == 0
    monkeypatch.setattr(resume, "resume_slot_from_history", real)
    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30) == 1
    assert NAME in state._slots


def test_every_literal_source_user_the_package_writes_is_known() -> None:
    import re
    from pathlib import Path

    import kiro_crew

    shape = re.compile(r"""source_user["']?\s*[:=]\s*["']([^"']+)["']""")
    root = Path(kiro_crew.__file__).parent
    written = {
        m.group(1)
        for path in root.rglob("*.py")
        for m in shape.finditer(path.read_text(encoding="utf-8"))
    }
    assert written and written <= dashboard_session_reopen._NOT_A_CHANNEL_PERSON


@pytest.mark.asyncio
async def test_a_close_without_an_instant_stands(state: Any) -> None:
    log = state.conversation_log
    await asyncio.to_thread(log.append, KEY, "user", "hello", source_user="U0SLACK")
    await asyncio.to_thread(log.update_metadata, KEY, {"closed": True})

    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 0) == 0
    assert NAME not in state._slots


@pytest.mark.asyncio
async def test_an_incognito_session_stays_closed(state: Any) -> None:
    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "U0SLACK"}})
    log = state.conversation_log
    await asyncio.to_thread(log.update_metadata, KEY, {"memory_mode": "incognito"})

    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30) == 0
    assert NAME not in state._slots


@pytest.mark.asyncio
async def test_a_close_made_after_the_scan_has_the_last_word(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "U0SLACK"}})
    # The scan judged an older close; the line now carries a newer one.
    monkeypatch.setattr(
        dashboard_session_reopen,
        "_reopen_candidates",
        lambda *_args: [(f"dashboard_{NAME}", 1.0)],
    )

    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30) == 0
    assert NAME not in state._slots


@pytest.mark.asyncio
async def test_a_close_persisted_just_before_the_clear_stands(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(_closed_session, state, {"kw": {"source_user": "U0SLACK"}})
    log = state.conversation_log
    newer = log.get_metadata(KEY)["closed_at"] + 60
    real_clear = log.clear_closed

    def _close_then_clear(key: str, **kwargs: Any) -> None:
        # Another process closes the session after the recheck, before the clear.
        log.update_metadata(key, {"closed": True, "closed_at": newer})
        real_clear(key, **kwargs)

    monkeypatch.setattr(log, "clear_closed", _close_then_clear)

    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30) == 0
    assert NAME not in state._slots
    assert log.get_metadata(KEY).get("closed_at") == newer


@pytest.mark.asyncio
async def test_a_failing_pass_does_not_raise(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> list:
        raise OSError("listing failed")

    monkeypatch.setattr(state.conversation_log, "list_sessions_indexed", _boom)
    assert await dashboard_session_reopen.reopen_replied_dashboard_sessions(state, 30) == 0


def test_only_a_person_row_newer_than_the_close_counts() -> None:
    rows = [
        {"role": "user", "ts": "2026-11-24T10:00:00+00:00", "source_user": "U0SLACK"},
        {"role": "user", "ts": "2026-11-24T12:00:00+00:00", "source_user": "autonudge"},
        {"role": "user", "ts": "not a time", "source_user": "U0SLACK"},
    ]
    close = 1_795_000_000.0  # six days before every row
    assert channel_person_wrote_after(rows, close)
    after_first = 1_795_518_000.0  # an hour after the first row, before the second
    assert not channel_person_wrote_after(rows, after_first)
