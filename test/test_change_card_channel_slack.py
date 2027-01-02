"""A change card raised by the owner's own Slack message, shown and pressed in Slack.

The owner's typed message in a Slack thread linked to a dashboard chat runs that
chat's turn. These tests serve the agent's propose route, the dashboard's card hook
and the Owner decision route on one app, with the press arm (``change_card_press_gate``)
in front, and a fake Slack client. They pin who may raise a card from a channel turn
(the owner alone; a teammate is sent to the dashboard), that the card is posted in the
thread the owner asked in, that the owner's press applies it through the decision
route and redraws the message, that anyone else's press is refused and audited, and
that a card answered on another surface is not applied twice.
"""

from __future__ import annotations

import ast
import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import change_cards_helpers
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import AGENT, SK, SLOT, Clock, _app, _card_headers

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
from kiro_crew.slack import change_card_actions as actions
from kiro_crew.slack import permission_cards

OWNER_ID = "UOWNER0001"
ANA_ID = "U0ANA00001"
ROOM = "C0ROOM0001"
THREAD = "1797000000.000100"
POSTED_TS = "1797000001.000200"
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


@pytest.fixture
def slack_world(world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A linked chat whose running turn the owner's own Slack message opened."""
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    store = CardStore(tmp_path / "cards.json", clock=Clock())
    app = _app(world, store)
    app.middlewares.insert(0, _press_arm)
    app.router.add_post(DECIDE, owner_cards_route(api_owner_card_decision, DECIDE_OPERATION))
    state = app["state"]
    slot = state._slots[SLOT]
    slot._turn_channel_origin = True
    slot._turn_user_sent = False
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
    # The suite's own guards (``_reset_permission_cards``, ``_reset_change_card_channel``)
    # forget the openers, the shown cards and the minted tokens around every test.
    return SimpleNamespace(
        app=app, state=state, slot=slot, store=store, world=world, slack=slack, audit=rows
    )


def _owner_typed_in_slack(w: SimpleNamespace, user: str = OWNER_ID) -> None:
    """The linked door: *user*'s typed Slack message opened the slot's running turn."""
    permission_cards.note_slack_opener(
        SK,
        user,
        typed=True,
        channel=ROOM,
        reply_ts=THREAD,
        post_thread_ts=THREAD,
        task=w.slot.task,
    )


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


async def _propose(client: TestClient, value: str = "ultra-brief") -> tuple[int, Any]:
    r = await client.post(
        "/api/cards/agent/propose",
        json={"kind": "setting.change", "params": {"path": "chat.verbosity", "value": value}},
        headers=AGENT,
    )
    return r.status, await r.json()


def _press_payload(
    card_id: str, op: str, user: str = OWNER_ID, ts: str = POSTED_TS, revision: int = 1
) -> dict:
    """A press of *card_id*'s *op* button, drawn at *revision*."""
    action = change_card_channel.action_id(op, card_id, revision)
    return {
        "channel": {"id": ROOM},
        "user": {"id": user},
        "message": {"ts": ts, "thread_ts": THREAD},
        "actions": [{"action_id": action, "value": card_id}],
    }


def _action_ids(blocks: list[dict[str, Any]]) -> list[str]:
    return [e["action_id"] for b in blocks if b["type"] == "actions" for e in b["elements"]]


def _context(blocks: list[dict[str, Any]]) -> str:
    return " ".join(e["text"] for b in blocks if b["type"] == "context" for e in b["elements"])


def _press_rows(w: SimpleNamespace) -> list[tuple[str, str, str]]:
    return [
        (r["caller"], r["outcome"], r.get("error", ""))
        for r in w.audit
        if r["operation"] == channel_press.OPERATION and r.get("source") == "slack"
    ]


# ── who may raise a card from a channel turn ────────────────────────────────


@pytest.mark.asyncio
async def test_an_owners_slack_message_raises_a_card_in_its_thread(slack_world, monkeypatch):
    _owner_typed_in_slack(slack_world)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, card = await _propose(client)
        await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["status"] == "pending"
    slack_world.slack.post_blocks.assert_awaited_once()
    channel, blocks, text = slack_world.slack.post_blocks.await_args.args
    assert channel == ROOM
    assert slack_world.slack.post_blocks.await_args.kwargs == {"thread_ts": THREAD}
    assert _action_ids(blocks) == [
        f"kc_card_apply_r1_{card['id']}",
        f"kc_card_decline_r1_{card['id']}",
    ]
    shown = " ".join(b["text"]["text"] for b in blocks if b["type"] == "section")
    assert "standard \u2192 ultra-brief" in shown
    assert text == blocks[0]["text"]["text"]
    assert posts.shown(card["id"]).message == POSTED_TS
    assert posts.shown(card["id"]).revision == 1


@pytest.mark.asyncio
async def test_a_channel_turn_the_owner_did_not_open_raises_no_card(slack_world, monkeypatch):
    _owner_typed_in_slack(slack_world, user=ANA_ID)  # Ana is not the owner: nothing is noted
    client = await _serve(slack_world, monkeypatch)
    try:
        status, body = await _propose(client)
    finally:
        await client.close()

    assert status == 403
    assert body["code"] == "channel_caller"
    assert slack_world.store.pending(SLOT) == []
    slack_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.parametrize(
    "flag", ["_turn_channel_narrowed", "_turn_foreign_steered", "_turn_steered"]
)
@pytest.mark.asyncio
async def test_an_owners_turn_anything_was_steered_into_raises_no_card(
    slack_world, monkeypatch, flag
):
    _owner_typed_in_slack(slack_world)
    setattr(slack_world.slot, flag, True)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, body = await _propose(client)
    finally:
        await client.close()

    assert status == 403
    assert body["code"] == "channel_caller"
    slack_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_teammates_channel_turn_is_sent_to_the_dashboard(slack_world, monkeypatch):
    from kiro_crew.slack import turn_requester

    async def member(key: str) -> tuple[str, object]:
        return (f"slack:{ANA_ID}", object())

    monkeypatch.setattr(turn_requester, "running_turn_member_off_loop", member)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, body = await _propose(client)
    finally:
        await client.close()

    assert status == 403
    assert body["code"] == guide_channel_origin.CODE_TEAMMATE
    slack_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_channel_turns_teammate_check_reads_the_people_record_off_the_loop(
    slack_world, monkeypatch
):
    from kiro_crew.slack import turn_requester

    loop_thread = threading.get_ident()
    read_on: list[int] = []

    def member(key: str) -> object:
        read_on.append(threading.get_ident())
        return object()

    monkeypatch.setattr(turn_requester, "_running_turn_openers", lambda key: {ANA_ID})
    monkeypatch.setattr(turn_requester, "_member", member)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, body = await _propose(client)
    finally:
        await client.close()

    assert status == 403 and body["code"] == guide_channel_origin.CODE_TEAMMATE
    assert read_on and loop_thread not in read_on


@pytest.mark.asyncio
async def test_an_owners_channel_turn_reads_the_shared_marks_off_the_loop(slack_world, monkeypatch):
    from kiro_crew.slack import turn_requester

    _owner_typed_in_slack(slack_world)
    loop_thread = threading.get_ident()
    read_on: list[int] = []
    real = turn_requester.shared_session_marked

    def marked(key: str) -> bool:
        read_on.append(threading.get_ident())
        return real(key)

    monkeypatch.setattr(turn_requester, "shared_session_marked", marked)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, card = await _propose(client)
        await _settle()
    finally:
        await client.close()

    assert status == 200, card
    slack_world.slack.post_blocks.assert_awaited_once()
    assert loop_thread not in read_on


@pytest.mark.asyncio
async def test_an_owners_channel_turn_may_use_the_card_operations_alone(slack_world) -> None:
    _owner_typed_in_slack(slack_world)
    slot = slack_world.slot
    for operation in guide_channel_origin.CHANNEL_CARD_OPERATIONS:
        assert await guide_channel_origin.refusal(slot, operation) is None, operation
    for operation in ("guide.start", "guide.observe", "member.update_self"):
        refused = await guide_channel_origin.refusal(slot, operation)
        assert refused is not None and refused[0] == "channel_caller", operation


def test_the_mcp_tool_names_the_teammate_refusal_as_off_dashboard() -> None:
    from kiro_crew import mcp_guide, mcp_mate

    assert guide_channel_origin.CODE_TEAMMATE in mcp_guide._OFF_DASHBOARD_CODES
    assert guide_channel_origin.CODE_TEAMMATE in mcp_mate._OFF_DASHBOARD_CODES


def _calls(node: ast.AST, name: str) -> bool:
    func = node.func if isinstance(node, ast.Call) else None
    return (isinstance(func, ast.Name) and func.id == name) or (
        isinstance(func, ast.Attribute) and func.attr == name
    )


def _functions_calling(name: str) -> list[tuple[str, ast.Module, ast.AST]]:
    """Every function of the dashboard package that calls *name*, with its module."""
    import kiro_crew

    found = []
    for path in sorted((Path(kiro_crew.__file__).parent / "dashboard").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if name not in text:
            continue
        tree = ast.parse(text)
        for fn in ast.walk(tree):
            if (
                isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                and fn.name != name
                and any(_calls(node, name) for node in ast.walk(fn))
            ):
                found.append((f"{path.name}:{fn.name}", tree, fn))
    return found


def _resolved_operations(tree: ast.Module, fn: ast.AST) -> set[str]:
    """The operation each ``_resolve_agent_caller`` call in *fn* names."""
    constants = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    out = set()
    for node in ast.walk(fn):
        if _calls(node, "_resolve_agent_caller") and len(node.args) >= 2:
            arg = node.args[1]
            if isinstance(arg, ast.Constant):
                out.add(str(arg.value))
            else:
                out.add(str(constants.get(getattr(arg, "id", ""), ast.unparse(arg))))
    return out


def test_every_route_that_raises_a_card_is_a_channel_card_operation() -> None:
    """A card the owner's own channel message may ask for by one tool, it may ask for by all.

    Each function that raises a card (``propose_for_caller``) is a route that resolved
    its caller under an operation, or a helper of one; that operation is admitted to
    the owner's channel turn, so no card tool is refused there while another works.
    """
    raising = _functions_calling("propose_for_caller")
    assert raising
    operations: set[str] = set()
    for where, tree, fn in raising:
        named = _resolved_operations(tree, fn)
        if not named:
            # A helper behind a route that resolved the caller: its callers name it.
            for _, caller_tree, caller in _functions_calling(fn.name):
                named |= _resolved_operations(caller_tree, caller)
        assert named, f"{where} raises a card under no resolved caller"
        operations |= named
    assert {"cards.propose", "cards.request_server", "cards.request_hook"} <= operations
    assert operations - guide_channel_origin.CHANNEL_CARD_OPERATIONS == set()


# ── the press ───────────────────────────────────────────────────────────────


async def _raised(w: SimpleNamespace, client: TestClient) -> dict[str, Any]:
    _owner_typed_in_slack(w)
    status, card = await _propose(client)
    assert status == 200, card
    await _settle()
    return card


@pytest.mark.asyncio
async def test_the_owners_press_applies_and_the_message_turns_applied(slack_world, monkeypatch):
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        assert await actions.handle_press(None, _press_payload(card["id"], "apply")) is True
        await _settle()
    finally:
        await client.close()

    assert slack_world.world.config["chat.verbosity"] == "ultra-brief"
    assert slack_world.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert slack_world.store.public(slack_world.store.get(card["id"]))["status"] == "applied"
    slack_world.slack.post_ephemeral.assert_not_awaited()
    channel, ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert (channel, ts) == (ROOM, POSTED_TS)
    assert _context(blocks) == "Applied."
    assert _action_ids(blocks) == [f"kc_card_undo_r1_{card['id']}"]
    assert _press_rows(slack_world) == [
        (f"slack:{OWNER_ID}", "requested", ""),
        (f"slack:{OWNER_ID}", "allowed", ""),
    ]


@pytest.mark.asyncio
async def test_the_owners_undo_and_decline_presses_answer_the_card(slack_world, monkeypatch):
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
        await actions.handle_press(None, _press_payload(card["id"], "undo"))
        await _settle()
        undone = slack_world.store.public(slack_world.store.get(card["id"]))
        status, second = await _propose(client, value="brief")
        await _settle()
        await actions.handle_press(None, _press_payload(second["id"], "decline"))
        await _settle()
    finally:
        await client.close()

    assert undone["status"] == "undone"
    assert slack_world.world.config["chat.verbosity"] == "standard"
    assert status == 200
    declined = slack_world.store.public(slack_world.store.get(second["id"]))
    assert declined["status"] == "cancelled"
    _channel, _ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert _context(blocks) == "Declined." and _action_ids(blocks) == []


@pytest.mark.asyncio
async def test_a_non_owners_press_is_refused_and_audited(slack_world, monkeypatch):
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        await actions.handle_press(None, _press_payload(card["id"], "apply", user=ANA_ID))
        await _settle()
    finally:
        await client.close()

    assert slack_world.world.calls == []
    assert slack_world.store.public(slack_world.store.get(card["id"]))["status"] == "pending"
    slack_world.slack.post_ephemeral.assert_awaited_once()
    assert slack_world.slack.post_ephemeral.await_args.args == (
        ROOM,
        ANA_ID,
        channel_press.NOT_OWNER_TEXT,
    )
    assert _press_rows(slack_world) == [(f"slack:{ANA_ID}", "denied", "not the owner")]
    assert press_token._unspent == {}


@pytest.mark.asyncio
async def test_a_second_press_from_another_surface_applies_nothing(slack_world, monkeypatch):
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        # The dashboard's own press: the card's plan step, sent as the browser sends it.
        step = card["plan"]["apply"][0]
        r = await client.request(
            step["method"], step["path"], json=step["body"], headers=_card_headers(card)
        )
        assert r.status == 200, await r.text()
        await _settle()
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
    finally:
        await client.close()

    assert slack_world.world.calls == [("PATCH", "/api/config/kirocrew")]
    _channel, _ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert _context(blocks) == "Applied."


@pytest.mark.asyncio
async def test_a_press_on_a_message_this_gateway_did_not_draw_runs_nothing(
    slack_world, monkeypatch
):
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        await actions.handle_press(None, _press_payload(card["id"], "apply", ts="1797000009.0009"))
        posts.reset()  # a restart: nothing is shown any more
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
    finally:
        await client.close()

    assert slack_world.world.calls == []
    texts = [c.args[2] for c in slack_world.slack.post_ephemeral.await_args_list]
    assert texts == [posts.NOT_SHOWN_TEXT, posts.NOT_SHOWN_TEXT]
    assert [row[1:] for row in _press_rows(slack_world)] == [
        ("denied", "card not shown here"),
        ("denied", "card not shown here"),
    ]


@pytest.mark.asyncio
async def test_a_press_token_is_refused_from_another_peer_and_for_another_card(
    slack_world, monkeypatch
):
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        other = await _propose(client, value="brief")
        sent: list[tuple[int, Any]] = []
        real = channel_press._loopback_send

        async def tampered(method, path, headers, body):
            # The token minted for this card, presented for the other card's decision.
            status, data = await real(
                method, path.replace(card["id"], other[1]["id"]), headers, body
            )
            sent.append((status, data))
            return status, data

        monkeypatch.setattr(channel_press, "_loopback_send", tampered)
        outcome = await channel_press.press(
            slack_world.state,
            card["id"],
            "apply",
            channel_press.ChannelPresser("slack", OWNER_ID, True),
        )
    finally:
        await client.close()

    assert outcome.ok is False
    assert sent[0][0] == 403 and sent[0][1]["code"] == "card_press_refused"
    assert slack_world.world.calls == []


async def _revise(client: TestClient, card: dict[str, Any], value: str) -> dict[str, Any]:
    """The owner edits the card in the dashboard: its revision moves on."""
    r = await client.post(
        f"/api/cards/{card['id']}/preview",
        json={"revision": card["revision"], "params": {"path": "chat.verbosity", "value": value}},
        headers={"X-Test-Auth": "owner"},
    )
    assert r.status == 200, await r.text()
    return await r.json()


@pytest.mark.asyncio
async def test_a_press_applies_the_revision_its_message_shows(slack_world, monkeypatch):
    """Revised in the dashboard while Slack took no redraw: the press applies nothing."""
    slack_down = {"now": False}

    async def update(channel, ts, text, blocks):
        if slack_down["now"]:
            raise RuntimeError("Slack is unreachable")

    slack_world.slack.update_message = AsyncMock(side_effect=update)
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        slack_down["now"] = True
        revised = await _revise(client, card, "brief")
        await _settle()
        shown_then = posts.shown(card["id"]).revision
        slack_down["now"] = False
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
        refused = list(slack_world.world.calls)
        # Told to read it again, and redrawn: the message shows revision 2 now.
        shown_after = posts.shown(card["id"]).revision
        await actions.handle_press(None, _press_payload(card["id"], "apply", revision=2))
        await _settle()
    finally:
        await client.close()

    assert revised["revision"] == 2 and shown_then == 1
    assert refused == []
    texts = [c.args[2] for c in slack_world.slack.post_ephemeral.await_args_list]
    assert texts == [channel_press.STALE_TEXT]
    assert (f"slack:{OWNER_ID}", "error", "status=409 code=stale_revision") in _press_rows(
        slack_world
    )
    assert shown_after == 2
    assert slack_world.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert slack_world.world.config["chat.verbosity"] == "brief"


@pytest.mark.asyncio
async def test_a_button_drawn_before_a_redraw_applies_nothing(slack_world, monkeypatch):
    """Pressed on revision 1 after the message was redrawn at revision 2: the press is of
    what its button showed, so it is answered as stale and changes nothing."""
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        await _revise(client, card, "brief")
        await _settle()
        shown_then = posts.shown(card["id"]).revision
        await actions.handle_press(None, _press_payload(card["id"], "apply", revision=1))
        await _settle()
        refused = list(slack_world.world.calls)
        await actions.handle_press(None, _press_payload(card["id"], "apply", revision=2))
        await _settle()
    finally:
        await client.close()

    assert shown_then == 2 and refused == []
    texts = [c.args[2] for c in slack_world.slack.post_ephemeral.await_args_list]
    assert texts == [channel_press.STALE_TEXT]
    assert _press_rows(slack_world)[0] == (f"slack:{OWNER_ID}", "denied", "revision not shown")
    assert slack_world.world.calls == [("PATCH", "/api/config/kirocrew")]
    assert slack_world.world.config["chat.verbosity"] == "brief"


@pytest.mark.asyncio
async def test_the_press_sends_the_revision_its_button_shows(slack_world, monkeypatch):
    client = await _serve(slack_world, monkeypatch)
    sent: list[dict[str, Any]] = []
    real_send = channel_press._loopback_send

    async def send(method, path, headers, body):
        sent.append(json.loads(body))
        return await real_send(method, path, headers, body)

    monkeypatch.setattr(channel_press, "_loopback_send", send)
    try:
        card = await _raised(slack_world, client)
        await _revise(client, card, "brief")
        await _settle()
        await actions.handle_press(None, _press_payload(card["id"], "apply", revision=2))
        await _settle()
    finally:
        await client.close()

    assert sent == [{"decision": "apply", "revision": 2}]


@pytest.mark.asyncio
async def test_a_card_is_not_posted_in_a_disconnected_slack_thread(slack_world, monkeypatch):
    slack_world.state.sessions = SimpleNamespace(is_slack_paused=lambda key: key == SK)
    _owner_typed_in_slack(slack_world)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, card = await _propose(client)
        await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card.get("shown_in_channel", "") == ""
    slack_world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_slack_thread_pause_is_read_off_the_event_loop(slack_world, monkeypatch):
    # The lookup holds the session map's lock, which a worker's map write can hold.
    loop_thread = threading.get_ident()
    read_on: list[int] = []

    def is_slack_paused(key: str) -> bool:
        read_on.append(threading.get_ident())
        return False

    slack_world.state.sessions = SimpleNamespace(is_slack_paused=is_slack_paused)
    _owner_typed_in_slack(slack_world)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, card = await _propose(client)
        await _settle()
    finally:
        await client.close()

    assert status == 200, card
    slack_world.slack.post_blocks.assert_awaited_once()
    assert read_on
    assert loop_thread not in read_on


@pytest.mark.asyncio
async def test_a_card_is_not_redrawn_in_a_slack_thread_disconnected_since(slack_world, monkeypatch):
    paused = {"now": False}
    slack_world.state.sessions = SimpleNamespace(is_slack_paused=lambda key: paused["now"])
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        paused["now"] = True
        await _revise(client, card, "brief")
        await _settle()
    finally:
        await client.close()

    slack_world.slack.post_blocks.assert_awaited_once()
    slack_world.slack.update_message.assert_not_awaited()
    assert posts.shown(card["id"]).revision == 1


@pytest.mark.asyncio
async def test_a_card_in_the_thread_is_shown_with_no_dashboard_tab_open(slack_world, monkeypatch):
    from kiro_crew import mcp_guide

    monkeypatch.setattr(routes, "send_card_update", AsyncMock(return_value=0))
    _owner_typed_in_slack(slack_world)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, card = await _propose(client)
        await _settle()
    finally:
        await client.close()

    assert status == 200, card
    assert card["delivered_clients"] == 1 and card["shown_in_channel"] == "slack"
    hint = mcp_guide._offer_next({**card, "widen": True}, "change")
    assert hint.startswith("Shown in this Slack conversation above your reply")
    assert "Queued" not in hint and "I understand" not in hint


@pytest.mark.parametrize(
    ("shown", "place"),
    [
        ("slack", "in this Slack conversation"),
        ("discord", "in this Discord conversation"),
        ("", ""),
    ],
)
def test_every_card_tools_next_text_says_where_the_card_is(monkeypatch, shown, place):
    """cards.propose, request_server, request_hook and member.propose_self read shown_in_channel."""
    from kiro_crew import mcp_core, mcp_guide, mcp_mate
    from kiro_crew.mcp_tools import server_request

    card: dict[str, Any] = {"id": "cc_1", "status": "pending", "title": "Add", "risk": "x"}
    card["delivered_clients"] = 1
    if shown:
        card["shown_in_channel"] = shown
    monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard:m", ""))
    monkeypatch.setattr(mcp_mate, "_post", lambda path, body, *, session_key: dict(card))
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: ("dashboard:m", ""))
    monkeypatch.setattr(mcp_core, "_post", lambda path, body=None, **_kw: dict(card))

    nexts = {
        "cards.propose": mcp_guide._offer_next(card, "change"),
        "request_hook": json.loads(server_request.propose_hook("propose_hook", {}))["next"],
    }
    for tool, args in (
        ("set_model", {"model": "model-a"}),
        ("propose_memory_changes", {"rows": []}),
    ):
        nexts[f"member.propose_self {tool}"] = json.loads(mcp_mate._call_tool_inner(tool, args))[
            "next"
        ]
    for tool, text in nexts.items():
        said = text.lower()
        if shown:
            assert place.lower() in said and "in this chat" not in said, (tool, text)
        else:
            assert "slack" not in said and "discord" not in said, (tool, text)
    # request_server answers with the card alone; its card carries where it was posted.
    answer = json.loads(server_request.request_server("request_server", {"server": "fs"}))
    assert answer["card"].get("shown_in_channel", "") == shown


@pytest.mark.parametrize("op", ["decline", "apply"])
@pytest.mark.asyncio
async def test_a_press_on_a_card_answered_since_its_message_was_drawn_runs_nothing(
    slack_world, monkeypatch, op
):
    """Applied, and the redraw lost: a Decline does not hide it, an Apply does not re-run it."""
    slack_down = {"now": False}

    async def update(channel, ts, text, blocks):
        if slack_down["now"]:
            raise RuntimeError("Slack is unreachable")

    slack_world.slack.update_message = AsyncMock(side_effect=update)
    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        slack_down["now"] = True
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
        assert posts.shown(card["id"]).ops == {"apply", "decline"}
        slack_down["now"] = False
        await actions.handle_press(None, _press_payload(card["id"], op))
        await _settle()
    finally:
        await client.close()

    rec = slack_world.store.get(card["id"])
    assert slack_world.store.public(rec)["status"] == "applied"
    assert not rec.get("dismissed")
    assert slack_world.world.calls == [("PATCH", "/api/config/kirocrew")]
    texts = [c.args[2] for c in slack_world.slack.post_ephemeral.await_args_list]
    assert texts == [channel_press.STALE_TEXT]
    assert _press_rows(slack_world)[-1] == (
        f"slack:{OWNER_ID}",
        "denied",
        "op not offered status=applied",
    )
    _channel, _ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert _context(blocks) == "Applied."
    assert _action_ids(blocks) == [f"kc_card_undo_r1_{card['id']}"]


def _store_holding(monkeypatch: pytest.MonkeyPatch, card: dict[str, Any]) -> None:
    from kiro_crew.dashboard import change_cards

    class _Store:
        async def warm(self) -> None:
            return None

        def get(self, card_id: object) -> dict[str, Any]:
            return card

        def public(self, rec: dict[str, Any]) -> dict[str, Any]:
            return dict(rec)

    monkeypatch.setattr(change_cards, "card_store_for", lambda state: _Store())


_UNDO = [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}]
_SIGN_IN = [{"method": "POST", "path": "/x", "repeat": {"until": "done"}}]

