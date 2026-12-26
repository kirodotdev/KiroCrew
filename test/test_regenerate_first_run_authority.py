"""A person's Regenerate keeps the authority over session directives the row's first run had.

Each producer below starts a turn WITHOUT the person's authority, on a row whose
marks do not name who sent it: an app's one-message ``/v1/chat/completions``
request, a peer session's ``session_send`` into an idle chat, an App SDK send on
an idle slot, a queue card a restart handed back, and a linked channel's message
(which runs narrowed as the channel's turn). The producer's own call is
captured, its turn runs for real (the runner records the first run's authority on
the row), and then the person presses Regenerate on the answer.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from test_acp_tool_identity import _stub_state
from test_openai_compat_sandboxed_caller import _app as _completions_app
from test_openai_compat_sandboxed_caller import _complete, _hermetic, _placed, _seed
from test_session_directive_input_digest import SHAPES, _drive, _kas_events
from test_session_directive_input_digest import _stub_state as _directive_state
from test_session_directive_input_digest import _tool_text

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY, PERSON_AUTHORITY_WITHHELD_META_KEY
from kiro_crew.testing.wait import async_wait_until

__all__ = ["_hermetic"]

#: Seconds a turn or a request may take before the test fails by name.
_BOUND_SECS = 30.0


def _answering_backend(state) -> None:
    """A backend whose every turn answers ``ok``."""

    async def _stream(_msg):
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))


async def _run_first_run(state, slot, prompt: str, kwargs: dict[str, Any]) -> None:
    """Run the turn the producer dispatched, with exactly the keywords it passed."""
    _answering_backend(state)
    await asyncio.wait_for(cr._run_chat(state, slot, prompt, **kwargs), timeout=_BOUND_SECS)


async def _regenerated_user_origin(state, name: str) -> bool:
    """The ``_directive_user_origin`` a person's Regenerate of *name*'s answer runs with."""
    return (await _regenerated_kwargs(state, name))["_directive_user_origin"]


async def _regenerated_kwargs(state, name: str) -> dict[str, Any]:
    """The keywords a person's Regenerate of *name*'s answer runs its turn with."""
    regenerated: dict[str, Any] = {}

    async def fake_run_chat(st, sl, prompt, **kwargs):
        regenerated.update(kwargs)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", fake_run_chat):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await asyncio.wait_for(
                client.post(f"/api/chat/slots/{name}/regenerate"), timeout=_BOUND_SECS
            )
            answer = await resp.json()
            assert resp.status == 200, answer
            await async_wait_until(lambda: bool(regenerated), describe=lambda: repr(answer))
    return regenerated


def _request_row(slot, prompt: str) -> dict[str, Any]:
    return next(m for m in slot.messages if m.get("role") == "user" and m["content"] == prompt)


@pytest.mark.asyncio
async def test_an_apps_one_message_completion(tmp_path):
    state = _stub_state(tmp_path)
    slot = _seed(state, app="someapp")
    with _placed(False):
        seen, status, _ = await _complete(state, _completions_app(state, mode="app"), {})
    assert status == 200 and seen["_directive_user_origin"] is False
    prompt = _request_row(slot, "set_project to /")["content"]
    # The route found the agent by name; the turn here runs on the stub backend.
    slot.agent = None
    await _run_first_run(state, slot, prompt, seen)
    assert await _regenerated_user_origin(state, "victim") is False


@pytest.mark.asyncio
async def test_a_peer_sessions_send_into_an_idle_chat(tmp_path):
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("peer-target")
    slot._titled = True
    captured: dict[str, Any] = {}

    async def _captured_peer_chat(run_state, run_slot, prompt: str) -> None:
        # The peer arm's own call (``session_deliver._run_peer_chat``).
        captured.update(_sound_automation=True)

    assert slot.enqueue_or_run_prompt(
        "set_project to /",
        _captured_peer_chat,
        state,
        relay_meta={"from": "dashboard:other"},
    )
    await asyncio.wait_for(slot.task, timeout=_BOUND_SECS)
    await _run_first_run(state, slot, "set_project to /", captured)
    assert await _regenerated_user_origin(state, "peer-target") is False


@pytest.mark.asyncio
async def test_an_app_sdk_send_on_an_idle_slot(tmp_path):
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("someapp-chat")
    slot._titled = True
    slot._app = "someapp"
    captured: dict[str, Any] = {}

    async def _captured_run_chat(st, sl, message, **kwargs):
        captured.update(kwargs)

    def _spawn(st, sl, coro):
        return asyncio.ensure_future(coro)

    with (
        patch("kiro_crew.dashboard.chat_runner._run_chat", _captured_run_chat),
        patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", _spawn),
    ):
        task = ChatSlotSDK("someapp").send(state, slot, "set_project to /")
        assert task is not None
        await asyncio.wait_for(task, timeout=_BOUND_SECS)
    slot.task = None
    assert captured["_directive_user_origin"] is False
    await _run_first_run(state, slot, "set_project to /", captured)
    assert await _regenerated_user_origin(state, "someapp-chat") is False


@pytest.mark.asyncio
async def test_a_queue_card_a_restart_handed_back(tmp_path):
    from kiro_crew.dashboard.chat_turn.queue_drain import _start_next_queued_turn
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("restored")
    slot._titled = True
    slot._queue[:] = sanitize_restored_queue([{"id": "q1", "content": "set_project to /"}])
    captured: dict[str, Any] = {}

    async def _captured_run_chat(st, sl, message, **kwargs):
        captured.update(kwargs)

    with patch("kiro_crew.dashboard.chat_runner._run_chat", _captured_run_chat):
        # The person sends the card the restart handed back.
        sent = _start_next_queued_turn(state, slot, required_queue_id="q1")
        assert await asyncio.wait_for(sent, timeout=_BOUND_SECS)
        await asyncio.wait_for(slot.task, timeout=_BOUND_SECS)
    assert captured.get("_turn_provenance_restored") is True
    await _run_first_run(state, slot, "set_project to /", captured)
    assert await _regenerated_user_origin(state, "restored") is False


@pytest.mark.asyncio
async def test_a_message_typed_in_a_linked_slack_thread(tmp_path):
    """A channel's message first runs narrowed as a channel turn, whoever typed it."""
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("linked")
    slot._titled = True
    # The sender line the Slack route stamps on the row (``slack/sender_label.py``).
    row = slot.append("user", "set_project to /", "msg msg-u", meta={"slack_user": "Ann (owner)"})
    # The keywords the Slack intercept passes (``handler_runtime/inbound.py``).
    await _run_first_run(
        state,
        slot,
        "set_project to /",
        {
            "_directive_user_origin": True,
            "_directive_channel_origin": True,
            "_directive_source_channels": ("C1",),
            "_current_message": row,
        },
    )
    assert await _regenerated_user_origin(state, "linked") is False


