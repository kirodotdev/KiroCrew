"""A change card raised by the Discord owner's own typed message, shown and pressed in Discord.

A Discord turn runs on the conversation's own session, which a dashboard slot only
mirrors. These tests drive the real ``DiscordDispatcher`` (its ``handle_message`` and
``on_interaction``) against a fake Discord client and sessions, and serve the agent's
propose route, the card hook and the Owner decision route on one app with the press
arm in front. They pin that only the owner's own typed message opens a turn that may
raise a card, that the card is posted in that direct message or thread with Discord
buttons, that the owner's press applies it through the decision route and redraws the
message, that anyone else's press is refused privately and audited, and that a secret
card only links to its page.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import change_cards_helpers
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import Clock, _app
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeProvider, _dispatcher, _Ev, _prime_live

from kiro_crew.acp.types import EVENT_COMPLETE
from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_card_channel_posts as posts
from kiro_crew.dashboard import change_card_channel_press as channel_press
from kiro_crew.dashboard import change_card_press_gate as gate
from kiro_crew.dashboard import change_card_press_token as press_token
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.crew_api_owner_cards import (
    DECIDE_OPERATION,
    api_owner_card_decision,
    owner_cards_route,
)
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import guide_channel_origin
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.discord import change_card_actions as actions
from kiro_crew.discord import change_card_turns
from kiro_crew.discord.client import DiscordInteraction
from kiro_crew.discord.transport import DiscordInboundMessage
from kiro_crew.history import _safe_key
from kiro_crew.testing.wait import await_until

OWNER = "111000000000000001"
GUEST = "222000000000000002"
STRANGER = "999000000000000009"
DM = "dm-owner"
THREAD = "t-allowed"
GUILD = "g1"
MIRROR = "discord-mirror"
DECIDE = "/v1/crew/owner/cards/{card_id}/decision"

world = change_cards_helpers.world


@web.middleware
async def _press_arm(request: web.Request, handler: Any) -> web.StreamResponse:
    """token_auth's first arm: a request with a press token is decided by the gate alone."""
    if gate.carries_press(request):

        async def _publish(_request: web.Request) -> None:
            return None

        return await gate.admit(request, handler, publish=_publish)
    return await handler(request)


def _owned_dispatcher() -> tuple[Any, Any, Any]:
    """Two allowed users, the first named ``discord.owner_id`` in the live config."""
    d, cli, sess = _dispatcher({OWNER, GUEST}, allowed_threads={THREAD})
    d.cfg.discord.owner_id = OWNER
    _prime_live(d.cfg)
    d.reconfigure(
        SimpleNamespace(
            allowed_user_ids=[OWNER, GUEST], allowed_thread_ids=[THREAD], owner_id=OWNER
        )
    )
    cli.thread_channels.add(THREAD)
    return d, cli, sess