#: ``(the card as it stands, the ops a press runs, the text any other op answers)``.
_PRESS_STATES = [
    ({"status": "pending"}, {"apply", "decline"}, channel_press.STALE_TEXT),
    ({"status": "pending", "step_running": True}, set(), channel_press.BUSY_TEXT),
    ({"status": "applying", "step_running": True}, set(), channel_press.BUSY_TEXT),
    (
        {"status": "applied", "plan": {"apply": _UNDO, "undo": _UNDO}},
        {"undo"},
        channel_press.STALE_TEXT,
    ),
    ({"status": "applied", "plan": {"apply": _UNDO}}, set(), channel_press.STALE_TEXT),
    (
        {"status": "applied", "plan": {"apply": _UNDO, "undo": _SIGN_IN}},
        set(),
        channel_press.STALE_TEXT,
    ),
    (
        {"status": "partial", "plan": {"apply": _UNDO, "undo": _UNDO}},
        {"undo"},
        channel_press.STALE_TEXT,
    ),
    ({"status": "failed"}, set(), channel_press.STALE_TEXT),
    ({"status": "cancelled"}, set(), channel_press.STALE_TEXT),
    ({"status": "expired"}, set(), channel_press.STALE_TEXT),
    (
        {"status": "undone", "plan": {"apply": _UNDO, "undo": _UNDO}},
        set(),
        channel_press.STALE_TEXT,
    ),
]


