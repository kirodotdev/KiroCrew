"""Text the owner's crew did not write takes no answer from the chat's Trust or YOLO.

An app's message in the owner's chat, another dashboard user's words (a relay teammate, a
channel user with a dashboard link) and a channel server's listed sender: each opens a turn
that does not follow the chat's mode, however it reaches the chat: sent, steered, queued or
retried. The harness is ``test_trust_yolo_rule_table.py``'s; the Shared Crew preview is off.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import _make_slot, _make_state
from session_control_helpers import _busy
from test_trust_yolo_rule_table import (
    _AS_TYPED,
    _ROUTED,
    CHMOD,
    EC2_ONE,
    KINDS,
    MKFS,
    OWNER_CHAT,
    Kind,
    _confirm_ask,
    _elicitations,
    both_modes,
    chat_of,
    shell,
)

from kiro_crew.dashboard import chat_delivery, session_deliver
from kiro_crew.dashboard.chat_delivery import queue_for_next_turn
from kiro_crew.dashboard.chat_turn.steer_queue import _requeue_unconsumed_steers
from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_SESSION,
    OUTSIDE_TEXT_META_KEY,
    note_steer,
    note_turn_opener,
    opener_is_outside,
    turn_follows_chat_mode,
)
from kiro_crew.dashboard.session_approvals import CARD_META_KEY

__all__ = ["chat_of"]

#: What each production caller passes for text the owner's crew did not write.
_APP_MESSAGE = {"_turn_actor": "app"}
_OTHER_USER = {"_directive_user_origin": True, "_outside_text": True}

outside_openers = pytest.mark.parametrize(
    "opener", [_APP_MESSAGE, _OTHER_USER], ids=["app_message", "other_dashboard_user"]
)
_PLAIN = Kind("chat", {})


@outside_openers
@both_modes
@pytest.mark.asyncio
async def test_their_denied_command_is_refused_in_the_owners_own_chat(chat_of, opener, mode):
    chat = chat_of(_PLAIN, mode)
    chat.slot._session_approvals = {"deny:permissions"}
    chat.slot._deny_waivers = {"chmod 777.*"}
    await chat.turn(shell(1, CHMOD), **opener)
    assert chat.cards == {}
    assert chat.approved == []


@outside_openers
@pytest.mark.asyncio
async def test_the_owners_earlier_yes_does_not_answer_their_cloud_command(chat_of, opener):
    chat = chat_of(_PLAIN, "trust", deny_rules=False)
    chat.slot._session_approvals = {"cloud:aws ec2"}
    await chat.turn(shell(1, EC2_ONE), **opener)
    assert list(chat.cards) == ["req-1"]
    assert CARD_META_KEY not in chat.cards["req-1"]
    assert chat.approved == []


@pytest.mark.parametrize(
    ("turn", "outside"),
    [
        ({}, False),
        ({"_crew_log_actor": "user"}, False),
        ({"_crew_log_actor": "cron"}, False),
        ({"_crew_log_actor": "app"}, True),
        ({"_card_origin": True}, True),
        ({"_outside_text": True}, True),
        ({"_turn_provenance_restored": True}, True),
    ],
    ids=["unmarked", "owner", "cron", "app", "card", "marked", "read_back_from_disk"],
)
def test_which_openers_the_owners_crew_did_not_write(monkeypatch, turn, outside):
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    assert opener_is_outside(SimpleNamespace(**turn)) is outside
    slot = _make_slot("chat-1")
    note_turn_opener(slot, "user", False, outside_text=outside)
    assert turn_follows_chat_mode(slot) is not outside


@pytest.mark.parametrize("outside", [True, False])
def test_steered_text_ends_the_turns_chat_mode_only_when_it_is_not_the_crews(monkeypatch, outside):
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    slot = _make_slot("chat-1")
    note_turn_opener(slot, "user", True)
    note_steer(slot, loop_wake=False, outside_text=outside)
    assert turn_follows_chat_mode(slot) is not outside


@pytest.mark.parametrize(
    ("channel_origin", "marked"), [(True, False), (False, True)], ids=["chat_app", "other_user"]
)
@pytest.mark.asyncio
async def test_a_message_from_a_chat_app_mid_turn_is_not_marked_as_another_persons(
    tmp_path, monkeypatch, channel_origin, marked
):
    """The chat's own person writes from Slack, Discord or Telegram (``channel_handoff``):
    the channel mark alone narrows that turn, so what the crew sends after it keeps the
    chat's mode. Another dashboard user's text is marked, read or put back."""
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state, client = _make_state(tmp_path)
    slot = state._slots["chat-1"] = _busy(_make_slot("chat-1"))
    slot._acp_client = client
    note_turn_opener(slot, "user", True)

    async def _turn_ends(_text: str, *_args: Any, **_kwargs: Any) -> bool:
        _requeue_unconsumed_steers(state, slot)
        return True

    client.steer = AsyncMock(side_effect=_turn_ends)
    await chat_delivery.steer_into_running_turn(
        state, slot, "one more thing", user_origin=True, channel_origin=channel_origin
    )
    client.steer.assert_awaited_once()
    assert slot._turn_foreign_steered is marked
    entry = next(item for item in slot._queue if item["content"] == "one more thing")
    assert ((entry.get("meta") or {}).get(OUTSIDE_TEXT_META_KEY) is True) is marked


@pytest.mark.parametrize("owner", [True, False], ids=["owner", "teammate"])
@pytest.mark.asyncio
async def test_a_channel_post_steered_into_a_turn_keeps_its_mode_only_when_it_is_the_owners(
    monkeypatch, owner
):
    """A post the turn did not read opens its own turn, marked as the one it steered."""
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    slot = _busy(_make_slot("chat-1"))
    note_turn_opener(slot, "user", True)
    follows_at_the_steer: list[bool] = []

    async def _steer(_state: Any, _slot: Any, text: str, **marks: Any) -> str:
        follows_at_the_steer.append(turn_follows_chat_mode(slot))
        slot._pending_steers.append(text)
        slot._steer_user_origin[text] = marks["user_origin"]
        slot._steer_owner_origin[text] = marks["owner_origin"]
        return chat_delivery.STEER_REQUEUED

    monkeypatch.setattr(chat_delivery, "steer_into_running_turn", _steer)
    state = MagicMock()
    origin = session_deliver.peer(steer=True, owner=owner, outside_text=not owner)
    outcome = await session_deliver.deliver(state, slot, "from a channel", origin)
    assert outcome == session_deliver.DELIVERED_REQUEUED
    assert follows_at_the_steer == [owner]
    _requeue_unconsumed_steers(state, slot)
    entry = next(item for item in slot._queue if item["content"] == "from a channel")
    marks = entry.get("meta") or {}
    assert (marks.get(OUTSIDE_TEXT_META_KEY) is True) is not owner


@pytest.mark.parametrize(
    ("owner", "marked"), [(True, False), (False, True)], ids=["owner", "other_user"]
)
def test_a_persons_queued_text_is_marked_unless_the_owner_typed_it(owner, marked):
    slot = _make_slot("chat-1")
    state = SimpleNamespace(
        broadcast_ws=lambda *_a, **_k: None, sessions=None, push_slots_update=lambda: None
    )
    queue_for_next_turn(
        state,
        slot,
        "later",
        directive_user_origin=True,
        directive_owner_origin=owner,
        author={"id": "p_made_up"},
    )
    assert (slot._queue[-1]["meta"].get(OUTSIDE_TEXT_META_KEY) is True) is marked


@pytest.mark.parametrize(
    ("opener", "marked"),
    [(_OTHER_USER, True), (_APP_MESSAGE, True), ({"_directive_user_origin": True}, False)],
    ids=["other_dashboard_user", "app_message", "owners_crew"],
)
@pytest.mark.asyncio
async def test_a_retry_takes_the_chats_mode_only_when_the_first_attempt_did(
    chat_of, monkeypatch, opener, marked
):
    """A refused call queues one recovery turn: its entry carries what the turn was."""
    queued: list[dict[str, Any]] = []
    chat = chat_of(_PLAIN, "yolo")
    real = type(chat.slot).queue_insert

    def _insert(slot: Any, *args: Any, **kwargs: Any) -> Any:
        queued.append(dict(kwargs.get("meta") or {}))
        return real(slot, *args, **kwargs)

    monkeypatch.setattr(type(chat.slot), "queue_insert", _insert)
    await chat.turn(shell(1, MKFS), answers={"req-1": "rejected"}, **opener)
    assert queued, "the refusal queued no recovery"
    assert (queued[0].get(OUTSIDE_TEXT_META_KEY) is True) is marked


@pytest.mark.parametrize("kind", KINDS, ids=lambda kind: kind.name)
@both_modes
@pytest.mark.asyncio
async def test_a_native_crew_childs_confirm_only_ask_is_accepted_too(
    chat_of, monkeypatch, kind, mode
):
    """The native-crew rung approves a live child's call before the mode's own rung does."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_native_crew_should_auto_approve", lambda *_a, **_k: True)
    chat = chat_of(kind, mode)
    child: dict[str, Any] = {"sub_session_id": "child-1", "child_calls_marked": True, **_ROUTED}
    await chat.turn(shell(1, "ls", **child), _confirm_ask("call-1"))
    assert chat.approved == ["req-1"]
    assert _elicitations(chat) == ["accept"]


