"""``GET /api/notifications/inbox``: every item waiting on the person, built on the server.

Pinned here: the route's label, the caller rules it shares with the reads it is built
from (through the real auth middleware and the real route table), the smart-off
answer, one item per source, every advertised answer route really registered, an
override card and a worker's approval carrying no answer, the source's own
redaction, oldest-first order, and an acked note left out.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from app_token_records import mark_apps_live
from chat_test_helpers import _make_state
from real_dashboard_state import settle_notification_writes

from kiro_crew.apps.manifest import AppManifest
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import responsive_chat, revocation_gen, route_access, token_auth
from kiro_crew.dashboard.handlers import notification_inbox
from kiro_crew.dashboard.routes import register_all
from kiro_crew.dashboard.server import _register_mcp_routes
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

PATH = notification_inbox.PATH
_APP = "radar-app"
_MANIFESTS = {
    _APP: AppManifest.from_dict(
        {
            "name": _APP,
            "version": "1.0.0",
            "displayName": _APP,
            "description": "inbox route fixture",
            "permissions": {
                "api": ["/api/notifications/*", "/api/approvals", "/api/ask-question/*"],
                "sessionApproval": True,
            },
        }
    )
}
_SECRET = "sk-ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789"
#: Set stamps for a turn that precedes an approval or a question. That item's own stamp
#: is ``time.time()``, a float; a row's is a microsecond ISO string. Read in the same tick
#: of a coarse clock (about 15.6 ms on Windows), the parsed row can round past the
#: float, which places the item before its own turn.
_TURN_ASKED = "2026-01-01T00:00:00+00:00"
_TURN_REPLIED = "2026-01-01T00:00:01+00:00"


@pytest.fixture(autouse=True)
def _settle_writes():
    yield
    settle_notification_writes()


@pytest.fixture
def smart(monkeypatch):
    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    _set(True)
    return _set


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_auth, "_get_secret", lambda: b"notification-inbox-route-key")
    mark_apps_live(monkeypatch, _MANIFESTS)
    monkeypatch.setattr(token_auth, "_state", token_auth.TokenStateManager())
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(
        "kiro_crew.apps.host_exec_grants.host_exec_granted", _MANIFESTS.__contains__
    )
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)
    monkeypatch.setattr(revocation_gen, "_gen", 0)
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", _MANIFESTS.get)
    monkeypatch.setattr("kiro_crew.apps.permissions.get_app_manifest", _MANIFESTS.get)
    monkeypatch.setattr("kiro_crew.apps.permissions.is_app_enabled", _MANIFESTS.__contains__)
    from kiro_crew.apps.manager import InstalledApp

    monkeypatch.setattr(
        "kiro_crew.apps.permissions._read_installed",
        lambda name, **_kw: InstalledApp(name=name) if name in _MANIFESTS else None,
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    st.crons = None
    return st


@contextlib.asynccontextmanager
async def _serve(state, *, gateway_paths: bool = False):
    """The routes behind the token middleware; with *gateway_paths*, the gateway's own
    internal and mixed path sets, so each route is judged on the branch it is in
    production."""
    middleware = token_auth.token_auth_middleware()
    if gateway_paths:
        from kiro_crew.dashboard.server_internal_paths import (
            _MIXED_INTERNAL_API_PATHS,
            _STRICT_INTERNAL_API_PATHS,
        )

        middleware = token_auth.token_auth_middleware(
            internal_paths=_STRICT_INTERNAL_API_PATHS | _MIXED_INTERNAL_API_PATHS,
            mixed_internal_paths=_MIXED_INTERNAL_API_PATHS,
            internal_secret="notification-inbox-internal",
        )
    app = web.Application(middlewares=[middleware])
    app["state"] = state
    # In the gateway's own order (``server.start_dashboard``).
    _register_mcp_routes(app)
    register_all(app)
    async with TestClient(TestServer(app)) as client:
        client.app_under_test = app  # type: ignore[attr-defined]
        yield client


def _q(app_name: str = "") -> dict[str, str]:
    return {"token": token_auth.generate_token("local-app", app=app_name)}


async def _inbox(client, app_name: str = "") -> Any:
    resp = await client.get(PATH, params=_q(app_name))
    assert resp.status == 200, await resp.text()
    return await resp.json()


# ── the sources ──────────────────────────────────────────────────────────────


async def _coordinator(state, approval_id: str, *, slot: str = "", **kwargs) -> asyncio.Task:
    task = asyncio.ensure_future(
        state.request_approval(approval_id, "cron", "shell", slot=slot, **kwargs)
    )
    await async_wait_until(
        lambda: approval_id in state._pending_approvals,
        describe=lambda: f"{approval_id!r} not yet pending",
    )
    return task


def _native(state, slot_key: str, request_id: str, tool_input: str = "ls -la") -> Any:
    slot = state.get_or_create_slot(slot_key, origin=SlotOrigin.USER)
    row = slot.append(
        "permission",
        "Run shell command",
        json.dumps({"request_id": request_id, "tool_input": tool_input}),
    )
    future = asyncio.get_running_loop().create_future()
    slot.register_approval(request_id, future, row)
    return future


def _question(state, ask_id: str, slot: str, ts: float) -> None:
    state._pending_questions[ask_id] = {
        "slot": slot,
        "questions": [
            {"question": "Which region?", "options": [{"label": "us-east-1"}, {"label": "eu"}]}
        ],
        "ts": ts,
    }


def _choice(state, slot_key: str) -> None:
    slot = state.get_or_create_slot(slot_key, origin=SlotOrigin.USER)
    slot.append("user", "help me pick", "msg msg-u", meta={"human": True})
    slot.append("assistant", "Pick one\n[OPTIONS: Short | Long | /deploy]", "msg msg-a")


def _note(state, *, acked: bool = False) -> dict[str, Any]:
    state.notify("cron", "Reminder: standup", "now", waits_on_person=True)
    note = state._notification_log[-1]
    if acked:
        note["acked"] = True
    return note


def _by_kind(body: dict, kind: str) -> list[dict]:
    return [item for item in body["items"] if item["kind"] == kind]


async def _settle(*tasks: asyncio.Task) -> None:
    for task in tasks:
        task.cancel()
        with contextlib.suppress(BaseException):
            await task


# ── the label and the gate ───────────────────────────────────────────────────


def _caller(monkeypatch, *, owner: bool, collaborator: bool) -> None:
    """Make the dashboard token read as *owner* and *collaborator* to every gate."""
    monkeypatch.setattr(
        "kiro_crew.shared_crew.collaborators.is_collaborator_request", lambda _r: collaborator
    )
    for where in (
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        "kiro_crew.dashboard.handlers.ask_question.is_owner_dashboard_request",
    ):
        monkeypatch.setattr(where, lambda _r: owner)


async def _drained(pending) -> None:
    """Wait for the settle tasks a test started, bounded and named, never forever."""
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    tasks = list(pending)
    try:
        await asyncio.wait_for(asyncio.gather(*tasks), FALLBACK_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        raise AssertionError(f"{len(tasks)} inbox_settle settle task(s) never finished") from None


def test_the_route_is_labelled():
    entry = route_access.ROUTES[("GET", PATH)]
    assert entry.action == "notifications.inbox.refresh"
    assert entry.tier == route_access.UNSTABLE


@pytest.mark.asyncio
async def test_an_unauthenticated_caller_is_refused(state, smart):
    async with _serve(state) as client:
        statuses = {
            path: (await client.get(path)).status
            for path in (PATH, "/api/approvals", "/api/ask-question/pending")
        }
    assert set(statuses.values()) == {statuses["/api/approvals"]}, statuses
    assert statuses[PATH] in (401, 403)


@pytest.mark.asyncio
async def test_an_app_token_gets_nothing_as_the_reads_give_it_nothing(state, smart):
    task = await _coordinator(state, "cron:a1", slot="")
    _question(state, "ask-1", "chat-1", 1.0)
    try:
        async with _serve(state) as client:
            approvals = await client.get("/api/approvals", params=_q(_APP))
            assert approvals.status == 200 and await approvals.json() == []
            questions = await client.get("/api/ask-question/pending", params=_q(_APP))
            assert questions.status == 403
            resp = await client.get(PATH, params=_q(_APP))
            assert resp.status == 403
            refused = await resp.json()
            assert "items" not in refused
            # Its own words, naming this route's purpose, not the ask-question routes.
            assert "/api/ask-question" not in json.dumps(refused)
            assert "inbox" in json.dumps(refused)
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_a_session_that_is_neither_owner_nor_collaborator_is_refused(
    state, smart, monkeypatch
):
    _caller(monkeypatch, owner=False, collaborator=False)
    async with _serve(state) as client:
        for path in (PATH, "/api/approvals", "/api/ask-question/pending"):
            resp = await client.get(path, params=_q())
            assert resp.status == 403, path


@pytest.mark.asyncio
async def test_a_collaborator_gets_the_questions_and_not_the_approvals(state, smart, monkeypatch):
    task = await _coordinator(state, "cron:a1", slot="")
    _question(state, "ask-1", "chat-1", 1.0)
    _caller(monkeypatch, owner=False, collaborator=True)
    try:
        async with _serve(state) as client:
            assert (await client.get("/api/approvals", params=_q())).status == 403
            pending = await client.get("/api/ask-question/pending", params=_q())
            assert pending.status == 200 and len((await pending.json())["pending"]) == 1
            body = await _inbox(client)
        assert [item["kind"] for item in body["items"]] == ["question"]
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_with_smart_notification_off_it_answers_disabled(state, smart):
    smart(False)
    task = await _coordinator(state, "cron:a1", slot="")
    try:
        async with _serve(state) as client:
            assert await _inbox(client) == {"enabled": False, "items": []}
    finally:
        await _settle(task)


# ── the items ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_each_source_gives_its_item_and_every_answer_route_is_registered(state, smart):
    task = await _coordinator(state, "spawn:helper", slot="")
    future = _native(state, "chat-native", "req-1")
    _question(state, "ask-1", "chat-q", 3.0)
    _choice(state, "chat-choice")
    _note(state)
    try:
        async with _serve(state) as client:
            body = await _inbox(client)
            router = client.app_under_test.router  # type: ignore[attr-defined]
        assert body["enabled"] is True and body["count"] == len(body["items"])
        kinds = sorted(item["kind"] for item in body["items"])
        assert kinds == ["approval", "approval", "choice", "note", "question"]

        coordinator = next(i for i in body["items"] if i["id"].startswith("approval:"))
        assert coordinator["payload"]["approval"] == state._pending_approvals["spawn:helper"]
        assert [a["action"] for a in coordinator["answer"]] == ["approve", "reject_once"]

        native = next(i for i in body["items"] if i["id"].startswith("native:"))
        assert native["slot"] == "chat-native"
        assert native["payload"]["approval"]["tool_input"] == "ls -la"
        assert [a["body"]["action"] for a in native["answer"]] == ["approved", "rejected_once"]
        assert all(a["body"]["request_mid"] for a in native["answer"])

        question = _by_kind(body, "question")[0]
        assert question["payload"]["questions"][0]["question"] == "Which region?"
        assert [a.get("label") for a in question["answer"]] == ["us-east-1", "eu", None, None]
        # The card also takes an answer of the person's own.
        assert question["answer"][2]["fill"] == "answers"
        # Each advertised body is the request the dashboard sends for the same press:
        # ``api.answerQuestion`` posts ``{answers: {question: label}}`` and a dismiss
        # ``{dismissed: true}``; ``api.decideApproval`` posts a coordinator decision to
        # ``/api/approvals/<id>/<approve|reject_once>?origin=coordinator&slot=&instance=``
        # and a native one with ``{action, origin, request_id, request_mid}``.
        assert question["answer"][0]["body"] == {"answers": {"Which region?": "us-east-1"}}
        assert question["answer"][-1]["body"] == {"dismissed": True}
        assert question["answer"][0]["path"] == "/api/ask-question/ask-1/answer"
        assert [urlsplit(a["path"]).path.rsplit("/", 1)[-1] for a in coordinator["answer"]] == [
            "approve",
            "reject_once",
        ]
        assert "origin=coordinator" in coordinator["answer"][0]["path"]
        assert set(native["answer"][0]["body"]) == {"action", "origin", "request_id", "request_mid"}

        choice = _by_kind(body, "choice")[0]
        assert choice["payload"]["options"] == ["Short", "Long", "/deploy"]
        # Listed with its chat, and offered no chat send: a send names no reply, so
        # a stale one could answer a newer question in the same chat.
        assert choice["answer"] is None

        note = _by_kind(body, "note")[0]
        assert note["answer"][0]["body"] == {"ts": note["payload"]["note"]["ts"]}

        for item in body["items"]:
            for action in item["answer"] or []:
                for call in (action, action.get("then")):
                    if not call:
                        continue
                    resolved = await router.resolve(
                        make_mocked_request(call["method"], urlsplit(call["path"]).path)
                    )
                    assert resolved.http_exception is None, call
                    assert resolved.route.method == call["method"], call
    finally:
        future.cancel()
        await _settle(task)


@pytest.mark.asyncio
async def test_an_advertised_approve_really_decides_the_request(state, smart):
    task = await _coordinator(state, "cron:go", slot="chat-go")
    state.get_or_create_slot("chat-go", origin=SlotOrigin.USER)
    try:
        async with _serve(state) as client:
            item = next(i for i in (await _inbox(client))["items"] if i["kind"] == "approval")
            approve = item["answer"][0]
            resp = await client.post(approve["path"], params=_q(), json=approve["body"])
            assert resp.status == 200, await resp.text()
        assert await asyncio.wait_for(task, 30) is True
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_an_override_card_and_a_workers_approval_carry_no_answer(state, smart):
    override = await _coordinator(
        state,
        "subagent:chmod",
        slot="",
        deny_override={"deny_override_rule": "chmod 777", "key": "chmod"},
    )
    worker = await _coordinator(state, "cron:worker", slot="chat-worker")
    state.get_or_create_slot("chat-worker", origin=SlotOrigin.USER)
    try:
        async with _serve(state) as client:
            real = state.serialize_slots

            def _stamped(**kwargs):
                rows = real(**kwargs)
                for row in rows:
                    if row.get("key") == "chat-worker":
                        row["crew_root"] = "chat-root"
                return rows

            state.serialize_slots = _stamped
            body = await _inbox(client)
        items = {i["id"].split(":")[1] + ":" + i["id"].split(":")[2]: i for i in body["items"]}
        assert items["subagent:chmod"]["answer"] is None
        assert items["cron:worker"]["answer"] is None
        assert items["cron:worker"]["open"] == "chat-root"
    finally:
        await _settle(override, worker)


@pytest.mark.asyncio
async def test_a_command_is_redacted_as_the_approvals_list_redacts_it(state, smart):
    task = await _coordinator(state, "cron:leak", slot="", tool_input=f"curl -d token={_SECRET}")
    future = _native(state, "chat-leak", "req-9", tool_input=f"echo {_SECRET}")
    try:
        async with _serve(state) as client:
            listed = await (await client.get("/api/approvals", params=_q())).json()
            slots = await (await client.get("/api/chat/slots", params=_q())).json()
            raw = await (await client.get(PATH, params=_q())).text()
        body = json.loads(raw)
        coordinator = next(i for i in body["items"] if i["id"].startswith("approval:"))
        assert coordinator["payload"]["approval"]["tool_input"] == listed[0]["tool_input"]
        assert _SECRET not in json.dumps(coordinator)
        rows = slots["slots"] if isinstance(slots, dict) else slots
        shown = next(r for r in rows if r["key"] == "chat-leak")["pending_approval_info"]
        native = next(i for i in body["items"] if i["id"].startswith("native:"))
        assert native["payload"]["approval"]["tool_input"] == shown["tool_input"]
    finally:
        future.cancel()
        await _settle(task)


@pytest.mark.asyncio
async def test_a_card_its_turn_went_on_without_is_listed_until_it_is_answered(state, smart):
    from kiro_crew.dashboard.chat_utils import parse_cls_meta

    future = _native(state, "chat-kept", "req-kept")
    slot = state.get_or_create_slot("chat-kept", origin=SlotOrigin.USER)
    card = next(row for row in slot.messages if row["role"] == "permission")
    card["cls"] = json.dumps({**parse_cls_meta(card["cls"]), "outlives_turn": "1"})
    slot.append("assistant", "That call waits for you. The rest is done.", "msg msg-a")
    try:
        async with _serve(state) as client:
            item = _by_kind(await _inbox(client), "approval")[0]
            assert item["request_id"] == "req-kept"
            approve = item["answer"][0]
            resp = await client.post(approve["path"], params=_q(), json=approve["body"])
            assert resp.status == 200, await resp.text()
            assert future.result() == "approved"
            assert _by_kind(await _inbox(client), "approval") == []
    finally:
        future.cancel()


@pytest.mark.asyncio
async def test_a_wait_the_owner_dismissed_is_not_listed(state, smart):
    _choice(state, "chat-choice")
    async with _serve(state) as client:
        (item,) = (await _inbox(client))["items"]
        await client.post(f"{PATH}/dismiss", params=_q(), json={"ids": [item["id"]]})
        assert (await _inbox(client))["items"] == []


@pytest.mark.asyncio
async def test_every_item_but_a_note_says_the_id_that_takes_it_off_the_list(state, smart):
    """A window that draws another crew's list has only the item to go by, and a wait
    that names just its chat is dismissed by another id than its own."""
    future = _native(state, "chat-native", "req-1")
    _question(state, "ask-1", "chat-q", 3.0)
    _choice(state, "chat-choice")
    _note(state)
    try:
        async with _serve(state) as client:
            items = (await _inbox(client))["items"]
            assert [i["kind"] for i in items if "dismiss_id" not in i] == ["note"]
            ids = [i["dismiss_id"] for i in items if "dismiss_id" in i]
            assert len(ids) == 3
            answer = await client.post(f"{PATH}/dismiss", params=_q(), json={"ids": ids})
            assert answer.status == 200
            assert [i["kind"] for i in (await _inbox(client))["items"]] == ["note"]
    finally:
        future.cancel()


@pytest.mark.asyncio
async def test_the_list_is_oldest_first_and_an_acked_note_is_absent(state, smart):
    _question(state, "ask-new", "chat-a", 2_000_000_000.0)
    _question(state, "ask-old", "chat-b", 1_000_000_000.0)
    kept = _note(state)
    _note(state, acked=True)
    async with _serve(state) as client:
        body = await _inbox(client)
    assert [i["id"] for i in body["items"]] == [
        "question:chat-b:ask-old",
        f"note:{kept['ts']}",
        "question:chat-a:ask-new",
    ]
    assert body["count"] == 3


@pytest.mark.asyncio
async def test_a_bot_thread_names_its_bot(state, smart, monkeypatch):
    from kiro_crew.members import DM_SLOT_MODE, member_slot_key

    key = member_slot_key("ada")
    state.get_or_create_slot(key, agent="Ada", mode=DM_SLOT_MODE)
    _question(state, "ask-bot", key, 1.0)
    monkeypatch.setattr(
        "kiro_crew.members.member_identity_for_session",
        lambda k: {"slug": "ada", "name": "Ada"} if k == key else None,
    )
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = body["items"]
    assert item["member"] == {"slug": "ada", "name": "Ada"}
    # An app's note about the Bot's chat is the app's own.
    note = _note(state)
    note.update(source="app:mochi", channel="mochi.alerts", slot=key)
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "note")
    assert item["slot"] == key and "member" not in item


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True], ids=["mcp-card", "native-card"])
async def test_a_stateless_card_is_listed_with_its_chat_and_no_send(state, smart, native):
    slot = state.get_or_create_slot("chat-card", origin=SlotOrigin.USER)
    slot._question_pending["card-1"] = {
        "blocking": False,
        "native": native,
        "questions": [{"question": "Ship it?", "options": [{"label": "Yes"}, {"label": "No"}]}],
        "ts": 5.0,
    }
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = body["items"]
    assert (item["kind"], item["id"]) == ("question", "question:chat-card:card-1")
    # Its answer is a chat message, which names no card: the chat answers it.
    assert (item["answer"], item["open"]) == (None, "chat-card")


# ── each item explains itself ───────────────────────────────────────────────


async def _open_briefed_card(state, monkeypatch, slot_key: str) -> str:
    """Open a briefed card through the real open handler; return its ask id."""
    import kiro_crew.dashboard.handlers.ask_question as h

    session = f"dashboard:{slot_key}"
    monkeypatch.setattr(h, "session_key_is_attested", lambda req, sk: sk == session)
    monkeypatch.setattr(h, "_slot_key_from_session", lambda state, sk: slot_key)

    async def _deliver(*_a, **_k):
        return 1

    monkeypatch.setattr(
        "kiro_crew.dashboard.interaction_coordinator.deliver_to_collaborators", _deliver
    )
    claims = {"internal_auth": True}
    req = MagicMock()
    req.app = {"state": state}
    req.headers = {"X-Session-Key": session}
    req.get = lambda k, d=None: claims.get(k, d)
    req.can_read_body = True
    req.match_info = {}

    async def _json():
        return {
            "background": "The cache bucket is full.",
            "why_you": "Only you know which region is paid for.",
            "questions": [
                {
                    "question": "Which region?",
                    "recommended": "eu",
                    "recommended_reason": "The other buckets are there.",
                    "options": [
                        {"label": "us", "consequence": "Europe builds slow down."},
                        {"label": "eu", "consequence": "A new bucket bills from today."},
                    ],
                }
            ],
        }

    req.json = _json
    resp = await h.api_agent_ask_open(req)
    assert resp.status == 200, resp.text
    return json.loads(resp.text)["ask_id"]


@pytest.mark.asyncio
async def test_a_question_item_carries_the_cards_brief_and_its_chat_context(
    state, smart, monkeypatch
):
    slot = state.get_or_create_slot("chat-q", origin=SlotOrigin.USER)
    slot.append("user", "Move the build cache", "msg msg-u", meta={"human": True}, ts=_TURN_ASKED)
    slot.append("assistant", "Half done; I need a region.", "msg msg-a", ts=_TURN_REPLIED)
    ask_id = await _open_briefed_card(state, monkeypatch, "chat-q")
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = body["items"]
    assert (item["kind"], item["ask_id"]) == ("question", ask_id)
    assert item["brief"] == {
        "background": "The cache bucket is full.",
        "why_you": "Only you know which region is paid for.",
    }
    (q,) = item["payload"]["questions"]
    assert (q["recommended"], q["recommended_reason"]) == ("eu", "The other buckets are there.")
    assert [o["consequence"] for o in q["options"]] == [
        "Europe builds slow down.",
        "A new bucket bills from today.",
    ]
    assert item["context"]["request"] == {"text": "Move the build cache", "truncated": False}
    assert item["context"]["last_reply"]["text"] == "Half done; I need a region."


def test_the_last_reply_has_no_steering_ack():
    from kiro_crew.dashboard.inbox_context import context_from_rows

    ack = "[STEERING steer-47068f62-a04b-4682-be3e-f8a540fea666: I named the waiting step.]"
    rows = [
        {"role": "user", "content": "Put the banner live", "meta": {"human": True}},
        {"role": "assistant", "content": f"It waits for your approval.\n\n{ack}"},
    ]
    assert context_from_rows(rows)["last_reply"]["text"] == "It waits for your approval."
    rows[1]["content"] = ack
    assert "last_reply" not in context_from_rows(rows)


@pytest.mark.asyncio
async def test_an_approval_item_says_why_and_what_follows_and_never_recommends(state, smart):
    task = await _coordinator(state, "cron:p1", slot="", tool_purpose="Delete the old build cache")
    future = _native(state, "chat-native", "req-1")
    try:
        async with _serve(state) as client:
            body = await _inbox(client)
        approvals = _by_kind(body, "approval")
        assert len(approvals) == 2
        coordinator = next(i for i in approvals if i["id"].startswith("approval:"))
        assert coordinator["brief"]["why_you"] == "Delete the old build cache"
        assert coordinator["approval_id"] == "cron:p1" and coordinator["instance"]
        native = next(i for i in approvals if i["id"].startswith("native:"))
        assert (native["request_id"], bool(native["request_mid"])) == ("req-1", True)
        for item in approvals:
            assert [o["action"] for o in item["brief"]["options"]] == ["approve", "reject_once"]
            # Stable action ids and the ids of the copy that says what each leads to,
            # never a display string: a device shows it in the person's language.
            catalog = json.loads(
                (REPO / "website/src/i18n/locales/en.json").read_text(encoding="utf-8")
            )
            for option in item["brief"]["options"]:
                assert set(option) == {"action", "i18n"}
                node: Any = catalog
                for part in option["i18n"]["id"].split("."):
                    node = node[part]
                assert isinstance(node, str) and node
            assert "recommended" not in json.dumps(item)
    finally:
        future.cancel()
        await _settle(task)


@pytest.mark.asyncio
async def test_a_choice_item_is_briefed_by_its_whole_reply(state, smart):
    _choice(state, "chat-choice")
    slot = state._slots["chat-choice"]
    slot.append("assistant", "x" * 5000 + "\n[OPTIONS: Short | Long]", "msg msg-a")
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = _by_kind(body, "choice")
    reply = item["brief"]["reply"]
    assert reply == {"text": "x" * 5000, "truncated": False}
    assert item["context"]["request"]["text"] == "help me pick"
    # The reply has one home: the brief. The context does not repeat it.
    assert "last_reply" not in item["context"]


@pytest.mark.asyncio
@pytest.mark.parametrize("posted", [True, False])
@pytest.mark.parametrize(("reply", "summary"), [("Pick **one**\n", "Pick one"), ("", "")])
async def test_a_choice_is_named_by_its_reply_and_no_other_message(
    state, smart, reply, summary, posted
):
    slot = state.get_or_create_slot("chat-choice", origin=SlotOrigin.USER)
    slot.append("user", "help me pick", "msg msg-u", meta={"human": True})
    slot.append("assistant", f"{reply}[OPTIONS: Short | Long]", "msg msg-a")
    if posted:
        slot.append("inject", "The build is green", "reconcile-note")
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "choice")
    assert item["summary"] == summary
    assert item.get("brief", {}).get("reply", {}).get("text", "") == reply.strip()


@pytest.mark.asyncio
async def test_a_choice_a_waiting_send_led_to_shows_that_send(state, smart):
    """The turn it waited for ended with no reply, so no row records that end."""
    slot = state.get_or_create_slot("chat-choice", origin=SlotOrigin.USER)
    slot.append("user", "Clean the cache", "msg msg-u", meta={"human": True})
    row = slot.append(
        "user", "help me pick", "msg msg-u", meta={"human": True, "queuedEntryId": "q1"}
    )
    responsive_chat.stamp_turn_began(slot, [{"id": "q1", "_responsive_row": row}])
    slot.append("tool", "rm -r cache", "msg msg-t")
    slot.append(
        "assistant",
        "Pick one\n[OPTIONS: Short | Long]",
        "msg msg-a",
        meta={"turn_stats": {"elapsed_ms": 1}},
    )
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "choice")
    assert item["context"]["request"]["text"] == "help me pick"


@pytest.mark.asyncio
async def test_a_message_sent_while_the_list_is_built_is_not_what_led_to_the_choice(
    state, smart, monkeypatch
):
    _choice(state, "chat-choice")
    build = notification_inbox._contexts

    async def _answered_meanwhile(st, items):
        st._slots["chat-choice"].append("user", "Short", "msg msg-u", meta={"human": True})
        return await build(st, items)

    monkeypatch.setattr(notification_inbox, "_contexts", _answered_meanwhile)
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "choice")
    assert item["context"]["request"]["text"] == "help me pick"
    assert item["brief"]["reply"]["text"] == "Pick one"


@pytest.mark.asyncio
async def test_a_note_item_is_briefed_by_its_body(state, smart):
    note = _note(state)
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = body["items"]
    assert item["note_ts"] == note["ts"]
    assert item["brief"] == {"body": {"text": "now", "truncated": False}}


@pytest.mark.asyncio
async def test_an_item_that_outlives_its_turn_keeps_that_turns_background(state, smart):
    """A chat stops on one request, its note stays unread, and the chat goes on with
    another: the note, and an approval or a question from before, still show the first."""
    slot = state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
    slot.append("user", "Move the build cache", "msg msg-u", meta={"human": True}, ts=_TURN_ASKED)
    slot.append("assistant", "Half of it is moved.", "msg msg-a", ts=_TURN_REPLIED)
    task = await _coordinator(state, "agent:sweep", slot="chat-a", tool_purpose="Delete it")
    _question(state, "ask-1", "chat-a", state._pending_approvals["agent:sweep"]["ts"])
    note = _note(state)
    note["slot"] = "chat-a"
    later = datetime.fromisoformat(note["ts"]) + timedelta(seconds=5)
    slot.append(
        "user", "What is for lunch?", "msg msg-u", meta={"human": True}, ts=later.isoformat()
    )
    slot.append("assistant", "Soup.", "msg msg-a")
    # Raised by the later turn, so that turn is its background.
    future = _native(state, "chat-a", "req-1")
    try:
        async with _serve(state) as client:
            body = await _inbox(client)
    finally:
        future.cancel()
        await _settle(task)
    shown = {
        item["id"].partition(":")[0]: {k: v["text"] for k, v in item["context"].items()}
        for item in body["items"]
    }
    before = {"request": "Move the build cache", "last_reply": "Half of it is moved."}
    assert shown == {
        "approval": before,
        "question": before,
        "note": before,
        "native": {"request": "What is for lunch?", "last_reply": "Soup."},
    }


@pytest.mark.asyncio
async def test_a_note_stamped_after_the_next_turn_began_keeps_its_own_replys_background(
    state, smart
):
    slot = state.get_or_create_slot("chat-bot", origin=SlotOrigin.USER)
    slot.append("user", "Move the build cache", "msg msg-u", meta={"human": True})
    slot.append("assistant", "Half of it is moved.", "msg msg-a")
    reply_ts = slot.messages[-1]["ts"]
    slot.append("user", "What is for lunch?", "msg msg-u", meta={"human": True})
    # Published once the Bot was looked up, so its own stamp is after that message.
    _mirror_note(state, "chat-bot", reply_ts=reply_ts)
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "note")
    shown = {k: v["text"] for k, v in item["context"].items()}
    assert shown == {"request": "Move the build cache", "last_reply": "Half of it is moved."}


@pytest.mark.asyncio
async def test_a_collaborator_gets_no_chat_context(state, smart, monkeypatch):
    slot = state.get_or_create_slot("chat-q", origin=SlotOrigin.USER)
    slot.append("user", "Move the build cache", "msg msg-u", meta={"human": True})
    _question(state, "ask-1", "chat-q", 1.0)
    _caller(monkeypatch, owner=False, collaborator=True)
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = body["items"]
    assert "context" not in item


def test_the_route_is_pane_allow_and_its_transcript_read_is_too():
    """Its context is the transcript text a relayed pane reads already."""
    from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES
    from kiro_crew.dashboard.instance_pane_route_class import OWNER_ONLY_READS

    for route in (
        ("GET", PATH),
        ("GET", "/api/chat/slots/{slot}"),
        ("GET", "/api/chat/slots"),
        ("GET", "/api/approvals"),
        ("GET", "/api/ask-question/pending"),
        ("GET", "/api/notifications"),
    ):
        assert route in PANE_ALLOW_ROUTES, route
        assert route not in OWNER_ONLY_READS, route


# ── the contract the dashboard reads ─────────────────────────────────────────

#: One real response with an item of every kind, read by the dashboard's own
#: contract test (``website/src/components/notifications/inboxContract.test.ts``),
#: which runs the web join on it. Regenerate with ``KIROCREW_UPDATE_INBOX_FIXTURE=1``.
CONTRACT_FIXTURE = Path(__file__).parent / "fixtures" / "notification_inbox_response.json"
REPO = Path(__file__).resolve().parent.parent


def _normalised(body: dict[str, Any]) -> dict[str, Any]:
    """*body* with every value that changes per run replaced by a stable token.

    An item's own minted ids (an approval's instance, an ask id, a row mid, a note ts,
    a reply stamp) become ``<name-N>`` wherever they appear in that item, keys
    included, numbered in the order the items list them; every ``ts``, ``created``
    and ``response_id`` value becomes ``<ts>``. Each item is named apart from the
    others: on a coarse clock (about 15.6 ms on Windows) a note and a chat's reply can
    carry one stamp, and a name shared by value would merge the two.
    """
    minted = 0

    def walk(value: Any, tokens: dict[str, str], key: str = "") -> Any:
        if isinstance(value, dict):
            return {walk(k, tokens): walk(v, tokens, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, tokens) for v in value]
        if key in ("ts", "created", "response_id", "created_at") and value not in (None, ""):
            return "<ts>"
        if isinstance(value, str):
            for raw, token in sorted(tokens.items(), key=lambda pair: -len(pair[0])):
                value = value.replace(raw, token)
        return value

    items = []
    for item in body["items"]:
        tokens: dict[str, str] = {}
        for field, name in (
            ("instance", "instance"),
            ("ask_id", "ask"),
            ("request_mid", "mid"),
            ("note_ts", "note-ts"),
            ("options_ts", "options-ts"),
        ):
            value = item.get(field)
            if value and value not in tokens:
                minted += 1
                tokens[value] = f"<{name}-{minted}>"
        items.append(walk(item, tokens))
    rest = {key: value for key, value in body.items() if key != "items"}
    return {**walk(rest, {}), "items": items}


@pytest.mark.asyncio
async def test_the_response_matches_the_contract_fixture(state, smart, monkeypatch, tmp_path):
    """Every kind, through the real handler, equals the committed fixture the
    dashboard's join is tested against, so the two halves cannot drift apart."""
    approval_slot = state.get_or_create_slot("chat-approval", origin=SlotOrigin.USER)
    approval_slot.append(
        "user", "Clear the build cache", "msg msg-u1", meta={"human": True}, ts=_TURN_ASKED
    )
    approval_slot.append(
        "assistant", "The cache is full; I will delete it.", "msg msg-a1", ts=_TURN_REPLIED
    )
    task = await _coordinator(
        state, "cron:sweep", slot="chat-approval", tool_purpose="Delete the old build cache"
    )
    future = _native(state, "chat-native", "req-1")
    state._slots["chat-native"].append("user", "List the hosts", "msg msg-u2", meta={"human": True})
    q_slot = state.get_or_create_slot("chat-q", origin=SlotOrigin.USER)
    q_slot.append(
        "user", "Move the build cache", "msg msg-u3", meta={"human": True}, ts=_TURN_ASKED
    )
    q_slot.append("assistant", "Half done; I need a region.", "msg msg-a3", ts=_TURN_REPLIED)
    await _open_briefed_card(state, monkeypatch, "chat-q")
    _choice(state, "chat-choice")
    # The same wait as the choice, cut from its reply: listed once, as the choice.
    _mirror_note(state, "chat-choice", reply_ts=state._slots["chat-choice"].messages[-1]["ts"])
    note = _note(state)
    note["slot"] = "chat-approval"
    try:
        async with _serve(state) as client:
            raw = await _inbox(client)
    finally:
        future.cancel()
        await _settle(task)
    # In a fixed order before the tokens are minted, not by ``ts``: these items are
    # made within a millisecond, and a coarse clock (about 15.6 ms on Windows) ties
    # them, so oldest-first would fall back to the ids. The order is pinned with set
    # stamps by ``test_the_list_is_oldest_first_and_an_acked_note_is_absent``.
    raw["items"].sort(key=lambda item: (item["kind"], item["slot"]))
    body = _normalised(raw)
    assert sorted({item["kind"] for item in body["items"]}) == [
        "approval",
        "choice",
        "note",
        "question",
    ]
    assert body["count"] == len(body["items"]) == 5
    text = json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if CONTRACT_FIXTURE.read_text(encoding="utf-8") != text:
        # The test writes only its own temporary directory; a person copies it over.
        actual = tmp_path / CONTRACT_FIXTURE.name
        actual.write_text(text, encoding="utf-8")
        raise AssertionError(
            f"the inbox response changed: the new response is at {actual}; copy it to "
            f"{CONTRACT_FIXTURE} and update the dashboard's join if it must follow"
        )


