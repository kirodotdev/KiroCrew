"""Chat, Slack link, send-message and browser routes act only for the caller's own session.

On the Slack and mirror link, send-message, browser and chat routes, an internal-secret
caller named another session in the request body (``caller_session``,
``session_key``, ``slot``) and the route acted for it. The deny rows below are those
bad cases; the legit rows are the uses that must keep working, pinned beside them.

Kernel placement is patched at its one read (``_caller_on_host``); ``peer_verified``
stands in for the transport attestation ``token_auth`` sets.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew.dashboard import sandboxed_internal_caller as sic
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import browser_ask, browser_ops
from kiro_crew.dashboard.handlers import messaging as proactive_send
from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError

pytestmark = pytest.mark.asyncio

BOB = "dashboard:bob"


@pytest.fixture(autouse=True)
def _placement(tmp_path, _floor_monkeypatch):
    monkeypatch = _floor_monkeypatch
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.dashboard.token_auth_sessionless._caller_on_host", lambda r: False
    )
    monkeypatch.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "linux")
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    monkeypatch.setattr(sic, "sel", lambda: MagicMock())


def _req(
    path: str = "/x",
    *,
    header: str = "",
    attested: bool = True,
    internal: bool = True,
    app: str | None = None,
    state=None,
    match_info: dict | None = None,
) -> web.Request:
    application = web.Application()
    application["state"] = state
    req = make_mocked_request(
        "POST",
        path,
        app=application,
        headers={"X-Session-Key": header} if header else {},
        match_info=match_info or {},
    )
    if internal:
        req["internal_auth"] = True
        if attested and header:
            req["peer_verified"] = True
    else:
        req["app"] = ""
    if app is not None:
        req["app"] = app
    return req


def _code(resp: web.Response | None) -> str | None:
    return None if resp is None else json.loads(resp.text)["code"]


# ── Slack link and mirror link ──

_LINK_ROUTES = [
    ("POST", "/api/chat/slots/{slot}/slack-link", "slot"),
    ("POST", "/api/chat/slots/{name}/slack-link", "name"),
    ("POST", "/api/chat/slots/{slot}/mirror-link", "slot"),
    ("POST", "/api/chat/slots/{name}/mirror-link", "name"),
]


@pytest.mark.parametrize("method,canonical,param", _LINK_ROUTES)
async def test_deny_link_on_another_sessions_slot(tmp_path, method, canonical, param) -> None:
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    req = _req(header=BOB, state=state, match_info={param: "s1"})
    assert _code(await sic.own_slot_route_refusal(req, method, canonical, param)) == "owner_only"


@pytest.mark.parametrize("method,canonical,param", _LINK_ROUTES)
async def test_legit_link_on_own_slot(tmp_path, method, canonical, param) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    own = effective_session_key(slot)
    req = _req(header=own, state=state, match_info={param: "s1"})
    assert await sic.own_slot_route_refusal(req, method, canonical, param) is None


async def test_legit_link_from_the_owner_browser(tmp_path) -> None:
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    req = _req(internal=False, state=state, match_info={"slot": "s1"})
    assert (
        await sic.own_slot_route_refusal(req, "POST", "/api/chat/slots/{slot}/slack-link", "slot")
        is None
    )


def test_both_registered_link_templates_are_held() -> None:
    from kiro_crew.dashboard.routes import sessions, taskrunner

    templates = set()
    for module in (sessions, taskrunner):
        app = web.Application()
        module_register = [getattr(module, n) for n in dir(module) if n.startswith("register")]
        for register in module_register:
            try:
                register(app)
            except TypeError:
                continue
        templates |= {
            ("POST", r.resource.canonical)
            for r in app.router.routes()
            if r.method == "POST"
            and r.resource
            and r.resource.canonical.endswith("-link")
            and ("slack-link" in r.resource.canonical or "mirror-link" in r.resource.canonical)
        }
    assert templates and templates <= sic.OWN_SLOT_ROUTES


# ── POST /api/chat slot ──


@pytest.fixture()
def _gate(monkeypatch):
    """``authorize_target`` and its prewarms; ``gate.allow`` decides like session control."""
    # Through the facade: each name is bound by more than one family member.
    from kiro_crew.dashboard import session_control as sc

    gate = SimpleNamespace(allow=False, calls=[])

    def authorize(state, *, caller_session_key, target, operation, **_kw):
        gate.calls.append((caller_session_key, target, operation))
        if not gate.allow:
            raise SessionControlError("session control is off", 403, "session_control_disabled")
        return state._slots[target]

    monkeypatch.setattr(sc, "authorize_target", authorize)
    monkeypatch.setattr(sc, "prewarm_app_reach", AsyncMock())
    monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
    return gate


async def test_deny_chat_send_to_another_slot_session_control_refuses(tmp_path, _gate) -> None:
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    resp = await sic.chat_target_refusal(_req(header=BOB, state=state), "s1", BOB)
    assert _code(resp) == "session_control_disabled"
    assert _gate.calls == [(BOB, "s1", "send")]


async def test_legit_chat_send_session_send_would_allow(tmp_path, _gate) -> None:
    """A conductor's send to its worker, with session control on, still goes through."""
    _gate.allow = True
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    assert await sic.chat_target_refusal(_req(header=BOB, state=state), "s1", BOB) is None


