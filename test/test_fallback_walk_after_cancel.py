"""A fallback walk that a cancel cut short does not carry into the next turn.

A cancel that reaches a throttle walk, inside the swap after the switch landed or in
the backoff after it, ends the cycle with no card and no requeue. The chat keeps the
sticky fallback record its restore reads, and the cycle's own state goes with the
turn: the next turn's restore probe runs, the primary gets its whole same-model
ladder, its own walk tries the chain again, and its card does not name candidates it
never tried. A turn cut short while the walk's replay is still queued leaves the walk
to that replay, and a turn that did not land keeps its counters as the landed reset
does.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_dashboard_chat

from kiro_crew.acp.client import AcpError
from kiro_crew.dashboard.chat_runner import _RECOVERY_TURN_META_KEY as RECOVERY_TURN_META_KEY
from kiro_crew.dashboard.chat_utils_injected_rows import (
    SUBAGENT_COMPLETION_KIND,
    SYNTHETIC_RECOVERY_KIND,
)
from kiro_crew.llm_helpers import TRANSIENT_RETRIES

_Base = test_dashboard_chat.TestRunChatTransientRetry

PRIMARY, FALLBACK = "claude-test-model", "fallback-model"
_SERVER_ERROR = _Base._TRANSIENT
_PLAIN_FAILURE = "a plain failure"

#: Where the cancel reaches the first turn's walk.
CANCEL_POINTS = ("in the swap after the switch landed", "in the backoff after the swap")


def _cancel_this_turn() -> None:
    """Cancel the running turn's task; it lands at the turn's next await."""
    task = asyncio.current_task()
    assert task is not None
    task.cancel()


def _chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, stream: Any, cancel_at: str):
    """A slot on PRIMARY with a one-candidate chain, and a client that records its picks."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: (FALLBACK,)
    )
    # No waits: the ladder's backoffs and the swap's.
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.transient_retry_delay", lambda _n: 0.0)
    state = _Base._make_state(tmp_path, monkeypatch)
    client = _Base._client(stream)
    # Synchronous methods on the real provider.
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.settings_withheld_reason = MagicMock(return_value="")
    client._model = client.served_model = PRIMARY
    client.available_models = MagicMock(return_value=[{"modelId": FALLBACK}])
    picks: list[str] = []

    async def _set_model(model_id: str) -> None:
        picks.append(model_id)
        client._model = client.served_model = model_id
        if len(picks) == 1 and cancel_at == CANCEL_POINTS[0]:
            # The switch has landed and the provider still awaits its own work.
            _cancel_this_turn()
            await asyncio.sleep(0)
        elif len(picks) == 1 and cancel_at == CANCEL_POINTS[1]:
            _cancel_this_turn()  # lands in the backoff the swap starts next

    client.set_model = AsyncMock(side_effect=_set_model)
    _Base._wire_sessions(state, client)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    return state, slot, client, picks


async def _cancelled_walk(state: Any, slot: Any) -> None:
    """Run a turn whose server errors spend the ladder and whose walk a cancel ends."""
    from kiro_crew.dashboard.chat import _run_chat

    await _run_chat(state, slot, "first")
    await _Base._drain_bg(state)
    # The cancel kept the record the next turn's restore reads, and ended the cycle.
    assert slot._active_fallback_model == FALLBACK
    assert slot._fallback_primary_model == PRIMARY
    assert (slot._transient_5xx_retries, slot._turn_retries) == (0, {})


async def _next_turn(state: Any, slot: Any) -> None:
    from kiro_crew.dashboard.chat import _run_chat

    await _run_chat(state, slot, "second")
    await _Base._drain_bg(state)


def _rows(slot: Any, role: str) -> list[str]:
    return [m["content"] for m in slot.messages if m.get("role") == role]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at", CANCEL_POINTS)