# ── one wait, two sources: listed once ───────────────────────────────────────


def _mirror_note(state, slot_key: str, **over: Any) -> dict[str, Any]:
    from kiro_crew.notifications.bus import NotificationPayload

    fields: dict[str, Any] = dict(
        source="system",
        channel="system.member",
        title="notifbot",
        body="Pick one\n[OPTIONS: Short | Long | /deploy]",
        dnd_exempt=True,
        meta={"slot": slot_key},
    )
    fields.update(over)
    state.notification_bus.push(NotificationPayload(**fields))
    note = state._notification_log[-1]
    assert note["inbox"] == "waiting"
    return note


@pytest.mark.asyncio
async def test_a_note_cut_from_the_live_reply_is_listed_once_as_its_choice(state, smart):
    _choice(state, "chat-bot")
    reply_ts = state._slots["chat-bot"].messages[-1]["ts"]
    _mirror_note(state, "chat-bot", reply_ts=reply_ts)
    async with _serve(state) as client:
        body = await _inbox(client)
    assert [i["kind"] for i in body["items"]] == ["choice"]
    assert body["count"] == 1


@pytest.mark.asyncio
async def test_a_note_cut_from_an_earlier_reply_is_another_wait(state, smart):
    _choice(state, "chat-bot")
    note = _mirror_note(state, "chat-bot", reply_ts="2000-01-01T00:00:00+00:00")
    async with _serve(state) as client:
        body = await _inbox(client)
    assert sorted(i["id"] for i in body["items"])[0].startswith("note:")
    assert {i["kind"] for i in body["items"]} == {"choice", "note"}
    assert f"note:{note['ts']}" in {i["id"] for i in body["items"]}


