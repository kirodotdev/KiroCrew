"""A message sent, or Stop pressed, on the dashboard while a Workflow's agents work, through the real slot.

The transport half is ``test_claude_workflow_steer.py``. Here the slot, its steer, its
queue and its agent-started turns are the dashboard's own code over a real ``AcpClient``
whose stdout the test writes. Only the session store around them is mocked.
"""

from __future__ import annotations

import json
import logging
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import make_mocked_request
from dashboard_approval_helpers import _make_slot, _make_state, _patch_stats
from pending_steer_helpers import _send
from session_control_helpers import _key, _peer_target
from session_control_helpers import _slot as _named_slot
from test_acp_client_agent_started_turns import (
    _AUTONOMOUS_END,
    _HUMAN_END,
    _PROMPT_END,
    _chunk,
    _feed,
    _steering_client,
    _update,
)
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_surfaces import _two_chats
from test_claude_workflow_agent_calls import (
    CALL,
    LATE,
    _append,
    _call,
    _result_row,
    _workflow_started,
)
from test_claude_workflow_steer import (
    _calls,
    _on,
    _proven,
    _rounds,
    _shared,
    _transcript,
    _use_row,
)

from kiro_crew import session_lifecycle
from kiro_crew.acp import workflow_agent_calls as wac
from kiro_crew.acp import workflow_steer as ws
from kiro_crew.acp.raw_sdk_workflow_cards import WorkflowRun
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import METHOD_CANCEL
from kiro_crew.dashboard import chat_handlers, chat_runner, deferred_steer
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import steer_retract
from kiro_crew.dashboard.chat_delivery import (
    STEER_UNAVAILABLE,
    queue_for_next_turn,
    steer_into_running_turn,
)
from kiro_crew.dashboard.responsive_chat import RESPONSE_GUIDANCE
from kiro_crew.essential_delivery import EssentialDelivery
from kiro_crew.providers import acp_turns
from kiro_crew.session_lifecycle import SessionLifecycleService, SessionLifecycleState
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until, default_timeout

TEXT = "how far are the agents?"