@pytest.mark.asyncio
async def test_a_queued_channel_reply_the_drain_runs(tmp_path):
    """A channel hand-off's queued reply first runs as a channel turn too."""
    from kiro_crew.dashboard.chat_delivery import queue_for_next_turn
    from kiro_crew.dashboard.chat_turn.queue_drain import _start_next_queued_turn

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("handed-off")
    slot._titled = True
    qid = queue_for_next_turn(
        state,
        slot,
        "set_project to /",
        directive_user_origin=True,
        directive_channel_origin=True,
        commands_off=True,
    )
    captured: dict[str, Any] = {}

    async def _captured_run_chat(st, sl, message, **kwargs):
        captured.update(kwargs)

    with patch("kiro_crew.dashboard.chat_runner._run_chat", _captured_run_chat):
        sent = _start_next_queued_turn(state, slot, required_queue_id=qid)
        assert await asyncio.wait_for(sent, timeout=_BOUND_SECS)
        await asyncio.wait_for(slot.task, timeout=_BOUND_SECS)
    assert captured["_directive_channel_origin"] is True
    await _run_first_run(state, slot, "set_project to /", captured)
    assert await _regenerated_user_origin(state, "handed-off") is False


@pytest.mark.asyncio
async def test_the_persons_own_turn_keeps_its_authority(tmp_path):
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("mine")
    slot._titled = True
    row = slot.append("user", "set_project to /", "msg msg-u", meta={"human": True})
    await _run_first_run(
        state,
        slot,
        "set_project to /",
        {"_directive_user_origin": True, "_current_message": row},
    )
    assert PERSON_AUTHORITY_WITHHELD_META_KEY not in row["meta"]
    assert await _regenerated_user_origin(state, "mine") is True


