"""The sandboxed-internal-caller rule on the routes that put words into a chat as
the person (``dashboard.sandboxed_internal_caller.PERSON_ONLY_ROUTES``):
regenerate, edit-resend, side turn and thread reply refuse such a caller on every
slot. The steering switch stays owner-only, as on main.

The checkpoint decision is read through stub handlers mounted on the real route
templates behind ``slot_ownership_middleware``. A stand-in auth middleware sets what
``token_auth`` would, and the kernel placement is patched at its one read,
``token_auth_sessionless._caller_on_host``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import sandboxed_internal_caller as sic
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware

#: Seconds one request may take before the test fails by name.
_BOUND_SECS = 30.0

_PERSON_ONLY = [
    ("POST", "/api/chat/slots/{slot}/regenerate"),
    ("POST", "/api/chat/slots/{slot}/edit-resend"),
    ("POST", "/api/chat/slots/{slot}/side/turn"),
    ("POST", "/api/chat/threads/{mid}/reply"),
    ("POST", "/api/chat/slots/{slot}/rewind"),
    ("POST", "/api/chat/slots/{slot}/continue"),
    ("POST", "/api/chat/slots/{slot}/repair-images"),
    ("PATCH", "/api/chat/slots/{slot}/queue/{queue_id}"),
    ("DELETE", "/api/chat/slots/{slot}/queue/{queue_id}"),
    ("PATCH", "/api/chat/slots/{slot}/side/queue/{queue_id}"),
    ("DELETE", "/api/chat/slots/{slot}/side/queue/{queue_id}"),
]

#: The person-only routes that name their slot in the path.
_SLOT_ROUTES = [r for r in _PERSON_ONLY if "{slot}" in r[1]]


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, _floor_monkeypatch):
    mp = _floor_monkeypatch
    mp.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    recorder = MagicMock()
    mp.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: recorder)
    mp.setattr(sic, "sel", lambda: recorder)
    mp.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    mp.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "linux")


def _auth(mode: str, *, attested: bool = True):
    """``mode``: ``internal`` (secret, no app), ``owner`` (cookie) or ``app``."""

    @web.middleware
    async def _mw(request: web.Request, handler):
        if mode == "internal":
            request["internal_auth"] = True
            if attested:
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

    return _mw


def _placed(on_host: bool):
    return patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", lambda r: on_host)


def _state(tmp_path):
    state = _make_state(tmp_path)
    state.get_or_create_slot("mine")
    state.get_or_create_slot("victim")
    state.get_or_create_slot("cron-own")._created_by = "cron:job1"
    state.get_or_create_slot("cron-other")._created_by = "cron:job2"
    return state


async def _ok(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


def _stub_app(state, mode: str, *, attested: bool = True) -> web.Application:
    app = web.Application(middlewares=[_auth(mode, attested=attested), slot_ownership_middleware])
    app["state"] = state
    for method, path in _PERSON_ONLY:
        app.router.add_route(method, path, _ok)
    return app


def _url(path: str, slot: str) -> str:
    return path.replace("{slot}", slot).replace("{mid}", "m1").replace("{queue_id}", "q1")


async def _call(app, method, path, headers, body=None) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        resp = await asyncio.wait_for(
            client.request(method, path, json=body if body is not None else {}, headers=headers),
            timeout=_BOUND_SECS,
        )
        try:
            data = await resp.json()
        except Exception:  # noqa: BLE001 - a handler may answer a non-JSON body
            data = {}
        return resp.status, data if isinstance(data, dict) else {}


def test_the_tables_name_the_routes_tested():
    assert set(_PERSON_ONLY) == set(sic.PERSON_ONLY_ROUTES)
    assert not set(sic.OWN_SLOT_ROUTES) & set(sic.PERSON_ONLY_ROUTES)


# ── the checkpoint decision ──


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), _PERSON_ONLY)
@pytest.mark.parametrize("slot", ["mine", "victim"])
async def test_person_only_route_refuses_every_slot(tmp_path, method, path, slot):
    state = _state(tmp_path)
    with _placed(False):
        got = await _call(
            _stub_app(state, "internal"),
            method,
            _url(path, slot),
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (got[0], got[1].get("code")) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), _PERSON_ONLY)
@pytest.mark.parametrize("attested", [True, False])
async def test_a_caller_naming_no_attested_session_is_refused(tmp_path, method, path, attested):
    state = _state(tmp_path)
    headers = {} if attested else {"X-Session-Key": "dashboard:mine"}
    with _placed(False):
        got = await _call(
            _stub_app(state, "internal", attested=attested), method, _url(path, "mine"), headers
        )
    assert (got[0], got[1].get("code")) == (403, "session_required")


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), _PERSON_ONLY)
@pytest.mark.parametrize("mode", ["host", "owner", "app", "cron"])
async def test_other_callers_are_not_judged(tmp_path, method, path, mode):
    """Host internal callers, the owner's cookie (also what ``kirocrew chat
    --headless`` signs in with), apps and an attested ``cron:`` script on the host
    reach the handler as before."""
    state = _state(tmp_path)
    app_mode = {"host": "internal", "cron": "internal"}.get(mode, mode)
    headers = {"X-Session-Key": "cron:job1"} if mode == "cron" else {}
    probe = MagicMock(return_value=True)
    with patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", probe):
        got = await _call(_stub_app(state, app_mode), method, _url(path, "victim"), headers)
    if mode == "app":
        # The app checkpoint answers for an app on a slot it does not own; this
        # rule adds nothing there.
        assert got[1].get("code") not in ("owner_only", "session_required")
    else:
        assert got == (200, {"ok": True})
    if mode in ("owner", "app"):
        probe.assert_not_called()


@pytest.mark.asyncio
async def test_windows_is_not_judged(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "win32")
    state = _state(tmp_path)
    with _placed(False):
        got = await _call(
            _stub_app(state, "internal"),
            "POST",
            "/api/chat/slots/victim/regenerate",
            {"X-Session-Key": "dashboard:mine"},
        )
    assert got == (200, {"ok": True})


# ── a script cron in its sandbox, on a slot it opened ──


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), _SLOT_ROUTES)
@pytest.mark.parametrize(
    ("slot", "reached"), [("cron-own", True), ("cron-other", False), ("victim", False)]
)
async def test_a_sandboxed_cron_reaches_only_a_slot_it_opened(
    tmp_path, method, path, slot, reached
):
    state = _state(tmp_path)
    with _placed(False):
        got = await _call(
            _stub_app(state, "internal"), method, _url(path, slot), {"X-Session-Key": "cron:job1"}
        )
    if reached:
        assert got == (200, {"ok": True})
    else:
        assert (got[0], got[1].get("code")) == (403, "owner_only")


@pytest.mark.asyncio
async def test_a_sandboxed_cron_is_refused_a_thread_reply(tmp_path):
    state = _state(tmp_path)
    with _placed(False):
        got = await _call(
            _stub_app(state, "internal"),
            "POST",
            "/api/chat/threads/m1/reply",
            {"X-Session-Key": "cron:job1"},
            {"slot_key": "cron-own", "text": "hi"},
        )
    assert (got[0], got[1].get("code")) == (403, "owner_only")


# ── the steering switch stays owner-only ──


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", ["mine", "victim"])
async def test_the_steering_switch_refuses_a_sandboxed_caller(tmp_path, slot):
    from kiro_crew.dashboard.handlers.chat_steering import api_chat_slot_steering_switch

    state = _state(tmp_path)
    app = web.Application(middlewares=[_auth("internal"), slot_ownership_middleware])
    app["state"] = state
    app.router.add_put("/api/chat/slots/{slot}/steering", api_chat_slot_steering_switch)
    with _placed(False):
        got = await _call(
            app, "PUT", f"/api/chat/slots/{slot}/steering", {"X-Session-Key": "dashboard:mine"}
        )
    assert (got[0], got[1].get("code")) == (403, "owner_only")