@pytest.mark.parametrize("op", ["apply", "decline", "undo"])
@pytest.mark.parametrize(
    "state,runs,refusal", _PRESS_STATES, ids=[str(sorted(s.items())) for s, _r, _t in _PRESS_STATES]
)
@pytest.mark.asyncio
async def test_a_press_runs_only_an_op_its_card_state_draws(
    slack_world, monkeypatch, state, runs, refusal, op
):
    card = {
        "id": "cc_pressstate12",
        "kind": "setting.change",
        "revision": 1,
        "plan": {"apply": _UNDO},
    }
    card = {**card, **state}
    _store_holding(monkeypatch, card)
    sent: list[str] = []

    async def send(method, path, headers, body):
        sent.append(path)
        return 200, {**card, "status": "applied"}

    outcome = await channel_press.press(
        slack_world.state,
        card["id"],
        op,
        channel_press.ChannelPresser("slack", OWNER_ID, True),
        send=send,
    )

    assert set(change_card_channel.ops_for(card)) == runs
    if op in runs:
        assert outcome.ok and sent == [channel_press.decision_path(card["id"])]
    else:
        assert not outcome.ok and sent == []
        assert outcome.message == refusal and outcome.card == card


@pytest.mark.asyncio
async def test_an_apply_a_channel_cannot_run_is_sent_to_the_dashboard(slack_world, monkeypatch):
    card = {"id": "cc_signin123456", "kind": "connection.connect", "revision": 1}
    _store_holding(monkeypatch, {**card, "status": "pending", "plan": {"apply": _SIGN_IN}})

    outcome = await channel_press.press(
        slack_world.state,
        card["id"],
        "apply",
        channel_press.ChannelPresser("slack", OWNER_ID, True),
    )

    assert outcome.message == channel_press.NEEDS_DASHBOARD_TEXT