async def test_legit_chat_send_to_own_created_or_new_slot(tmp_path, _gate) -> None:
    state = _make_state(tmp_path)
    own = state.get_or_create_slot("s1")
    made = state.get_or_create_slot("s2")
    sic.note_opened(state, made, BOB)
    session = effective_session_key(own)
    for name, caller in (("s1", session), ("s2", BOB), ("new-slot", BOB)):
        assert await sic.chat_target_refusal(_req(header=caller, state=state), name, caller) is None
    assert _gate.calls == []


# ── send-message caller_session ──


@pytest.fixture()
def _rows(monkeypatch):
    rows: list[dict] = []
    monkeypatch.setattr(
        proactive_send,
        "_sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: rows.append(kw)),
    )
    return rows


_SEND_ROWS = [
    # (header, attested, body caller_session, kept)
    (BOB, True, "cron:j1", False),  # attested as B naming A's cron
    ("", False, "cron:j1", False),  # a bare body naming a cron
    ("cron:j2", True, "cron:j1", False),  # one cron naming another
    ("cron:j1", True, "cron:j1", True),  # ctx.notify(session="origin")
    ("cron:j1:run7", False, "cron:j1:run7", True),  # LLM cron, lenient key in both
    ("cron:j1:run7", True, "cron:j1", True),  # job id compared, not the whole key
    (BOB, True, BOB, True),  # send_message with a verified chat key
]


@pytest.mark.parametrize("header,attested,caller,kept", _SEND_ROWS)
async def test_send_message_caller_session_table(_rows, header, attested, caller, kept) -> None:
    body = {"text": "hi", "session": "origin", "caller_session": caller}
    await proactive_send._drop_foreign_caller_session(_req(header=header, attested=attested), body)
    assert (body["caller_session"] == caller) is kept
    assert bool(_rows) is not kept


@pytest.mark.parametrize("kind", ["owner", "app", "none"])
async def test_legit_send_message_body_untouched(_rows, kind) -> None:
    body = {"text": "hi", **({} if kind == "none" else {"caller_session": "cron:j1"})}
    req = _req(internal=kind != "owner", app="someapp" if kind == "app" else None)
    await proactive_send._drop_foreign_caller_session(req, body)
    assert body.get("caller_session", "") == ("" if kind == "none" else "cron:j1")
    assert not _rows


# ── browser op, handback, ask poll ──


@pytest.mark.parametrize(
    "declared,named,refused",
    [
        (BOB, BOB, False),  # the browser tool: body key == header
        ("", "anonymous:4242", False),  # a CLI run with no dashboard session
        (BOB, "dashboard:alice", True),
        ("", "dashboard:alice", True),
    ],
)
def test_session_key_match_table(declared, named, refused) -> None:
    from kiro_crew.dashboard.session_key_match import session_key_mismatch

    assert bool(session_key_mismatch(declared, named, unresolved_prefix="anonymous:")) is refused


