"""A change card raised from a plain Slack door: a DM or a thread on Slack's own session.

A Slack DM to the bot, or a thread no dashboard chat is linked to, runs its turn on
Slack's own session, which a dashboard slot only mirrors. The owner's own typed
message opens that turn (``permission_cards.note_slack_opener``, from the turn's own
task with its session manager), and these tests hold the turn open as the transport
does, with the turn's task holding the session's turn lease. They pin that only that
turn may raise a card, that the card is posted where the message was, that the
owner's press applies it, and that a steered turn and a teammate's turn raise none.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import change_cards_helpers
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import Clock, _app

from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_card_channel_posts as posts
from kiro_crew.dashboard import change_card_channel_press as channel_press
from kiro_crew.dashboard import change_card_press_gate as gate
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.crew_api_owner_cards import (
    DECIDE_OPERATION,
    api_owner_card_decision,
    owner_cards_route,
)
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import guide_channel_origin
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.slack import change_card_actions as actions
from kiro_crew.slack import permission_cards

OWNER_ID = "UOWNER0001"
ANA_ID = "U0ANA00001"
DM = "D0OWNER0001"
ROOM = "C0ROOM0001"
THREAD = "1797000000.000100"
POSTED_TS = "1797000001.000200"
MIRROR = "slack-mirror"
DECIDE = "/v1/crew/owner/cards/{card_id}/decision"

#: The flat DM session (``transport_dispatch.flat_dm_session_key``) and a thread's own.
DM_KEY = f"slack:{DM}"
THREAD_KEY = f"slack:{THREAD}"

world = change_cards_helpers.world


@web.middleware
async def _press_arm(request: web.Request, handler: Any) -> web.StreamResponse:
    """token_auth's first arm: a request with a press token is decided by the gate alone."""
    if gate.carries_press(request):

        async def _publish(_request: web.Request) -> None:
            return None

        return await gate.admit(request, handler, publish=_publish)
    return await handler(request)


@pytest.fixture
def own_world(world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The Slack gateway's sessions, and the dashboard app whose slot mirrors them."""
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    store = CardStore(tmp_path / "cards.json", clock=Clock())
    app = _app(world, store)
    app.middlewares.insert(0, _press_arm)
    app.router.add_post(DECIDE, owner_cards_route(api_owner_card_decision, DECIDE_OPERATION))
    state = app["state"]
    slack = MagicMock()
    slack.post_blocks = AsyncMock(return_value=POSTED_TS)
    slack.update_message = AsyncMock()
    slack.post_ephemeral = AsyncMock()
    rows: list[dict[str, Any]] = []
    sel = SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr(handler, "is_owner", lambda user: user == OWNER_ID)
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: state)
    monkeypatch.setattr(surface, "slack", lambda: slack)
    monkeypatch.setattr(surface, "outbound_permitted", AsyncMock(return_value=True))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)
    # The Slack session manager's registry, as ``live_session_entry`` reads it.
    sessions = SimpleNamespace(_sessions={})
    # The suite's own guards (``_reset_permission_cards``, ``_reset_change_card_channel``)
    # forget the openers, the shown cards and the minted tokens around every test.
    return SimpleNamespace(
        app=app, state=state, store=store, world=world, slack=slack, sessions=sessions, audit=rows
    )


def _mirror(w: SimpleNamespace, session_key: str) -> _ChatSlot:
    """The channel-born dashboard slot that mirrors *session_key*; it runs no turn itself."""
    slot = _ChatSlot(MIRROR)
    slot.linked_session_key = session_key
    slot.channel_origin = True
    w.state._slots[MIRROR] = slot
    return slot