@pytest.mark.parametrize(("channel", "applies"), [("slack", True), ("discord", False)])
@pytest.mark.asyncio
async def test_one_press_applies_a_card_that_widens_only_where_apply_asks_first(
    slack_world, monkeypatch, channel, applies
):
    card = {
        "id": "cc_widenpress12",
        "kind": "setting.change",
        "revision": 1,
        "status": "pending",
        "widen": True,
        "plan": {"apply": _UNDO},
    }
    _store_holding(monkeypatch, card)
    sent: list[str] = []

    async def send(method, path, headers, body):
        sent.append(path)
        return 200, {**card, "status": "applied"}

    async def pressed(op):
        presser = channel_press.ChannelPresser(channel, OWNER_ID, True)
        return await channel_press.press(slack_world.state, card["id"], op, presser, send=send)

    applied = await pressed("apply")

    assert applied.ok is applies
    if applies:
        assert sent == [channel_press.decision_path(card["id"])]
    else:
        assert sent == [] and applied.code == "not_offered"
        assert applied.message == channel_press.CONFIRM_IN_DASHBOARD_TEXT
        # Decline stays one press on every channel.
        assert (await pressed("decline")).ok and sent == [channel_press.decision_path(card["id"])]


@pytest.mark.asyncio
async def test_a_press_the_listener_cannot_take_sends_the_owner_to_the_dashboard(
    slack_world, monkeypatch
):
    card = {"id": "cc_unreached123", "kind": "setting.change", "revision": 1}
    _store_holding(monkeypatch, {**card, "status": "pending", "plan": {"apply": _UNDO}})

    async def send(method, path, headers, body):
        raise channel_press.PressNotSent("no listener")

    outcome = await channel_press.press(
        slack_world.state,
        card["id"],
        "apply",
        channel_press.ChannelPresser("slack", OWNER_ID, True),
        send=send,
    )

    assert not outcome.ok and outcome.code == "unreachable"
    assert outcome.message == channel_press.UNREACHABLE_TEXT
    assert outcome.message == "Answer this in the dashboard. Nothing changed."


