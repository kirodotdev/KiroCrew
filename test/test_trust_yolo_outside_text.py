"""Text the owner's crew did not write takes no answer from the chat's Trust or YOLO.

An app's message in the owner's chat, another dashboard user's words (a relay teammate, a
channel user with a dashboard link) and a channel server's listed sender: each opens a turn
that does not follow the chat's mode, however it reaches the chat: sent, steered, queued,
retried, continued, or passed on by such a turn to another chat. The harness is
``test_trust_yolo_rule_table.py``'s; the Shared Crew preview is off.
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
    _PEER,
    _ROUTED,
    _TYPED,
    CHMOD,
    EC2_ONE,
    KINDS,
    MKFS,
    OWNER_CHAT,
    Kind,
    _confirm_ask,
    _elicitations,
    answered,
    both_modes,
    chat_of,
    shell,
)

from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard import chat_delivery, outside_text, session_deliver
from kiro_crew.dashboard.archived_prefix import request_marks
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
from kiro_crew.dashboard.slot_queue_repository import APPROVAL_OPENER_KEY
from kiro_crew.messaging import owner_grants
from kiro_crew.shared_crew.attribution import author_stamp
from kiro_crew.shared_crew.contracts import Principal, PrincipalKind
from kiro_crew.testing.wait import finished

__all__ = ["chat_of"]

#: What each production caller passes for text the owner's crew did not write.
_APP_MESSAGE = {"_turn_actor": "app"}
_OTHER_USER = {"_directive_user_origin": True}

outside_openers = pytest.mark.parametrize(
    "opener",
    [
        _APP_MESSAGE,
        _OTHER_USER,
        answered(actor="app", outside=True),
        answered(user=True, outside=True),
        answered(card=True, outside=True),
    ],
    ids=[
        "app_message",
        "other_dashboard_user",
        "approval_answered_of_an_app",
        "approval_answered_of_another_user",
        "approval_answered_of_a_card",
    ],
)
_PLAIN = Kind("chat", {})

#: Queue entries, with the origin marks and the meta mark their producers leave.
_BY_THE_OWNER = {**_OTHER_USER, "_directive_owner_origin": True}
_BY_THE_CREW = {**_OTHER_USER, "meta": {OUTSIDE_TEXT_META_KEY: False}}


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
        (_OTHER_USER, True),
        ({**_OTHER_USER, "_directive_owner_origin": True}, False),
        ({**_OTHER_USER, "_directive_channel_origin": True}, False),
        ({**_OTHER_USER, "_queued_entries": (_BY_THE_OWNER,)}, False),
        ({**_OTHER_USER, "_queued_entries": (_BY_THE_OWNER, _OTHER_USER)}, True),
        ({"_queued_entries": ({}, _OTHER_USER)}, True),
        ({**_OTHER_USER, "_queued_entries": (_BY_THE_CREW,)}, False),
        ({"_queued_entries": ({"meta": {OUTSIDE_TEXT_META_KEY: True}},)}, True),
    ],
    ids=[
        "unmarked",
        "an_actor_alone",
        "cron",
        "app",
        "card",
        "marked",
        "read_back_from_disk",
        "another_person",
        "the_owner",
        "a_channel_message",
        "the_owners_queued_send",
        "another_persons_send_in_the_batch",
        "another_persons_send_beside_a_peers",
        "a_retry_said_to_be_the_crews",
        "an_entry_said_to_be_outside",
    ],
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
def test_a_persons_queued_text_is_outside_unless_the_owner_typed_it(owner, marked):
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
    assert opener_is_outside(SimpleNamespace(_queued_entries=tuple(slot._queue))) is marked


def _queued_retries(chat: Any, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The entries the chat's turns put at the queue's head, as they are put there."""
    queued: list[dict[str, Any]] = []
    real = type(chat.slot).queue_insert

    def _insert(slot: Any, *args: Any, **kwargs: Any) -> Any:
        qid = real(slot, *args, **kwargs)
        queued.append(next(item for item in slot._queue if item["id"] == qid))
        return qid

    monkeypatch.setattr(type(chat.slot), "queue_insert", _insert)
    return queued


@pytest.mark.parametrize("someone_else_steers", [False, True])
@pytest.mark.asyncio
async def test_a_retry_may_use_the_yes_its_first_attempt_was_told_of(
    chat_of, monkeypatch, someone_else_steers
):
    """And not once another's text reached that attempt: the retry repeats it."""
    chat = chat_of(_PLAIN, "yolo")
    queued = _queued_retries(chat, monkeypatch)

    def _steer() -> None:
        note_steer(chat.slot, loop_wake=False, outside_text=True)

    script = [_steer, shell(1, MKFS)] if someone_else_steers else [shell(1, MKFS)]
    opener = {**answered(card=True, outside=True), "_synthetic_payload": False}
    await chat.turn(*script, answers={"req-1": "rejected"}, **opener)
    assert queued, "the refusal queued no recovery"
    assert (queued[0].get(APPROVAL_OPENER_KEY) == "made-up") is not someone_else_steers