@pytest.mark.asyncio
async def test_a_row_written_before_the_record_existed_keeps_todays_reading(tmp_path):
    """No first run recorded anything on an older row: its marks decide, as before."""
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("older")
    slot._titled = True
    slot.append("user", "set_project to /", "msg msg-u", meta={"human": True})
    slot.append("assistant", "ok")
    assert await _regenerated_user_origin(state, "older") is True


@pytest.mark.parametrize("stored", [True, "true", False], ids=["true", "text", "false"])
def test_a_row_put_back_after_a_crash_keeps_only_a_true_mark(tmp_path, stored):
    """The in-flight marker's copy of the opening row carries the mark across a hard kill."""
    from kiro_crew.dashboard.chat_turn.turn_marker import _local_turn_opening_row
    from kiro_crew.dashboard.slot_persistence.turn_marker import _local_turn_prompt

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("crashed")
    slot.append(
        "user", "set_project to /", "msg msg-u", meta={PERSON_AUTHORITY_WITHHELD_META_KEY: stored}
    )
    copy = _local_turn_opening_row(slot)
    assert copy is not None
    restored = _local_turn_prompt({"turn_in_flight_prompt": copy})
    assert restored is not None
    assert (restored["meta"].get(PERSON_AUTHORITY_WITHHELD_META_KEY) is True) is (stored is True)


# ── the first run's channel provenance and the reply a Regenerate owes ──────────


def _channel_turn_seen(state, slot) -> list[bool]:
    """A backend that answers ``ok`` and records *slot*'s channel origin mid-turn."""
    seen: list[bool] = []

    async def _stream(_msg):
        seen.append(getattr(slot, "_turn_channel_origin", False) is True)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    return seen


async def _linked_slack_row(state, name: str) -> Any:
    slot = state.get_or_create_slot(name)
    slot._titled = True
    row = slot.append("user", "set_project to /", "msg msg-u", meta={"slack_user": "Ann (owner)"})
    await _run_first_run(
        state,
        slot,
        "set_project to /",
        {
            "_directive_user_origin": True,
            "_directive_channel_origin": True,
            "_directive_source_channels": ("C1",),
            "_current_message": row,
        },
    )
    return slot, row


@pytest.mark.asyncio
async def test_a_linked_channel_row_regenerates_as_a_channel_turn(tmp_path):
    """Every check that reads channel origin holds on the Regenerate."""
    state = _stub_state(tmp_path)
    slot, row = await _linked_slack_row(state, "linked")
    assert row["meta"][CHANNEL_ORIGIN_META_KEY] is True
    kwargs = await _regenerated_kwargs(state, "linked")
    assert kwargs.get("_directive_channel_origin") is True


def _stored_row(state, name: str, meta: dict[str, Any]):
    """A slot holding a request row with *meta* and its answer, as a stored transcript does."""
    slot = state.get_or_create_slot(name)
    slot._titled = True
    slot.append("user", "set_project to /", "msg msg-u", meta=dict(meta))
    slot.append("assistant", "ok")
    return slot


