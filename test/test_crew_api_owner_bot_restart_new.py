# SPDX-License-Identifier: Apache-2.0
"""A Bot restart with ``conversation: "new"``: the next engine starts on an empty conversation.

The clear runs for real down to the session manager's ``discard_conversation``, which is a
double: what is pinned is when it is called, what goes with the old conversation, and that
an answer with ``replaced: false`` leaves nothing behind that drops the conversation later.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_crew_api_owner_bot_restart as base
from chat_test_helpers import _make_state
from crew_pause_store import isolate_pause_store
from guide_route_helpers import run_guide_app
from member_goals_helpers import ORDINARY, _seed, _slug

from kiro_crew import crew_pause
from kiro_crew import members as members_mod
from kiro_crew.dashboard import chat_handlers, chat_runner, conversation_clear
from kiro_crew.dashboard import crew_api_owner_bot_new_conversation as new
from kiro_crew.dashboard import crew_api_owner_bot_restart as restart
from kiro_crew.dashboard import stop_report_hold
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTOMATION_NOTICE_KIND,
    SUBAGENT_COMPLETION_KIND,
)
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

KEY = base.KEY


@pytest.fixture
def chat(tmp_path, monkeypatch) -> SimpleNamespace:
    isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    state = _make_state(tmp_path)
    provider = MagicMock()
    provider.has_active_turn = MagicMock(return_value=False)
    state.sessions.get_provider = MagicMock(return_value=provider)
    state.sessions.reset = AsyncMock(side_effect=AssertionError("a Reload keeps the conversation"))
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.start_in_flight = MagicMock(return_value=False)
    state.subagents = None
    slot = state.get_or_create_slot(KEY, mode=members_mod.DM_SLOT_MODE, agent=ORDINARY)
    resets: list[tuple[str, str | None]] = []
    starts: list[Any] = []

    async def record(slug: str, member: str | None, _at: str) -> bool:
        resets.append((slug, member))
        return True

    async def stop(_state, the_slot, **_kwargs):
        stop_report_hold.hold(_state, the_slot)
        the_slot.task.ended, the_slot.task = True, None
        return {"ok": True}

    async def drain(_state, the_slot, **_kwargs):
        drained.append([item["id"] for item in the_slot._queue])

    drained: list[list[str]] = []
    monkeypatch.setattr(conversation_clear, "record_reset", record)
    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", lambda *_a, **_k: starts.append(1))
    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stop)
    monkeypatch.setattr(base.crew_pause_handlers, "drain_held_queue", drain)
    monkeypatch.setattr(new, "REPORTS_WAIT_SECS", 0.0)
    return SimpleNamespace(
        state=state, slot=slot, resets=resets, starts=starts, drained=drained, provider=provider
    )


def _discards(chat) -> int:
    return chat.state.sessions.discard_conversation.await_count


async def _restarted(chat) -> tuple[int, dict[str, Any]]:
    answer = await restart._restarted(chat.state, chat.slot, ORDINARY, "rid", new_for="scout")
    lifts = [t for t in chat.state._background_tasks if "_let_queue_go" in repr(t.get_coro())]
    await asyncio.gather(*lifts)
    return base._body(answer)


def _report(**more: Any) -> dict[str, Any]:
    return {
        "id": "r1",
        "content": "the old helper is done",
        "kind": SUBAGENT_COMPLETION_KIND,
    } | more


def _assert_kept(chat, answer: tuple[int, dict[str, Any]], code: str) -> None:
    status, body = answer
    assert (status, body["error"]["code"], body["error"]["replaced"]) == (409, code, False)
    assert chat.slot._pending_discard_conversation_key is None, "no later turn end drops it"
    assert chat.resets == []
    assert not stop_report_hold.holds(chat.slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True])
async def test_the_next_engine_starts_empty_and_the_old_report_goes(chat, running) -> None:
    """The report of a sub-agent that ended before does not reach the new conversation."""
    if running:
        base._run(chat.slot)
    chat.slot._queue.append(_report())
    status, body = await _restarted(chat)
    assert (status, body["stopped"], body["replaced"], body["queued"]) == (200, running, True, 0)
    assert chat.state.sessions.discard_conversation.await_args.kwargs["replay"] is False
    assert (chat.slot._queue, chat.slot._held_reports) == ([], [])
    assert chat.resets == [("scout", ORDINARY)], "the dashboard folds the earlier messages"
    assert len(chat.starts) == 1
    assert chat_runner.CONVERSATION_CLEARED in json.dumps(chat.slot.messages, default=str)
    assert not stop_report_hold.holds(chat.slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["queue", "steer", "held"])
async def test_a_message_that_waits_refuses_it_before_the_stop(chat, where) -> None:
    base._run(chat.slot)
    if where == "steer":
        chat.slot._pending_steers.append("wait")
    else:
        held = {RESTORED_QUEUE_KEY: True} if where == "held" else {}
        chat.slot._queue.append({"id": "q1", "content": "next", **held})
    base._assert_untouched(await _restarted(chat), "slot_queue_pending")
    assert chat.slot.turn_running and _discards(chat) == 0


@pytest.mark.asyncio
async def test_a_gateway_notice_is_no_message_and_stays(chat) -> None:
    chat.slot._queue.append({"id": "n1", "content": "notice", "kind": AUTOMATION_NOTICE_KIND})
    status, body = await _restarted(chat)
    assert (status, body["queued"]) == (200, 1)
    assert chat.drained == [["n1"]]


@pytest.mark.asyncio
async def test_a_message_that_arrives_meanwhile_runs_after_it(chat, monkeypatch) -> None:
    async def arrive(_state, _session) -> None:
        chat.slot._queue.append({"id": "late", "content": "sent meanwhile"})

    monkeypatch.setattr(restart, "_stop_sub_agents", arrive)
    status, body = await _restarted(chat)
    assert (status, body["queued"], _discards(chat)) == (200, 1, 1)
    assert chat.drained == [["late"]]


@pytest.mark.asyncio
async def test_a_turn_that_ran_meanwhile_keeps_the_conversation(chat, monkeypatch) -> None:
    """A message found the chat idle while its sub-agents were stopped; its turn is over."""

    async def turn(_state, _session) -> None:
        stop_report_hold.release(chat.state, chat.slot)

    monkeypatch.setattr(restart, "_stop_sub_agents", turn)
    _assert_kept(chat, await _restarted(chat), "turn_started")
    assert _discards(chat) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before-the-clear", "at-its-lock", "admitted-at-its-lock"])
async def test_a_turn_whose_engine_still_starts_keeps_the_conversation(
    chat, monkeypatch, when
) -> None:
    """That turn has no engine yet and has not ended the hold; it loads the old conversation."""
    chat.state.sessions.get_provider.return_value = None
    if when == "before-the-clear":
        reports_are_in = new._reports_are_in

        async def then_a_turn(*args) -> bool:
            arrived = await reports_are_in(*args)
            base._run(chat.slot)
            return arrived

        monkeypatch.setattr(new, "_reports_are_in", then_a_turn)
    else:

        async def discard(_key, *, refuse_if, **_kwargs) -> bool:
            if when == "at-its-lock":
                base._run(chat.slot)
            else:
                chat.slot._turn_admission_reserved = True
            return not refuse_if()

        chat.state.sessions.discard_conversation.side_effect = discard
    _assert_kept(chat, await _restarted(chat), "turn_started")
    assert chat.slot.running and chat.starts == []


@pytest.mark.asyncio
async def test_the_clear_waits_for_the_engine_a_hard_stop_starts(chat) -> None:
    """That engine loads the old conversation: a clear before it is there drops nothing."""
    starts = iter([True, True, False])
    chat.state.sessions.start_in_flight.side_effect = lambda _key: next(starts)

    async def discard(*_args, **_kwargs) -> bool:
        assert next(starts, None) is None, "the start has ended"
        return True

    chat.state.sessions.discard_conversation.side_effect = discard
    base._run(chat.slot)
    status, body = await _restarted(chat)
    assert (status, body["replaced"], _discards(chat)) == (200, True, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["the-wait-runs-out", "at-the-clears-lock"])
async def test_an_engine_that_still_loads_the_old_conversation_keeps_it(
    chat, monkeypatch, when
) -> None:
    if when == "the-wait-runs-out":
        monkeypatch.setattr(restart, "START_WAIT_SECS", 0.0)
        chat.state.sessions.start_in_flight.return_value = True
    else:
        chat.state.sessions.restoring_start_in_flight = MagicMock(return_value=True)
        chat.state.sessions.discard_conversation.side_effect = (
            lambda _key, *, refuse_if, **_kwargs: not refuse_if()
        )
    _assert_kept(chat, await _restarted(chat), "engine_busy")
    assert _discards(chat) == (0 if when == "the-wait-runs-out" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["session-busy", "sub-agent-left"])
async def test_a_refused_clear_is_taken_back_with_its_reports(chat, why) -> None:
    chat.slot._queue.append(_report())
    if why == "session-busy":
        chat.state.sessions.discard_conversation.return_value = False
    else:
        chat.state.subagents = MagicMock()
        chat.state.subagents.cancel_for_parent = AsyncMock(return_value=(0, 0))
        chat.state.subagents.cancel = AsyncMock()
        chat.state.subagents.running_agents_for = MagicMock(return_value=[{"id": "slow"}])
    _assert_kept(chat, await _restarted(chat), "engine_busy")
    assert chat.drained == [["r1"]], "the old conversation still gets its report"


@pytest.mark.asyncio
async def test_a_discard_the_bot_asked_for_itself_stays_owed(chat) -> None:
    chat.state.sessions.discard_conversation.return_value = False
    chat.slot._pending_discard_conversation_key = "dashboard:" + KEY
    status, body = await _restarted(chat)
    assert (status, body["error"]["replaced"]) == (409, False)
    assert chat.slot._pending_discard_conversation_key == "dashboard:" + KEY


@pytest.mark.asyncio
async def test_an_engine_that_cannot_start_does_not_say_the_conversation_is_kept(
    chat, monkeypatch
) -> None:
    """The old conversation is gone by then: ``replaced: false`` would say it is kept."""

    def schedule(_state, slot, *, on_ended=None, **_kwargs):
        async def start() -> None:
            slot._eager_spawn_failures += 1

        slot._eager_spawn_task = asyncio.get_running_loop().create_task(start())

    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", schedule)
    status, body = await _restarted(chat)
    assert (status, body["replaced"]) == (200, True)
    assert chat.slot._eager_spawn_failures == 1, "the answer waited for the start"


@pytest.mark.asyncio
async def test_a_paused_bots_stopped_turn_goes_with_the_conversation(chat) -> None:
    crew_pause.pause(KEY, ["worker-1"], [KEY, "worker-1"])
    status, _body = await _restarted(chat)
    assert status == 200
    assert crew_pause.record(KEY)["stopped"] == ["worker-1"]
    assert crew_pause.root_paused(KEY)


# ── the route ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "want"),
    [
        (None, False),
        ({}, False),
        ({"conversation": "keep"}, False),
        ({"conversation": "new"}, True),
        ({"conversation": "other"}, None),
        ({"conversation": None}, None),
        ({"conversation": ["new"]}, None),
        ({"conversation": "new", "force": True}, None),
        ([], None),
    ],
)
def test_the_body_holds_conversation_alone(chat, monkeypatch, body, want) -> None:
    """*want*: whether the restart is asked for an empty conversation; None is a 400."""
    _seed()
    members_mod.write_dm_binding(_slug(ORDINARY), member=ORDINARY, slot_key=KEY)
    asked: list[bool] = []

    async def restarted(*_args, new_for: str | None = None):
        asked.append(new_for is not None)
        return restart.web.json_response({})

    monkeypatch.setattr(restart, "_restarted", restarted)

    async def go(client):
        path = base.PATH.format(slug=_slug(ORDINARY))
        r = await client.post(path, headers={"X-Test-Auth": "owner"}, json=body)
        return r.status, await r.json()

    status, answer = run_guide_app(go, chat.state, extra_routes=[base._route()])
    if want is None:
        assert (status, answer["error"]["code"], asked) == (400, "invalid_request", [])
    else:
        assert (status, asked) == (200, [want])