@pytest.mark.asyncio
async def test_a_note_that_names_no_reply_is_its_own_wait_and_no_answer_reads_it(state, smart):
    """Two questions can offer the same choices: a ``send_message`` question stays listed
    beside the chat's live choice, and answering that choice does not mark it read."""
    from kiro_crew.dashboard import inbox_settle

    _choice(state, "chat-bot")
    note = _mirror_note(
        state,
        "chat-bot",
        channel="system.agent",
        body="Retry the backup?\n\n1. Short\n2. Long\n3. /deploy",
        meta={"slot": "chat-bot", "asks_user": True},
    )
    async with _serve(state) as client:
        body = await _inbox(client)
    assert sorted(i["kind"] for i in body["items"]) == ["choice", "note"]
    state._slots["chat-bot"].append("user", "Short", "msg msg-u", meta={"human": True})
    await _drained(inbox_settle._pending)
    assert not note.get("acked")
    async with _serve(state) as client:
        body = await _inbox(client)
    assert [i["payload"]["note"]["ts"] for i in _by_kind(body, "note")] == [note["ts"]]


@pytest.mark.asyncio
async def test_a_note_for_a_closed_chat_is_still_listed(state, smart):
    note = _mirror_note(state, "chat-gone", reply_ts="2026-12-22T07:37:41.768396+00:00")
    async with _serve(state) as client:
        body = await _inbox(client)
    assert [i["id"] for i in body["items"]] == [f"note:{note['ts']}"]


