"""Dev Fleet's wheel copy on the gateway's core routes, and the restart About keeps.

Make live is core's ``POST /api/gateway/live-target/cutover``, the machine owner's
alone; Restart is the dashboard's ``POST /api/restart``, the one Settings → About uses;
the backend reads the pointer and holds removal leases on core's
``/api/gateway/live-target`` routes with its app token. The copy's manifest declares
each by its exact ``permissions.api`` entry, and a built-in approves what it ships, so
a registered copy's token reaches the pointer and the lease routes and nothing else
under ``/api/gateway/``, and is still refused the cutover and the restart.

``POST /api/restart`` takes no app gate: it answers the owner on a host with no app
installed at all, as it did before any app declared it. It and a removal lease never both
go ahead; ``test_gateway_restart_exclusion.py`` pins that for every restart.

Owning specs: docs/system-specs/modules/dev-fleet.md and
docs/system-specs/modules/app-kit-platform.md, section 52.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.sel as sel_module
from kiro_crew import gateway_service_facts
from kiro_crew.apps import core_route_grants, manager
from kiro_crew.apps.builtins.dev_fleet import pointer_broker
from kiro_crew.dashboard.handlers import gateway_cutover as routes
from kiro_crew.dashboard.handlers import updates_apply
from kiro_crew.gateway_cutover import cutover, leases

NAME = "dev-fleet"
OWNER = "owner-subject"
SHIPPED = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "apps"
    / "builtins"
    / "dev_fleet"
    / "app.json"
)


class _RecordingSel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, *args: Any, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture(autouse=True)
def app_home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> _RecordingSel:
    recorder = _RecordingSel()
    monkeypatch.setattr(routes, "sel", lambda: recorder)
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def registered(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The real wheel copy registered as a built-in, turned on with its enable recorded.

    Registration writes the approved set a built-in ships; the enable and its sealed
    marker stand in for the owner's own, so the grant read is the real one.
    """
    shipped = json.loads(SHIPPED.read_text(encoding="utf-8"))
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [shipped])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])
    manager.register_builtin_apps()
    monkeypatch.setattr(core_route_grants, "is_app_enabled", lambda name: name == NAME)
    monkeypatch.setattr(core_route_grants, "host_exec_granted", lambda name: name == NAME)
    return shipped


@pytest.fixture
def fresh_leases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leases, "_REMOVAL_LEASES", {})
    monkeypatch.setattr(leases, "_POD_STARTS", {})
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)


def _server(identity: str) -> web.Application:
    """The core routes and the restart, behind what the token middleware publishes."""

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if identity == "owner":
            request["app"] = ""
            request["user"] = OWNER
            request["is_dashboard_user"] = True
        elif identity == "app":
            request["app"] = NAME
            request["user"] = f"app:{NAME}"
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = SimpleNamespace(owner_id=OWNER, _gateway_restart_in_progress=False)
    routes.register(app)
    app.router.add_post("/api/restart", updates_apply.api_gateway_restart)
    return app


async def _call(
    identity: str, method: str, path: str, body: Any = None
) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(_server(identity))) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


# ── the copy calls the core routes ────────────────────────────────────────────


def test_the_backend_client_speaks_the_core_routes() -> None:
    assert pointer_broker.POINTER_ROUTE == routes.POINTER_PATH
    assert pointer_broker.LEASE_ROUTE == routes.LEASE_PATH


def test_the_manifest_declares_each_core_route_by_its_exact_entry() -> None:
    api = json.loads(SHIPPED.read_text(encoding="utf-8"))["permissions"]["api"]
    for path in (routes.CUTOVER_PATH, routes.POINTER_PATH, routes.LEASE_PATH, "/api/restart"):
        assert f"={path}" in api, path


# ── the copy's token reaches the pointer and the lease, and nothing else ──────