@pytest.mark.parametrize(
    "lost",
    [
        pytest.param(lambda: aiohttp.ServerDisconnectedError(), id="connection-lost"),
        pytest.param(lambda: asyncio.TimeoutError(), id="timeout"),
    ],
)
@pytest.mark.asyncio
async def test_a_press_whose_answer_was_lost_reports_how_the_card_stands(
    slack_world, monkeypatch, lost
):
    """Sent, applied, then the answer was lost: the reply never says nothing changed."""
    client = await _serve(slack_world, monkeypatch)
    real_send = channel_press._loopback_send

    async def send(method, path, headers, body):
        await real_send(method, path, headers, body)
        raise lost()

    try:
        card = await _raised(slack_world, client)
        monkeypatch.setattr(channel_press, "_loopback_send", send)
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
    finally:
        await client.close()

    assert slack_world.world.config["chat.verbosity"] == "ultra-brief"
    [reply] = [c.args[2] for c in slack_world.slack.post_ephemeral.await_args_list]
    assert "Nothing changed" not in reply
    assert reply == channel_press.UNCONFIRMED_TEXT.format(status="Applied.")
    assert _press_rows(slack_world)[-1] == (f"slack:{OWNER_ID}", "error", "answer lost")
    _channel, _ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert _context(blocks) == "Applied."


