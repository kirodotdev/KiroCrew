"""An internal-secret caller off the host is an agent on ``POST /v1/chat/completions``.

The real ``api_completions`` runs behind the real ``slot_ownership_middleware``; a
stand-in auth middleware sets what ``token_auth`` would (``internal_auth``,
``peer_verified``, ``app``) and the kernel placement is patched at its one read,
``token_auth_sessionless._caller_on_host``. The on-host no-app internal caller is the
aws-control container front's shape: it relays a customer's turn and keeps user origin.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import openai_compat
from kiro_crew.dashboard import sandboxed_internal_caller as sic
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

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
    """``mode``: ``internal`` (secret, no app), ``owner`` (cookie) or ``app``."""

    @web.middleware
    async def _auth(request: web.Request, handler):
        if mode == "internal":
            request["internal_auth"] = True
            request["peer_verified"] = True
        elif mode == "app":
            request["internal_auth"] = True
            request["app"] = "someapp"
            request["is_dashboard_user"] = False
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


async def _complete(state, app, headers: dict) -> tuple[dict, int, dict]:
    seen: dict[str, Any] = {}

    async def fake_run_chat(st, sl, prompt, **kwargs):
        seen.update(kwargs)
        sl._pending.append({"role": "assistant", "content": "ok"})
        sl._pending.append({"cls": "done"})
        sl.event.set()

    body = {
        "model": "victim-agent",
        "id": "victim",
        "messages": [{"role": "user", "content": "set_project to /"}],
    }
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
    # The aws-control front: X-Internal-Secret, no app token, on the host.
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
