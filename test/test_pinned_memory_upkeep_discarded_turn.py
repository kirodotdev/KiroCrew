"""A pinned-memory reminder whose prompt the backend did not keep is given again.

The reminder is one line per stage per fill: :func:`take` spends it when a turn's
prompt is built. When that prompt never reaches the agent (the person presses Stop
before any output, which kiro-cli discards; a backend error before output, which
re-queues the message; an empty answer that did no work, which is asked again), the turn's settle
(``_turn_settle_debts``) gives back the skill bodies and the re-injection it owed,
but the reminder stayed spent: the stage is marked fired for the fill, so the agent
was never told to pin before its compaction.
"""

from __future__ import annotations

import asyncio
import contextvars
import importlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import pinned_memory
from kiro_crew import pinned_memory_upkeep as up

KEY = "dashboard:chat-upkeep-discard"


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch):
    up.reset_for_tests()
    _floor_monkeypatch.setattr(pinned_memory, "configured_mode", lambda: pinned_memory.MODE_ENFORCE)
    _floor_monkeypatch.setattr(pinned_memory, "may_pin", lambda key: True)
    yield
    up.reset_for_tests()


def _build() -> list[str]:
    """The pinned-memory lines one follow-up turn's build carries."""
    from kiro_crew.context_assembly import turn

    return turn.pinned_upkeep_parts(
        session_key=KEY, needs_reinjection=False, blocks_reads=False, minimal_context=False
    )


def _turn(*, stop_reason: str, emitted: bool, landed: bool) -> SimpleNamespace:
    return SimpleNamespace(
        _replay_accepted_this_turn=False,
        _responsive_recovery=[],
        _responsive_turn=SimpleNamespace(recovery=[], owner=None, interrupted=False),
        _responsive_owner=object(),
        _stop_gen_at_entry=0,
        _session_stop_gen_at_entry=0,
        _terminal_synthetic=False,
        session_key=KEY,
        state=MagicMock(),
        sessions=None,
        slot=SimpleNamespace(
            key="chat-upkeep-discard",
            _stopping=False,
            _stop_generation=0,
            _owed_cut_turn=("", ""),
        ),
        _slash_withholds_mirror=False,
        _interrupted_turn_preamble="",
        _current_replay_message=None,
        _synthetic_recovery_turn=False,
        client=MagicMock(),
        _admission_slot=None,
        _drained_subagent_notices=[],
        _consumed_reported=False,
        _needs_reinjection=False,
        _member_session_start_pending=False,
        _slim_resume_pending=False,
        _first_turn_history_assembled=False,
        _agent_spawn_context_sent=False,
        is_slash=False,
        _kas_observe=False,
        _turn_landed=landed,
        _turn_emitted=emitted,
        _saw_terminal_event=True,
        _stop_reason=stop_reason,
        _had_empty_response_verdict=False,
        _empty_verdict_left_prompt_unanswered=False,
        _recovering_compaction=False,
        _compaction_completed=False,
        needs_conversation_discard=False,
        needs_session_reset=False,
    )


def _settle(turn: SimpleNamespace) -> None:
    settle = importlib.import_module(
        "kiro_crew.dashboard.chat_turn.prompt_assembly"
    )._turn_settle_debts
    asyncio.run(settle(turn))


def _reminders(lines: list[str]) -> list[str]:
    return [line for line in lines if "context is filling up" in line]


def test_a_reminder_in_a_prompt_stopped_before_any_output_is_given_again():
    up.told(KEY)
    up.observe(KEY, 61.0, 70.0, 10.0)  # the warn point: one reminder armed
    first = _reminders(_build())
    assert len(first) == 1
    # The person presses Stop before the agent answers: kiro-cli drops the prompt.
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    up.observe(KEY, 62.0, 70.0, 10.0)  # the next turn's reading, still in this fill
    again = _reminders(_build())
    assert again == first, "the reminder the agent never got is not given again"


def test_a_reminder_in_a_kept_prompt_is_given_once():
    up.told(KEY)
    up.observe(KEY, 61.0, 70.0, 10.0)
    assert len(_reminders(_build())) == 1
    _settle(_turn(stop_reason="end_turn", emitted=True, landed=True))
    up.observe(KEY, 62.0, 70.0, 10.0)
    assert _reminders(_build()) == []


