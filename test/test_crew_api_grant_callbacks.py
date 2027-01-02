"""What a tool call from a local grant's session may do on the gateway.

Such a call arrives as an internal request whose ``request["app"]`` is the grant's
claim (``token_auth_callers.derive_caller_app``). Each test puts the claim where the
middleware would.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import test_card_turn_subagent_policy as subagent_policy
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from kiro_crew.dashboard import card_send
from kiro_crew.dashboard import crew_api_app_turn as app_turn
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import api_send_message
from kiro_crew.dashboard.handlers import knowledge as knowledge_handlers
from kiro_crew.dashboard.token_auth_callers import derive_caller_app

GRANT = "grt_0123456789abcdef"
CLAIM = f"{app_turn.LOCAL_GRANT_APP_PREFIX}{GRANT}"


def _app_with(claim: str, method: str, path: str, route) -> web.Application:
    """*route* behind a middleware that stands in for token auth's internal branch."""

    @web.middleware
    async def _caller(request: web.Request, handler):
        request["app"] = claim
        request["internal_auth"] = True
        request["user"] = "U_OWNER"
        return await handler(request)

    app = web.Application(middlewares=[_caller])
    app.router.add_route(method, path, route)
    state = MagicMock()
    state.slack_client = None
    state.owner_id = "U_OWNER"
    app["state"] = state
    return app


# -- whose a session was, once its slot is gone ------------------------------------


def test_a_grants_turn_whose_slot_is_gone_is_never_read_as_the_person():
    slots: dict[str, object] = {}

    assert derive_caller_app(slots, "dashboard:resp-g-0123abcd") == app_turn.GONE_GRANT_CLAIM
    assert app_turn.grant_of_request({"app": app_turn.GONE_GRANT_CLAIM}) == "gone"
    # The control: any other Crew API turn, and the person's own tab.
    assert derive_caller_app(slots, "dashboard:resp-0123abcd") == ""
    assert derive_caller_app(slots, "dashboard:chat-1") == ""


def test_a_grants_turn_whose_slot_is_there_is_read_from_the_slot():
    slots = {"resp-g-0123abcd": SimpleNamespace(_app=CLAIM, linked_session_key="")}

    assert derive_caller_app(slots, "dashboard:resp-g-0123abcd") == CLAIM


# -- the memory setting and the session's mode -------------------------------------


@pytest.mark.parametrize(
    ("setting", "mode"),
    [
        ("read", "incognito"),
        ("none", "temporary"),
        ("read_write", "persistent"),
        ("?", "temporary"),
    ],
)
def test_the_memory_setting_names_the_sessions_mode(setting, mode):
    assert app_turn.session_memory_mode(setting) == mode
    assert set(la.MEMORY_SETTINGS) <= set(app_turn._SESSION_MODES)


# -- the knowledge library ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("claim", "setting", "refused"),
    [
        (CLAIM, "read", True),
        (CLAIM, "none", True),
        (CLAIM, "read_write", False),
        ("", "read", False),
    ],
)
async def test_a_grants_session_adds_a_document_only_under_read_write(claim, setting, refused):
    store = MagicMock()
    store.memory_setting.return_value = setting
    with (
        patch.object(la, "gateway_local_authorization", return_value=store),
        patch("kiro_crew.sel.sel") as sel,
    ):
        answer = await app_turn.knowledge_document_refusal({"app": claim})

    assert (answer is not None) is refused
    if refused:
        assert answer.status == 403
        store.memory_setting.assert_called_once_with(GRANT)
        sel.return_value.log_tool_invocation.assert_called_once_with(**_DOCUMENT_DENIED)
    else:
        sel.return_value.log_tool_invocation.assert_not_called()


#: The SEL event a refused document writes: the grant and the code, never the document.
_DOCUMENT_DENIED = {
    "session_key": "dashboard",
    "tool_name": "knowledge.agent_document.add",
    "outcome": "denied",
    "resources": f"grant={GRANT} code=grant_memory_read_only",
}


@pytest.mark.asyncio
async def test_a_grant_that_cannot_be_read_adds_no_document():
    with (
        patch.object(la, "gateway_local_authorization", side_effect=OSError("unreadable")),
        patch("kiro_crew.sel.sel") as sel,
    ):
        answer = await app_turn.knowledge_document_refusal({"app": CLAIM})

    assert answer is not None and answer.status == 403
    sel.return_value.log_tool_invocation.assert_called_once_with(**_DOCUMENT_DENIED)


@pytest.mark.asyncio
async def test_the_document_route_refuses_a_grants_session_before_it_reads_the_switch():
    store = MagicMock()
    store.memory_setting.return_value = "read"
    app = _app_with(
        CLAIM, "POST", "/api/knowledge/agent-document", knowledge_handlers.add_agent_document_route
    )
    with (
        patch.object(la, "gateway_local_authorization", return_value=store),
        patch("kiro_crew.sel.sel") as sel,
    ):
        async with TestClient(TestServer(app)) as client:
            answered = await client.post(
                "/api/knowledge/agent-document", json={"title": "t", "content": "c"}
            )
            body = await answered.json()

    assert (answered.status, body["code"]) == (403, "grant_memory_read_only")
    sel.return_value.log_tool_invocation.assert_called_once_with(**_DOCUMENT_DENIED)


