"""A Conductor thread admits every shared user (``slack.shared_access``), not only its starter.

A shared user's message in a Conductor thread the owner started reaches the
conductor and is recorded as that person's turn. What stays the owner's is pinned
here too: Trust, ``/kirocrew approval``, a card another person's turn posted, the
words that change what the thread is, a Channel Conductor and a code channel. A
thread joined to a Bot's chat already admitted a shared user and still does.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import pytest
from slack_owner_trust_helpers import run_shared_users_at_owner_trust
from test_slack_conductor_thread_commands import (  # noqa: F401
    OTHER_SHARED,
    OWNER,
    PRIVATE,
    SHARED,
    STRANGER,
    TEAM,
    THREAD,
    _bind,
    _cfg,
    _click,
    _gate,
    _on,
    _shared_confirmed,
    _Slack,
    _slash_gate,
)

from kiro_crew.dashboard.session_control_parts import code_channel_exemption as ex
from kiro_crew.slack import conductor_thread as ct
from kiro_crew.slack import handler as _handler
from kiro_crew.slack import shared_access
from kiro_crew.slack.code_channels.shared_refusal import (
    shared_user_refused_for_slot,
    shared_user_refused_in,
)
from kiro_crew.slack.code_channels.store import Binding, store
from kiro_crew.slack.turn_requester import turn_requester


@pytest.fixture(autouse=True)
def _shared_users_at_owner_trust(monkeypatch):
    """These tests cover the ``owner`` trust level (``slack.shared_access.trust``)."""
    run_shared_users_at_owner_trust(monkeypatch)


CODE_CHANNEL = "C0CODE00001"
OTHER_BOT = "U0OTHERBOT1"


def _slot(key: str = "chat-conductor", *, running: bool = False) -> MagicMock:
    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=running)
    slot.key = key
    slot.linked_session_key = "slack:t"
    slot._queue = []
    slot.queue_append = MagicMock(return_value="q1")
    return slot


async def _route(
    monkeypatch, slot: Any, user: str, turn: asyncio.Event, text: str = "hello"
) -> Any:
    """Route *user*'s reply in the thread through the linked-thread route, refusals unpatched."""
    from kiro_crew.slack.code_channels import routing

    async def _parked_turn(*_a: Any, **_k: Any) -> None:
        await turn.wait()

    state = MagicMock()
    state.get_linked_slot = MagicMock(return_value=slot)
    state._background_tasks = set()
    state._slots = {}
    monkeypatch.setattr(_handler, "_dashboard_state", state)
    monkeypatch.setattr(routing, "shared_user_refused_unbound", AsyncMock(return_value=False))
    monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", _parked_turn)
    return await _handler.route_linked_thread(text, "slack:t", user, PRIVATE, _Slack(), THREAD)


@pytest.fixture(autouse=True)
def _no_author_record():
    ex.forget_senders()
    yield
    ex.forget_senders()


# ── the message reaches the conductor, as that person's turn ──────────────


@pytest.mark.asyncio
async def test_a_shared_users_message_runs_as_their_turn_in_the_owners_thread(monkeypatch):
    """The report: admitted at the shared-access gate, then dropped as owner-only."""
    binding = _bind()
    _shared_confirmed(monkeypatch)
    slot, turn = _slot(), asyncio.Event()
    assert await _route(monkeypatch, slot, SHARED, turn) is _handler.LinkedRoute.ROUTED
    assert turn_requester(slot) == SHARED  # their own cards answer to them
    assert ex._recorded_senders(slot) == (frozenset({SHARED}), False)  # never the owner
    slot._turn_channel_origin = True
    assert ex._sender_refusal(slot, binding) == ""  # the conductor may still conduct
    turn.set()
    await slot.task