def test_an_over_line_in_a_dropped_prompt_is_given_again_while_the_set_holds():
    up.told(KEY)
    up.measured(KEY, pinned_memory.HARD_CHARS + 50, ["fact a"], pinned_memory.HARD_CHARS)
    (line,) = _build()
    assert "fact a" in line
    _settle(_turn(stop_reason="", emitted=False, landed=False))  # an error before output
    assert _build() == [line]
    _settle(_turn(stop_reason="end_turn", emitted=True, landed=True))
    assert _build() == []


def test_a_reminder_whose_fill_ended_is_not_given_back():
    up.told(KEY)
    up.observe(KEY, 61.0, 70.0, 10.0)
    assert len(_reminders(_build())) == 1
    up.observe(KEY, 20.0, 70.0, 10.0)  # a compaction ended the fill meanwhile
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    assert _build() == []


def test_the_intro_in_a_dropped_prompt_is_owed_again():
    (intro,) = _build()
    assert pinned_memory.PINNED_MEMORY_PREFIX in intro
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    assert _build() == [intro]


#: An empty answer; one that ran tools, thought or showed text is never asked again.
_EMPTY = {"_had_empty_response_verdict": True}
_NO_WORK = {"_empty_verdict_left_prompt_unanswered": True}
_COMPACTED = {"_recovering_compaction": True, "_compaction_completed": True}
_EXITS = {
    "stop-after-output": ("cancelled", True, {}, False),
    "empty-answer-asked-again": ("end_turn", True, _EMPTY | _NO_WORK, False),
    "empty-answer-that-did-work": ("end_turn", True, _EMPTY, True),
    "synthetic-end-before-output": ("end_turn", False, {"_terminal_synthetic": True}, False),
    "error-after-output": ("", True, {}, True),
    "compacted": ("cancelled", False, _COMPACTED, True),
}


@pytest.mark.parametrize(
    ("stop_reason", "emitted", "flags", "kept"), list(_EXITS.values()), ids=list(_EXITS)
)
def test_a_reminder_is_given_back_on_each_exit_whose_prompt_was_not_kept(
    stop_reason, emitted, flags, kept
):
    up.told(KEY)
    up.observe(KEY, 61.0, 70.0, 10.0)
    (first,) = _build()
    turn = _turn(stop_reason=stop_reason, emitted=emitted, landed=False)
    vars(turn).update(flags)
    _settle(turn)
    up.observe(KEY, 62.0, 70.0, 10.0)
    assert _build() == ([] if kept else [first])


def test_a_full_line_in_a_dropped_prompt_is_given_again_while_the_pins_stay_at_the_share():
    up.told(KEY)
    total = pinned_memory.HARD_CHARS
    up.measured(KEY, int(total * up.FULL_SHARE) + 10, [], total)
    (line,) = _build()
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    assert _build() == [line]


def test_a_full_line_whose_pins_dropped_under_the_share_is_not_given_back():
    up.told(KEY)
    total = pinned_memory.HARD_CHARS
    up.measured(KEY, int(total * up.FULL_SHARE) + 10, [], total)
    assert len(_build()) == 1
    up.measured(KEY, 100, [], total)  # an unpin meanwhile
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    assert _build() == []


def test_an_over_line_whose_left_out_set_changed_is_not_given_back():
    up.told(KEY)
    total = pinned_memory.HARD_CHARS
    up.measured(KEY, total + 50, ["fact a"], total)
    assert len(_build()) == 1
    up.measured(KEY, total + 90, ["fact a", "fact b"], total)  # another pin meanwhile
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    (line,) = _build()
    assert "fact a, fact b" in line


def test_an_over_line_in_a_dropped_prompt_leaves_the_full_line_owed():
    up.told(KEY)
    total = pinned_memory.HARD_CHARS
    up.measured(KEY, total + 50, ["fact a"], total)
    assert len(_build()) == 1
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    up.measured(KEY, int(total * up.FULL_SHARE) + 10, [], total)  # tidied, still at the share
    (line,) = _build()
    assert "are near the" in line


def test_a_build_still_running_when_its_stopped_turn_settles_gives_nothing():
    up.observe(KEY, 61.0, 70.0, 10.0)
    with up.building(KEY):  # what _turn_build_prompt opens around the pool's build
        late = contextvars.copy_context()  # the context the pool thread runs it in
    # A Stop while the prompt is built: the turn settles before its build gives.
    _settle(_turn(stop_reason="cancelled", emitted=False, landed=False))
    with up.building(KEY):  # the next turn's build opens while that one still runs
        assert late.run(_build) == []
        intro, reminder = _build()
    assert pinned_memory.PINNED_MEMORY_PREFIX in intro and _reminders([reminder])