# -- a message -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        {"channel": "C0123ABC456"},
        {"user": "U0123ABC456"},
        {"session": "origin"},
        {"session": "slack"},
        # A configured destination, which is delivered before any Slack-shaped check.
        {"channel_type": "discord", "target_id": "t1"},
        # The session's own conversation on that transport.
        {"channel_type": "discord"},
        # A cron's key, which routes a bare send to the owner's Slack DM.
        {"caller_session": "cron:abc123"},
    ],
)
@pytest.mark.asyncio
async def test_a_grants_session_sends_a_message_to_no_channel_person_or_session(target):
    app = _app_with(CLAIM, "POST", "/api/send-message", api_send_message)
    with patch("kiro_crew.sel.sel") as sel:
        async with TestClient(TestServer(app)) as client:
            answered = await client.post("/api/send-message", json={"text": "hello", **target})
            body = await answered.json()

    assert (answered.status, body["code"]) == (403, "grant_message_target_refused")
    # One denied event naming the grant and the code; the message text is not in it.
    sel.return_value.log_tool_invocation.assert_called_once_with(
        session_key="dashboard",
        tool_name="send_message",
        outcome="denied",
        resources=f"grant={GRANT} code=grant_message_target_refused",
    )


def test_a_message_with_no_target_and_any_other_callers_message_are_not_refused():
    with patch("kiro_crew.sel.sel") as sel:
        assert app_turn.message_target_refusal({"app": CLAIM}, "", "", "", "", "") is None
        assert app_turn.message_target_refusal({"app": ""}, "C0123ABC456") is None
        assert app_turn.message_target_refusal({"app": "notely"}, "", "", "origin") is None
        sel.return_value.log_tool_invocation.assert_not_called()
        assert app_turn.message_target_refusal({"app": CLAIM}, "", "", "origin") is not None
        # A channel transport's target, which the route reads from channel_type and target_id.
        assert (
            app_turn.message_target_refusal({"app": CLAIM}, "", "", "", "123", "discord")
            is not None
        )
    assert sel.return_value.log_tool_invocation.call_count == 2


# -- a sub-agent ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_turn_on_a_grants_session_starts_no_sub_agent(monkeypatch, close_subagent_managers):
    """The grant's turn runs under the card mark of its own session key
    (``test_crew_api_app_turn`` pins that), and the spawn gate refuses under it."""
    slot = SimpleNamespace(key="resp-g-0123abcd", _app=CLAIM, linked_session_key="")
    monkeypatch.setattr(subagent_policy, "_PARENT", effective_session_key(slot))

    manager, info, audit = subagent_policy._spawn(card_turn=True, policy="auto")

    assert info is not None and info.done is True
    assert "Dashboard card" in info.error
    assert info.id not in manager._tasks
    outcomes = [
        c.kwargs.get("outcome") for c in audit.return_value.log_tool_invocation.call_args_list
    ]
    assert "rejected_card_origin_turn" in outcomes


# -- work handed on -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("claim", "refused"),
    [(CLAIM, True), (app_turn.GONE_GRANT_CLAIM, True), ("notely", False), ("", False)],
    ids=["grant", "grant_slot_gone", "installed_app", "owner"],
)
async def test_a_grants_session_hands_no_work_on(claim, refused):
    """The grant the session belongs to decides. The routes that only stop work still pass."""

    async def _ok(_request):
        return web.json_response({"ok": True})

    starts = [
        "/api/taskrunner/start",
        "/api/workflows/run",
        "/api/crons",
        "/api/autonudge",
        "/api/session-control/send",
        "/api/spawn/a1/steer",
    ]
    stops = ["/api/taskrunner/cancel", "/api/crons/tools"]
    app = _app_with(claim, "POST", starts[0], _ok)
    app.middlewares.append(card_send.card_turn_delegation_middleware)
    for path in [*starts[1:], *stops]:
        app.router.add_post(path, _ok)
    with patch("kiro_crew.dashboard.chat_handlers.sel") as sel:
        async with TestClient(TestServer(app)) as client:
            for path in [*starts, *stops]:
                resp = await client.post(path, headers={"X-Session-Key": "dashboard:resp-g-0a"})
                want = 403 if refused and path in starts else 200
                assert resp.status == want, path
                if want == 403:
                    assert (await resp.json())["code"] == "app_turn_delegation_refused"
    assert sel.return_value.log_api_access.call_count == (len(starts) if refused else 0)


@pytest.mark.parametrize(
    ("claim", "refused"),
    [(CLAIM, True), (app_turn.GONE_GRANT_CLAIM, True), ("notely", False), ("", False)],
    ids=["grant", "grant_slot_gone", "installed_app", "owner"],
)
def test_a_grants_session_schedules_nothing_and_still_lists_and_stops(claim, refused):
    app = web.Application()
    app["state"] = SimpleNamespace(_slots={}, get_slot=lambda _key: None)
    request = make_mocked_request("POST", "/api/crons/tools", app=app)
    request["app"] = claim

    def refusal(tool: str):
        return card_send.card_turn_cron_tool_refusal(request, "dashboard:resp-g-0a", tool)

    with patch("kiro_crew.dashboard.chat_handlers.sel"):
        for tool in ("cron_add", "cron_update", "cron_resume", "cron_trigger"):
            assert (refusal(tool) is not None) is refused, tool
        for tool in ("cron_list", "cron_pause", "cron_remove", "cron_remove_all"):
            assert refusal(tool) is None, tool