@pytest.mark.parametrize(
    ("opener", "crew_steers", "outside"),
    [
        (_OTHER_USER, False, True),
        (_APP_MESSAGE, False, True),
        (_PEER, False, False),
        (_TYPED, False, False),
        (_TYPED, True, False),
    ],
    ids=["other_dashboard_user", "app_message", "a_peer", "the_owner", "owner_then_a_peers_steer"],
)
@pytest.mark.asyncio
async def test_a_retry_takes_the_chats_mode_only_when_the_first_attempt_did(
    chat_of, monkeypatch, opener, crew_steers, outside
):
    """A refused call queues one recovery turn, whose entry the drain hands to its turn. A
    peer's steer takes the owner mark off the retry, and the retry is the crew's all the
    same."""
    chat = chat_of(_PLAIN, "yolo")
    queued = _queued_retries(chat, monkeypatch)

    def _a_peer_steers() -> None:
        chat.slot._turn_owner_sent = False
        note_steer(chat.slot, loop_wake=False)

    script = [_a_peer_steers, shell(1, MKFS)] if crew_steers else [shell(1, MKFS)]
    await chat.turn(*script, answers={"req-1": "rejected"}, **opener)
    assert queued, "the refusal queued no recovery"
    assert opener_is_outside(SimpleNamespace(_queued_entries=(queued[0],))) is outside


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


# ── The answer a row keeps, for the Continue that runs its request again ──


def _continue_is_outside(rows: list[dict[str, Any]]) -> bool:
    """What a Continue of the chat whose window is *rows* reads."""
    return request_marks(reversed(rows), "", SimpleNamespace(key="s")).is_outside()


@pytest.mark.parametrize(
    ("opener", "outside"),
    [(_APP_MESSAGE, True), (_OTHER_USER, True), (_TYPED, False), (_PEER, False)],
    ids=["app_message", "other_dashboard_user", "the_owner", "a_peer"],
)
@pytest.mark.asyncio
async def test_a_request_keeps_whether_its_last_run_took_the_mode(chat_of, opener, outside):
    chat = chat_of(_PLAIN, "yolo")
    row = chat.slot.append("user", "hello", "msg msg-u")
    await chat.turn(shell(1, "ls"), _current_message=row, **opener)
    assert _continue_is_outside([row]) is outside
    await chat.turn(shell(2, "ls"), _current_message=row, **_TYPED)
    assert _continue_is_outside([row]) is False


_THEIRS = {"role": "user", "meta": {OUTSIDE_TEXT_META_KEY: True}}
_TEAMMATE = author_stamp(Principal(id="p_made_up", kind=PrincipalKind.HUMAN))


@pytest.mark.asyncio
async def test_a_loops_turn_says_it_took_the_mode_on_its_own_row(chat_of):
    """Else a Continue of it reads the user row above, which may be another person's."""
    chat = chat_of(_PLAIN, "yolo")
    row = chat.slot.append("nudge", "go on", "msg msg-n")
    await chat.turn(shell(1, "ls"), _current_message=row, _directive_self_wake=True)
    assert _continue_is_outside([_THEIRS, row]) is False


@pytest.mark.parametrize(
    ("rows", "outside"),
    [
        ([{"role": "user", "meta": {OUTSIDE_TEXT_META_KEY: True}}, {"role": "assistant"}], True),
        ([{"role": "user"}, {"role": "inject", "meta": {OUTSIDE_TEXT_META_KEY: True}}], True),
        ([{"role": "user", "meta": {"channelOrigin": True}}], True),
        ([{"role": "user", "meta": {OUTSIDE_TEXT_META_KEY: True}}, {"role": "user"}], False),
        # A loop's or a cron delivery's turn after their message is the crew's own.
        ([_THEIRS, {"role": "nudge", "meta": {OUTSIDE_TEXT_META_KEY: False}}], False),
        ([_THEIRS, {"role": "subagent"}], True),
        # The owner's steer into their turn does not make the turn the owner's.
        ([_THEIRS, {"role": "user", "meta": {"steer": True}}], True),
        # A row saved before rows had the mark, by the author the server stamped on it.
        ([{"role": "user", "meta": {"author": _TEAMMATE}}], True),
        ([], False),
    ],
    ids=[
        "their_message",
        "an_apps_message_after",
        "a_channels",
        "a_newer_message",
        "a_loops_turn_after",
        "a_note_after",
        "the_owners_steer_into_it",
        "an_unmarked_teammates",
        "empty",
    ],
)
def test_a_continue_reads_the_newest_request(rows, outside):
    assert _continue_is_outside(rows) is outside


