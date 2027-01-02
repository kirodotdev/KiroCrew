"""``sessions_find`` and ``sessions_overview`` over a gateway's whole set of live sessions.

500 sessions (``MAX_LIVE_SLOTS``) through the real slot projection, transcripts and
summary sidecars, with newer closed chats beside them. The one asked for is last by
activity: no part of the find may stop at the newest rows.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import desktop_agent_sessions as das
from kiro_crew.dashboard import desktop_agent_sessions_find as daf
from kiro_crew.dashboard.desktop_agent_sessions_find import find
from kiro_crew.dashboard.state_parts.slot_directory import MAX_LIVE_SLOTS

OLD = "2026-01-01T00:00:00+00:00"
NEW = "2026-12-01T00:00:00+00:00"


@pytest.fixture
def full_state(tmp_path, monkeypatch) -> Any:
    from kiro_crew import history
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = SimpleNamespace(session_summary=SimpleNamespace(enabled=True))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    for module in (das, daf):
        monkeypatch.setattr(module, "shared_stores", lambda: frozenset({""}))
    # A window no wider than the roster: closed chats must take none of it.
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", MAX_LIVE_SLOTS)
    state = _make_state(tmp_path)
    state._tags = [{"id": "a1b2c3d4e5f6", "name": "payroll", "order": 0}]
    log = state.conversation_log
    # One list for them all: a broadcast after each of 500 builds 125,000 rows.
    with state.suspend_slots_push():
        for i in range(MAX_LIVE_SLOTS):
            last = i == MAX_LIVE_SLOTS - 1
            slot = state.get_or_create_slot(f"s{i}")
            slot.title = "Quarterly forecast" if last else f"Chat {i}"
            slot.tags = ["a1b2c3d4e5f6"] if last else []
            slot.append("assistant", "hello", "msg msg-a")
            slot.messages[-1]["ts"] = OLD if last else NEW
            key = f"dashboard:s{i}"
            log.append(key, "user", "rotate the certificate" if last else "groceries")
            if last:
                log.set_cached_intent_summary(
                    key, {"intents": [{"title": "Move the warehouse"}]}, log.session_mtime(key)
                )
                for path in log._dir.glob(f"*s{i}.jsonl"):
                    os.utime(path, (1_700_000_000, 1_700_000_000))
    for i in range(30):
        log.append(f"dashboard:closed-{i}", "user", "rotate the certificate again")
    return state


def test_a_session_ranked_last_of_five_hundred_is_found_by_every_field(full_state) -> None:
    async def _ask() -> tuple[das.Roster, dict[str, Any]]:
        roster = await das.read_roster(full_state)
        entries = await das.with_summaries(full_state, roster.entries, 60)
        asks = {"title": "forecast", "tag": "payroll", "chat": "certificate", "goal": "warehouse"}
        log = full_state.conversation_log
        # The limit has a test of its own: a slow machine must not end a read here.
        answers = {by: await find(log, entries, ask, within=600) for by, ask in asks.items()}
        return roster, answers

    roster, answers = asyncio.run(_ask())

    assert len(roster.entries) == MAX_LIVE_SLOTS
    assert roster.entries[-1].slot == f"s{MAX_LIVE_SLOTS - 1}", "the target is last"
    for by, answer in answers.items():
        assert [m["target"] for m in answer["matches"]] == [
            f"session:{roster.entries[-1].identity}"
        ], by
        said = "Found" if by == "title" else "Nothing matches exactly. Nearest:"
        assert answer["say"] == f'{said} "Quarterly forecast".', by
    say = das.overview(roster)["say"]
    assert say == "500 sessions: 500 idle. This report names 50 of them, the newest."


def test_the_reads_with_a_limit_cover_a_full_gateway() -> None:
    assert das.SUMMARY_READS >= MAX_LIVE_SLOTS


def test_the_roster_lets_the_loop_run_between_slices(full_state, monkeypatch) -> None:
    monkeypatch.setattr(das, "ROSTER_SLICE_S", 0.0)
    rows = full_state.serialize_slots(dashboard_user=True)

    async def _rows(**_: Any) -> list[dict[str, Any]]:
        return rows

    monkeypatch.setattr(full_state, "serialize_slots_yielding", _rows)
    turns = 0
    ticking: list[asyncio.Future[None]] = []

    async def _tick() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    listed = das._listed

    async def _listed(*args: Any) -> Any:
        # Counted from here on: while a worker thread reads the 500 files, the turns say
        # nothing of the slices, and a loop that never rests takes the interpreter from it.
        answer = await listed(*args)
        ticking.append(asyncio.ensure_future(_tick()))
        return answer

    monkeypatch.setattr(das, "_listed", _listed)

    async def _count() -> int:
        roster = await das.read_roster(full_state)
        ticking[0].cancel()
        return len(roster.entries)

    assert asyncio.run(_count()) == MAX_LIVE_SLOTS
    assert turns >= MAX_LIVE_SLOTS


def test_a_summary_whose_file_is_held_is_marked_unread(full_state, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_summary
    from kiro_crew.history_derivation import TranscriptBusy

    def _busy(*_: Any, **__: Any) -> Any:
        raise TranscriptBusy("held")

    monkeypatch.setattr(full_state.conversation_log, "derivation_hold", _busy)
    slot = full_state.get_slot("s0")
    assert asyncio.run(
        chat_summary.read_cached_intent_summary(full_state.conversation_log, slot)
    ) == (None, False), "the side panel's own read still answers empty"

    roster = asyncio.run(das.read_roster(full_state))
    (entry,) = asyncio.run(das.with_summaries(full_state, roster.entries[:1], 60))
    assert entry.summary_unread is True