def test_every_slot_flag_that_waits_on_the_person_gives_an_item():
    from kiro_crew.dashboard.handlers.notification_inbox import _slot_items

    rows = [
        {"key": "full", "needs_full_chat": True},
        {"key": "input", "needs_input": True},
        {"key": "approval", "pending_approval": True},
        {"key": "choice", "has_options": True, "options": ["A", "B"], "options_ts": "t1"},
        {"key": "idle", "waiting_for_input": True},
    ]
    items = {item["slot"]: item for item in _slot_items(rows, set())}
    assert sorted(items) == ["approval", "choice", "full", "input"]
    assert items["full"]["id"] == "chat:full" and items["full"]["answer"] is None
    # A question card already lists its chat, on the dashboard's bell and here alike.
    assert [i["slot"] for i in _slot_items(rows[:1], {"full"})] == []
    # A Crew Mode worker's choice is its conductor's to answer while that chat is open.
    worker = {**rows[3], "key": "worker", "crew_root": "idle"}
    assert _slot_items([worker, rows[4]], set()) == []
    (item,) = _slot_items([worker], set())
    # Its conductor is closed, so the worker that asked is the chat to answer in.
    assert (item["slot"], item["open"]) == ("worker", "worker")


@pytest.mark.asyncio
@pytest.mark.parametrize("marked_unread", [False, True])
async def test_the_mirrored_note_is_read_when_the_choice_is_answered_by_any_path(
    state, smart, marked_unread
):
    from kiro_crew.dashboard import inbox_settle

    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    reply_ts = slot.messages[-1]["ts"]
    note = _mirror_note(state, "chat-bot", reply_ts=reply_ts)
    other = _mirror_note(state, "chat-other", reply_ts=reply_ts)
    if marked_unread:
        assert await state.ack_notification(note["ts"])
        assert await state.unack_notification(note["ts"])
    # The answer lands as a live user row, as the route's advertised send, the chat,
    # another device or a chat app all make it; no dashboard is open.
    slot.append("user", "Short", "msg msg-u", meta={"human": True})
    await _drained(inbox_settle._pending)
    assert note["acked"] is True
    assert not other.get("acked")
    async with _serve(state) as client:
        body = await _inbox(client)
    assert [i["payload"]["note"]["ts"] for i in _by_kind(body, "note")] == [other["ts"]]