@pytest.mark.asyncio
async def test_the_loopback_send_says_when_nothing_was_sent(monkeypatch):
    """A listener that refuses the connection, or a port not known yet: not sent."""
    import socket

    monkeypatch.delenv("KIROCREW_BOUND_HOST", raising=False)
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))  # bound and never listening: a connection is refused
        monkeypatch.setenv("KIROCREW_BOUND_PORT", str(held.getsockname()[1]))
        with pytest.raises(channel_press.PressNotSent):
            await channel_press._loopback_send("POST", "/x", {}, b"{}")
    monkeypatch.delenv("KIROCREW_BOUND_PORT")
    with pytest.raises(channel_press.PressNotSent):
        await channel_press._loopback_send("POST", "/x", {}, b"{}")


def test_a_secret_cards_undo_has_the_dashboards_label(monkeypatch):
    """The channel's Undo of a saved secret reads as the dashboard's (``undo_delete_secret``)."""
    monkeypatch.delenv("KIROCREW_BOUND_HOST", raising=False)
    catalog = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json"
    if not catalog.is_file():
        pytest.skip("the dashboard's catalog is not in this checkout")
    words = json.loads(catalog.read_text(encoding="utf-8"))["components"]["changeCards"]
    card = {
        "id": "cc_secretundo12",
        "kind": "secret.save",
        "status": "applied",
        "undo_label": "delete_secret",
        "plan": {"apply": _UNDO, "undo": _UNDO},
    }

    labels = [b.label for b in change_card_channel._buttons(card, "slack")]

    assert labels == [words["undo_delete_secret"]]


@pytest.mark.asyncio
async def test_a_press_of_a_button_its_message_no_longer_draws_runs_nothing(
    slack_world, monkeypatch
):
    """Redrawn too long to press (its rows grew), the message's old Apply runs nothing."""
    from kiro_crew.dashboard import change_card_channel_rows

    client = await _serve(slack_world, monkeypatch)
    try:
        card = await _raised(slack_world, client)
        monkeypatch.setattr(change_card_channel_rows, "row_text", lambda row, card=None: "x" * 4000)
        posts.card_changed(slack_world.state, card)
        await _settle()
        ops_after = posts.shown(card["id"]).ops
        await actions.handle_press(None, _press_payload(card["id"], "apply"))
        await _settle()
    finally:
        await client.close()

    assert ops_after == frozenset()
    assert slack_world.world.calls == []
    assert slack_world.store.public(slack_world.store.get(card["id"]))["status"] == "pending"
    texts = [c.args[2] for c in slack_world.slack.post_ephemeral.await_args_list]
    assert texts == [channel_press.STALE_TEXT]
    assert _press_rows(slack_world) == [(f"slack:{OWNER_ID}", "denied", "op not shown")]
    _channel, _ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert _action_ids(blocks) == []


