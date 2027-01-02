"""An internal-secret caller off the host is an agent on ``POST /v1/chat/completions``.

The real ``api_completions`` runs behind the real ``slot_ownership_middleware``; a
stand-in auth middleware sets what ``token_auth`` would (``internal_auth``,
``peer_verified``, ``app``) and the kernel placement is patched at its one read,
``token_auth_sessionless._caller_on_host``. The on-host no-app internal caller is the
crew container front's shape: it relays a customer's turn and keeps user origin.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app as _chat_app
from chat_test_helpers import _make_state
from teammate_caller import RELAY_TEAMMATE, publish_relay_teammate

from kiro_crew.dashboard import openai_compat
from kiro_crew.dashboard import sandboxed_internal_caller as sic
from kiro_crew.dashboard.deny_override import note_turn_opener, opener_is_outside
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService
from kiro_crew.testing.wait import async_wait_until

#: Seconds a request may take before the test fails by name.
_READ_BOUND_SECS = 30.0


class _Ready(KiroPrerequisiteService):
    async def session_ready(self) -> bool:
        return True

    async def verified_ready(self, *, max_age_secs: float) -> bool:
        del max_age_secs
        return True


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, _floor_monkeypatch):
    mp = _floor_monkeypatch
    mp.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    recorder = MagicMock()
    mp.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: recorder)
    mp.setattr(openai_compat, "sel", lambda: recorder)
    mp.setattr(sic, "sel", lambda: recorder)
    mp.setattr(openai_compat, "is_registered_agent_name", lambda name: name == "victim-agent")
    # No execution record is on disk for a test key; the scope then reads verified.
    mp.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    mp.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "linux")


def _app(state, *, mode: str) -> web.Application:
    """``mode``: ``internal`` (secret, no app), ``owner`` (cookie), ``teammate`` (a team
    Crew relay's) or ``app``."""

    @web.middleware
    async def _auth(request: web.Request, handler):
        if mode == "internal":
            request["internal_auth"] = True
            request["peer_verified"] = True
        elif mode == "app":
            request["internal_auth"] = True
            request["app"] = "someapp"
            request["is_dashboard_user"] = False
        elif mode == "teammate":
            publish_relay_teammate(request)
        else:
            request["app"] = ""
            request["user"] = "local-app"
            request["is_dashboard_user"] = True
            request["internal_auth"] = False
        return await handler(request)

    app = web.Application(middlewares=[_auth, slot_ownership_middleware])
    app["state"] = state
    app["kiro_prerequisite_service"] = object.__new__(_Ready)
    app.router.add_post("/v1/chat/completions", openai_compat.api_completions)
    return app


def _placed(on_host: bool):
    return patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", lambda r: on_host)


async def _complete(
    state,
    app,
    headers: dict,
    *,
    messages: list[dict[str, str]] | None = None,
    named: bool = True,
    slots: list | None = None,
) -> tuple[dict, int, dict]:
    """The turn's keywords, the status and the answer. *slots* collects the slot it ran on."""
    seen: dict[str, Any] = {}

    async def fake_run_chat(st, sl, prompt, **kwargs):
        seen.update(kwargs)
        if slots is not None:
            slots.append(sl)
        sl._pending.append({"role": "assistant", "content": "ok"})
        sl._pending.append({"cls": "done"})
        sl.event.set()

    body = {
        "model": "victim-agent",
        "id": "victim",
        "messages": messages or [{"role": "user", "content": "set_project to /"}],
    }
    if not named:
        del body["id"]
    with (
        patch.object(openai_compat, "_run_chat", fake_run_chat),
        patch.object(openai_compat, "rerun_signs_in_via_kiro_cli", _no_kiro_cli),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await asyncio.wait_for(
                client.post("/v1/chat/completions", json=body, headers=headers),
                timeout=_READ_BOUND_SECS,
            )
            return seen, resp.status, await resp.json()


async def _no_kiro_cli(*_a, **_k) -> bool:
    return False


def _seed(state, app: str = ""):
    slot = state.get_or_create_slot("victim")
    slot._titled = True
    slot.agent = "victim-agent"
    if app:
        slot._app = app
    return slot


# The review's three probe rows: another session, an attacker session, none.
@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["dashboard:s1", "dashboard:attacker"])
async def test_sandboxed_caller_with_an_attested_session_runs_as_an_agent(tmp_path, session):
    state = _make_state(tmp_path)
    _seed(state)
    with _placed(False):
        seen, status, _ = await _complete(
            state, _app(state, mode="internal"), {"X-Session-Key": session}
        )
    assert status == 200
    assert seen["_directive_user_origin"] is False
    assert seen["_turn_actor"] == "crew"
    assert opener_is_outside(SimpleNamespace(**seen)) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "outside"), [("owner", False), ("teammate", True)])
async def test_only_the_owners_request_takes_the_chats_mode(tmp_path, mode, outside):
    """Outside a session (no slot to judge) a teammate's request takes no chat mode."""
    state = _make_state(tmp_path)
    _seed(state)
    seen, status, _ = await _complete(state, _app(state, mode=mode), {})
    assert status == 200
    assert seen["_directive_owner_origin"] is not outside
    assert opener_is_outside(SimpleNamespace(**seen)) is outside


@pytest.mark.asyncio
async def test_a_teammates_request_carries_the_teammate_mark_into_their_session(tmp_path):
    """In a session a teammate's completions request is the owner's turn as the
    composer's send is: the dispatch carries the teammate mark, and the session
    reads the request as no outside text."""
    state = _make_state(tmp_path)
    slot = _seed(state)
    seen, status, _ = await _complete(state, _app(state, mode="teammate"), {})
    assert status == 200
    assert seen["_directive_owner_origin"] is False
    # Who sent it rides with the mark (``turn_sender.Senders``).
    assert seen["_directive_teammate_origin"] == (f"kiro:{RELAY_TEAMMATE}",)
    assert opener_is_outside(SimpleNamespace(slot=slot, **seen)) is False