@pytest.mark.parametrize(
    "handler,body",
    [
        (browser_ops.api_browser_op, {"op": "goto", "args": {}, "session_key": "dashboard:alice"}),
        (browser_ops.api_browser_handback, {"session_key": "dashboard:alice"}),
        (browser_ask.api_browser_ask_poll, {"session_key": "dashboard:alice", "ask_id": "a"}),
    ],
    ids=["op", "handback", "ask_poll"],
)
async def test_deny_browser_route_for_another_session(monkeypatch, handler, body) -> None:
    ran = AsyncMock(side_effect=AssertionError("acted for the named session"))
    monkeypatch.setattr(browser_ops, "run_browser_op", ran)
    monkeypatch.setattr(browser_ops, "browse_refusal", ran)
    monkeypatch.setattr(browser_ask, "browse_refusal", ran)
    monkeypatch.setattr(browser_ops.harness_ops, "OPS", {"goto"})
    req = _req("/api/browser/op", header=BOB)
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    resp = await handler(req)
    assert (resp.status, _code(resp)) == (403, "session_key_mismatch")
    ran.assert_not_awaited()


async def test_legit_browser_op_in_own_chat_and_anonymous(monkeypatch) -> None:
    seen: list[str] = []

    async def run(session_key, *a, **kw):
        seen.append(session_key)
        return {"ok": True}, 200

    monkeypatch.setattr(browser_ops, "run_browser_op", run)
    monkeypatch.setattr(browser_ops.harness_ops, "OPS", {"goto"})
    for header, key in ((BOB, BOB), ("", "anonymous:4242")):
        req = _req("/api/browser/op", header=header)
        req.json = AsyncMock(  # type: ignore[method-assign]
            return_value={"op": "goto", "args": {}, "session_key": key}
        )
        assert (await browser_ops.api_browser_op(req)).status == 200
    assert seen == [BOB, "anonymous:4242"]


# ── POST /api/chat end to end: the key the send lands in ──