@pytest.fixture
def discord_world(world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The Discord gateway, and the dashboard app whose slot mirrors its sessions."""
    store = CardStore(tmp_path / "cards.json", clock=Clock())
    app = _app(world, store)
    app.middlewares.insert(0, _press_arm)
    app.router.add_post(DECIDE, owner_cards_route(api_owner_card_decision, DECIDE_OPERATION))
    state = app["state"]
    d, cli, sess = _owned_dispatcher()
    rows: list[dict[str, Any]] = []
    sel = SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)
    monkeypatch.setattr(
        "kiro_crew.messaging.identity.channel_outbound_permitted", AsyncMock(return_value=True)
    )
    # The suite's own guard (``_reset_change_card_channel``) forgets the turns, the shown
    # cards and the minted tokens around every test.
    return SimpleNamespace(
        app=app, state=state, store=store, world=world, d=d, cli=cli, sess=sess, audit=rows
    )


def _mirror(w: SimpleNamespace, session_key: str) -> _ChatSlot:
    """The channel-born dashboard slot that mirrors *session_key*; it runs no turn itself."""
    slot = _ChatSlot(MIRROR)
    slot.linked_session_key = session_key
    slot.channel_origin = True
    w.state._slots[MIRROR] = slot
    return slot


def _typed(
    user: str,
    channel: str,
    *,
    thread: str | None = None,
    message_id: str = "m-typed",
    text: str = "please make your answers ultra brief",
) -> DiscordInboundMessage:
    """A message *user* typed, as ``DiscordTransport.receive`` hands it over."""
    msg = DiscordInboundMessage(
        channel_type="discord",
        user_id=user,
        conversation_id=channel,
        text=text,
        thread_id=thread,
        message_id=message_id,
    )
    msg.person_origin = True
    return msg


@contextlib.asynccontextmanager
async def _turn_held(
    w: SimpleNamespace, msg: DiscordInboundMessage, *, mirrored: bool = True, **handle_kw: Any
) -> AsyncIterator[str]:
    """*msg* runs through ``handle_message`` and its turn is held open; yields its session key.

    The fake session records the task that acquired it as the turn's holder, as
    ``SessionManager.get_or_create`` does. *mirrored* gives the conversation its
    dashboard slot first, as an earlier exchange would have.
    """
    started = asyncio.Event()
    finish = asyncio.Event()
    holders: dict[str, Any] = {}
    provider = FakeProvider()

    async def _held(message: str) -> Any:
        started.set()
        await finish.wait()
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")

    async def _acquire(key: str, **kw: Any) -> Any:
        holders[key] = asyncio.current_task()
        return provider, True, False

    provider.stream = _held  # type: ignore[method-assign]
    w.sess.get_or_create = _acquire
    w.sess._gp = provider  # what a mid-turn message finds running
    w.sess.turn_holder = lambda key: holders.get(key)
    key = w.d._session_key(msg.user_id, msg.thread_id or "")
    if mirrored:
        _mirror(w, key)
    task = asyncio.get_running_loop().create_task(w.d.handle_message(msg, **handle_kw))
    try:
        await asyncio.wait_for(started.wait(), 30)
        yield key
    finally:
        finish.set()
        holders.clear()
        await asyncio.wait_for(task, 30)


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


async def _propose(client: TestClient, session_key: str, value: str = "ultra-brief"):
    r = await client.post(
        "/api/cards/agent/propose",
        json={"kind": "setting.change", "params": {"path": "chat.verbosity", "value": value}},
        headers={"X-Test-Auth": "internal", "X-Session-Key": session_key},
    )
    return r.status, await r.json()


def _card_posts(w: SimpleNamespace) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """``(channel, content, components)`` of every message that shows a change card."""
    return [
        (channel, text, components)
        for channel, (text, components) in zip(w.cli.send_channels, w.cli.sent)
        if _custom_ids(components)
    ]


def _custom_ids(components: Any) -> list[str]:
    return [
        b["custom_id"]
        for row in components or []
        for b in row.get("components", [])
        if str(b.get("custom_id", "")).startswith(change_card_channel.ACTION_PREFIX)
    ]


def _itx(
    card_id: str,
    op: str,
    user: str,
    channel: str,
    message_id: str,
    guild: str = "",
    *,
    revision: int = 1,
):
    """A press of *card_id*'s *op* button, drawn at *revision*."""
    return DiscordInteraction(
        interaction_id="i-press",
        interaction_token="tok-press",
        channel_id=channel,
        user_id=user,
        message_id=message_id,
        custom_id=change_card_channel.action_id(op, card_id, revision),
        guild_id=guild,
    )


def _press_rows(w: SimpleNamespace) -> list[tuple[str, str, str]]:
    return [
        (r["caller"], r["outcome"], r.get("error", ""))
        for r in w.audit
        if r["operation"] == channel_press.OPERATION and r.get("source") == "discord"
    ]


def _followups(w: SimpleNamespace) -> list[str]:
    return [text for verb, _tok, text, _c, _dest in w.cli.webhook_writes if verb == "followup"]


async def _raised_in(
    w: SimpleNamespace, client: TestClient, channel: str, *, thread: str | None = None
) -> tuple[dict[str, Any], str]:
    """The owner asks in *channel*; the card it raised and the message that shows it."""
    async with _turn_held(w, _typed(OWNER, channel, thread=thread)) as key:
        status, card = await _propose(client, key)
        await _settle()
    assert status == 200, card
    w.d._session_resume.dashboard_state = w.state  # as the gateway wires it
    return card, posts.shown(card["id"]).message


# ── who may raise a card from a Discord turn ────────────────────────────────


@pytest.mark.asyncio
async def test_an_owners_discord_dm_raises_a_card(discord_world, monkeypatch):
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM)) as key:
            status, card = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["status"] == "pending"
    [(channel, content, components)] = _card_posts(discord_world)
    assert channel == DM
    assert _custom_ids(components) == [
        f"kc_card_apply_r1_{card['id']}",
        f"kc_card_decline_r1_{card['id']}",
    ]
    assert "standard \u2192 ultra-brief" in content
    assert content.startswith("**")
    rows = [r["outcome"] for r in discord_world.audit if r["operation"] == posts.POST_OPERATION]
    assert rows == ["allowed"]


