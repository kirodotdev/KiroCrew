"""Only a turn whose prompt was a sub-agent completion takes a completion steer.

``_turn_open`` records it on the slot (``_turn_takes_completion_steer``) for the
turn's lifetime, and the turn's end clears it, so a completion that arrives while
a person's turn runs keeps its usual path (``completion_steer``).
"""

from __future__ import annotations

import asyncio

import pytest
from dashboard_chat_helpers import (
    drain_background,
    run_chat_client,
    run_chat_state,
    wire_run_chat_sessions,
)

from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent


@pytest.mark.parametrize(
    "message,actor,takes",
    [
        ("[Subagent completion event] the child finished", "subagent", True),
        ("please look at this", "", False),
    ],
    ids=["completion-turn", "person-turn"],
)
@pytest.mark.asyncio
async def test_the_turn_records_whether_it_takes_a_completion_steer(
    tmp_path, monkeypatch, message: str, actor: str, takes: bool
) -> None:
    from kiro_crew.dashboard.chat import _run_chat

    seen: list[bool] = []
    state = run_chat_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    async def _stream(_msg):
        seen.append(slot._turn_takes_completion_steer)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    wire_run_chat_sessions(state, run_chat_client(_stream))
    kwargs = {"_turn_actor": actor} if actor else {}

    await asyncio.wait_for(_run_chat(state, slot, message, **kwargs), timeout=30)
    await drain_background(state)

    assert seen == [takes]
    assert slot._turn_takes_completion_steer is False


@pytest.mark.asyncio
async def test_a_completion_turn_after_a_steered_one_starts_with_no_steer_of_its_own(
    tmp_path, monkeypatch
) -> None:
    """What a steered turn left on the slot is not read as the next turn's."""
    from kiro_crew.dashboard import completion_steer
    from kiro_crew.dashboard.chat import _run_chat

    state = run_chat_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    seen: list[tuple[bool, list]] = []

    async def _stream(_msg):
        seen.append((slot._turn_took_final_completion_steer, list(slot._completion_steers)))
        if len(seen) == 1:
            # The first turn takes the final result by steer, and a ticket stays behind.
            slot._turn_took_final_completion_steer = True
            slot._completion_steers.append(
                completion_steer.CompletionSteer(
                    text="[Subagent completion event] late", task=None, on_consumed=lambda: None
                )
            )
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    wire_run_chat_sessions(state, run_chat_client(_stream))
    for report in ("one child finished", "another child finished"):
        await asyncio.wait_for(
            _run_chat(state, slot, f"[Subagent completion event] {report}", _turn_actor="subagent"),
            timeout=30,
        )
        await drain_background(state)

    assert seen == [(False, []), (False, [])]


@pytest.mark.parametrize(
    "steered,reply,stop_reason,ran",
    [
        (True, "the consolidated report", "end_turn", True),
        (False, "the consolidated report", "end_turn", False),
        (True, "", "end_turn", False),
        (True, "the consolidated report", "refusal", False),
    ],
    ids=["steered-and-answered", "not-steered", "quiet-end", "refused"],
)
@pytest.mark.asyncio
async def test_a_turn_that_took_the_final_result_by_steer_counts_for_the_synthesis_gate(
    tmp_path, monkeypatch, steered: bool, reply: str, stop_reason: str, ran: bool
) -> None:
    """The steered final note counts as the turn's own, but only on a successful reply."""
    from kiro_crew.dashboard.chat import _run_chat

    state = run_chat_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    async def _stream(_msg):
        # What `completion_steer` records when the turn consumes the final result.
        slot._turn_took_final_completion_steer = steered
        if reply:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=reply)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason)

    wire_run_chat_sessions(state, run_chat_client(_stream))

    await asyncio.wait_for(
        _run_chat(
            state, slot, "[Subagent completion event] one child finished", _turn_actor="subagent"
        ),
        timeout=30,
    )
    await drain_background(state)

    assert slot._synthesis_final_turn_ran is ran