async def _chat(state, slot: str, header: str, **extra):
    import asyncio
    from unittest.mock import patch

    from aiohttp.test_utils import TestClient, TestServer
    from test_sandboxed_internal_chat_caller import _app

    seen: dict = {}

    async def fake_run_chat(st, sl, msg, **kwargs):
        seen["slot"] = sl.key
        sl.append("chunk", "ok", "chunk")

    with patch("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat):
        async with TestClient(TestServer(_app(state, mode="internal"))) as client:
            resp = await asyncio.wait_for(
                client.post(
                    "/api/chat",
                    json={"slot": slot, "message": "hi", **extra},
                    headers={"X-Session-Key": header},
                ),
                timeout=30,
            )
            body = await resp.json() if resp.content_type == "application/json" else {}
            if resp.content_type == "text/event-stream":
                await asyncio.wait_for(resp.content.readany(), timeout=30)
            resp.close()
            return resp.status, body, seen


@pytest.mark.parametrize("spelling", ["s1", "dashboard:s1", "dashboard_s1"])
async def test_deny_chat_send_by_any_spelling_of_another_slot(tmp_path, _gate, spelling) -> None:
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")._titled = True
    status, body, seen = await _chat(state, spelling, BOB)
    assert (status, body.get("code")) == (403, "session_control_disabled")
    assert not seen


async def test_legit_a_sandboxed_agent_continues_the_chat_it_opened(tmp_path, _gate) -> None:
    state = _make_state(tmp_path)
    status, _, seen = await _chat(state, "fresh", BOB)
    assert status == 200 and seen
    assert state._slots["fresh"]._created_by == BOB
    state._slots["fresh"].task = None
    status, _, _ = await _chat(state, "fresh", BOB)
    assert status == 200
    assert _gate.calls == []


async def test_deny_a_channel_conversation_named_as_a_new_chat(tmp_path, _gate) -> None:
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda name: name  # the map holds it
    req = _req(header=BOB, state=state)
    resp = await sic.chat_target_refusal(req, "slack:1700000000.000100", BOB)
    assert _code(resp) == "owner_only"


async def test_legit_a_channel_shaped_name_no_conversation_has_opens_a_chat(tmp_path) -> None:
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda name: ""  # nothing to adopt
    req = _req(header=BOB, state=state)
    assert await sic.chat_target_refusal(req, "slack:1700000000.000100", BOB) is None


async def test_deny_an_own_chat_rebound_to_another_session_before_delivery(tmp_path) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    own = effective_session_key(slot)
    req = _req(header=own, state=state)
    assert await sic.chat_target_refusal(req, "s1", own) is None
    assert sic.peer_send_recheck(req, state, slot, own) is None
    slot.linked_session_key = "slack:1700000000.000100"  # a channel bound it meanwhile
    assert _code(sic.peer_send_recheck(req, state, slot, own)) == "chat_changed"


async def test_deny_a_peer_send_that_answers_a_question(tmp_path, _gate) -> None:
    _gate.allow = True
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")._titled = True
    status, body, seen = await _chat(state, "s1", BOB, answers={"q1": "yes"})
    assert (status, body.get("code")) == (403, "peer_send_settings")
    assert not seen


async def test_legit_opened_by_reads_the_session_recorded_at_the_mint(tmp_path) -> None:
    """The ``_created_by`` stamp stays in ``create_session``'s slot-key form; the grant is
    the attested session recorded when the chat was opened."""
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    child = state.get_or_create_slot("child")
    own = effective_session_key(parent)
    child._created_by = sic.creator_key(state, own)
    assert child._created_by == "parent"
    assert not sic.opened_by(state, child, own)  # a stamp alone grants nothing
    sic.note_opened(state, child, own)
    assert sic.opened_by(state, child, own)


async def test_legit_a_peer_send_session_send_allows_runs_end_to_end(tmp_path, _gate) -> None:
    _gate.allow = True
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")._titled = True
    status, _, seen = await _chat(state, "s1", BOB)
    assert status == 200 and seen == {"slot": "s1"}
    # Judged at admission, before the turn admission, and after it, before the row.
    assert [c[2] for c in _gate.calls] == ["send", "send", "send"]


async def test_deny_a_peer_send_that_changes_the_chats_settings(tmp_path, _gate) -> None:
    _gate.allow = True
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")._titled = True
    status, body, seen = await _chat(state, "s1", BOB, color_theme="ocean")
    assert (status, body.get("code")) == (403, "peer_send_settings")
    assert not seen


async def test_deny_a_peer_send_the_recheck_refuses(tmp_path, _gate, monkeypatch) -> None:
    """Admitted, then the chat is mirrored before delivery: the recheck refuses it."""
    from kiro_crew.dashboard import session_control as sc

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")._titled = True
    calls: list[str] = []

    def authorize(state, *, caller_session_key, target, operation, **_kw):
        calls.append(operation)
        if len(calls) > 1:
            raise SessionControlError("mirrored", 403, "mirrored_target")
        return state._slots[target]

    monkeypatch.setattr(sc, "authorize_target", authorize)
    status, body, seen = await _chat(state, "s1", BOB)
    assert (status, body.get("code")) == (403, "mirrored_target")
    assert not seen


async def test_deny_a_closed_chat_kept_in_history_named_as_a_new_chat(tmp_path, _gate) -> None:
    state = _make_state(tmp_path)
    # A message-first legacy transcript has no metadata line: existence decides.
    state.conversation_log = SimpleNamespace(
        get_metadata_status=lambda key: ({}, True), has_log=lambda key: True
    )
    req = _req(header=BOB, state=state)
    assert _code(await sic.chat_target_refusal(req, "chat-7", BOB)) == "owner_only"


async def test_deny_a_creator_grant_after_the_slot_was_adopted(tmp_path) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("mine")
    sic.note_opened(state, slot, BOB)
    assert sic.opened_by(state, slot, BOB)
    slot.linked_session_key = "cron:j1"  # a binder adopted it onto another session
    assert not sic.opened_by(state, slot, BOB)


async def test_deny_backfill_of_a_session_rebound_after_the_link(tmp_path, monkeypatch) -> None:
    """The rows posted into a new thread are the linked session's: a slot rebound
    while the transcript is read posts nothing."""
    from kiro_crew.dashboard import chat_slack
    from kiro_crew.dashboard.chat_backfill import BackfillSelection

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    linked = effective_session_key(slot)
    client = SimpleNamespace(post_message=AsyncMock())
    state.slack_client = client

    def rebinding_select(st, sl, **_kw):
        sl.linked_session_key = "cron:j1"  # a binder adopted the slot meanwhile
        return BackfillSelection([{"role": "user", "content": "hi"}], [], 0)

    monkeypatch.setattr(chat_slack, "select_backfill_messages", rebinding_select)
    await chat_slack.drain_slack_backfill(state, slot, "C1", "1700000000.000100")
    client.post_message.assert_not_awaited()
    # The linker's pinned session decides too: a slot already rebound posts nothing.
    await chat_slack.drain_slack_backfill(state, slot, "C1", "1700000000.000100", linked)
    client.post_message.assert_not_awaited()


async def test_deny_a_chat_another_send_opened_while_the_send_was_judged(tmp_path) -> None:
    state = _make_state(tmp_path)
    state.conversation_log = SimpleNamespace(has_log=lambda key: False)
    req = _req(header=BOB, state=state)
    assert await sic.chat_target_refusal(req, "fresh", BOB) is None  # absent at admission
    state.get_or_create_slot("fresh")  # another sender opened it meanwhile
    changed = sic.chat_target_changed(req, state, "fresh", BOB, req.get(sic.OBSERVED_KEY))
    assert _code(changed) == "chat_changed"


async def test_deny_creator_rights_through_a_rebound_parent(tmp_path) -> None:
    """A child stamped with its parent's slot key is not the parent's new session's."""
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    child = state.get_or_create_slot("child")
    child._created_by = "parent"  # the slot-key stamp create_session writes
    parent.linked_session_key = "cron:j9"  # a binder rebound the parent
    assert not sic.opened_by(state, child, "cron:j9")


async def test_deny_a_settings_write_after_the_own_chat_was_rebound(tmp_path, monkeypatch) -> None:
    """Admitted on its own chat, the slot is rebound in place during an await before
    the persona write: the send is refused and the settings are untouched."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    own = effective_session_key(slot)

    async def rebinding_race(request, st, sl, body, message):
        sl.linked_session_key = "cron:j9"
        return None

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._settle_send_race", rebinding_race)
    status, body, seen = await _chat(state, "s1", own, color_theme="custom-ocean")
    assert (status, body.get("code")) == (409, "chat_changed")
    assert slot.color_theme != "custom-ocean"
    assert not seen


async def test_legit_a_peer_message_leaves_the_chats_question_open(tmp_path, _gate) -> None:
    _gate.allow = True
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot._question_pending = {"c1": {"blocking": False}}
    status, _, seen = await _chat(state, "s1", BOB)
    assert status == 200 and seen
    assert "c1" in slot._question_pending


async def test_deny_a_replacement_chat_inheriting_the_old_creator_grant(tmp_path) -> None:
    """The owner reopens a name an agent's closed chat used: the new slot has no grant."""
    state = _make_state(tmp_path)
    first = state.get_or_create_slot("mine")
    sic.note_opened(state, first, BOB)
    state._slots.pop("mine")  # closed
    replacement = state.get_or_create_slot("mine")  # the owner's mint, no note_opened
    assert not sic.opened_by(state, replacement, BOB)


async def test_deny_a_mint_the_session_map_bound_to_a_channel_conversation(tmp_path) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("slack:1700000000.000100")
    slot.linked_session_key = "slack:1700000000.000100"  # the mint adopted it
    req = _req(header=BOB, state=state)
    assert _code(sic.minted_channel_refusal(req, slot, BOB)) == "owner_only"
    plain = state.get_or_create_slot("fresh")
    assert sic.minted_channel_refusal(req, plain, BOB) is None


# ── Late refusals, the cold audit log and the admission order ──


@pytest.mark.parametrize("header,code", [(BOB, "owner_only"), ("", "session_required")])
async def test_a_denied_link_audits_off_the_loop_when_the_log_is_cold(
    tmp_path, monkeypatch, header, code
) -> None:
    """A cold audit log starts on a worker, never on the gateway loop."""
    import threading

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: False)
    threads: list[threading.Thread] = []
    monkeypatch.setattr(sic, "_audit", lambda *a, **k: threads.append(threading.current_thread()))
    req = _req(header=header, state=state, match_info={"slot": "s1"})
    route = "/api/chat/slots/{slot}/slack-link"
    assert _code(await sic.own_slot_route_refusal(req, "POST", route, "slot")) == code
    assert threads and all(t is not threading.main_thread() for t in threads)