@pytest.mark.asyncio
async def test_an_edit_that_is_not_saved_settles_no_note(state, smart):
    """An edited answer is first written to a copy of the chat, and the save can refuse it."""
    from kiro_crew.dashboard import inbox_settle

    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    prospective = copy.copy(slot)
    prospective.messages = list(slot.messages)
    prospective.append("user", "Long", "msg msg-u", meta={"human": True})
    await _drained(inbox_settle._pending)
    assert not note.get("acked")


@pytest.mark.asyncio
async def test_the_mirrored_note_is_no_wait_of_its_own_while_a_message_is_queued(state, smart):
    """The chat offers no choice then, for the message may be the answer. Taken back, it
    offers the choice again."""
    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    other = _mirror_note(state, "chat-bot", reply_ts="2000-01-01T00:00:00+00:00")
    qid = slot.queue_append("Short", "msg msg-u")
    async with _serve(state) as client:
        body = await _inbox(client)
        assert [i["payload"]["note"]["ts"] for i in _by_kind(body, "note")] == [other["ts"]]
        assert not _by_kind(body, "choice") and not note.get("acked")
        assert slot.queue_remove_by_id(qid) is not None
        assert len(_by_kind(await _inbox(client), "choice")) == 1


_YEAR_ONE = "0001-01-01T00:00:00"  # ValueError on Linux, OSError on Windows