@pytest.mark.asyncio
async def test_an_apps_expiring_grant_answers_ordinary_calls_alone(chat_of, monkeypatch):
    """``_trust_scope`` is an app's grant, not the owner's Trust: a cloud command asks, and
    the owner's yes to it covers that one call."""
    from kiro_crew.dashboard import chat_runner

    chat = chat_of(OWNER_CHAT, "normal", deny_rules=False)
    chat.slot._trust_scope = "app:made-up:1"
    monkeypatch.setattr(chat_runner, "_slot_is_trusted", lambda _slot, **_k: True)
    await chat.turn(shell(1, "ls"), shell(2, EC2_ONE), answers={"req-2": "approved"})
    assert chat.approved == ["req-1", "req-2"]
    assert list(chat.cards) == ["req-2"]
    assert CARD_META_KEY not in chat.cards["req-2"]
    assert chat.slot._session_approvals == set()


@pytest.mark.asyncio
async def test_the_owners_next_typed_turn_follows_the_mode_again(chat_of):
    chat = chat_of(_PLAIN, "trust")
    await chat.turn(shell(1, CHMOD), **_APP_MESSAGE)
    assert chat.cards == {}
    await chat.turn(shell(2, CHMOD), answers={"req-2": DENY_OVERRIDE_SESSION}, **_AS_TYPED)
    assert chat.approved == ["req-2"]
