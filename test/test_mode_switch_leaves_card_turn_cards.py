"""A switch to Trust or YOLO leaves open the waiting card of a turn that takes no auto-approval.

A Dashboard card's turn asks a person for every tool call, whatever the chat's mode
(``_ChatTurn._card_origin``; an app's turn and a channel server message's untrusted
turn start the same way). The person's later switch of the chat to Trust or YOLO is
not that answer: the sweep that approves a chat's waiting cards
(``slot_approval._sweep_pending_approvals``) leaves such a card open, from both of
its callers, the mode route (``apply_approval_mode``) and one chat's own YOLO
(``mode_scope.chat_yolo_pick``). The owner's own turn is swept as before.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_mode_security_helpers import (  # noqa: F401 -- autouse fixtures, requested by name
    _hermetic_home,
    _isolate_safety_override,
)
from chat_runner_coverage_helpers import (
    _answer_card,
    _complete,
    _permission,
    _quiet_sel,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)

from kiro_crew import kept_grants, kept_yolo
from kiro_crew import safety_override as so
from kiro_crew.dashboard import (
    chat_handlers,
    chat_runner,
    chat_yolo,
    kas_workflow_triggers,
    mode_scope,
    token_secret,
    yolo_migration,
)
from kiro_crew.testing.wait import await_until

REQUEST = "req-cov-1"
#: The card field the sweep reads, by the name a saved transcript holds it under
#: (``grant_answers.CARD_TURN_META_KEY``).
CARD_TURN_META_KEY = "card_turn"

#: A turn the owner typed in their own dashboard: the turn a mode switch answers.
_OWNERS = {"_directive_user_origin": True, "_directive_owner_origin": True}
#: A Dashboard card's turn, as ``api_chat`` starts it.
_CARDS = {"_card_origin": True}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch):
    """No audit trail, no program-identity read, no Kiro Workflows router."""
    _floor_monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    _floor_monkeypatch.setattr(so, "sel", MagicMock())
    _floor_monkeypatch.setattr(kas_workflow_triggers, "recheck_step_approvals", AsyncMock())
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        yield


def _grants_reset() -> None:
    kept_grants._reset_for_tests()
    kept_yolo._reset_for_tests()
    chat_yolo._reset_for_tests()
    yolo_migration._reset_for_tests()
    so.reset_singleton()


@pytest.fixture
def grants(tmp_path, monkeypatch):
    """YOLO as a fresh gateway holds it: none live, its records under the test's home."""
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(so, "_breadcrumb_path", lambda: tmp_path / "last_grant.json")
    monkeypatch.setattr(so, "_enqueue_job", lambda job: job())
    monkeypatch.setattr(so, "resolve_configured_duration", lambda: (3600, False))
    _grants_reset()
    yield
    _grants_reset()


async def _asking_turn(tmp_path, **turn_kwargs):
    """Start one turn whose shell call asks; ``(state, slot, client, task)`` once its card waits."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    state._slots[slot.key] = slot
    _set_stream(client, [_permission(), _complete()])
    slot._empty_response_retries = 2
    waits = asyncio.Event()

    def _note_card() -> None:
        future = slot._approval_futures.get(REQUEST)
        if future is not None and not future.done():
            waits.set()

    state.push_slots_update.side_effect = _note_card
    task = asyncio.create_task(chat_runner._run_chat(state, slot, "hello", **turn_kwargs))
    # As the send route holds it: the slot reads its running turn off this task.
    slot.task = task
    asked = asyncio.ensure_future(waits.wait())
    # The turn's own end is raced, so a turn that never asks fails here by name.
    await await_until(
        asyncio.ensure_future(asyncio.wait({task, asked}, return_when=asyncio.FIRST_COMPLETED)),
        what="the turn's approval card",
    )
    asked.cancel()
    assert waits.is_set(), "the turn ended without asking"
    return state, slot, client, task


async def _end_turn(slot, task) -> None:
    """Decline a card the switch left open, and let the turn end."""
    _answer_card(slot, "rejected")
    await await_until(task, what="the turn's end")
    await _settle(slot)


def _card_meta(slot) -> dict:
    cards = [m for m in slot.messages if m.get("role") == "permission"]
    assert len(cards) == 1
    return json.loads(cards[0]["cls"])


async def _switch(state, slot, mode: str) -> None:
    """The owner picks *mode* for the chat in the dashboard's picker."""
    answer = await chat_handlers.apply_approval_mode(
        state,
        mode=mode,
        slot=slot,
        slot_key=slot.key,
        request_app="",
        cron_creator="",
        audit_caller=lambda label: label,
        owner_set=True,
    )
    assert answer.status == 200