@pytest.mark.parametrize(
    "value", ["nan", "inf", "-inf", float("nan"), float("inf"), True, "x", _YEAR_ONE]
)
def test_a_time_that_is_no_time_reads_as_none(value):
    from kiro_crew.dashboard.handlers.notification_inbox import _epoch

    assert _epoch(value) == 0.0


@pytest.mark.asyncio
async def test_a_replayed_user_row_settles_nothing(state, smart):
    from kiro_crew.dashboard import inbox_settle

    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    slot.append("user", "Short", "msg msg-u", broadcast=False)
    await _drained(inbox_settle._pending)
    assert not note.get("acked")


@pytest.mark.asyncio
async def test_an_answer_given_with_smart_notification_off_settles_a_wait_stamped_on(state, smart):
    """The setting decides which notes are stamped waiting, not whether an answer counts:
    turned back on, the inbox does not list a wait answered while it was off (B3)."""
    from kiro_crew.dashboard import inbox_settle

    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    smart(False)
    slot.append("user", "Long", "msg msg-u", meta={"human": True})
    await _drained(inbox_settle._pending)
    assert note["acked"] is True


@pytest.mark.asyncio
async def test_an_answer_after_a_system_notice_settles_the_reply_the_list_offers(state, smart):
    """A compaction notice after the reply is passed over, as the slot list passes it (B4)."""
    from kiro_crew.dashboard import inbox_settle

    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    slot.append("assistant", "Context compacted.", "msg msg-n", meta={"kind": "compaction"})
    async with _serve(state) as client:
        assert [i["kind"] for i in (await _inbox(client))["items"]] == ["choice"]
    slot.append("user", "Short", "msg msg-u", meta={"human": True})
    await _drained(inbox_settle._pending)
    assert note["acked"] is True


@pytest.mark.asyncio
async def test_a_note_chip_answer_settles_the_mirrored_wait(state, smart):
    """A follow-up note chip answers the choice without a user row (B5)."""
    from kiro_crew.dashboard import inbox_settle

    slot = state.get_or_create_slot("chat-bot", origin=SlotOrigin.USER)
    slot.append("user", "Ship it?", "msg msg-u", meta={"human": True})
    slot.append(
        "assistant",
        "CI is red.\n[OPTIONS: Wait for CI | Fix it]\n<!-- option-action:note=Wait for CI -->",
        "msg msg-a",
    )
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    plain = _mirror_note(state, "chat-bot", reply_ts="another reply")
    slot.append("inject", "Wait for CI", "", meta={"noteSession": "n1", "optionAction": "note"})
    await _drained(inbox_settle._pending)
    assert note["acked"] is True and not plain.get("acked")


# ── the other pairs: one identity, no special case ───────────────────────────


@pytest.mark.asyncio
async def test_a_kas_ask_note_is_listed_once_as_its_chat(state, smart, monkeypatch):
    slot = state.get_or_create_slot("chat-wf", origin=SlotOrigin.USER)
    slot.append("user", "Run the release workflow", "msg msg-u", meta={"human": True})
    state.notify(
        "approval",
        "Release · Build is waiting for your approval",
        "A workflow step is waiting for you. Open the chat to answer it.",
        meta={"slot": "chat-wf"},
        kas_ask="wf-1:node-2",
        channel="system.approval",
        publisher_session="chat-wf",
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_projection.kas_slot_needs_person", lambda key: key == "chat-wf"
    )
    async with _serve(state) as client:
        body = await _inbox(client)
    assert [i["id"] for i in body["items"]] == ["chat:chat-wf"]
    assert body["count"] == 1


@pytest.mark.asyncio
async def test_a_note_that_names_no_live_wait_is_listed_beside_the_live_items(state, smart):
    from types import SimpleNamespace

    import kiro_crew.dashboard.chat_runner as cr

    _choice(state, "chat-bot")
    # A dead turn, a refused cron run that offers the allow, a pending config change:
    # each names no reply, no choices and no ask, so none is the choice's wait.
    cr._notify_turn_died(
        SimpleNamespace(slot=state._slots["chat-bot"], state=state, session_key="sid-1"),
        "chat_stopped_error",
    )
    state.notify("cron", "nightly was refused", "Allow it?", waits_on_person=True)
    state.notify(
        "agent",
        "A config change waits for a restart",
        "Restart to apply it.",
        meta={"slot": "chat-bot"},
        waits_on_person=True,
    )
    async with _serve(state) as client:
        body = await _inbox(client)
    assert sorted(i["kind"] for i in body["items"]) == ["choice", "note", "note", "note"]
    assert body["count"] == 4