@pytest.fixture(autouse=True)
def _session_files(tmp_path, manual_clock, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(wac, "claude_session_dir", lambda sid, _cwd: tmp_path / sid)
    _floor_monkeypatch.setattr(wac, "POLL_SECS", DEFAULT_INTERVAL_SECS)
    manual_clock.install(_floor_monkeypatch, ws)


def _tool_rows(slot: Any) -> dict[str, dict]:
    rows = [m for m in slot.messages if m.get("role") == "tool"]
    by_call = {m["meta"]["tool_call_id"]: m for m in rows}
    assert len(by_call) == len(rows), "a call has two rows"
    return by_call


@pytest.mark.asyncio
@pytest.mark.parametrize("an_agent_calls_first", [False, True])
async def test_the_message_runs_as_soon_as_the_agents_turn_gives_way(
    tmp_path, an_agent_calls_first
) -> None:
    """*an_agent_calls_first*: an agent's next call opens a turn of its own before the
    refused text has reached the queue; that turn gives way as well."""
    state, session = _make_state(tmp_path)
    slot = _make_slot()
    client, reader, sent = _steering_client()
    provider = SimpleNamespace(
        _client=client,
        _to_llm_event=acp_turns._to_llm_event,
        essential_delivery=EssentialDelivery(),
    )
    prompts: list[str] = []
    order: list[str] = []

    async def stream(message: str, *_a: Any, **_k: Any) -> Any:
        prompts.append(message)
        order.append("prompt")
        async for event in client.stream_events(message, timeout=default_timeout()):
            yield acp_turns._to_llm_event(event)

    async def stream_unsolicited(*args: Any, **kwargs: Any) -> Any:
        order.append("agent")
        async for event in acp_turns.stream_unsolicited(provider, *args, **kwargs):
            yield event

    session._client = session.client = client
    session.last_prompt_stats = None
    session.context_usage_pct = MagicMock(return_value=0.0)
    session.agent_turn_pending = MagicMock(
        side_effect=lambda: acp_turns.agent_turn_pending(provider)
    )
    session.stream_unsolicited = MagicMock(side_effect=stream_unsolicited)
    session.stream = MagicMock(side_effect=stream)
    state._slots[slot.key] = slot
    state.sessions.get_provider = MagicMock(return_value=session)

    def watch(*_a: Any) -> None:
        client.on_agent_turn = lambda _c: chat_runner._on_agent_turn(state, slot, session)

    watch()
    with (
        _patch_stats(),
        patch.object(acp_turns, "record_live_children_after_turn", AsyncMock()),
        patch.object(chat_runner, "_watch_agent_turns", watch),
    ):
        client._maybe_start_idle_reader()
        _feed(reader, _workflow_started("s1"), _update(_call()))
        await async_wait_until(lambda: CALL in _calls(client).open and slot.running)
        await async_wait_until(lambda: CALL in _tool_rows(slot))
        _append(_transcript(tmp_path), _use_row(), _use_row(LATE))

        # The dashboard reaches the client's own steer, which refuses.
        with patch.object(client, "steer", wraps=client.steer) as steer:
            outcome = await steer_into_running_turn(state, slot, TEXT, user_origin=True)
        assert outcome == STEER_UNAVAILABLE
        assert steer.await_count == 1
        if an_agent_calls_first:
            await async_wait_until(lambda: not slot.running)
            _feed(reader, _update(_call(LATE)))
            await async_wait_until(lambda: order.count("agent") == 2)
        queue_for_next_turn(
            state, slot, TEXT, directive_user_origin=True, composer_send=True, turn_actor=""
        )
        await chat_runner._drain_parked_queues(state, [slot.key])

        # Nothing else was written: the agent's call is still running.
        await async_wait_until(lambda: prompts)
        assert order == ["agent"] * (2 if an_agent_calls_first else 1) + ["prompt"]
        assert TEXT in prompts[0]
        assert CALL in _calls(client).open

        # The call ends in the message's turn, on the row the agents' turn drew.
        _append(_transcript(tmp_path), _result_row("a.txt"))
        await async_wait_until(lambda: CALL not in _calls(client).open)
        _feed(reader, _chunk("One of two is done."), _HUMAN_END, _PROMPT_END)
        await async_wait_until(lambda: not slot.running)

    assert sent == []
    assert not slot._queue
    [user] = [m for m in slot.messages if m.get("role") == "user"]
    assert user["content"] == TEXT
    assert any("One of two is done." in str(m.get("content")) for m in slot.messages)
    row = _tool_rows(slot)[CALL]
    assert "a.txt" in str(row)
    await client._stop_idle_reader()


@pytest.mark.asyncio
@pytest.mark.parametrize("another", ["none", "refused", "queue-mode"])
async def test_a_turn_ends_for_no_message_once_the_last_refused_one_is_cancelled(
    tmp_path, monkeypatch, another
) -> None:
    state, session = _make_state(tmp_path)
    slot = _make_slot()
    client, reader, sent = _steering_client()
    prompts: list[str] = []
    provider = SimpleNamespace(
        _client=client,
        _to_llm_event=acp_turns._to_llm_event,
        essential_delivery=EssentialDelivery(),
    )

    async def stream_unsolicited(*args: Any, **kwargs: Any) -> Any:
        async for event in acp_turns.stream_unsolicited(provider, *args, **kwargs):
            yield event

    async def stream(message: str, *_a: Any, **_k: Any) -> Any:
        prompts.append(message)
        return
        yield

    session._client = session.client = client
    session.last_prompt_stats = None
    session.context_usage_pct = MagicMock(return_value=0.0)
    session.agent_turn_pending = MagicMock(
        side_effect=lambda: acp_turns.agent_turn_pending(provider)
    )
    session.stream_unsolicited = MagicMock(side_effect=stream_unsolicited)
    session.stream = MagicMock(side_effect=stream)
    state._slots[slot.key] = slot
    state.sessions.get_provider = MagicMock(return_value=session)
    client.on_agent_turn = lambda _c: chat_runner._on_agent_turn(state, slot, session)
    with (
        _patch_stats(),
        patch.object(acp_turns, "record_live_children_after_turn", AsyncMock()),
        patch.object(chat_runner, "_watch_agent_turns", MagicMock()),
    ):
        client._maybe_start_idle_reader()
        _feed(reader, _workflow_started("s1"), _update(_call()))
        await async_wait_until(lambda: CALL in _tool_rows(slot))
        for text in (TEXT,) if another == "none" else ("and hurry", TEXT):
            # Text sent in Queue mode asks for no steer, so it waits for the turn's own end.
            if text == TEXT or another == "refused":
                outcome = await steer_into_running_turn(state, slot, text, user_origin=True)
                assert outcome == STEER_UNAVAILABLE
            queue_for_next_turn(
                state, slot, text, directive_user_origin=True, composer_send=True, turn_actor=""
            )
        [queue_id] = [entry["id"] for entry in slot._queue if entry["content"] == TEXT]
        request = make_mocked_request(
            "DELETE",
            f"/api/chat/slots/{slot.key}/queue/{queue_id}",
            match_info={"slot": slot.key, "queue_id": queue_id},
            app={"state": state},
        )
        assert (await chat_handlers.api_chat_slot_queue_cancel(request)).status == 200
        _append(_transcript(tmp_path), _use_row())
        await async_wait_until(lambda: _proven(client))
        if another == "refused":
            await async_wait_until(lambda: prompts and not slot.running)
            assert "and hurry" in prompts[0] and TEXT not in prompts[0]
        else:
            await _rounds(monkeypatch)
            assert slot.running
            _feed(reader, _chunk("Both are done."), _AUTONOMOUS_END)
            if another == "none":
                await async_wait_until(lambda: not slot.running)
                assert not prompts
            else:
                await async_wait_until(lambda: prompts and not slot.running)
                assert "and hurry" in prompts[0] and TEXT not in prompts[0]
    assert sent == []
    await client._stop_idle_reader()


def test_a_message_the_turn_still_holds_keeps_the_wait() -> None:
    slot = _make_slot()
    slot._acp_client = SimpleNamespace(forget_refused_steer=MagicMock())
    forget = slot._acp_client.forget_refused_steer
    for waiting in (slot._pending_steers, slot._deferred_steers):
        waiting.append(TEXT)
        steer_retract.forget_refused_steer(slot, "another")
        # Only the cancelled one is taken back, in either form the client was handed.
        forget.assert_called_once_with("another", RESPONSE_GUIDANCE + "another")
        waiting.clear()
        forget.reset_mock()
    steer_retract.forget_refused_steer(slot, "another")
    forget.assert_called_once_with()


def _task(status: str) -> dict[str, Any]:
    """Claude Code's report that the Workflow task moved to *status*."""
    frame = _workflow_started("s1")
    message = {"type": "system", "subtype": "task_updated", "task_id": "wtask1"}
    message["patch"] = {"status": status}
    return {**frame, "params": {**frame["params"], "message": message}}


class _Sessions:
    """The slice of the session store the real ``stop_turn`` reaches."""

    def __init__(self, key: str, provider: Any) -> None:
        self._sessions = {
            key: SimpleNamespace(provider=provider, queue=[], prev_turn_cancelled=False)
        }
        self._compacting: set[str] = set()
        self._background_tasks: set = set()
        self._cfg = SimpleNamespace(agent=SimpleNamespace(soft_stop_budget_secs=default_timeout()))
        self.resets: list[str] = []

    def _fold_key(self, key: str) -> str:
        return key

    async def _send_abort_for_session(self, key: str, session: Any) -> None:
        return None

    async def reset(self, key: str, **_: Any) -> bool:
        self.resets.append(key)
        self._sessions.pop(key, None)
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("claude_code_answers", [True, False])
async def test_stop_settles_as_stopped_and_keeps_the_session(
    tmp_path, monkeypatch, claude_code_answers
) -> None:
    """Without Claude Code's answer the same press still ends in the reset."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    state, session = _make_state(tmp_path)
    slot = _make_slot()
    client, reader, _sent = _steering_client()
    written: list[str] = []

    def write(data: bytes) -> None:
        written.append(json.loads(data)["method"])
        if claude_code_answers:
            _append(_transcript(tmp_path), _result_row("rejected", is_error=True))
            _feed(reader, _task("killed"))
        else:
            client._cancel_ts -= client._cancel_grace_secs

    client._process.stdin = SimpleNamespace(write=write, drain=AsyncMock())
    provider = SimpleNamespace(
        _client=client,
        _to_llm_event=acp_turns._to_llm_event,
        essential_delivery=EssentialDelivery(),
        capabilities=SimpleNamespace(keeps_history_on_cancel=True),
    )
    provider.cancel = lambda **kwargs: acp_turns.cancel(provider, **kwargs)

    async def stream_unsolicited(*args: Any, **kwargs: Any) -> Any:
        async for event in acp_turns.stream_unsolicited(provider, *args, **kwargs):
            yield event

    session._client = session.client = client
    session.last_prompt_stats = None
    session.context_usage_pct = MagicMock(return_value=0.0)
    session.agent_turn_pending = MagicMock(
        side_effect=lambda: acp_turns.agent_turn_pending(provider)
    )
    session.stream_unsolicited = MagicMock(side_effect=stream_unsolicited)
    state._slots[slot.key] = slot
    state.sessions.get_provider = MagicMock(return_value=session)
    state.sessions.is_compacting = MagicMock(return_value=False)
    key = chat_handlers.effective_session_key(slot)
    owner = _Sessions(key, provider)
    deps = SimpleNamespace(
        logger=logging.getLogger("test.workflow_stop"),
        monotonic=time.monotonic,
        provider_has_unfinished_turn=lambda _provider: False,
    )
    service = SessionLifecycleService(owner, deps, SessionLifecycleState())
    service._respawn_as = AsyncMock()
    state.sessions.stop_turn = service.stop_turn

    def watch(*_a: Any) -> None:
        client.on_agent_turn = lambda _c: chat_runner._on_agent_turn(state, slot, session)

    watch()
    with (
        _patch_stats(),
        patch.object(acp_turns, "record_live_children_after_turn", AsyncMock()),
        patch.object(chat_runner, "_watch_agent_turns", watch),
    ):
        client._maybe_start_idle_reader()
        _feed(reader, _workflow_started("s1"), _update(_call()))
        await async_wait_until(lambda: CALL in _tool_rows(slot))
        _append(_transcript(tmp_path), _use_row())

        await chat_handlers.stop_slot_turn(state, slot, source="dashboard")
        await async_wait_until(lambda: not slot.running)

    assert written == [METHOD_CANCEL]
    cards = [json.loads(m["cls"]) for m in slot.messages if "stop_event" in str(m.get("cls"))]
    assert [card["state"] for card in cards] == [
        "stopped" if claude_code_answers else "stop_failed_reset"
    ]
    assert owner.resets == ([] if claude_code_answers else [key])
    if claude_code_answers:
        assert "rejected" in str(_tool_rows(slot)[CALL])
    await client._stop_idle_reader()


@pytest.mark.asyncio
async def test_a_held_peer_message_stays_saved_until_the_open_call_is_proven_and_goes_once(
    tmp_path, monkeypatch, harness  # noqa: F811
) -> None:
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state, session = _make_state(tmp_path)
    state.sessions.get_mirror_link = MagicMock(return_value=None)
    caller = _named_slot(state, "chat-1")
    slot = _peer_target(state, "chat-2", caller)
    rt, chat, _other, stdout = await _two_chats(tmp_path)
    steered = _shared(rt, chat)
    # The dashboard's turn draws the Workflow, so its record is a real one.
    chat._raw_sdk.tasks["wtask1"].workflow = WorkflowRun(task_id="wtask1", name="w")
    rt.send_notification = AsyncMock()
    prompts: list[str] = []

    async def send_request(_method: str, params: dict, **_: Any) -> int:
        prompts.append(json.dumps(params["prompt"]))
        rt._routed_requests[100 + len(prompts)] = chat.session_id
        return 100 + len(prompts)

    rt.send_request = send_request

    def saved() -> int:
        """How often a save made now keeps the message."""
        return sum(TEXT in entry["content"] for entry in slot.durable_queue_entries())

    client = AcpSessionProvider(chat, rt, session_key=_key(slot))
    session._client = session.client = client
    session.last_prompt_stats = None
    session.context_usage_pct = MagicMock(return_value=0.0)
    session.agent_turn_pending = MagicMock(return_value=False)
    session.stream = MagicMock(side_effect=lambda message, *_a, **_k: client.stream(message))
    state.sessions.get_provider = MagicMock(return_value=session)
    with _patch_stats(), patch.object(chat_runner, "_watch_agent_turns", MagicMock()):
        queue_for_next_turn(
            state, slot, "go", directive_user_origin=True, composer_send=True, turn_actor=""
        )
        await chat_runner._drain_parked_queues(state, [slot.key])
        await async_wait_until(lambda: chat._prompt_written and slot._acp_client is client)
        _feed(stdout, _on("s-a", _call()))
        await async_wait_until(lambda: CALL in chat._active_tool_calls)

        # Refused at once (``peer_steer_loss_recovery`` is off), then tried at a boundary.
        out = await _send(state, caller, target=slot.key, message=TEXT)
        assert out.get("pending_steer") is True, out
        with patch.object(client, "steer", wraps=client.steer) as steer:
            deferred_steer.schedule_flush(state, slot)
            await async_wait_until(lambda: steer.call_count)
        # A gateway that dies now starts again from this save.
        assert saved() == 1
        await async_wait_until(slot._deferred_flush_task.done)
        assert saved() == 1 and steered == []

        _append(_transcript(tmp_path, "s-a"), _use_row())
        await async_wait_until(lambda: _proven(chat))
        deferred_steer.schedule_flush(state, slot)
        await async_wait_until(slot._deferred_flush_task.done)
        assert len(steered) == 1 and TEXT in steered[0] and saved() == 0
        # Else the turn can read its end first, and the message is queued once more.
        await async_wait_until(lambda: chat._steers_proven)
        said = {"type": "text", "text": "Rebased."}
        _feed(stdout, _on("s-a", {"sessionUpdate": "agent_message_chunk", "content": said}))
        _feed(stdout, {"jsonrpc": "2.0", "id": 101, "result": {"stopReason": "end_turn"}})
        await async_wait_until(lambda: not slot.running)

    assert len(steered) == len(prompts) == 1
    assert not slot._queue and not slot._pending_steers and not slot._deferred_steers
    rt._reader_task.cancel()