async def _pick_chat_yolo(state, slot) -> None:
    """The owner picks YOLO for this one chat (YOLO per chat, from Settings)."""
    chat_yolo.restore_at_boot()
    chat_yolo.set_available(True)
    answer = await mode_scope.chat_yolo_pick(
        state,
        slot,
        owner_set=True,
        audit_caller=lambda label: label,
        pick=mode_scope.begin_pick(state, slot),
    )
    assert answer.status == 200 and chat_yolo.live(f"dashboard:{slot.key}")


# ── The mode route: the chat is switched to Trust or YOLO ───────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "yolo"])
async def test_a_switch_leaves_a_card_turns_waiting_card_open(tmp_path, grants, mode):
    # Given: a Dashboard card's turn in a Normal chat, its tool call waiting on a card
    state, slot, client, task = await _asking_turn(tmp_path, **_CARDS)
    waiting = slot._approval_futures[REQUEST]
    # When: the owner switches the chat to Trust or YOLO
    await _switch(state, slot, mode)
    # Then: the card still waits for a person, and the call was not approved
    assert not waiting.done()
    await _end_turn(slot, task)
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "yolo"])
async def test_a_switch_still_answers_the_owners_own_waiting_card(tmp_path, grants, mode):
    """The control: the turn the owner typed is swept as it always was."""
    state, slot, client, task = await _asking_turn(tmp_path, **_OWNERS)
    assert CARD_TURN_META_KEY not in _card_meta(slot)
    await _switch(state, slot, mode)
    assert slot._approval_futures.get(REQUEST) is None or slot._approval_futures[REQUEST].done()
    await _end_turn(slot, task)
    client.approve_tool.assert_awaited_once_with(REQUEST)


# ── One chat's own YOLO ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_chats_own_yolo_leaves_a_card_turns_waiting_card_open(tmp_path, grants):
    """The chat's own YOLO reaches no turn the owner did not send, so the card stays."""
    state, slot, client, task = await _asking_turn(tmp_path, **_CARDS)
    waiting = slot._approval_futures[REQUEST]
    await _pick_chat_yolo(state, slot)
    assert not waiting.done()
    await _end_turn(slot, task)
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_chats_own_yolo_leaves_a_marked_card_open_on_a_turn_it_reaches(
    tmp_path, grants, monkeypatch
):
    # Given: a card's turn, with the reach check that already skips it taken away
    state, slot, client, task = await _asking_turn(tmp_path, **_CARDS)
    monkeypatch.setattr(
        "kiro_crew.dashboard.effective_mode.chat_yolo_reaches", lambda _s, **_k: True
    )
    waiting = slot._approval_futures[REQUEST]
    # When: the owner turns on YOLO for this chat
    await _pick_chat_yolo(state, slot)
    # Then: the sweep runs on the chat, and the marked card still waits
    assert not waiting.done()
    await _end_turn(slot, task)
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_chats_own_yolo_still_answers_the_owners_own_waiting_card(tmp_path, grants):
    """The control: the turn the owner typed is swept as it always was."""
    state, slot, client, task = await _asking_turn(tmp_path, **_OWNERS)
    await _pick_chat_yolo(state, slot)
    await _end_turn(slot, task)
    client.approve_tool.assert_awaited_once_with(REQUEST)


# ── The mark the sweep reads ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_card_turns_card_is_marked_when_it_is_drawn(tmp_path):
    _state, slot, _client, task = await _asking_turn(tmp_path, **_CARDS)
    assert _card_meta(slot).get(CARD_TURN_META_KEY) == "1"
    await _end_turn(slot, task)


@pytest.mark.parametrize("mode", ["trust", "yolo"])
def test_the_sweep_answers_every_card_but_the_marked_one(monkeypatch, mode):
    monkeypatch.setattr(chat_handlers, "_mark_permission_resolved", lambda *a: False)
    monkeypatch.setattr(chat_handlers, "native_resolution_target", lambda _m: {})
    loop = asyncio.new_event_loop()
    try:
        slot = _slot()
        marked, plain = loop.create_future(), loop.create_future()
        slot._approval_futures = {"marked": marked, "plain": plain}
        slot.messages = [
            {
                "role": "permission",
                "cls": json.dumps({"request_id": "marked", CARD_TURN_META_KEY: "1"}),
            },
            {"role": "permission", "cls": json.dumps({"request_id": "plain"})},
        ]
        chat_handlers._sweep_pending_approvals(MagicMock(), slot, mode, lambda label: label)
        assert not marked.done()
        assert plain.result() == "approved"
    finally:
        loop.close()