def test_a_thread_many_shared_users_wrote_in_can_still_dispatch(monkeypatch):
    """The author record holds the owner and a list of shared users, not only two people."""
    people = [f"U0SHARED{n:03d}" for n in range(1, 41)]
    binding = _bind()
    cfg = SimpleNamespace(
        slack=SimpleNamespace(
            shared_access=SimpleNamespace(enabled=True, user_ids=people, verify_with_slack=False)
        )
    )
    monkeypatch.setattr(_handler, "_orch_cfg", cfg)
    monkeypatch.setattr(
        shared_access,
        "_verdicts",
        {
            person: shared_access.Verdict(person, True, shared_access.REASON_LISTED)
            for person in people
        },
    )
    slot = _slot()
    for person in (OWNER, *people):
        ex.note_channel_sender(slot, person)
    slot._turn_channel_origin = True
    assert ex._sender_refusal(slot, binding) == ""


def test_shrinking_shared_list_keeps_recorded_authors_without_overflow(monkeypatch):
    people = [f"U0SHARED{n:03d}" for n in range(1, 9)]
    binding = _bind()
    cfg = SimpleNamespace(
        slack=SimpleNamespace(
            shared_access=SimpleNamespace(enabled=True, user_ids=people, verify_with_slack=False)
        )
    )
    monkeypatch.setattr(_handler, "_orch_cfg", cfg)
    monkeypatch.setattr(
        shared_access,
        "_verdicts",
        {
            person: shared_access.Verdict(person, True, shared_access.REASON_LISTED)
            for person in people
        },
    )
    slot = _slot()
    for person in (OWNER, *people):
        ex.note_channel_sender(slot, person)
    slot._turn_channel_origin = True
    assert ex._sender_refusal(slot, binding) == ""

    cfg.slack.shared_access.user_ids = people[:-1]
    ex.note_channel_sender(slot, OWNER)
    assert ex._sender_refusal(slot, binding) == (
        "the channel's session has been driven from Slack by someone other than the owner"
    )
    assert ex._recorded_senders(slot) == (frozenset({OWNER, *people}), False)

    cfg.slack.shared_access.user_ids = people
    assert ex._sender_refusal(slot, binding) == ""


def test_replacing_a_shared_user_keeps_every_author_without_overflow(monkeypatch):
    people = [f"U0SHARED{n:03d}" for n in range(1, 9)]
    newcomer = "U0SHARED009"
    binding = _bind()
    cfg = SimpleNamespace(
        slack=SimpleNamespace(
            shared_access=SimpleNamespace(enabled=True, user_ids=people, verify_with_slack=False)
        )
    )
    monkeypatch.setattr(_handler, "_orch_cfg", cfg)
    monkeypatch.setattr(
        shared_access,
        "_verdicts",
        {
            person: shared_access.Verdict(person, True, shared_access.REASON_LISTED)
            for person in (*people, newcomer)
        },
    )
    slot = _slot()
    for person in (OWNER, *people):
        ex.note_channel_sender(slot, person)
    slot._turn_channel_origin = True
    assert ex._sender_refusal(slot, binding) == ""

    cfg.slack.shared_access.user_ids = [*people[:-1], newcomer]
    ex.note_channel_sender(slot, newcomer)
    assert ex._sender_refusal(slot, binding) == (
        "the channel's session has been driven from Slack by someone other than the owner"
    )
    assert ex._recorded_senders(slot) == (frozenset({OWNER, *people, newcomer}), False)

    cfg.slack.shared_access.user_ids = [*people, newcomer]
    assert ex._sender_refusal(slot, binding) == ""


def test_named_and_unnamed_authors_refuse_when_shared_access_is_off(monkeypatch):
    binding = _bind()
    cfg = SimpleNamespace(
        slack=SimpleNamespace(shared_access=SimpleNamespace(enabled=False, user_ids=[]))
    )
    monkeypatch.setattr(_handler, "_orch_cfg", cfg)
    slot = _slot()
    for n in range(9):
        ex.note_channel_sender(slot, f"U0SHARED{n:03d}")
    slot._turn_channel_origin = True
    assert ex._sender_refusal(slot, binding) == (
        "the channel's session has been driven from Slack by someone other than the owner"
    )
    assert ex._recorded_senders(slot) == (
        frozenset(f"U0SHARED{n:03d}" for n in range(9)),
        False,
    )

    ex.note_channel_sender(slot, "")
    assert ex._sender_refusal(slot, binding) == (
        "the channel's session has been driven by a Slack author who could not be named"
    )