@contextlib.asynccontextmanager
async def _turn_held(
    w: SimpleNamespace,
    session_key: str,
    *,
    user: str = OWNER_ID,
    channel: str,
    post_thread_ts: str | None,
) -> AsyncIterator[tuple[_ChatSlot, asyncio.Task[Any]]]:
    """*user*'s typed message opens a turn on *session_key* and holds its lease.

    The turn's own task notes the opener, as ``handle_message_transport`` does, and
    is the session's ``turn_owner`` until the turn ends.
    """
    noted = asyncio.Event()
    finish = asyncio.Event()

    async def _turn() -> None:
        w.sessions._sessions[session_key] = SimpleNamespace(turn_owner=asyncio.current_task())
        permission_cards.note_slack_opener(
            session_key,
            user,
            typed=True,
            channel=channel,
            reply_ts=post_thread_ts or "1797000000.000900",
            post_thread_ts=post_thread_ts,
            sessions=w.sessions,
        )
        noted.set()
        await finish.wait()

    slot = _mirror(w, session_key)
    task = asyncio.get_running_loop().create_task(_turn())
    try:
        await asyncio.wait_for(noted.wait(), 30)
        yield slot, task
    finally:
        finish.set()
        await asyncio.wait_for(task, 30)
        w.sessions._sessions.pop(session_key, None)


