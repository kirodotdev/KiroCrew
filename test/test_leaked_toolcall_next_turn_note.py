"""A tool call leaked as text in a turn no person started is corrected on the next turn.

The leak card asks a person to start a new chat or compact this one, because the
leaked text stays in the chat's context and the model tends to write it again.
Nobody reads that card on an automated wake, so a watch loop that leaked once
went on writing the same text on every later wake. After such a turn the chat's
next turn now carries one short note, through the chat's pending context, telling
the model its last reply wrote a tool call as text and not to repeat it. It never
asks for the call to be made again (the notice-only rule of the leak card). A turn
a person started keeps the card alone: the person reads it and decides.

The machine-syntax fixture is assembled from fragments, as in
``test_leaked_toolcall_notice.py``, so this file holds no raw invoke block.
"""

from __future__ import annotations

import pytest
from turn_harness import Do, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.context import ContextBuilder

# Read from the prompt by its words, so the file collects (and fails) without the fix.
_NOTE = "Do not repeat or copy that text"
_NOTE_HEADER = '[Background context from "Kiro Crew"]'

_LEAK = (
    "call "
    + "<"
    + 'invoke name="spawn_run">'
    + "<"
    + 'parameter name="task">reconcile the queue</'
    + "parameter>"
    + "</"
    + "invoke>"
)

_AUTOMATED = {"_turn_actor": "cron"}

# Each turn's prompt is built by a real ContextBuilder, whose SkillsLoader opens the
# skill index and starts the catalog worker; the fixture closes both at teardown.
pytestmark = pytest.mark.usefixtures("close_skills_loaders")


def _with_builder(ctx) -> None:
    """Give the chat the context builder a gateway runs with: it drains pending context."""
    ctx.state.context_builder = ContextBuilder()


def _leaking_turn(*, calls_before: int = 0) -> list[AcpEvent]:
    events: list[AcpEvent] = []
    for i in range(calls_before):
        events += [
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=f"t{i}", title="fs_read", tool_kind="read"),
            AcpEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id=f"t{i}", tool_output="ok", tool_final=True
            ),
        ]
    return [
        *events,
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=_LEAK),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]


def _clean_turn() -> list[AcpEvent]:
    return [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Nothing changed."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]


def _prompts(record) -> list[str]:
    return [str(call.args[0]) for call in record.provider_calls if call.name == "stream"]


def _wake(events: list[AcpEvent], *, then: TurnScript | None = None, setup=None) -> TurnScript:
    return TurnScript(
        events=events,
        message="watch wake",
        user_row=False,
        run_kwargs=_AUTOMATED,
        setup=setup,
        then=then,
    )


class TestAnAutomatedLeakIsCorrectedOnTheNextTurn:
    @pytest.mark.asyncio
    async def test_the_next_wake_reads_the_correction(self):
        record = await run_turn(
            _wake(_leaking_turn(), setup=_with_builder, then=_wake(_clean_turn()))
        )
        (first,) = _prompts(record)
        (second,) = _prompts(record.then)
        assert _NOTE not in first
        assert _NOTE in second
        assert _NOTE_HEADER in second

    @pytest.mark.asyncio
    async def test_a_mixed_turn_leak_is_corrected_too(self):
        record = await run_turn(
            _wake(_leaking_turn(calls_before=2), setup=_with_builder, then=_wake(_clean_turn()))
        )
        (second,) = _prompts(record.then)
        assert _NOTE in second

    @pytest.mark.asyncio
    async def test_the_correction_is_read_once(self):
        record = await run_turn(
            _wake(
                _leaking_turn(),
                setup=_with_builder,
                then=_wake(_clean_turn(), then=_wake(_clean_turn())),
            )
        )
        (third,) = _prompts(record.then.then)
        assert _NOTE not in third

    @pytest.mark.asyncio
    async def test_a_note_still_waiting_is_not_queued_twice(self):
        from kiro_crew.dashboard.chat_turn import turn_ending

        def _second_leak(ctx) -> None:
            turn_ending._correct_leak_on_next_turn(ctx.slot)

        record = await run_turn(
            TurnScript(
                events=[*_leaking_turn()[:-1], Do(_second_leak), _leaking_turn()[-1]],
                message="watch wake",
                user_row=False,
                run_kwargs=_AUTOMATED,
                setup=_with_builder,
                then=_wake(_clean_turn()),
            )
        )
        (second,) = _prompts(record.then)
        assert second.count(_NOTE) == 1

    @pytest.mark.asyncio
    async def test_a_clean_automated_turn_queues_nothing(self):
        record = await run_turn(
            _wake(_clean_turn(), setup=_with_builder, then=_wake(_clean_turn()))
        )
        (second,) = _prompts(record.then)
        assert _NOTE not in second

    def test_the_correction_never_asks_to_make_the_call_again(self):
        from kiro_crew.dashboard.chat_turn.turn_ending import (
            LEAKED_TOOL_CALL_CORRECTION,
            LEAKED_TOOL_CALL_CORRECTION_SOURCE,
        )

        assert _NOTE in LEAKED_TOOL_CALL_CORRECTION
        assert _NOTE_HEADER == f'[Background context from "{LEAKED_TOOL_CALL_CORRECTION_SOURCE}"]'
        text = LEAKED_TOOL_CALL_CORRECTION.lower()
        for phrase in ("re-issue", "reissue", "retry", "try again", "make it now", "run it now"):
            assert phrase not in text
        assert "do not repeat" in text


class TestAPersonsTurnKeepsTheCardAlone:
    @pytest.mark.asyncio
    async def test_a_person_started_leak_queues_no_correction(self):
        record = await run_turn(
            TurnScript(
                events=_leaking_turn(),
                message="do it",
                setup=_with_builder,
                then=TurnScript(events=_clean_turn(), message="and now?"),
            )
        )
        (second,) = _prompts(record.then)
        assert _NOTE not in second
        cards = [
            row
            for row in record.window
            if row.get("role") == "notice" and "as plain text" in str(row.get("content", ""))
        ]
        assert len(cards) == 1