def test_a_registered_copy_holds_the_pointer_and_lease_entries(registered) -> None:
    assert core_route_grants.app_holds_exact_entry(NAME, routes.POINTER_PATH)
    assert core_route_grants.app_holds_exact_entry(NAME, routes.LEASE_PATH)
    for other in ("/api/gateway", "/api/gateway/live-target/x", "/api/gateway/restart"):
        assert not core_route_grants.app_holds_exact_entry(NAME, other), other


@pytest.mark.asyncio
async def test_the_copys_token_reads_the_pointer(registered, audit, monkeypatch) -> None:
    state = cutover.PointerState(live="/wt/main", staged=None, staged_cancel_available=False)
    monkeypatch.setattr(cutover, "pointer_state", AsyncMock(return_value=state))
    # The service facts probe the host's service manager; this test is about the token.
    monkeypatch.setattr(gateway_service_facts, "facts", AsyncMock(return_value={}))
    status, body = await _call("app", "GET", routes.POINTER_PATH)
    assert status == 200 and body["live"] == "/wt/main"
    assert [r["outcome"] for r in audit.rows if r["operation"] == routes.POINTER_OPERATION] == [
        "read"
    ]


@pytest.mark.asyncio
async def test_the_copys_token_takes_and_releases_a_lease(registered, audit, fresh_leases) -> None:
    status, body = await _call("app", "POST", routes.LEASE_PATH, {"path": "/wt/feat"})
    assert status == 200 and body["granted"] is True
    assert leases.removal_in_progress()
    status, _ = await _call("app", "DELETE", routes.LEASE_PATH, {"token": body["token"]})
    assert status == 200
    assert not leases.removal_in_progress()
    outcomes = [r["outcome"] for r in audit.rows if r["operation"] == routes.LEASE_OPERATION]
    assert outcomes == ["granted", "released"]


@pytest.mark.asyncio
async def test_the_copys_token_is_refused_the_cutover(registered, audit, monkeypatch) -> None:
    """The copy declares the cutover's exact entry for its page; its token gets nothing."""
    make_live = AsyncMock(side_effect=AssertionError("an app token must not cut over"))
    monkeypatch.setattr(cutover, "make_live", make_live)
    status, body = await _call("app", "POST", routes.CUTOVER_PATH, {"path": "/wt/feat"})
    assert (status, body["code"]) == (403, "owner_only")
    make_live.assert_not_awaited()
    assert [r["outcome"] for r in audit.rows if r["operation"] == routes.CUTOVER_OPERATION] == [
        "denied"
    ]


@pytest.mark.asyncio
async def test_the_copys_token_is_refused_the_restart(registered, audit, monkeypatch) -> None:
    """``=/api/restart`` is for the page, which sends the owner's session; the token the
    entry admits through the token check restarts nothing."""
    started = AsyncMock()
    monkeypatch.setattr(updates_apply, "_start_gateway_restart", started)
    status, body = await _call("app", "POST", "/api/restart", {"force": True})
    assert (status, body["code"]) == (403, "owner_only")
    started.assert_not_awaited()
    assert [r["outcome"] for r in audit.rows if r["operation"] == "update.restart"] == ["denied"]


# ── the owner's restart takes no app gate ─────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_restart_works_with_no_app_installed(
    app_home: Path, audit, monkeypatch
) -> None:
    """Settings → About restarts the gateway on a host where no app declares anything."""
    assert manager._recorded_app_names(manager.apps_dir()) == ()
    holder_read = AsyncMock(side_effect=AssertionError("the restart reads no app grant"))
    monkeypatch.setattr(core_route_grants, "app_holds_exact_entry", holder_read)
    started = AsyncMock(return_value=web.json_response({"ok": True, "status": "restarting"}))
    monkeypatch.setattr(updates_apply, "_start_gateway_restart", started)
    status, body = await _call("owner", "POST", "/api/restart", {"force": True})
    assert (status, body) == (200, {"ok": True, "status": "restarting"})
    started.assert_awaited_once()
    assert not [r for r in audit.rows if r.get("outcome") == "denied"]