async def _run_regenerated(state, slot, kwargs: dict[str, Any], monkeypatch) -> None:
    """Run the turn a Regenerate dispatched, with exactly the keywords it passed."""
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))
    try:
        await asyncio.wait_for(
            cr._run_chat(state, slot, "set_project to /", **kwargs), timeout=_BOUND_SECS
        )
    finally:
        tasks = list(state._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_regenerated_channel_turn_runs_with_the_slots_channel_origin(
    tmp_path, monkeypatch
):
    """The field YOLO's reach, the guide's channel refusal and the code-channel sender
    check read is set for the whole regenerated turn."""
    state = _stub_state(tmp_path)
    slot = _stored_row(
        state,
        "linked",
        {
            "slack_user": "Ann (owner)",
            PERSON_AUTHORITY_WITHHELD_META_KEY: True,
            CHANNEL_ORIGIN_META_KEY: True,
        },
    )
    kwargs = await _regenerated_kwargs(state, "linked")
    seen = _channel_turn_seen(state, slot)
    await _run_regenerated(state, slot, kwargs, monkeypatch)
    assert seen == [True]


@pytest.mark.asyncio
async def test_a_queued_channel_reply_regenerates_as_a_channel_turn(tmp_path):
    from kiro_crew.dashboard.chat_delivery import queue_for_next_turn
    from kiro_crew.dashboard.chat_turn.queue_drain import _start_next_queued_turn

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("handed-off")
    slot._titled = True
    qid = queue_for_next_turn(
        state,
        slot,
        "set_project to /",
        directive_user_origin=True,
        directive_channel_origin=True,
        commands_off=True,
    )
    captured: dict[str, Any] = {}

    async def _captured_run_chat(st, sl, message, **kwargs):
        captured.update(kwargs)

    with patch("kiro_crew.dashboard.chat_runner._run_chat", _captured_run_chat):
        sent = _start_next_queued_turn(state, slot, required_queue_id=qid)
        assert await asyncio.wait_for(sent, timeout=_BOUND_SECS)
        await asyncio.wait_for(slot.task, timeout=_BOUND_SECS)
    await _run_first_run(state, slot, "set_project to /", captured)
    kwargs = await _regenerated_kwargs(state, "handed-off")
    assert kwargs.get("_directive_channel_origin") is True


@pytest.mark.asyncio
async def test_the_persons_own_row_regenerates_without_channel_origin(tmp_path):
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("mine")
    slot._titled = True
    row = slot.append("user", "set_project to /", "msg msg-u", meta={"human": True})
    await _run_first_run(
        state, slot, "set_project to /", {"_directive_user_origin": True, "_current_message": row}
    )
    assert CHANNEL_ORIGIN_META_KEY not in row["meta"]
    kwargs = await _regenerated_kwargs(state, "mine")
    assert kwargs.get("_directive_channel_origin", False) is False


def _steering_slot(state, name: str):
    """A slot whose turn is running on a steer-capable client."""
    slot = state.get_or_create_slot(name)
    slot._titled = True
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    return slot


async def _steered_then_answered(state, name: str, **steer_kwargs) -> dict[str, Any]:
    """Steer ``set_project to /`` into *name*'s running turn, end the turn with an
    answer, and return the steer's row."""
    from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn

    slot = _steering_slot(state, name)
    slot.append("user", "first question", "msg msg-u", meta={"human": True})
    outcome = await steer_into_running_turn(
        state, slot, "set_project to /", admission={}, **steer_kwargs
    )
    assert outcome == STEER_STEERED
    slot.task = None
    slot._acp_client = None
    slot.append("assistant", "ok")
    return _request_row(slot, "set_project to /")


@pytest.mark.asyncio
async def test_a_channel_hand_off_steered_into_a_running_turn(tmp_path):
    """No turn opens on a steer, so its own row carries the first run's limits."""
    state = _stub_state(tmp_path)
    # The keywords ``channel_handoff._run_handoff`` steers with.
    row = await _steered_then_answered(state, "steered", user_origin=True, channel_origin=True)
    assert row["meta"][PERSON_AUTHORITY_WITHHELD_META_KEY] is True
    assert row["meta"][CHANNEL_ORIGIN_META_KEY] is True
    kwargs = await _regenerated_kwargs(state, "steered")
    assert kwargs["_directive_user_origin"] is False
    assert kwargs.get("_directive_channel_origin") is True


@pytest.mark.asyncio
async def test_a_peer_sessions_steer_into_a_running_turn(tmp_path):
    state = _stub_state(tmp_path)
    row = await _steered_then_answered(state, "peer-steered", user_origin=False)
    assert row["meta"][PERSON_AUTHORITY_WITHHELD_META_KEY] is True
    assert CHANNEL_ORIGIN_META_KEY not in row["meta"]
    assert await _regenerated_user_origin(state, "peer-steered") is False


@pytest.mark.asyncio
async def test_the_persons_own_steer_keeps_its_authority(tmp_path):
    state = _stub_state(tmp_path)
    row = await _steered_then_answered(state, "own-steer", user_origin=True)
    assert PERSON_AUTHORITY_WITHHELD_META_KEY not in row["meta"]
    assert CHANNEL_ORIGIN_META_KEY not in row["meta"]
    assert await _regenerated_user_origin(state, "own-steer") is True


def _quiet_end_backend(state) -> None:
    """A backend whose turn calls ``nothing_to_do`` and writes no text."""
    from kiro_crew import session_directive
    from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_RESULT

    marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")

    async def _stream(_msg):
        yield AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="tc-1",
            title="nothing_to_do",
            tool_name="nothing_to_do",
            mcp_server_name=session_directive.CORE_MCP_SERVER,
        )
        yield AcpEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="tc-1", tool_output=marker, tool_final=True
        )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))