@pytest.mark.asyncio
async def test_a_card_that_changed_while_it_was_posted_is_redrawn(slack_world, monkeypatch):
    """Revised in the dashboard before Slack answered the post: no redraw could find the
    message then, so the post itself redraws it once the message is kept."""
    client = await _serve(slack_world, monkeypatch)
    revised: list[dict[str, Any]] = []

    async def post_blocks(channel, blocks, text, *, thread_ts=None):
        [card] = slack_world.store.pending(SLOT)
        revised.append(await _revise(client, card, "brief"))
        return POSTED_TS

    slack_world.slack.post_blocks = AsyncMock(side_effect=post_blocks)
    try:
        card = await _raised(slack_world, client)
    finally:
        await client.close()

    assert revised[0]["revision"] == 2
    assert posts.shown(card["id"]).revision == 2
    _channel, ts, _text, blocks = slack_world.slack.update_message.await_args.args
    assert ts == POSTED_TS
    shown = " ".join(b["text"]["text"] for b in blocks if b["type"] == "section")
    assert "brief" in shown and "ultra-brief" not in shown


def test_the_gateways_routes_load_no_channel_card_module(tmp_path: Path) -> None:
    """A gateway that never shows a card in a channel never loads the modules that do;
    its shutdown ends their redraws only once they are loaded."""
    import subprocess
    import sys
    import textwrap

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    script = textwrap.dedent("""
        import asyncio, sys
        from aiohttp import web
        from kiro_crew.dashboard.server import _register_mcp_routes

        app = web.Application()
        _register_mcp_routes(app)
        [hook] = [h for h in app.on_shutdown if h.__name__ == "_stop_channel_card_redraws"]
        asyncio.run(hook(app))
        print("loaded", sorted(m for m in sys.modules if "change_card_channel" in m))
        from kiro_crew.dashboard import change_card_channel_posts as posts

        stopped = []
        async def stop(app=None):
            stopped.append(app is not None)
        posts.stop = stop
        asyncio.run(hook(app))
        print("stopped", stopped)
        """)
    out = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )

    assert out.returncode == 0, out.stderr
    assert "loaded []" in out.stdout
    assert "stopped [True]" in out.stdout


#: ``KIROCREW_BOUND_HOST`` as the listener exports it, and whether a press reaches it.
_BINDS = [("", True), ("::1", True), ("192.0.2.10", False), ("2001:db8::5", False)]


@pytest.mark.parametrize("platform", ["slack", "discord"])
@pytest.mark.parametrize("host,reached", _BINDS)
def test_a_gateway_no_press_reaches_draws_no_button(monkeypatch, platform, host, reached):
    """Bound to one address that is not loopback, a press could never land: no buttons."""
    from kiro_crew.messaging.cards import Platform, gateway_link

    monkeypatch.setenv("KIROCREW_BOUND_PORT", "7777")
    monkeypatch.setenv("KIROCREW_BOUND_HOST", host)
    chat = gateway_link("http://127.0.0.1:7777/chat?session=chat-1", "Open in dashboard")
    links = change_card_channel.CardLinks(chat=chat)
    pending = {
        "id": "cc_bindcheck123",
        "slot_key": SLOT,
        "kind": "setting.change",
        "status": "pending",
        "title": "Make answers brief",
        "risk": "normal",
        "changes": [{"label": "Verbosity", "before": "standard", "after": "brief"}],
        "plan": {"apply": _UNDO, "undo": _UNDO},
    }
    applied = {**pending, "status": "applied"}

    shown = change_card_channel.drawn(pending, links, Platform(platform))
    undo = change_card_channel.drawn(applied, links, Platform(platform))

    assert shown is not None and undo is not None
    assert shown.ops == (frozenset({"apply", "decline"}) if reached else frozenset())
    assert undo.ops == (frozenset({"undo"}) if reached else frozenset())
    text = json.dumps(shown.rendered.blocks or shown.rendered.content)
    there = change_card_channel._ANSWER_THERE_LINK_TEXT
    assert (there in text) is not reached
    assert reached or "http://127.0.0.1:7777/chat?session=chat-1" in text


@pytest.mark.asyncio
async def test_a_card_raised_where_no_press_reaches_is_posted_without_buttons(
    slack_world, monkeypatch
):
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "7777")
    monkeypatch.setenv("KIROCREW_BOUND_HOST", "192.0.2.10")
    _owner_typed_in_slack(slack_world)
    client = await _serve(slack_world, monkeypatch)
    try:
        status, card = await _propose(client)
        await _settle()
    finally:
        await client.close()

    assert status == 200, card
    _channel, blocks, _text = slack_world.slack.post_blocks.await_args.args
    assert _action_ids(blocks) == []
    assert change_card_channel._ANSWER_THERE_TEXT in json.dumps(blocks)
    assert posts.shown(card["id"]).ops == frozenset()