async def _serve(w: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    client = TestClient(TestServer(w.app))
    await client.start_server()

    async def send(method: str, path: str, headers: dict[str, str], body: bytes):
        r = await client.request(method, path, data=body, headers=headers)
        return r.status, await r.json()

    monkeypatch.setattr(channel_press, "_loopback_send", send)
    return client


async def _settle() -> None:
    if routes._BACKGROUND:
        await asyncio.gather(*list(routes._BACKGROUND))
    await asyncio.wait_for(posts.drain(), 30)


async def _propose(client: TestClient, session_key: str) -> tuple[int, Any]:
    r = await client.post(
        "/api/cards/agent/propose",
        json={"kind": "setting.change", "params": {"path": "chat.verbosity", "value": "brief"}},
        headers={"X-Test-Auth": "internal", "X-Session-Key": session_key},
    )
    return r.status, await r.json()


def _action_ids(blocks: list[dict[str, Any]]) -> list[str]:
    return [e["action_id"] for b in blocks if b["type"] == "actions" for e in b["elements"]]


def _context(blocks: list[dict[str, Any]]) -> str:
    return " ".join(e["text"] for b in blocks if b["type"] == "context" for e in b["elements"])


# ── who may raise a card from a plain Slack door ────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_plain_slack_dm_raises_a_card_in_the_dm(own_world, monkeypatch):
    client = await _serve(own_world, monkeypatch)
    try:
        async with _turn_held(own_world, DM_KEY, channel=DM, post_thread_ts=None):
            status, card = await _propose(client, DM_KEY)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["shown_in_channel"] == "slack"
    assert card["slot_key"] == MIRROR
    own_world.slack.post_blocks.assert_awaited_once()
    channel, blocks, _text = own_world.slack.post_blocks.await_args.args
    # A DM's top level is the owner's own: the card is answered where they typed.
    assert channel == DM
    assert own_world.slack.post_blocks.await_args.kwargs == {"thread_ts": None}
    assert _action_ids(blocks) == [
        f"kc_card_apply_r1_{card['id']}",
        f"kc_card_decline_r1_{card['id']}",
    ]


@pytest.mark.asyncio
async def test_the_owners_plain_slack_thread_raises_its_card_in_the_thread(own_world, monkeypatch):
    client = await _serve(own_world, monkeypatch)
    try:
        async with _turn_held(own_world, THREAD_KEY, channel=ROOM, post_thread_ts=THREAD):
            status, card = await _propose(client, THREAD_KEY)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["shown_in_channel"] == "slack"
    channel, _blocks, _text = own_world.slack.post_blocks.await_args.args
    assert channel == ROOM
    assert own_world.slack.post_blocks.await_args.kwargs == {"thread_ts": THREAD}


@pytest.mark.asyncio
async def test_the_owners_press_in_a_plain_dm_applies_the_card(own_world, monkeypatch):
    client = await _serve(own_world, monkeypatch)
    try:
        async with _turn_held(own_world, DM_KEY, channel=DM, post_thread_ts=None):
            status, card = await _propose(client, DM_KEY)
            await _settle()
        assert status == 200, card
        payload = {
            "channel": {"id": DM},
            "user": {"id": OWNER_ID},
            "message": {"ts": POSTED_TS},
            "actions": [
                {
                    "action_id": change_card_channel.action_id(
                        "apply", card["id"], card["revision"]
                    ),
                    "value": card["id"],
                }
            ],
        }
        assert await actions.handle_press(None, payload) is True
        await _settle()
    finally:
        await client.close()

    assert own_world.world.config["chat.verbosity"] == "brief"
    assert own_world.store.public(own_world.store.get(card["id"]))["status"] == "applied"
    channel, ts, _text, blocks = own_world.slack.update_message.await_args.args
    assert (channel, ts) == (DM, POSTED_TS)
    assert _context(blocks) == "Applied."


@pytest.mark.parametrize(
    "steer", ["slack_steer", "_turn_steered", "_turn_foreign_steered", "_turn_channel_narrowed"]
)
@pytest.mark.asyncio
async def test_a_plain_slack_turn_anything_was_steered_into_raises_no_card(
    own_world, monkeypatch, steer
):
    client = await _serve(own_world, monkeypatch)
    try:
        async with _turn_held(own_world, DM_KEY, channel=DM, post_thread_ts=None) as (slot, task):
            if steer == "slack_steer":
                # ``midturn.steer_if_busy``: the owner's next message went into the turn.
                permission_cards.note_steered(task)
            else:
                setattr(slot, steer, True)
            status, body = await _propose(client, DM_KEY)
    finally:
        await client.close()

    assert status == 409 and body["code"] == "no_dashboard_turn"
    assert own_world.store.pending(MIRROR) == []
    own_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_teammates_plain_slack_turn_is_sent_to_the_dashboard(own_world, monkeypatch):
    from kiro_crew.slack import turn_requester

    async def member(key: str) -> tuple[str, object] | None:
        return (f"slack:{ANA_ID}", object()) if key == THREAD_KEY else None

    monkeypatch.setattr(turn_requester, "running_turn_member_off_loop", member)
    client = await _serve(own_world, monkeypatch)
    try:
        # Ana is not the owner, so her message notes no opener.
        async with _turn_held(
            own_world, THREAD_KEY, user=ANA_ID, channel=ROOM, post_thread_ts=THREAD
        ):
            status, body = await _propose(client, THREAD_KEY)
    finally:
        await client.close()

    assert status == 403
    assert body["code"] == guide_channel_origin.CODE_TEAMMATE
    own_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_plain_slack_turn_another_task_took_over_raises_no_card(own_world, monkeypatch):
    client = await _serve(own_world, monkeypatch)
    try:
        async with _turn_held(own_world, DM_KEY, channel=DM, post_thread_ts=None):
            # A wake took the session's turn lease after the owner's turn noted itself.
            own_world.sessions._sessions[DM_KEY] = SimpleNamespace(turn_owner=object())
            status, body = await _propose(client, DM_KEY)
    finally:
        await client.close()

    assert status == 409 and body["code"] == "no_dashboard_turn"
    own_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_owners_plain_slack_turn_may_use_the_card_operations_alone(own_world):
    async with _turn_held(own_world, DM_KEY, channel=DM, post_thread_ts=None) as (slot, _task):
        for operation in guide_channel_origin.CHANNEL_CARD_OPERATIONS:
            assert await guide_channel_origin.lease_refusal(slot, operation) is None, operation
        for operation in ("guide.start", "guide.observe", "member.update_self"):
            refused = await guide_channel_origin.lease_refusal(slot, operation)
            assert refused is not None and refused[1] == "no_dashboard_turn", operation
