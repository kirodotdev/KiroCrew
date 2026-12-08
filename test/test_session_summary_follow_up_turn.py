"""A turn that ends while the previous turn's summary pass is still in its model call.

The first pass is refused at publication (the transcript moved under it), and the
follow-up turn's own pass is skipped as ``in_flight``. That skip owes a pass, which
runs when the first pass ends and summarizes the latest transcript, reading the
current config and surviving a failed pass before it.

No real model is called: ``run_bg_oneliner`` is patched and counted, and the test
holds the first call on an ``asyncio.Event`` so the follow-up turn lands inside it.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from chat_test_helpers import move_transcript_past

from kiro_crew.config.loader import KiroCrewConfig, SessionSummaryConfig
from kiro_crew.dashboard import chat_summary
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog

pytestmark = pytest.mark.asyncio


class _State:
    def __init__(self, log):
        self.conversation_log = log
        self.sessions = object()
        self.pushed: list[str] = []

    def push_session_summary(self, key):
        self.pushed.append(key)

    def flush_slot_now(self, slot):
        if not slot._dirty or not slot.messages:
            return
        gen = slot._dirty_gen
        _save_slot_to_history(self, slot)
        if slot._dirty_gen == gen:
            slot._dirty = False


def _cfg():
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True)
    return cfg


def _rows(n):
    out = []
    for i in range(n):
        out.append({"role": "user", "content": f"request {i}"})
        out.append({"role": "assistant", "content": f"reply {i}"})
    return out


def _reply(user_turns):
    return json.dumps(
        {
            "intents": [
                {
                    "title": f"covers {user_turns} turns",
                    "ranges": [[1, user_turns]],
                    "status": "active",
                    "verified": None,
                    "initial_intent": "x",
                    "progress": [],
                    "next_steps": [],
                }
            ]
        }
    )


async def _land_turn(state, slot, rows):
    """Land *rows* as a finished turn's window, written off the loop as the flush does."""
    slot.messages = [dict(r) for r in rows]
    assert await asyncio.to_thread(_save_slot_to_history, state, slot)
    slot._dirty = False
    slot._last_stop_reason = "end_turn"


# Bounds every wait the test unblocks itself, so a regression fails here by name
# instead of hanging the worker.
_WAIT_SECS = 60
# The smallest session the turn-end gates summarize at all.
_MIN_TURNS = SessionSummaryConfig().min_user_turns


def _live_config(monkeypatch, cfg):
    """Serve the config an owed pass reloads from *cfg*['now'] instead of disk."""
    monkeypatch.setattr(chat_summary.KiroCrewConfig, "load", staticmethod(lambda: cfg["now"]))


async def _follow_up_inside_first_call(
    tmp_path, monkeypatch, first_turns, *, first_fails, retire_slot=False, opt_out=False
):
    """Turn A's pass reaches its model call; turn B ends and its pass runs; A's call ends.

    Returns the stored payload, its staleness, the model calls made and what
    turn B's own pass returned. With *first_fails* A's model call raises. With
    *retire_slot* A's pass is an app's forced pass whose slot stops being current
    before its call returns. With *opt_out* the operator switches summaries off
    after turn B's pass and before A's call returns.
    """
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    slot.memory_mode = "persistent"
    state = _State(log)
    hkey = slot_history_key(slot)

    release = asyncio.Event()
    entered = asyncio.Event()
    calls: list[int] = []

    async def fake(sessions, prompt, *args, **kwargs):
        turns = prompt.count("USER (turn ")
        calls.append(turns)
        if len(calls) == 1:
            entered.set()
            await asyncio.wait_for(release.wait(), timeout=_WAIT_SECS)
            if first_fails:
                raise RuntimeError("provider failed")
        return _reply(turns)

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)
    cfg = _cfg()
    live = {"now": cfg}
    _live_config(monkeypatch, live)

    # Turn A ends; its pass is dispatched and reaches the model call.
    rows = _rows(first_turns)
    await _land_turn(state, slot, rows)
    current = {"slot": True}
    first_kwargs = {"force": True, "still_current": lambda: current["slot"]} if retire_slot else {}
    first = asyncio.create_task(
        chat_summary.generate_session_summary(state, slot, cfg=cfg, **first_kwargs)
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=_WAIT_SECS)

        # Turn B (a short follow-up) runs and ends while that call is still out.
        sig = log.session_mtime(hkey)
        rows = rows + [
            {"role": "user", "content": "one more thing"},
            {"role": "assistant", "content": "done"},
        ]
        await _land_turn(state, slot, rows)
        move_transcript_past(log, hkey, sig)
        second = await asyncio.wait_for(
            chat_summary.generate_session_summary(state, slot, cfg=cfg), timeout=_WAIT_SECS
        )
        current["slot"] = not retire_slot
        if opt_out:
            off = _cfg()
            off.session_summary = SessionSummaryConfig(enabled=False)
            live["now"] = off
    finally:
        release.set()
        await asyncio.wait_for(first, timeout=_WAIT_SECS)

    payload, stale = log.read_intent_summary(hkey)
    return payload, stale, calls, second


