"""The turn-end summary pass after a rewind or a Regenerate.

A rewind or a Regenerate rewrites the transcript (the content generation
advances) and leaves the genuine user-turn count the same or lower. The cadence
gate compares that count with the count at the last pass, so on the pinned code
the pass after the rewritten turn is refused as ``cadence`` and the panel keeps
the summary of the conversation the person discarded.

No real model is called: ``run_bg_oneliner`` is patched at the module boundary,
and the test counts how many times it is reached.
"""

from __future__ import annotations

import json

import pytest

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


def _cfg(**overrides):
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(**{"enabled": True, **overrides})
    return cfg


def _rows(n):
    out = []
    for i in range(n):
        out.append({"role": "user", "content": f"request {i}"})
        out.append({"role": "assistant", "content": f"reply {i}"})
    return out


def _reply(tag):
    return json.dumps(
        {
            "intents": [
                {
                    "title": f"intent {tag}",
                    "ranges": [[1, 1]],
                    "status": "active",
                    "verified": None,
                    "initial_intent": "x",
                    "progress": [],
                    "next_steps": [],
                }
            ],
            "constraints": [],
        }
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("s1")
    slot.memory_mode = "persistent"
    slot._last_stop_reason = "end_turn"
    state = _State(log)
    calls: list[str] = []

    async def fake(*args, **kwargs):
        calls.append("call")
        return _reply(len(calls))

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)
    return state, slot, log, calls


def _finish_turn(state, slot, rows, *, rewrite):
    """Land *rows* as the slot's window the way the dashboard does after a turn."""
    slot.messages = [dict(r) for r in rows]
    if rewrite:
        # The rewind / Regenerate save: an explicit snapshot rewrites the file.
        assert _save_slot_to_history(state, slot, messages=list(slot.messages))
    else:
        assert _save_slot_to_history(state, slot)
    slot._dirty = False
    slot._last_stop_reason = "end_turn"


async def _turn_end_pass(state, slot, cfg):
    return await chat_summary.generate_session_summary(state, slot, cfg=cfg)


async def test_regenerate_of_the_last_reply_is_summarized(env):
    state, slot, log, calls = env
    cfg = _cfg()  # regenerate_after_turns defaults to 1: "one pass per turn"
    rows = _rows(3)
    _finish_turn(state, slot, rows, rewrite=False)
    assert await _turn_end_pass(state, slot, cfg) is True
    assert len(calls) == 1

    hkey = slot_history_key(slot)
    gen_before = log.rotation_generation(hkey)
    # Regenerate: the last reply is replaced; the user-turn count is unchanged.
    regenerated = rows[:-1] + [{"role": "assistant", "content": "reply 2, regenerated"}]
    _finish_turn(state, slot, regenerated, rewrite=True)
    assert log.rotation_generation(hkey) != gen_before, "the rewrite did not advance gen"

    await _turn_end_pass(state, slot, cfg)
    _, stale = log.read_intent_summary(hkey)
    assert len(calls) == 2, (
        f"the turn-end pass after a Regenerate made {len(calls) - 1} model call(s); "
        f"the panel serves the old summary (stale={stale})"
    )
    assert stale is False


@pytest.mark.parametrize("rewind_to,done", [(2, 6), (4, 6), (6, 6)])
async def test_rewind_is_summarized_on_its_first_turn(env, rewind_to, done):
    """Rewind to user message *rewind_to* of *done*, edit it, and let it run."""
    state, slot, log, calls = env
    cfg = _cfg()
    rows = _rows(done)
    _finish_turn(state, slot, rows, rewrite=False)
    assert await _turn_end_pass(state, slot, cfg) is True
    assert len(calls) == 1

    hkey = slot_history_key(slot)
    kept = rows[: 2 * (rewind_to - 1)]
    edited = kept + [
        {"role": "user", "content": "edited request"},
        {"role": "assistant", "content": "reply to the edit"},
    ]
    _finish_turn(state, slot, edited, rewrite=True)
    await _turn_end_pass(state, slot, cfg)
    payload, stale = log.read_intent_summary(hkey)
    assert len(calls) == 2, (
        f"rewind to message {rewind_to} of {done}: the pass after the edited turn made "
        f"{len(calls) - 1} model call(s); the panel keeps the summary of the "
        f"{done}-message conversation (stale={stale}, user_turns="
        f"{(payload or {}).get('user_turns')})"
    )
    assert stale is False
    assert payload["user_turns"] == rewind_to


async def test_plain_appends_still_follow_the_cadence(env):
    """Control: an ordinary append keeps the configured cadence."""
    state, slot, log, calls = env
    cadence = 3
    cfg = _cfg(regenerate_after_turns=cadence)
    first = 3
    rows = _rows(first)
    _finish_turn(state, slot, rows, rewrite=False)
    assert await _turn_end_pass(state, slot, cfg) is True
    for i in range(first, first + cadence - 1):
        rows = rows + _rows(i + 1)[-2:]
        _finish_turn(state, slot, rows, rewrite=False)
        await _turn_end_pass(state, slot, cfg)
    assert len(calls) == 1
    rows = rows + _rows(first + cadence)[-2:]
    _finish_turn(state, slot, rows, rewrite=False)
    await _turn_end_pass(state, slot, cfg)
    assert len(calls) == 2