# ── Text such a turn sends to another chat ──


def _sending_chat(state: Any, **turn: Any) -> Any:
    """``chat-9`` with a turn running, opened as *turn* says."""
    slot = state._slots["chat-9"] = _busy(_make_slot("chat-9"))
    opener = SimpleNamespace(**turn)
    note_turn_opener(
        slot,
        getattr(opener, "_crew_log_actor", "user"),
        turn.get("_directive_owner_origin", False),
        outside_text=opener_is_outside(opener),
    )
    return slot


@pytest.mark.parametrize(
    ("turn", "outside"),
    [
        (_BY_THE_OWNER, False),
        ({"_crew_log_actor": "cron"}, False),
        ({"_crew_log_actor": "autonudge"}, False),
        ({}, False),
        (_OTHER_USER, True),
        ({"_crew_log_actor": "app"}, True),
        ({"_card_origin": True}, True),
        ({"_outside_text": True}, True),
    ],
    ids=["owner", "cron", "loop", "a_peer", "other_user", "app", "card", "listed_sender"],
)
def test_what_a_turn_sends_is_the_crews_when_the_turn_is(tmp_path, monkeypatch, turn, outside):
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state, _client = _make_state(tmp_path)
    _sending_chat(state, **turn)
    assert outside_text.sender_is_outside(state, "dashboard:chat-9") is outside


@pytest.mark.parametrize(
    "mark", ["_turn_channel_narrowed", "_turn_foreign_steered", "_turn_run_from_channel"]
)
def test_text_from_a_turn_outside_words_reached_is_outside(tmp_path, monkeypatch, mark):
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state, _client = _make_state(tmp_path)
    slot = _sending_chat(state)
    setattr(slot, mark, True)
    assert outside_text.sender_is_outside(state, "dashboard:chat-9") is True


@pytest.mark.parametrize(
    ("key", "outside"),
    [
        ("dashboard:chat-9", False),
        ("slack:1700000000.000100", True),
        ("telegram:direct:42", False),
    ],
    ids=["an_idle_chat", "a_channel_conversation", "the_owners_direct_message"],
)
def test_a_session_with_no_turn_here_is_the_crews_unless_it_is_a_channels(tmp_path, key, outside):
    state, _client = _make_state(tmp_path)
    state._slots["chat-9"] = _make_slot("chat-9")
    assert outside_text.sender_is_outside(state, key) is outside


def test_a_direct_message_from_someone_else_is_outside(tmp_path):
    """Their turn gets none of the owner's grants, so neither does what it sends."""
    state, _client = _make_state(tmp_path)
    with owner_grants.withheld_turn("telegram:direct:42", False):
        assert outside_text.sender_is_outside(state, "telegram:direct:42") is True


@pytest.mark.parametrize("own", [True, False], ids=["the_run", "a_slack_reply_under_its_post"])
def test_a_jobs_session_sends_as_the_crew_while_the_jobs_own_turn_holds_it(tmp_path, own):
    state, _client = _make_state(tmp_path)
    mode = lambda: ""  # noqa: E731
    if own:
        run_mode.begin("cron:nightly", mode)
    assert outside_text.sender_is_outside(state, "cron:nightly") is not own


@pytest.mark.parametrize("follows", [True, False], ids=["owners", "another_persons"])
def test_a_sub_agent_sends_as_the_turn_that_started_it(tmp_path, follows):
    state, _client = _make_state(tmp_path)
    run = SimpleNamespace(
        id="made-up",
        done=False,
        started=1.0,
        app="",
        root_session_key="dashboard:chat-9",
        parent_session_key="dashboard:chat-9",
        _deny_follows_chat_mode=follows,
    )
    state.subagents = SimpleNamespace(_agents={"made-up": run})
    assert outside_text.sender_is_outside(state, "subagent:made-up") is not follows


@pytest.mark.asyncio
async def test_what_an_outside_turn_sends_runs_in_the_target_with_no_mode(chat_of, monkeypatch):
    """The target is on YOLO and allowed the kind before: neither answers the sent text."""
    chat = chat_of(_PLAIN, "yolo")
    chat.slot._session_approvals = {"deny:permissions"}
    ran: list[dict[str, Any]] = []

    async def _turn(_state: Any, _slot: Any, _prompt: str, **marks: Any) -> None:
        ran.append(marks)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _turn)
    origin = session_deliver.peer(steer=False, caller_key="chat-9", outside_text=True)
    await session_deliver.deliver(chat.state, chat.slot, "please chmod it", origin)
    await finished(chat.slot.task, "the started turn")
    await chat.turn(shell(1, CHMOD), **ran[0])
    assert chat.cards == {}
    assert chat.approved == []