@pytest.mark.asyncio
async def test_the_first_message_of_a_new_discord_conversation_raises_its_card(
    discord_world, tmp_path, monkeypatch
):
    """No transcript and no slot yet: the card's request surfaces the conversation."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import channel_slots

    state = _make_state(tmp_path / "dashboard")
    state.sessions.channel_key_for_stem = lambda stem: ""
    state.sessions.get_agent = lambda key: ""
    state._change_card_store = discord_world.store
    discord_world.app["state"] = discord_world.state = state
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM), mirrored=False) as key:
            assert state.conversation_log.get_metadata_status(key) == ({}, True)
            status, card = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    slot = channel_slots.linked_channel_slot(state, key)
    assert slot is not None and card["slot_key"] == slot.key
    [(channel, _content, components)] = _card_posts(discord_world)
    assert channel == DM
    assert _custom_ids(components)[0] == f"kc_card_apply_r1_{card['id']}"


def _roles(rows: Any) -> list[str]:
    return [r["role"] for r in rows if r.get("role") in ("user", "card", "assistant")]


@pytest.mark.asyncio
async def test_a_discord_card_lands_below_the_message_that_raised_it(
    discord_world, tmp_path, monkeypatch
):
    """The question is written when the turn is admitted, and the card the turn raises
    waits for that write, so it follows the question."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import channel_slots

    state = _make_state(tmp_path / "dashboard")
    state.sessions.channel_key_for_stem = lambda stem: ""
    state.sessions.get_agent = lambda key: ""
    state._change_card_store = discord_world.store
    discord_world.app["state"] = discord_world.state = state
    discord_world.d.conv_log = state.conversation_log
    discord_world.d._session_resume.dashboard_state = state  # as the gateway wires it
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM), mirrored=False) as key:
            status, card = await _propose(client, key)
            await _settle()
            slot = channel_slots.linked_channel_slot(state, key)
            assert slot is not None, (status, card)
            during = _roles(slot.messages)
    finally:
        await client.close()

    assert status == 200, card
    assert during == ["user", "card"]
    assert _roles(slot.messages)[:2] == ["user", "card"]
    await asyncio.to_thread(state.flush_slot_now, slot)
    on_disk = await asyncio.to_thread(state.conversation_log.read_messages, key)
    assert _roles(on_disk)[:2] == ["user", "card"]
    assert [r["content"] for r in on_disk if r["role"] == "user"] == [
        "please make your answers ultra brief"
    ]