def test_the_one_wait_rule_gives_every_case_of_the_shared_table():
    """The dashboard's ``sameWait`` and ``mirrorsChatWait`` read the same table."""
    from kiro_crew.notifications.inbox import mirrors_chat_wait, same_wait

    table = json.loads((CONTRACT_FIXTURE.parent / "inbox_same_wait_cases.json").read_text("utf-8"))
    for case in table["same_wait"]:
        chat = case["chat"]
        got = same_wait(case["note"], slot=chat["key"], reply_ts=chat["options_ts"])
        assert got is case["expect"], case["name"]
    for case in table["mirrors_chat_wait"]:
        assert mirrors_chat_wait(case["note"], slot=case["slot"]) is case["expect"], case["name"]


@pytest.mark.asyncio
async def test_the_chat_app_note_gets_the_brief_redacted_before_any_cut(state, smart, monkeypatch):
    import kiro_crew.dashboard.handlers.ask_question as h
    import kiro_crew.notifications.bridge_question_note as bq

    state.get_or_create_slot("chat-red", origin=SlotOrigin.USER)
    seen: list[dict] = []
    monkeypatch.setattr(bq, "schedule_pending_question", lambda *a, **kw: seen.append(kw))
    token = "sk-ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789"
    background = "x" * 590 + " " + token + " tail"
    session = "dashboard:chat-red"
    monkeypatch.setattr(h, "session_key_is_attested", lambda req, sk: sk == session)
    monkeypatch.setattr(h, "_slot_key_from_session", lambda st, sk: "chat-red")

    async def _deliver(*_a, **_k):
        return 1

    monkeypatch.setattr(
        "kiro_crew.dashboard.interaction_coordinator.deliver_to_collaborators", _deliver
    )
    claims = {"internal_auth": True}
    req = MagicMock()
    req.app = {"state": state}
    req.headers = {"X-Session-Key": session}
    req.get = lambda k, d=None: claims.get(k, d)
    req.can_read_body = True
    req.match_info = {}

    async def _json():
        return {
            "background": background,
            "questions": [{"question": "Go?", "options": [{"label": "Yes"}, {"label": "No"}]}],
        }

    req.json = _json
    real = state._redact_brief
    monkeypatch.setattr(state, "_redact_brief", lambda b: {**real(b), "background": "[redacted]"})
    resp = await h.api_agent_ask_open(req)
    assert resp.status == 200
    (call,) = seen
    # The note gets the card's redacted brief, whole, so its own cut never splits a
    # credential.
    assert call["brief"]["background"] == "[redacted]"
    assert token not in json.dumps(call["brief"])


@pytest.mark.asyncio
async def test_an_approval_text_with_hidden_characters_is_returned_as_the_approvals_list_has_it(
    state, smart
):
    purpose = "Clean \u202ebuild\u200b"
    task = await _coordinator(state, "cron:hid", slot="", tool_purpose=purpose)
    try:
        async with _serve(state) as client:
            body = await _inbox(client)
            listed = await (await client.get("/api/approvals", params=_q())).json()
        (item,) = _by_kind(body, "approval")
        # The same text the approvals list returns; the client draws it visibly.
        assert item["brief"]["why_you"] == purpose.strip()
        assert item["payload"]["approval"]["tool_purpose"] == listed[0]["tool_purpose"]
    finally:
        await _settle(task)


def test_the_rule_copied_from_the_dashboard_gives_every_case_of_the_shared_table():
    """``offeredReplyOptions`` reads the same table."""
    from kiro_crew.dashboard.handlers.notification_inbox import _offered

    table = json.loads((CONTRACT_FIXTURE.parent / "inbox_rule_cases.json").read_text("utf-8"))
    for case in table["offered"]:
        assert _offered(case["row"]) == case["expect"], case["row"]


# ── each advertised action runs for the caller it is advertised to ──────────


def _calls(body: dict) -> list[tuple[str, dict]]:
    """The first advertised call of every item, and the call that follows it."""
    calls = []
    for item in body["items"]:
        for call in ((item["answer"] or [None])[0], ((item["answer"] or [{}])[0]).get("then")):
            if call:
                calls.append((item["id"], call))
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["owner session", "owner link", "collaborator link"])
async def test_every_advertised_action_runs_as_its_auth_mark_says(
    state, smart, monkeypatch, caller
):
    """Run each action as a device would, with the credential its ``auth`` mark names (D3).

    The device read the inbox with a ``kirocrew token`` link, which the gateway exchanged
    for a session cookie. An action marked ``session`` is refused to the link alone and
    runs with that cookie; one marked ``token`` runs with the link alone. A collaborator
    is advertised only what it can run.
    """
    import kiro_crew.dashboard.chat as chat_route

    sent: list[dict] = []

    async def _chat(request):  # the chat send itself is not under test, only its gate
        sent.append(await request.json())
        return web.json_response({"ok": True})

    # The name ``routes/chat.py`` registers, read when ``_serve`` registers the routes.
    monkeypatch.setattr(chat_route, "api_chat", _chat)
    if caller == "collaborator link":
        _caller(monkeypatch, owner=False, collaborator=True)
    task = await _coordinator(state, "cron:go", slot="chat-go")
    state.get_or_create_slot("chat-go", origin=SlotOrigin.USER)
    future = _native(state, "chat-native", "req-1")
    _question(state, "ask-1", "chat-q", 3.0)
    _choice(state, "chat-choice")
    _note(state)
    link = {"token": token_auth.generate_token("local-app")}
    try:
        async with _serve(state, gateway_paths=True) as client:
            resp = await client.get(PATH, params=link)
            assert resp.status == 200, await resp.text()
            body = await resp.json()
            assert "GET /?token=" in body["session"]
            calls = _calls(body)
            marks = {f"{i.split(':')[0]} {c['action']}": c["auth"] for i, c in calls}
            for item_id, call in calls:
                if caller == "owner session":
                    resp = await client.request(call["method"], call["path"], json=call["body"])
                    assert resp.status not in (401, 403), (item_id, call, await resp.text())
                    continue
                client.session.cookie_jar.clear()
                resp = await client.request(
                    call["method"], call["path"], params=link, json=call["body"]
                )
                # Past the gate, a handler may still answer 404 for a test double it
                # cannot find (the question here has no live card); the gate is the claim.
                refused = resp.status in (401, 403)
                assert refused is (call["auth"] == "session"), (item_id, call, await resp.text())
        if caller == "collaborator link":
            assert set(marks.values()) == {"token"}, marks
        else:
            # The native approval is on the mixed branch.
            assert marks == {
                "approval approve": "token",
                "native approve": "session",
                "question answer": "token",
                "note ack": "token",
            }, marks
            if caller == "owner session":
                assert future.done()
        # No advertised action is a chat send.
        assert sent == []
    finally:
        future.cancel()
        await _settle(task)


# ── known limits, each pinned until its issue is fixed ───────────────────────