@pytest.mark.parametrize(
    "risk,widen,asks",
    [
        ("normal", False, False),
        ("widen", False, True),
        ("normal", True, True),
        # A capabilities card that also launches code: it widens, so it asks.
        ("code_exec", True, True),
        # The dashboard asks no "I understand" for code alone, and neither does Slack.
        ("code_exec", False, False),
    ],
)
def test_apply_asks_slacks_confirm_exactly_where_the_dashboard_asks_i_understand(
    risk, widen, asks
) -> None:
    from kiro_crew.messaging.cards import Platform, render

    card = {
        "id": "cc_askfirst1234",
        "slot_key": SLOT,
        "kind": "setting.change",
        "status": "pending",
        "title": "Let the agent run tools",
        "risk": risk,
        "widen": widen,
        "changes": [{"label": "Allowed tools", "before": "none", "after": "all"}],
        "plan": {"apply": _UNDO},
    }
    spec = change_card_channel.card_spec(card, change_card_channel.CardLinks(), channel="slack")

    blocks = render(spec, Platform.SLACK).blocks
    apply, decline = [e for b in blocks if b["type"] == "actions" for e in b["elements"]]
    assert apply["action_id"] == "kc_card_apply_r0_cc_askfirst1234"
    assert ("confirm" in apply) is asks
    assert "confirm" not in decline
    if asks:
        dialog = apply["confirm"]
        # The dialog names what Apply applies before it warns.
        assert dialog["text"]["text"] == (
            "Let the agent run tools\n"
            "Allowed tools: none \u2192 all\n"
            "This lets bots do more without asking you."
        )
        assert dialog["style"] == "danger" and apply["style"] == "danger"
    # Discord keeps one press: the same two buttons, no dialog.
    components = render(spec, Platform.DISCORD).components
    assert [c["custom_id"] for row in components for c in row["components"]] == [
        "kc_card_apply_r0_cc_askfirst1234",
        "kc_card_decline_r0_cc_askfirst1234",
    ]
    assert "confirm" not in json.dumps(components)


def test_a_needs_a_person_card_has_no_apply_in_a_channel() -> None:
    card = {
        "id": "cc_abcdefgh1234",
        "slot_key": SLOT,
        "kind": "connection.connect",
        "status": "pending",
        "title": "Connect GitHub",
        "risk": "normal",
        "changes": [],
        "plan": {"apply": [{"method": "POST", "path": "/x", "repeat": {"until": "done"}}]},
    }
    chat = change_card_channel.CardLinks()
    spec = change_card_channel.card_spec(card, chat, channel="slack")
    buttons = [b for block in spec.body if hasattr(block, "buttons") for b in block.buttons]
    assert [b.action_id for b in buttons] == ["kc_card_decline_r0_cc_abcdefgh1234"]


def test_an_action_id_names_its_op_revision_and_card_or_nothing() -> None:
    card_id = "cc_ab-cd_ef0123"
    for op in change_card_channel.OPS:
        for revision in (0, 7, 123456789):
            drawn = change_card_channel.action_id(op, card_id, revision)
            assert change_card_channel.parse_action_id(drawn) == (op, card_id, revision)
    for bad in (
        "kc_card_apply_",
        "kc_card_apply_x",
        "kc_card_apply_" + card_id,
        "kc_card_apply_r_" + card_id,
        "kc_card_apply_r1x_" + card_id,
        "kc_card_apply_r-1_" + card_id,
        "kc_card_apply_r1234567890_" + card_id,
        "kc_card_drop_r1_" + card_id,
        "apply_r1_" + card_id,
    ):
        assert change_card_channel.parse_action_id(bad) is None, bad


def test_a_secret_is_never_typed_into_a_channel(monkeypatch) -> None:
    """A ``secret.save`` card has no Apply and no field in a channel: one link to its page."""
    import json

    from kiro_crew.config import loader
    from kiro_crew.messaging.cards import Platform, render

    config = SimpleNamespace(
        slack=SimpleNamespace(use_tunnel_url=False),
        dashboard=SimpleNamespace(url="http://127.0.0.1:7777"),
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: config))
    card = {
        "id": "cc_secret12345",
        "slot_key": SLOT,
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

    blocks = render(
        change_card_channel.card_spec(card, change_card_channel.links_for(card), channel="slack"),
        Platform.SLACK,
    ).blocks

    assert _action_ids(blocks) == ["kc_card_decline_r0_cc_secret12345"]
    assert not [b for b in blocks if b["type"] == "input"]
    shown = json.dumps(blocks)
    assert "<http://127.0.0.1:7777/cards/cc_secret12345/secret|Enter the value>" in shown
    assert "/chat?" not in shown


def test_a_long_widening_card_keeps_the_warning_in_slacks_confirm() -> None:
    from kiro_crew.messaging.cards import Platform, render
    from kiro_crew.messaging.cards.limits import SLACK_LIMITS

    card = {
        "id": "cc_longconfirm12",
        "slot_key": SLOT,
        "kind": "setting.change",
        "status": "pending",
        "title": "Let the agent run tools",
        "risk": "widen",
        "changes": [
            {"label": f"Tool {i}", "before": "ask", "after": "run without asking"}
            for i in range(30)
        ],
        "plan": {"apply": _UNDO},
    }
    spec = change_card_channel.card_spec(card, change_card_channel.CardLinks(), channel="slack")

    blocks = render(spec, Platform.SLACK).blocks
    apply, _decline = [e for b in blocks if b["type"] == "actions" for e in b["elements"]]
    text = apply["confirm"]["text"]["text"]
    assert len(text) <= SLACK_LIMITS.confirm_text
    assert text.startswith("Let the agent run tools\nTool 0: ask \u2192 run without asking\n")
    assert text.endswith("\u2026\nThis lets bots do more without asking you.")


@pytest.mark.asyncio
async def test_a_redraw_that_ended_in_this_loop_pass_does_not_hold_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task is done one callback before it leaves the set: the wait lets the loop run it."""
    woke: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def redraw() -> None:
        woke.set_result(None)

    task = asyncio.ensure_future(redraw())
    posts._tasks.add(task)
    task.add_done_callback(posts._tasks.discard)
    asked = 0
    real = asyncio.gather

    def gather(*tasks: Any, **options: Any) -> Any:
        nonlocal asked
        asked += 1
        assert asked < 5, "the wait asks a finished redraw again and again"
        return real(*tasks, **options)

    monkeypatch.setattr(posts.asyncio, "gather", gather)
    await woke
    assert task.done() and posts._tasks == {task}
    await posts.drain()
    assert not posts._tasks