async def test_peer_admission_prewarms_the_config_last_before_the_gate(
    tmp_path, monkeypatch, _gate
) -> None:
    """The code-channel store is loaded before the fence reads it, and a config saved
    during the fence read is read by the prewarm, off the loop, not by
    ``authorize_target`` on it."""
    from kiro_crew.dashboard import session_control as sc

    order: list[str] = []
    monkeypatch.setattr(sc, "caller_slot_key", lambda state, session: "bob-slot")
    monkeypatch.setattr(
        sc, "_caller_is_ownership_fenced", lambda state, key: order.append("fence") or False
    )
    monkeypatch.setattr(
        sc, "prewarm_enabled_check", AsyncMock(side_effect=lambda: order.append("prewarm"))
    )
    monkeypatch.setattr(
        sc, "load_code_channel_lineage", AsyncMock(side_effect=lambda: order.append("lineage"))
    )
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    await sic.chat_target_refusal(_req(header=BOB, state=state), "s1", BOB)
    assert _gate.calls and order == ["lineage", "fence", "prewarm"]


def _sic_rows(monkeypatch) -> list[tuple]:
    rows: list[tuple] = []
    monkeypatch.setattr(
        sic,
        "_audit",
        lambda request, session, error="", **kw: rows.append(
            (session, kw.get("outcome", "denied"), error)
        ),
    )
    return rows