@pytest.mark.asyncio
async def test_a_message_sent_while_the_conductor_is_busy_is_queued(monkeypatch):
    _bind()
    _shared_confirmed(monkeypatch)
    busy = asyncio.Event()
    slot = _slot(running=True)
    slot.task = asyncio.ensure_future(busy.wait())
    assert await _route(monkeypatch, slot, SHARED, asyncio.Event()) is _handler.LinkedRoute.ROUTED
    slot.queue_append.assert_called_once()
    assert turn_requester(slot) == ""  # the running turn is not theirs
    busy.set()
    await slot.task


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [STRANGER, OTHER_BOT, OTHER_SHARED])
async def test_anyone_else_is_still_refused_at_the_route(monkeypatch, user):
    """A stranger, another bot, and a listed person who is not confirmed."""
    _bind()
    _shared_confirmed(monkeypatch)
    monkeypatch.setattr(_handler, "is_shared_listed", lambda u: u in (SHARED, OTHER_SHARED))
    slot = _slot()
    routed = await _route(monkeypatch, slot, user, asyncio.Event())
    assert routed is _handler.LinkedRoute.REFUSED
    assert ex._recorded_senders(slot) == (frozenset(), False)


@pytest.mark.asyncio
async def test_a_thread_joined_to_a_bots_chat_admits_a_shared_user(monkeypatch):
    """No thread binding: the Bot's chat is a linked dashboard chat like any other."""
    _shared_confirmed(monkeypatch)
    slot, turn = _slot("member-research"), asyncio.Event()
    assert await _route(monkeypatch, slot, SHARED, turn) is _handler.LinkedRoute.ROUTED
    assert turn_requester(slot) == SHARED
    turn.set()
    await slot.task


# ── the locks every admitted person meets ─────────────────────────────────


@pytest.mark.parametrize("text", ["!stop", "!compact", "!title new name"])
def test_a_shared_users_control_words_pass_the_gate_to_their_own_handlers(monkeypatch, text):
    _bind()
    _shared_confirmed(monkeypatch)
    assert _gate(_Slack(), text, user=SHARED) is False
    # ``!compact`` and ``!title`` ask this before they act on the thread's session.
    assert (
        shared_user_refused_for_slot("chat-conductor", THREAD, sender=SHARED, channel=PRIVATE)
        is False
    )


@pytest.mark.parametrize(
    "text, reply",
    [
        ("!conductor again", ct.ALREADY_TEXT),
        ("!bot research", ct.LOCKED_TEXT),
        ("!ta kirocrew", ct.LOCKED_TEXT),
        ("/agent kirocrew", ct.LOCKED_TEXT),
        ("!link-to-dashboard", ct.ALREADY_TEXT),
    ],
)
def test_a_shared_user_cannot_change_what_the_thread_is(monkeypatch, text, reply):
    _bind()
    _shared_confirmed(monkeypatch)
    slack = _Slack()
    assert _gate(slack, text, user=SHARED) is True
    assert slack.posts == [(PRIVATE, reply, THREAD)]


def test_an_ended_thread_tells_a_shared_user_it_has_ended(monkeypatch):
    _bind(ended=True)
    _shared_confirmed(monkeypatch)
    slack = _Slack()
    assert _gate(slack, "keep going", user=SHARED) is True
    assert slack.posts == [(PRIVATE, ct.ENDED_TEXT, THREAD)]


def test_the_threads_session_is_not_theirs_from_another_channel(monkeypatch):
    _bind()
    _shared_confirmed(monkeypatch)
    assert shared_user_refused_for_slot(
        "chat-conductor", "9.9", sender=SHARED, channel="C0OTHER0001"
    )


# ── what stays the owner's ────────────────────────────────────────────────