@pytest.mark.parametrize(
    "opening_final,after,ran",
    [
        (False, "the consolidated report", True),
        (False, "", False),
        (True, "", False),
    ],
    ids=["text-after-the-final-steer", "steered-no-text-after", "final-opening-no-text-after"],
)
@pytest.mark.asyncio
async def test_only_text_after_the_final_steer_answers_it(
    tmp_path, monkeypatch, opening_final: bool, after: str, ran: bool
) -> None:
    """Text streamed before the final result was steered in answers what came before it."""
    from kiro_crew.acp.types import EVENT_STEER_CONSUMED, AcpEvent
    from kiro_crew.agent_sdk.backends_turns import wrap_user_message
    from kiro_crew.dashboard.chat import _run_chat

    state = run_chat_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    async def _stream(_msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="working on the first result")
        # The final result reaches the turn by steer (`completion_steer`).
        slot._turn_took_final_completion_steer = True
        yield AcpEvent(
            kind=EVENT_STEER_CONSUMED,
            text=wrap_user_message("[Subagent completion event] the last child finished"),
        )
        if after:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=after)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    wire_run_chat_sessions(state, run_chat_client(_stream))

    from kiro_crew.dashboard.state import SUBAGENT_FINAL_COMPLETION_NOTE

    # The opening report may itself be marked final while a sibling still runs.
    opening = "[Subagent completion event] one child finished"
    if opening_final:
        opening += "\n\n" + SUBAGENT_FINAL_COMPLETION_NOTE
    await asyncio.wait_for(
        _run_chat(state, slot, opening, _turn_actor="subagent"),
        timeout=30,
    )
    await drain_background(state)

    assert slot._synthesis_final_turn_ran is ran


_BEFORE = "Reading the first result now."
_AFTER = "Both checks passed."


class _SteerClient:
    """The turn's harness: takes a steer and accepts the write."""

    supports_refusal_steer = True

    async def steer(self, _text: str, *, origin: str) -> bool:
        return True


@pytest.mark.asyncio
async def test_a_steered_card_keeps_the_text_streamed_before_it_above_it_once(
    tmp_path, monkeypatch
) -> None:
    """The card goes below what the turn streamed so far; the reply after it is only new text."""
    from types import SimpleNamespace

    from kiro_crew.acp.types import EVENT_STEER_CONSUMED, AcpEvent
    from kiro_crew.agent_sdk.backends_turns import wrap_user_message
    from kiro_crew.dashboard import completion_steer
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history
    from kiro_crew.testing.wait import async_wait_until

    state = run_chat_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    announce = "[Subagent completion event] the second child finished"
    steered: list[asyncio.Task] = []

    async def _stream(_msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_BEFORE)
        slot._acp_client = _SteerClient()
        loop = asyncio.get_running_loop()
        steered.append(
            asyncio.ensure_future(
                completion_steer.steer_into_completion_turn(
                    state,
                    slot,
                    SimpleNamespace(id="a2"),
                    announce=announce,
                    sub_meta={},
                    on_consumed=lambda: None,
                    deadline=loop.time()
                    + 30,  # flake-ok: the product's own steer bound, not a wait
                )
            )
        )
        await async_wait_until(lambda: bool(slot._completion_steers))
        yield AcpEvent(kind=EVENT_STEER_CONSUMED, text=wrap_user_message(announce))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_AFTER)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    wire_run_chat_sessions(state, run_chat_client(_stream))
    # The dashboard runs a turn as the slot's task, which a completion steer waits on.
    slot.task = asyncio.ensure_future(
        _run_chat(
            state, slot, "[Subagent completion event] one child finished", _turn_actor="subagent"
        )
    )
    await asyncio.wait_for(slot.task, timeout=30)
    await asyncio.wait_for(steered[0], timeout=30)
    await drain_background(state)

    def _shape(messages: list[dict]) -> list[tuple[str, str]]:
        return [
            (m["role"], str(m.get("content", "")))
            for m in messages
            if m.get("role") in ("assistant", "subagent", "chunk", "streaming")
        ]

    for rows in (
        _shape(slot._messages),
        _shape(_rehydrate_slot_from_history(run_chat_state(tmp_path, monkeypatch), "s1")._messages),
    ):
        card = next(i for i, (role, _c) in enumerate(rows) if role == "subagent")
        assert [r for r, _c in rows if r in ("chunk", "streaming")] == [], rows
        assert sum(_BEFORE in c for _r, c in rows) == 1, rows
        assert any(_BEFORE in c for _r, c in rows[:card]), rows
        assert [c for _r, c in rows[card + 1 :]] == [_AFTER], rows
