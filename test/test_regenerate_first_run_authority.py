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

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.history_schema import PERSON_AUTHORITY_WITHHELD_META_KEY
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
    return regenerated["_directive_user_origin"]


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