def test_trust_and_other_peoples_cards_stay_out_of_a_shared_users_reach(monkeypatch):
    """With Trust on the thread a shared user's turn runs without asking, so who may
    turn it on, and whose card a person may answer, must not move."""
    _bind()
    answered, dstate = _click(monkeypatch, SHARED, "approve_tool")
    assert answered == "approve_tool"  # the card their own turn posted
    for who, action, asker in (
        (SHARED, "trust_tool", None),  # Trust on their own card
        (SHARED, "approve_tool", ""),  # the owner's turn
        (SHARED, "approve_tool", OTHER_SHARED),  # another shared user's turn
    ):
        answered, dstate = _click(monkeypatch, who, action, asker=asker)
        assert answered is None, (who, action, asker)
        dstate.resolve_slot_approval.assert_not_called()


def test_a_shared_user_cannot_set_the_threads_approval_mode(monkeypatch):
    _command, replies = _slash_gate(monkeypatch, "approval trust", SHARED)
    assert replies == ["⛔ You are not authorized to use this command."]


@pytest.mark.asyncio
async def test_a_shared_users_stop_stops_nothing(monkeypatch):
    """The thread's Stop is decided before the gate, and it is the owner's."""
    from kiro_crew.slack.code_channels import routing, thread_stop_gate

    binding = _bind()
    _shared_confirmed(monkeypatch)
    monkeypatch.setattr(_handler, "_dashboard_state", None)
    audit, stopped = MagicMock(), AsyncMock()
    monkeypatch.setattr(routing, "_audit", audit)
    monkeypatch.setattr(thread_stop_gate.stop_helpers, "stop_channel", stopped)
    decided = await thread_stop_gate.decide(
        None, _cfg(), binding, text="!stop", sender_id=SHARED, from_trusted_bot=False
    )
    assert decided is routing.DROP
    assert audit.call_args.args[:3] == (SHARED, thread_stop_gate.OPERATION, "denied")
    stopped.assert_not_awaited()


def test_a_channel_conductor_stays_the_owners(monkeypatch):
    _bind(channel_wide=True)
    _shared_confirmed(monkeypatch)
    slack = _Slack()
    assert _gate(slack, "please also do X", user=SHARED) is True
    assert slack.ephemerals == [(PRIVATE, SHARED, ct.OWNER_ONLY_TEXT, THREAD)]
    assert shared_user_refused_in(PRIVATE, THREAD, sender=SHARED) is True


def test_a_code_channel_and_a_thread_inside_it_stay_refused(monkeypatch):
    _shared_confirmed(monkeypatch)
    store().put_binding(
        Binding(channel_id=CODE_CHANNEL, team_id=TEAM, session_key="chat-code", anchor_ts="1.1")
    )
    assert shared_user_refused_in(CODE_CHANNEL, sender=SHARED) is True
    assert shared_user_refused_in(CODE_CHANNEL, THREAD, sender=SHARED) is True
    assert shared_user_refused_for_slot("chat-code", THREAD, sender=SHARED, channel=CODE_CHANNEL)


# ── who counts as a shared user ───────────────────────────────────────────


@pytest.mark.parametrize(
    "verify, reason, admitted",
    [
        (False, shared_access.REASON_LISTED, True),  # the owner's list alone
        (True, shared_access.REASON_LISTED, False),  # Slack must confirm, and has not
        (True, shared_access.REASON_OK, True),  # Slack confirmed
        (False, "", False),  # listed, never checked
    ],
)
def test_admission_follows_verify_with_slack(monkeypatch, verify, reason, admitted):
    _bind()
    cfg = SimpleNamespace(
        slack=SimpleNamespace(
            shared_access=SimpleNamespace(enabled=True, user_ids=[SHARED], verify_with_slack=verify)
        )
    )
    monkeypatch.setattr(_handler, "_orch_cfg", cfg)
    monkeypatch.setattr(shared_access, "_verdicts", {})
    if reason:
        shared_access._verdicts[SHARED] = shared_access.Verdict(SHARED, True, reason)
    assert _gate(_Slack(), "hi", user=SHARED) is not admitted
    assert shared_user_refused_in(PRIVATE, THREAD, sender=SHARED) is not admitted