async def test_the_next_turns_card_names_no_candidate_it_did_not_try(
    cancel_at: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _stream(msg: str):
        if "first" in msg:
            raise AcpError(_SERVER_ERROR)
        raise AcpError(_PLAIN_FAILURE, transient=False)
        yield  # pragma: no cover

    state, slot, _client, picks = _chat(tmp_path, monkeypatch, _stream, cancel_at)
    await _cancelled_walk(state, slot)

    await _next_turn(state, slot)

    assert picks == [FALLBACK, PRIMARY], "the next turn's restore probe did not run"
    cards = [t for t in _rows(slot, "error") if t.startswith("Error:")]
    assert cards == [f"Error: {_PLAIN_FAILURE}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at", CANCEL_POINTS)
async def test_the_next_turns_walk_starts_from_the_top(
    cancel_at: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[tuple[str, str]] = []

    async def _stream(msg: str):
        # The primary keeps failing; the fallback answers.
        attempts.append((msg, chat[2]._model))
        if chat[2]._model == PRIMARY:
            raise AcpError(_SERVER_ERROR)
        yield _text("answered on the fallback")
        yield _complete()

    chat = _chat(tmp_path, monkeypatch, _stream, cancel_at)
    state, slot, _client, picks = chat
    await _cancelled_walk(state, slot)
    notices_before = len(_rows(slot, "notice"))

    await _next_turn(state, slot)

    # Restored at the turn's start, given the whole same-model ladder, then walked onto
    # the candidate again.
    assert picks == [FALLBACK, PRIMARY, FALLBACK]
    on_primary = [m for msg, m in attempts if "second" in msg and m == PRIMARY]
    assert len(on_primary) == TRANSIENT_RETRIES + 1
    # The selected model's ladder ended on server errors, and this walk's own first
    # swap says so.
    swap_notices = _rows(slot, "notice")[notices_before:]
    assert len(swap_notices) == 1 and "keeps returning server errors" in swap_notices[0]
    assert any("answered on the fallback" in t for t in _rows(slot, "assistant"))


#: What waits behind the cancelled turn, and whether it continues the cycle.
_WAITING = {
    "the-walks-replay": (SYNTHETIC_RECOVERY_KIND, True, False),
    "an-owed-completion-replay": (SUBAGENT_COMPLETION_KIND, True, False),
    "a-replay-a-stop-holds": (SYNTHETIC_RECOVERY_KIND, True, True),
    "a-person-s-message-put-back": ("", True, False),
    "a-new-sub-agent-completion": (SUBAGENT_COMPLETION_KIND, False, False),
    "nothing": None,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting", sorted(_WAITING))
async def test_a_cancelled_turn_ahead_of_a_waiting_retry(
    waiting: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that runs ahead of a retry the cycle queued (a steer the cycle left, a
    sub-agent completion) and is cut short leaves the cycle to that retry. A message put
    back or a new completion continues no cycle."""
    from kiro_crew.dashboard.chat import _run_chat

    entry = _WAITING[waiting]

    async def _stream(msg: str):
        if entry is not None and entry[2]:
            # The Stop that cuts this turn short sets the queued report aside.
            slot._held_reports.append(slot._queue.pop(0))
        _cancel_this_turn()
        await asyncio.sleep(0)
        yield  # pragma: no cover

    state, slot, _client, _picks = _chat(tmp_path, monkeypatch, _stream, "")
    slot._fallback_candidate_idx = 1
    slot._fallback_walked = [FALLBACK]
    slot._transient_5xx_retries = 2
    slot._turn_retries = {"transient_5xx": 2}
    if entry is not None:
        kind, stamped, _held = entry
        meta = {RECOVERY_TURN_META_KEY: "t-walk"} if stamped else {}
        slot.queue_insert(0, "first", kind=kind, meta=meta)

    await _run_chat(state, slot, "a turn ahead of the retry")

    state_left = (
        slot._fallback_candidate_idx,
        slot._fallback_walked,
        slot._transient_5xx_retries,
        slot._turn_retries,
    )
    continues = entry is not None and entry[1] and entry[0] != ""
    # A turn that is not a recovery starts its own re-send count either way.
    assert state_left == ((1, [FALLBACK], 2, {}) if continues else (0, [], 0, {}))
    await _Base._drain_bg(state)


@pytest.mark.asyncio
async def test_a_cancel_in_the_same_model_backoff_ends_the_ladder(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat import _run_chat

    async def _stream(msg: str):
        raise AcpError(_SERVER_ERROR)
        yield  # pragma: no cover

    async def _backoff(_secs: float) -> None:
        _cancel_this_turn()
        await asyncio.sleep(0)

    state, slot, _client, _picks = _chat(tmp_path, monkeypatch, _stream, "")
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._recovery_delay", _backoff)

    turn = asyncio.ensure_future(_run_chat(state, slot, "first"))
    with pytest.raises(asyncio.CancelledError):
        await turn
    await _Base._drain_bg(state)

    assert (slot._transient_5xx_retries, slot._turn_retries) == (0, {})
    assert not slot._queue


@pytest.mark.asyncio
async def test_a_turn_that_did_not_land_keeps_its_counters(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that wrote its tool call as text gets a notice and no reset, landed or not."""
    from kiro_crew.dashboard.chat import _run_chat

    leak = (
        "call <"
        + 'invoke name="spawn_run"> <'
        + 'parameter name="task">reconcile</'
        + "parameter> </"
        + "invoke>"
    )

    async def _stream(msg: str):
        yield _text(leak)
        yield _complete()

    state, slot, _client, _picks = _chat(tmp_path, monkeypatch, _stream, "")
    slot._transient_5xx_retries = 2
    slot._fallback_candidate_idx = 1
    slot._fallback_walked = [FALLBACK]

    await _run_chat(state, slot, "go")

    assert (slot._transient_5xx_retries, slot._fallback_candidate_idx) == (2, 1)
    assert slot._fallback_walked == [FALLBACK]


@pytest.mark.asyncio
async def test_a_nested_turn_does_not_end_the_cycle(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat import _run_chat

    async def _stream(msg: str):
        _cancel_this_turn()
        await asyncio.sleep(0)
        yield  # pragma: no cover

    state, slot, _client, _picks = _chat(tmp_path, monkeypatch, _stream, "")
    slot._fallback_candidate_idx = 1
    slot._fallback_walked = [FALLBACK]

    await _run_chat(state, slot, "nested", _prompt_depth=1)

    assert (slot._fallback_candidate_idx, slot._fallback_walked) == (1, [FALLBACK])


def _text(text: str) -> Any:
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    return LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _complete() -> Any:
    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

    return LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