@pytest.mark.asyncio
async def test_a_crew_workers_approvals_are_listed_per_request(state, smart):
    """Pins today's unit, deferred to its issue (the assertion names it): the route lists one item per Crew Mode worker
    request, each opening the conductor and answered there, while the bell rolls the
    workers up into one conductor item. The fix must update this test."""
    first = await _coordinator(state, "cron:w1", slot="chat-w1")
    second = await _coordinator(state, "cron:w2", slot="chat-w2")
    for key in ("chat-root", "chat-w1", "chat-w2"):
        state.get_or_create_slot(key, origin=SlotOrigin.USER)
    try:
        async with _serve(state) as client:
            real = state.serialize_slots

            def _stamped(**kwargs):
                rows = real(**kwargs)
                for row in rows:
                    if row.get("key") in ("chat-w1", "chat-w2"):
                        row["crew_root"] = "chat-root"
                return rows

            state.serialize_slots = _stamped
            body = await _inbox(client)
        workers = [i for i in body["items"] if i["kind"] == "approval"]
        assert body["count"] == len(workers) == 2
        assert {(i["open"], i["answer"] is None) for i in workers} == {
            ("chat-root", True)
        }, "deferred to https://github.com/kirodotdev/KiroCrew/issues/57152: update this test"
    finally:
        await _settle(first, second)


def test_the_answerable_rule_gives_every_case_of_the_shared_table():
    """The dashboard's ``decidedInItsChat`` must give the same cases (``model.ts``)."""
    from kiro_crew.dashboard.handlers.notification_inbox import _decided_in_its_chat

    table = Path(__file__).parent / "fixtures" / "inbox_answerable_cases.json"
    for case in json.loads(table.read_text(encoding="utf-8"))["cases"]:
        decided = _decided_in_its_chat(case["approval"], case["slot"])
        assert decided is case["in_its_chat"], case["name"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", [{"soft_confirm": "s3.rb"}, {"aws_first_use": "1"}])
async def test_a_card_whose_warning_lives_in_its_chat_carries_no_answer(state, smart, mark):
    task = await _coordinator(state, "cron:rb", slot="chat-rb", **mark)
    state.get_or_create_slot("chat-rb", origin=SlotOrigin.USER)
    try:
        async with _serve(state) as client:
            (item,) = [i for i in (await _inbox(client))["items"] if i["kind"] == "approval"]
        assert item["answer"] is None and item["open"] == "chat-rb"
    finally:
        await _settle(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", [{"soft_confirm": "s3.rb"}, {"aws_first_use": "1"}])
async def test_a_card_with_no_chat_is_answered_in_place(state, smart, mark):
    """A scheduled job's request names no chat, so no other card could answer it."""
    task = await _coordinator(state, "cron:rb", slot="", **mark)
    try:
        async with _serve(state) as client:
            (item,) = _by_kind(await _inbox(client), "approval")
        assert [a["action"] for a in item["answer"]] == ["approve", "reject_once"]
    finally:
        await _settle(task)


@pytest.mark.asyncio
async def test_a_reply_carries_the_links_its_chat_blocks(state, smart, monkeypatch):
    from kiro_crew.dashboard import chat_utils_display

    _choice(state, "chat-choice")
    slot = state._slots["chat-choice"]
    slot.workspace = "team"
    asked: list[str | None] = []
    hosts = {"team": frozenset({"allowed.example"})}

    def _hosts(workspace):
        asked.append(workspace)
        return hosts.get(workspace, frozenset())

    monkeypatch.setattr(chat_utils_display, "allowed_hosts_for", _hosts)
    # Over the query-length rule, which an allowed host lifts.
    link = "https://%s/x?q=" + "A" * 250
    slot.append(
        "assistant",
        f"See {link % 'blocked.example'} and {link % 'allowed.example'}\n[OPTIONS: Go | Stop]",
        "msg msg-a",
    )
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "choice")
    reply = item["brief"]["reply"]
    # The transcript's own records, under the hosts allowed in the chat's workspace.
    want = chat_utils_display.blocked_links_for_workspace(reply["text"], "team")
    assert want and reply["link_blocks"] == want
    assert "allowed.example" not in json.dumps(want) and "team" in asked


@pytest.mark.asyncio
async def test_a_waiting_note_do_not_disturb_silenced_is_listed_and_not_counted(state, smart):
    state.notification_dnd.set_manual()
    state.notify("cron", "Reminder: standup", "now", waits_on_person=True)
    async with _serve(state) as client:
        body = await _inbox(client)
    (item,) = _by_kind(body, "note")
    assert item["payload"]["note"]["silenced"] is True
    assert body["count"] == 0


@pytest.mark.asyncio
async def test_a_recurring_jobs_result_offers_the_jobs_own_acknowledge(state, smart, tmp_path):
    from kiro_crew.cron import CronService

    smart(True)
    state.crons = CronService(base_dir=tmp_path / "crons")
    job = state.crons.add_job(name="nightly", message="m", every_secs=3600)
    state.notification_channel_settings.update("system.cron", priority="critical")
    meta = {"job_id": job.id, "result_ts": 1790000000.0}
    state.notify("cron", "Cron: nightly", "Two tests failed.", meta=meta)
    async with _serve(state) as client:
        (item,) = _by_kind(await _inbox(client), "note")
        assert [a["action"] for a in item["answer"]] == ["acknowledge", "ack"]
        ack = item["answer"][0]
        done = await client.request(ack["method"], ack["path"], json=ack["body"], params=_q())
        assert done.status == 200, await done.text()
        assert (await _inbox(client))["items"] == []
    # The job was told, so its later runs do not repeat it.
    assert "Two tests failed." in json.dumps(state.crons.get_job(job.id).acked_items)


@pytest.mark.asyncio
async def test_an_apps_note_is_never_a_reminder_that_offers_done(state, smart):
    from kiro_crew.dashboard.handlers import notification_inbox as inbox_route

    smart(True)
    by_app = {"ts": "1.0", "source": "app:mochi", "channel": "mochi.alerts", "one_shot": True}
    (item,) = inbox_route._note_items(
        [{**by_app, "kind": "app", "inbox": "waiting", "title": "t", "body": "b"}], can_ack=True
    )
    assert [a["action"] for a in item["answer"]] == ["ack"]


@pytest.mark.asyncio
async def test_a_reminder_that_fired_before_the_setting_is_listed_and_done_removes_it(state, smart):
    """Its one-time job is gone, so nothing would bring the reminder back."""
    smart(False)
    state.notify("cron", "Call the bank", "now", meta={"one_shot": True}, waits_on_person=True)
    state.notify("cron", "Nightly report", "42 rows")
    smart(True)
    async with _serve(state) as client:
        body = await _inbox(client)
        (item,) = _by_kind(body, "note")
        assert (item["title"], body["count"]) == ("Call the bank", 1)
        (action,) = item["answer"]
        assert (action["action"], action["method"]) == ("dismiss", "DELETE")
        done = await client.request(
            action["method"], action["path"], json=action["body"], params=_q()
        )
        assert done.status == 200, await done.text()
        assert (await _inbox(client))["items"] == []
    assert [note["title"] for note in state._notification_log] == ["Nightly report"]


def test_the_route_is_registered_without_importing_its_module(tmp_path):
    """Registering the route imports nothing: the inbox module loads on its first read."""
    import subprocess
    import sys

    from kiro_crew.dashboard.handlers import notification_inbox
    from kiro_crew.dashboard.routes import system

    assert system.NOTIFICATION_INBOX_PATH == notification_inbox.PATH
    probe = (
        "import sys\n"
        "import kiro_crew.dashboard.routes.system\n"
        "print('kiro_crew.dashboard.handlers.notification_inbox' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        cwd=tmp_path,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert out.stdout.strip() == "False"


@pytest.mark.asyncio
async def test_a_settle_whose_write_fails_announces_nothing_and_leaves_the_note_unread(
    state, smart, monkeypatch
):
    """Persist before publish: a failed rewrite neither keeps the note read in memory nor
    announces it, so a restart cannot bring back a note every device saw leave."""
    from kiro_crew.dashboard import inbox_settle
    from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

    _choice(state, "chat-bot")
    slot = state._slots["chat-bot"]
    note = _mirror_note(state, "chat-bot", reply_ts=slot.messages[-1]["ts"])
    monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
    state.broadcast_ws.reset_mock()
    slot.append("user", "Short", "msg msg-u", meta={"human": True})
    await _drained(inbox_settle._pending)
    assert not note.get("acked")
    assert not [c for c in state.broadcast_ws.call_args_list if c.args[0] == "notification_ack"]