@pytest.mark.parametrize("first_turns", [_MIN_TURNS, 10, 40])
async def test_a_follow_up_turn_inside_the_model_call_is_summarized(
    tmp_path, monkeypatch, first_turns
):
    payload, stale, calls, second = await _follow_up_inside_first_call(
        tmp_path, monkeypatch, first_turns, first_fails=False
    )
    have = (payload or {}).get("user_turns")
    assert payload is not None and not stale and have == first_turns + 1, (
        f"after turn {first_turns + 1} ended inside turn {first_turns}'s summary call: "
        f"model calls {calls}, follow-up pass returned {second}, stored summary covers "
        f"{have} user turns (stale={stale}); no pass is left to cover the follow-up turn"
    )
    assert len(calls) == 2


async def test_a_failed_first_call_still_runs_the_owed_pass(tmp_path, monkeypatch):
    payload, stale, calls, _ = await _follow_up_inside_first_call(
        tmp_path, monkeypatch, _MIN_TURNS, first_fails=True
    )
    assert calls == [_MIN_TURNS, _MIN_TURNS + 1]
    assert payload is not None and not stale
    assert payload["user_turns"] == _MIN_TURNS + 1


async def test_the_owed_pass_keeps_the_app_pass_slot_identity(tmp_path, monkeypatch):
    payload, _, calls, _ = await _follow_up_inside_first_call(
        tmp_path, monkeypatch, _MIN_TURNS, first_fails=False, retire_slot=True
    )
    assert calls == [_MIN_TURNS]
    assert payload is None


async def test_the_owed_pass_honours_an_opt_out_made_during_the_call(tmp_path, monkeypatch):
    # The first pass carries the caller's config snapshot, as Generate does; the
    # owed pass reads the configuration current when it runs.
    payload, _, calls, _ = await _follow_up_inside_first_call(
        tmp_path, monkeypatch, _MIN_TURNS, first_fails=False, opt_out=True
    )
    assert calls == [_MIN_TURNS], f"owed pass called the model after the opt-out: {calls}"
    assert payload is None


async def test_a_failed_owed_pass_still_runs_the_pass_owed_after_it(tmp_path, monkeypatch):
    """Turn B ends inside A's call; turn C ends inside B's owed pass, whose call fails."""
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    slot.memory_mode = "persistent"
    state = _State(log)
    hkey = slot_history_key(slot)
    cfg = _cfg()
    _live_config(monkeypatch, {"now": cfg})

    entered = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]
    calls: list[int] = []

    async def fake(sessions, prompt, *args, **kwargs):
        turns = prompt.count("USER (turn ")
        calls.append(turns)
        n = len(calls) - 1
        if n < 2:
            entered[n].set()
            await asyncio.wait_for(release[n].wait(), timeout=_WAIT_SECS)
            if n == 1:
                raise asyncio.TimeoutError("model call timed out")
        return _reply(turns)

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)

    async def follow_up(rows, text):
        sig = log.session_mtime(hkey)
        rows = rows + [{"role": "user", "content": text}, {"role": "assistant", "content": "ok"}]
        await _land_turn(state, slot, rows)
        move_transcript_past(log, hkey, sig)
        skipped = await asyncio.wait_for(
            chat_summary.generate_session_summary(state, slot, cfg=cfg), timeout=_WAIT_SECS
        )
        assert skipped is False
        return rows

    rows = _rows(_MIN_TURNS)
    await _land_turn(state, slot, rows)
    first = asyncio.create_task(chat_summary.generate_session_summary(state, slot, cfg=cfg))
    try:
        await asyncio.wait_for(entered[0].wait(), timeout=_WAIT_SECS)
        rows = await follow_up(rows, "turn b")
        release[0].set()
        await asyncio.wait_for(entered[1].wait(), timeout=_WAIT_SECS)
        rows = await follow_up(rows, "turn c")
    finally:
        for event in release:
            event.set()
        await asyncio.wait_for(first, timeout=_WAIT_SECS)

    assert calls == [_MIN_TURNS, _MIN_TURNS + 1, _MIN_TURNS + 2], calls
    payload, stale = log.read_intent_summary(hkey)
    assert payload is not None and not stale
    assert payload["user_turns"] == _MIN_TURNS + 2
    assert slot._summary_in_flight is False