async def test_a_slack_link_refused_on_a_late_rebind_is_audited(tmp_path, monkeypatch) -> None:
    """The ``session_changed`` 409 after admission leaves a denied row."""
    from kiro_crew.dashboard import chat_slack

    rows = _sic_rows(monkeypatch)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    own = effective_session_key(slot)

    async def rebound(*_a, **_kw):
        raise chat_slack.SlackLinkError(409, "session_changed", "the session changed")

    monkeypatch.setattr(chat_slack, "link_slot_to_slack", rebound)
    req = _req(header=own, state=state, match_info={"slot": "s1"})
    req[sic.OWN_SESSION_KEY] = own
    resp = await chat_slack.api_chat_slot_slack_link(req)
    assert (resp.status, _code(resp)) == (409, "session_changed")
    assert (own, "denied", "the session changed while linking") in rows


async def test_a_mirror_link_refused_on_a_late_rebind_is_audited(tmp_path, monkeypatch) -> None:
    """The mirror route's own ``session_changed`` 409 leaves a denied row."""
    from chat_mirror_helpers import _fake_transport, _prep

    from kiro_crew.dashboard import chat_mirror

    rows = _sic_rows(monkeypatch)
    state = _prep(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    own = effective_session_key(slot)
    transport = _fake_transport()

    async def resolve_then_rebind(target_id):
        slot.linked_session_key = "cron:j1"  # a binder adopted the slot meanwhile
        return ("123", None)

    transport.resolve_configured_target = resolve_then_rebind
    state.register_channel_transport(transport)
    monkeypatch.setattr(chat_mirror, "_resolve_channel_target", lambda *a, **k: (None, transport))
    req = _req(header=own, state=state, match_info={"slot": "s1"})
    req[sic.OWN_SESSION_KEY] = own
    req._read_bytes = json.dumps({"channel_type": "telegram", "target_id": "user:123"}).encode()
    resp = await chat_mirror.api_chat_slot_mirror_link(req)
    assert (resp.status, _code(resp)) == (409, "session_changed")
    assert (own, "denied", "the session changed while linking") in rows
    # The claim never ran: a refused rebind must not leave a binding behind.
    assert state.sessions.get_mirror_link(own) is None