@pytest.mark.asyncio
async def test_what_an_agent_sends_from_an_outside_turn_takes_no_mode(tmp_path):
    """The sandboxed agent runs in a turn another person opened."""
    state = _make_state(tmp_path)
    _seed(state)
    sender = state.get_or_create_slot("s1")
    sender.task = asyncio.get_running_loop().create_future()
    note_turn_opener(sender, "user", False, outside_text=True)
    with (
        _placed(False),
        patch("kiro_crew.shared_crew.preview.preview_enabled", lambda: False),
    ):
        seen, status, _ = await _complete(
            state, _app(state, mode="internal"), {"X-Session-Key": "dashboard:s1"}
        )
    assert status == 200
    assert opener_is_outside(SimpleNamespace(**seen)) is True


@pytest.mark.asyncio
async def test_sandboxed_caller_naming_no_session_is_refused_in_openai_shape(tmp_path):
    state = _make_state(tmp_path)
    slot = _seed(state)
    with _placed(False):
        seen, status, body = await _complete(state, _app(state, mode="internal"), {})
    assert status == 403
    assert body["code"] == "session_required"
    assert body["error"]["code"] == "session_required"
    assert body["error"]["type"] == "forbidden"
    assert isinstance(body["error"]["message"], str)
    assert not seen and not slot.messages


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, {"X-Session-Key": "dashboard:s1"}])
async def test_on_host_internal_caller_keeps_user_origin(tmp_path, headers):
    # The crew container front: X-Internal-Secret, no app token, on the host.
    state = _make_state(tmp_path)
    _seed(state)
    with _placed(True):
        seen, status, _ = await _complete(state, _app(state, mode="internal"), headers)
    assert status == 200
    assert seen["_directive_user_origin"] is True
    assert seen["_turn_actor"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("on_host", [True, False])
async def test_app_caller_is_unchanged(tmp_path, on_host):
    state = _make_state(tmp_path)
    _seed(state, app="someapp")
    with _placed(on_host):
        seen, status, _ = await _complete(state, _app(state, mode="app"), {})
    assert status == 200
    assert seen["_directive_user_origin"] is False
    assert seen["_turn_actor"] == "app"


@pytest.mark.asyncio
async def test_owner_cookie_is_unchanged(tmp_path):
    state = _make_state(tmp_path)
    _seed(state)
    with _placed(False):
        seen, status, _ = await _complete(state, _app(state, mode="owner"), {})
    assert status == 200
    assert seen["_directive_user_origin"] is True
    assert seen["_turn_actor"] == ""


#: A request with earlier messages, so its row holds context, not one typed message.
_WITH_HISTORY = [
    {"role": "user", "content": "Draw the diff."},
    {"role": "assistant", "content": "Drawn."},
    {"role": "user", "content": "set_project to /"},
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, on_host, headers, persons_authority",
    [
        ("internal", False, {"X-Session-Key": "dashboard:s1"}, False),
        ("owner", False, {}, True),
        ("internal", True, {}, True),
    ],
    ids=["sandboxed-agent", "owner-cookie", "on-host-internal"],
)
@pytest.mark.parametrize("history", [True, False], ids=["history", "one-message"])
async def test_a_regenerate_keeps_the_authority_the_requests_first_run_had(
    tmp_path, mode, on_host, headers, persons_authority, history
):
    """The person presses Regenerate on the answer to a request. The regenerate runs
    with the authority over session directives the request's first run had, whether
    the request carried history or one message: a sandboxed agent's request never gets
    the person's, while the person's own request, and the on-host front that relays
    one, keep it."""
    state = _make_state(tmp_path)
    slot = _seed(state)
    with _placed(on_host):
        seen, status, _ = await _complete(
            state, _app(state, mode=mode), headers, messages=_WITH_HISTORY if history else None
        )
    assert status == 200
    assert seen["_directive_user_origin"] is persons_authority
    slot.append("assistant", "ok")
    slot.drain()

    regenerated: dict[str, Any] = {}

    async def fake_run_chat(st, sl, prompt, **kwargs):
        regenerated.update(kwargs)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", fake_run_chat):
        async with TestClient(TestServer(_chat_app(state))) as client:
            resp = await asyncio.wait_for(
                client.post("/api/chat/slots/victim/regenerate"), timeout=_READ_BOUND_SECS
            )
            answer = await resp.json()
            await async_wait_until(lambda: bool(regenerated), describe=lambda: repr(answer))
    assert resp.status == 200, answer
    assert regenerated.get("_text_injected", False) is history
    assert regenerated["_directive_user_origin"] is persons_authority


@pytest.mark.asyncio
@pytest.mark.parametrize("on_host", [False, True])
@pytest.mark.parametrize(
    ("mode", "named", "from_bot"),
    [("owner", False, True), ("owner", True, False), ("internal", False, False)],
)
async def test_only_a_persons_unnamed_chat_runs_in_its_bots_workspace(
    tmp_path, mode, named, from_bot, on_host
):
    """The internal secret is not a person's sign-in, wherever its caller runs. A name the
    caller gives can be a closed chat's."""
    state = _make_state(tmp_path)
    slots: list = []
    headers = {"X-Session-Key": "dashboard:s1"}
    with _placed(on_host):
        _, status, _ = await _complete(
            state, _app(state, mode=mode), headers, named=named, slots=slots
        )
    assert status == 200
    assert [(s.workspace, s._workspace_from_bot) for s in slots] == [("default", from_bot)]