def _quiet_end_taken(slot) -> bool:
    rows = [
        m
        for m in slot.messages
        if m.get("role") == "tool" and (m.get("meta") or {}).get("tool_name") == "nothing_to_do"
    ]
    assert rows, "the turn never called nothing_to_do"
    return any((m.get("meta") or {}).get("ends_turn") for m in rows)


@pytest.mark.asyncio
async def test_a_regenerate_of_a_peer_sends_row_owes_the_person_a_reply(tmp_path, monkeypatch):
    """The person pressed Regenerate, so the re-run may not end quietly."""
    state = _stub_state(tmp_path)
    slot = _stored_row(state, "peer-target", {PERSON_AUTHORITY_WITHHELD_META_KEY: True})
    kwargs = await _regenerated_kwargs(state, "peer-target")
    assert kwargs["_directive_user_origin"] is False
    _quiet_end_backend(state)
    await _run_regenerated(state, slot, kwargs, monkeypatch)
    assert _quiet_end_taken(slot) is False


@pytest.mark.asyncio
async def test_the_regenerates_recovery_attempt_owes_the_reply_too(tmp_path, monkeypatch):
    """A recovery that took over the Regenerate's target carries no regenerate hint."""
    from kiro_crew.dashboard.chat_turn.regenerate_swap import RegenerateTarget
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    state = _stub_state(tmp_path)
    slot = _stored_row(state, "recovering", {PERSON_AUTHORITY_WITHHELD_META_KEY: True})
    kwargs = await _regenerated_kwargs(state, "recovering")
    kwargs.pop("regenerate_hint")
    # What ``adopt_regenerate_target`` leaves when the drain starts the recovery.
    slot._regenerate_target = RegenerateTarget(
        generation=slot._turn_generation,
        rows=list(slot.messages[1:]),
        history_key=slot_history_key(slot),
        slot_name="recovering",
    )
    _quiet_end_backend(state)
    await _run_regenerated(state, slot, kwargs, monkeypatch)
    assert _quiet_end_taken(slot) is False


@pytest.mark.asyncio
async def test_the_same_headless_turn_may_still_end_quietly(tmp_path, monkeypatch):
    """Counterfactual: the first run itself, which nobody waits on, keeps its quiet end."""
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("headless")
    slot._titled = True
    row = slot.append("user", "set_project to /", "msg msg-u")
    _quiet_end_backend(state)
    await _run_regenerated(state, slot, {"_current_message": row}, monkeypatch)
    assert _quiet_end_taken(slot) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("hint", "owed"), [("regenerate the answer", True), ("", False)])
async def test_a_claimed_directive_record_owes_the_reply_on_a_regenerate(
    tmp_path, monkeypatch, hint, owed
):
    """A directive the turn claims from the out-of-band queue, with no marker in its
    result, reaches the applier reply-owed on a Regenerate and only then."""
    state = _directive_state(tmp_path)
    slot = state.get_or_create_slot("claimed-regenerate")
    slot._titled = True
    events = _kas_events(SHAPES["absent"](_tool_text()))
    spy = await _drive(state, slot, events, monkeypatch, regenerate_hint=hint)
    spy.assert_called_once()
    assert spy.call_args.kwargs.get("producer_reply_owed", False) is owed