@pytest.mark.asyncio
async def test_a_later_discord_message_shows_above_the_card_it_raises(
    discord_world, tmp_path, monkeypatch
):
    """An open tab reads the question in before the turn runs, as it does for Slack."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import channel_slots

    state = _make_state(tmp_path / "dashboard")
    state.sessions.get_agent = lambda key: ""
    state._change_card_store = discord_world.store
    discord_world.app["state"] = discord_world.state = state
    discord_world.d.conv_log = state.conversation_log
    discord_world.d._session_resume.dashboard_state = state  # as the gateway wires it
    key = discord_world.d._session_key(OWNER, "")
    state.sessions.channel_key_for_stem = lambda stem: key if stem == _safe_key(key) else ""
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM), mirrored=False):
            pass
        slot = channel_slots.linked_channel_slot(state, key)
        assert slot is not None and _roles(slot.messages) == ["user"]
        async with _turn_held(discord_world, _typed(OWNER, DM, message_id="m-2"), mirrored=False):
            status, card = await _propose(client, key)
            await _settle()
            during = _roles(slot.messages)
    finally:
        await client.close()

    assert status == 200, card
    assert during == ["user", "user", "card"]


@pytest.mark.asyncio
async def test_a_non_owners_first_discord_message_surfaces_no_slot(
    discord_world, tmp_path, monkeypatch
):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path / "dashboard")
    state.sessions.channel_key_for_stem = lambda stem: ""
    state._change_card_store = discord_world.store
    discord_world.app["state"] = discord_world.state = state
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(GUEST, DM), mirrored=False) as key:
            status, body = await _propose(client, key)
    finally:
        await client.close()

    assert (status, body["code"]) == (409, "no_live_slot")
    assert state._slots == {}
    assert _card_posts(discord_world) == []


@pytest.mark.asyncio
async def test_an_owners_message_in_an_allowed_thread_raises_its_card_there(
    discord_world, monkeypatch
):
    client = await _serve(discord_world, monkeypatch)
    try:
        card, _message_id = await _raised_in(discord_world, client, THREAD, thread=THREAD)
    finally:
        await client.close()

    [(channel, _content, components)] = _card_posts(discord_world)
    assert channel == THREAD
    assert _custom_ids(components)[0] == f"kc_card_apply_r1_{card['id']}"


@pytest.mark.asyncio
async def test_a_non_owner_discord_sender_is_refused(discord_world, monkeypatch):
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(GUEST, THREAD, thread=THREAD)) as key:
            status, body = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 409
    assert body["code"] == "no_dashboard_turn"
    assert discord_world.store.pending(MIRROR) == []
    assert _card_posts(discord_world) == []


@pytest.mark.parametrize(
    "handle_kw",
    [
        {"interpret_commands": False, "origin_tag": "opt-tag"},  # an option press
        {"interpret_commands": False},  # a queued message replayed
        {"skill_trigger_text": "nudge"},  # generated text
    ],
)
@pytest.mark.asyncio
async def test_an_owners_turn_not_opened_by_their_typing_raises_no_card(
    discord_world, monkeypatch, handle_kw
):
    if "origin_tag" in handle_kw:
        # The press's tag is the session's own, so the turn runs.
        monkeypatch.setattr(
            "kiro_crew.discord.transport_dispatch.session_provenance_tag",
            lambda key: "opt-tag",
        )
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM), **handle_kw) as key:
            status, body = await _propose(client, key)
    finally:
        await client.close()

    assert status == 409 and body["code"] == "no_dashboard_turn"
    assert _card_posts(discord_world) == []


@pytest.mark.asyncio
async def test_an_owners_turn_anything_was_steered_into_raises_no_card(discord_world, monkeypatch):
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM)) as key:
            # The owner's own follow-up, steered into the running turn by ``_handle_busy``.
            discord_world.sess._busy = True
            await discord_world.d.handle_message(_typed(OWNER, DM))
            status, body = await _propose(client, key)
    finally:
        await client.close()

    assert status == 409 and body["code"] == "no_dashboard_turn"
    assert _card_posts(discord_world) == []


@pytest.mark.parametrize(
    "flag", ["_turn_steered", "_turn_foreign_steered", "_turn_channel_narrowed"]
)
@pytest.mark.asyncio
async def test_an_owners_turn_its_mirror_slot_saw_steered_raises_no_card(
    discord_world, monkeypatch, flag
):
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM)) as key:
            # Text the dashboard tab steered into the conversation's running turn.
            setattr(discord_world.state._slots[MIRROR], flag, True)
            status, body = await _propose(client, key)
    finally:
        await client.close()

    assert status == 409 and body["code"] == "no_dashboard_turn"
    assert _card_posts(discord_world) == []


@pytest.mark.asyncio
async def test_a_dm_scope_unified_key_raises_no_card(discord_world, monkeypatch):
    discord_world.d.cfg.messaging.dm_scope = "unified"
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM)) as key:
            assert key.startswith("unified:")
            status, body = await _propose(client, key)
    finally:
        await client.close()

    assert status == 409 and body["code"] == "no_dashboard_turn"


@pytest.mark.asyncio
async def test_an_owners_discord_turn_may_use_the_card_operations_alone(discord_world):
    async with _turn_held(discord_world, _typed(OWNER, DM)):
        slot = discord_world.state._slots[MIRROR]
        for operation in guide_channel_origin.CHANNEL_CARD_OPERATIONS:
            assert guide_channel_origin.channel_lease_turn_admitted(slot, operation), operation
        for operation in ("guide.start", "guide.observe", "member.update_self"):
            assert not guide_channel_origin.channel_lease_turn_admitted(slot, operation)
    # The turn ended: nothing is admitted any more.
    assert not guide_channel_origin.channel_lease_turn_admitted(slot, "cards.propose")


# ── the press ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_discord_press_applies(discord_world, monkeypatch):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id))
        await _settle()
    finally:
        await client.close()

    assert w.world.config["chat.verbosity"] == "ultra-brief"
    assert w.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert w.store.public(w.store.get(card["id"]))["status"] == "applied"
    assert _followups(w) == []
    edited_id, content, components = w.cli.edits[-1]
    assert edited_id == message_id and w.cli.edit_channels[-1] == DM
    assert "-# Applied." in content
    assert _custom_ids(components) == [f"kc_card_undo_r1_{card['id']}"]
    assert _press_rows(w) == [
        (f"discord:{OWNER}", "requested", ""),
        (f"discord:{OWNER}", "allowed", ""),
    ]


@pytest.mark.asyncio
async def test_the_owners_undo_and_decline_presses_answer_the_card(discord_world, monkeypatch):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id))
        await _settle()
        await w.d.on_interaction(_itx(card["id"], "undo", OWNER, DM, message_id))
        await _settle()
        undone = w.store.public(w.store.get(card["id"]))
        second, second_id = await _raised_in(w, client, DM)
        await w.d.on_interaction(_itx(second["id"], "decline", OWNER, DM, second_id))
        await _settle()
    finally:
        await client.close()

    assert undone["status"] == "undone"
    assert w.world.config["chat.verbosity"] == "standard"
    assert w.store.public(w.store.get(second["id"]))["status"] == "cancelled"
    edited_id, content, components = w.cli.edits[-1]
    assert edited_id == second_id
    assert "-# Declined." in content and _custom_ids(components) == []


@pytest.mark.asyncio
async def test_a_non_owners_discord_press_is_refused_and_audited(discord_world, monkeypatch):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, THREAD, thread=THREAD)
        await w.d.on_interaction(_itx(card["id"], "apply", GUEST, THREAD, message_id, guild=GUILD))
        await _settle()
    finally:
        await client.close()

    assert w.world.calls == []
    assert w.store.public(w.store.get(card["id"]))["status"] == "pending"
    assert _followups(w) == [channel_press.NOT_OWNER_TEXT]
    [(verb, token, _text, _components, destination)] = w.cli.webhook_writes
    assert (verb, token, destination) == ("followup", "tok-press", THREAD)
    assert _press_rows(w) == [(f"discord:{GUEST}", "denied", "not the owner")]
    assert press_token._unspent == {}


@pytest.mark.asyncio
async def test_a_press_from_off_the_roster_is_dropped_and_audited(discord_world, monkeypatch):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, THREAD, thread=THREAD)
        await w.d.on_interaction(
            _itx(card["id"], "apply", STRANGER, THREAD, message_id, guild=GUILD)
        )
        await _settle()
    finally:
        await client.close()

    assert w.world.calls == []
    assert w.cli.webhook_writes == [] and w.cli.acked == []
    assert _press_rows(w) == [(f"discord:{STRANGER}", "denied", "unauthorized user")]


@pytest.mark.asyncio
async def test_a_press_on_a_message_this_gateway_did_not_draw_runs_nothing(
    discord_world, monkeypatch
):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, "some-other-message"))
        posts.reset()  # a restart: nothing is shown any more
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id))
        await _settle()
    finally:
        await client.close()

    assert w.world.calls == []
    assert _followups(w) == [posts.NOT_SHOWN_TEXT, posts.NOT_SHOWN_TEXT]
    assert [row[1:] for row in _press_rows(w)] == [
        ("denied", "card not shown here"),
        ("denied", "card not shown here"),
    ]


@pytest.mark.asyncio
async def test_a_card_answered_in_the_dashboard_is_redrawn_in_discord(discord_world, monkeypatch):
    from change_cards_helpers import _card_headers

    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        step = card["plan"]["apply"][0]
        r = await client.request(
            step["method"], step["path"], json=step["body"], headers=_card_headers(card)
        )
        assert r.status == 200, await r.text()
        await _settle()
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id))
        await _settle()
    finally:
        await client.close()

    assert w.world.calls == [("PATCH", "/api/config/kirocrew")]
    edited_id, content, _components = w.cli.edits[-1]
    assert edited_id == message_id and "-# Applied." in content


# ── what the card shows ─────────────────────────────────────────────────────


def _secret_card() -> dict[str, Any]:
    return {
        "id": "cc_secret12345",
        "slot_key": MIRROR,
        "kind": "secret.save",
        "status": "pending",
        "title": "Save secret GITHUB_TOKEN",
        "risk": "normal",
        "changes": [],
        "plan": {
            "apply": [
                {
                    "method": "POST",
                    "path": "/api/secrets",
                    "body": {"name": "GITHUB_TOKEN"},
                    "fill": [{"path": "value", "source": "user"}],
                }
            ]
        },
    }


def _dashboard_at(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    from kiro_crew.config import loader

    config = SimpleNamespace(
        slack=SimpleNamespace(use_tunnel_url=True), dashboard=SimpleNamespace(url=url)
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: config))


@pytest.mark.asyncio
async def test_a_secret_is_never_typed_into_discord(monkeypatch) -> None:
    """A ``secret.save`` card has no Apply and no field in Discord: one link to its page."""
    _dashboard_at(monkeypatch, "http://127.0.0.1:7777")
    # Slack's links would go through the tunnel; Discord's never do.
    monkeypatch.setattr(
        "kiro_crew.dashboard.urls.tunnel_origin_if_opted_in", lambda opted: "https://tunnel.example"
    )

    drawn = await actions._drawn(_secret_card())
    content, components = drawn.rendered.content, drawn.rendered.components

    assert _custom_ids(components) == ["kc_card_decline_r0_cc_secret12345"]
    assert "[Enter the value](http://127.0.0.1:7777/cards/cc_secret12345/secret)" in content
    assert "/chat?" not in content and "tunnel.example" not in content
    assert "**Save secret GITHUB\\_TOKEN**" in content


@pytest.mark.asyncio
async def test_a_card_raised_where_no_press_reaches_is_posted_without_buttons(
    discord_world, monkeypatch
):
    _dashboard_at(monkeypatch, "http://127.0.0.1:7777")
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "7777")
    monkeypatch.setenv("KIROCREW_BOUND_HOST", "192.0.2.10")
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM)) as key:
            status, card = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["shown_in_channel"] == "discord"
    (content, components), *_ = discord_world.cli.sent
    assert _custom_ids(components) == []
    assert change_card_channel._ANSWER_THERE_LINK_TEXT in content
    assert "](http://127.0.0.1:7777/" in content
    assert posts.shown(card["id"]).ops == frozenset()


@pytest.mark.asyncio
async def test_a_card_too_long_for_discord_is_drawn_with_a_shorter_reason(monkeypatch) -> None:
    """Over Discord's cap with its whole reason, the card keeps every row whole and its
    buttons, and cuts the reason."""
    _dashboard_at(monkeypatch, "http://127.0.0.1:7777")
    card = {
        "id": "cc_longcard1234",
        "slot_key": MIRROR,
        "kind": "setting.change",
        "status": "pending",
        "title": "Change many settings",
        "reason": "r" * 500,
        "risk": "normal",
        "changes": [
            {"label": f"Setting {n}", "before": "b" * 90, "after": "a" * 90} for n in range(8)
        ],
        "plan": {"apply": [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}]},
    }

    drawn = await actions._drawn(card)
    content = drawn.rendered.content

    assert len(content) <= 2000
    assert "r" * 500 not in content and "r" * 150 in content
    for n in range(8):
        assert f"Setting {n}: {'b' * 90} \u2192 {'a' * 90}" in content
    assert _custom_ids(drawn.rendered.components)[0] == "kc_card_apply_r0_cc_longcard1234"


@pytest.mark.parametrize("op", ["decline", "apply"])
@pytest.mark.asyncio
async def test_a_discord_press_on_a_card_answered_since_its_message_was_drawn_runs_nothing(
    discord_world, monkeypatch, op
):
    """Applied, and the redraw lost: a Decline does not hide it, an Apply does not re-run it."""
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        w.cli.edit_ok = False
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id))
        await _settle()
        assert posts.shown(card["id"]).ops == {"apply", "decline"}
        w.cli.edit_ok = True
        await w.d.on_interaction(_itx(card["id"], op, OWNER, DM, message_id))
        await _settle()
    finally:
        await client.close()

    rec = w.store.get(card["id"])
    assert w.store.public(rec)["status"] == "applied" and not rec.get("dismissed")
    assert w.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert _followups(w) == [channel_press.STALE_TEXT]
    assert _press_rows(w)[-1] == (f"discord:{OWNER}", "denied", "op not offered status=applied")
    edited_id, content, components = w.cli.edits[-1]
    assert edited_id == message_id and "-# Applied." in content
    assert _custom_ids(components) == [f"kc_card_undo_r1_{card['id']}"]


@pytest.mark.asyncio
async def test_a_discord_press_applies_the_revision_its_message_shows(discord_world, monkeypatch):
    """Revised in the dashboard while Discord took no redraw: the press applies nothing."""
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        w.cli.edit_ok = False
        r = await client.post(
            f"/api/cards/{card['id']}/preview",
            json={"revision": 1, "params": {"path": "chat.verbosity", "value": "brief"}},
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        await _settle()
        shown_then = posts.shown(card["id"]).revision
        w.cli.edit_ok = True
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id))
        await _settle()
        refused = list(w.world.calls)
        # Told to read it again, and redrawn: the message shows revision 2 now.
        shown_after = posts.shown(card["id"]).revision
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id, revision=2))
        await _settle()
    finally:
        await client.close()

    assert shown_then == 1 and refused == []
    assert _followups(w) == [channel_press.STALE_TEXT]
    assert (f"discord:{OWNER}", "error", "status=409 code=stale_revision") in _press_rows(w)
    assert shown_after == 2
    assert w.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert w.world.config["chat.verbosity"] == "brief"


@pytest.mark.asyncio
async def test_a_card_in_discord_is_shown_with_no_dashboard_tab_open(discord_world, monkeypatch):
    from kiro_crew import mcp_guide

    monkeypatch.setattr(routes, "send_card_update", AsyncMock(return_value=0))
    client = await _serve(discord_world, monkeypatch)
    try:
        async with _turn_held(discord_world, _typed(OWNER, DM)) as key:
            status, card = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["delivered_clients"] == 1 and card["shown_in_channel"] == "discord"
    hint = mcp_guide._offer_next({**card, "widen": True}, "change")
    assert hint.startswith("Shown in this Discord conversation above your reply")
    assert "Queued" not in hint and "I understand" not in hint


# ── the owner record ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_handle_message_notes_only_a_typed_message_as_its_own_turn(monkeypatch):
    d, _cli, _sess = _owned_dispatcher()
    noted: list[dict[str, Any]] = []
    real = change_card_turns.note_turn

    def note(dispatcher, session_key, msg, channel_id, **kw):
        noted.append({"key": session_key, "channel": channel_id, **kw})
        return real(dispatcher, session_key, msg, channel_id, **kw)

    monkeypatch.setattr(change_card_turns, "note_turn", note)

    await d.handle_message(_typed(OWNER, DM))
    await d.handle_message(_typed(OWNER, DM), interpret_commands=False)

    assert [(n["channel"], n["own_text"], n["own_session"]) for n in noted] == [
        (DM, True, True),
        (DM, False, True),
    ]
    assert {n["key"] for n in noted} == {d._session_key(OWNER)}


@pytest.mark.asyncio
async def test_the_record_names_the_owners_own_typed_message_alone():
    d, _cli, sess = _owned_dispatcher()
    key = d._session_key(OWNER)
    noted = asyncio.Event()
    release = asyncio.Event()

    async def turn(msg: Any) -> None:
        change_card_turns.note_turn(d, key, msg, DM, own_text=True, own_session=True)
        noted.set()
        await release.wait()

    generated = _typed(OWNER, DM)
    generated.person_origin = False
    for msg, admitted in (
        (_typed(OWNER, DM), True),
        (_typed(GUEST, DM), False),
        (generated, False),
    ):
        task = asyncio.get_running_loop().create_task(turn(msg))
        sess.turn_holder = lambda _key, task=task: task
        await await_until(noted, what="the turn noted")
        assert (change_card_turns.owner_turn(key) is not None) is admitted
        sess.turn_holder = lambda _key: None  # another task holds the session now
        assert change_card_turns.owner_turn(key) is None
        release.set()
        await await_until(task, what="the turn")
        noted.clear()
        release.clear()
        assert change_card_turns.owner_turn(key) is None


@pytest.mark.asyncio
async def test_a_discord_button_drawn_before_a_redraw_applies_nothing(discord_world, monkeypatch):
    """Pressed on revision 1 after the message was redrawn at revision 2: stale, no change."""
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, message_id = await _raised_in(w, client, DM)
        r = await client.post(
            f"/api/cards/{card['id']}/preview",
            json={"revision": 1, "params": {"path": "chat.verbosity", "value": "brief"}},
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        await _settle()
        shown_then = posts.shown(card["id"]).revision
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id, revision=1))
        await _settle()
        refused = list(w.world.calls)
        await w.d.on_interaction(_itx(card["id"], "apply", OWNER, DM, message_id, revision=2))
        await _settle()
    finally:
        await client.close()

    assert shown_then == 2 and refused == []
    assert _followups(w) == [channel_press.STALE_TEXT]
    assert _press_rows(w)[0] == (f"discord:{OWNER}", "denied", "revision not shown")
    assert w.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert w.world.config["chat.verbosity"] == "brief"


@pytest.mark.asyncio
async def test_a_card_is_not_posted_in_a_disconnected_discord_conversation(
    discord_world, monkeypatch
):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        async with _turn_held(w, _typed(OWNER, DM)) as key:
            w.sess.paused_deliveries.add((key, True))
            status, card = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert "shown_in_channel" not in card
    assert _card_posts(w) == []


@pytest.mark.asyncio
async def test_the_discord_conversation_pause_is_read_off_the_event_loop(
    discord_world, monkeypatch
):
    # The lookup holds the session map's lock, which a worker's map write can hold.
    w = discord_world
    loop_thread = threading.get_ident()
    read_on: list[int] = []
    client = await _serve(w, monkeypatch)
    try:
        async with _turn_held(w, _typed(OWNER, DM)) as key:

            def is_mirror_paused(k: str, *, origin: bool = False) -> bool:
                read_on.append(threading.get_ident())
                return False

            monkeypatch.setattr(w.sess, "is_mirror_paused", is_mirror_paused)
            status, card = await _propose(client, key)
            await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert len(_card_posts(w)) == 1
    assert read_on
    assert loop_thread not in read_on


@pytest.mark.asyncio
async def test_a_card_is_not_redrawn_in_a_discord_conversation_disconnected_since(
    discord_world, monkeypatch
):
    w = discord_world
    client = await _serve(w, monkeypatch)
    try:
        card, _message_id = await _raised_in(w, client, DM)
        w.sess.paused_deliveries.add((w.d._session_key(OWNER, ""), True))
        r = await client.post(
            f"/api/cards/{card['id']}/preview",
            json={"revision": 1, "params": {"path": "chat.verbosity", "value": "brief"}},
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        await _settle()
    finally:
        await client.close()

    assert len(_card_posts(w)) == 1
    assert w.cli.edits == []
    assert posts.shown(card["id"]).revision == 1


async def test_drain_returns_when_a_finished_redraw_is_still_registered() -> None:
    """drain() entered between a redraw finishing and its discard callback
    running must still return: gather of a finished task never yields, so
    drain has to let the loop run the callback that empties _tasks."""

    async def _done() -> None:
        return None

    task = asyncio.create_task(_done())
    await task
    posts._tasks.add(task)
    asyncio.get_running_loop().call_soon(posts._tasks.discard, task)
    try:
        await asyncio.wait_for(posts.drain(), 5)
    finally:
        posts._tasks.discard(task)
    assert task not in posts._tasks
