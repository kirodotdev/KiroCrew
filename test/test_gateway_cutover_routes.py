"""The live-target routes under ``/api/gateway/live-target`` (``handlers/gateway_cutover.py``).

The cutover answers the machine owner alone: a Shared Crew teammate, an app token, an
internal caller and any other dashboard session are refused 403, each with the owner
gate's own denial row. The pointer read and the removal lease answer only an app token
whose app holds the route's approved exact ``permissions.api`` entry with its owner's
enable recorded: a broader entry the token check admits is refused there, and so is a
held-back, disabled or unrecorded one. The token an exact entry admits reaches no other
``/api/gateway/`` route, and is refused by the cutover even when its app declares the
cutover's own exact entry. ``POST /api/restart`` refuses an app token server-side, and a
teammate keeps it. The pointer read also answers the gateway's service facts under
``service``, with the route's tier, gate and audit row unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from teammate_caller import TEAMMATE_SUBJECT, enable_teammates, publish_teammate

import kiro_crew.apps.manifest as manifest_mod
import kiro_crew.sel as sel_module
from kiro_crew import gateway_service_facts
from kiro_crew.apps.core_route_grants import app_holds_exact_entry
from kiro_crew.apps.host_exec_grants import revoke_host_exec
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    disable_app,
    enable_app,
    install_app,
    update_app,
)
from kiro_crew.dashboard import route_access, token_auth_app_scope
from kiro_crew.dashboard.handlers import gateway_cutover as routes
from kiro_crew.dashboard.handlers import updates_apply
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.token_auth_app_scope import app_token_path_allowed
from kiro_crew.gateway_cutover import cutover, leases, service
from kiro_crew.service import gateway_backends as backends
from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates
from kiro_crew.testing.synthetic_credentials import github_classic

OWNER = "owner-subject"
APP = "fleet-app"
POINTER = routes.POINTER_PATH
LEASE = routes.LEASE_PATH
CUTOVER = routes.CUTOVER_PATH
RESTORE = routes.RESTORE_PATH
#: The pointer state's keys before the service facts joined them.
POINTER_STATE_KEYS = {
    "ok",
    "live",
    "staged",
    "staged_cancel_available",
    "previous",
    "live_verified",
    "pinned",
    "restore_restart_pending",
    "restorable",
}
#: A service answer as ``gateway_service_facts.facts`` shapes it.
SERVICE = {
    "manager": "systemd",
    "active": True,
    "start_id": "123456789",
    "reason": None,
    "manual_restart_command": "kirocrew restart",
}
#: Every ``/api/gateway/`` path a token must not reach through the pointer's exact entry.
OTHER_GATEWAY_PATHS = (
    LEASE,
    CUTOVER,
    RESTORE,
    "/api/gateway",
    "/api/gateway/live-target/",
    "/api/gateway/live-target/x",
    "/api/gateway/restart",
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
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    token_auth_app_scope._app_perms_cache.clear()
    return home


@pytest.fixture(autouse=True)
def _no_other_gateway_on_host(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """It asks the host's own service manager, which can run a system-wide kirocrew unit."""
    _floor_monkeypatch.setattr(
        service.gateway_identity, "restart_hits_another_gateway", lambda: False
    )


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> _RecordingSel:
    recorder = _RecordingSel()
    monkeypatch.setattr(routes, "sel", lambda: recorder)
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def fresh_leases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leases, "_REMOVAL_LEASES", {})
    monkeypatch.setattr(leases, "_POD_STARTS", {})
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)


@pytest.fixture
def service_answer(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    stub = AsyncMock(return_value=dict(SERVICE))
    monkeypatch.setattr(gateway_service_facts, "facts", stub)
    return stub


@pytest.fixture
def make_live(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    stub = AsyncMock(return_value={"ok": True, "dry_run": True, "plan": {"restart": "manual"}})
    monkeypatch.setattr(cutover, "make_live", stub)
    return stub


def _source(tmp_path: Path, api: list[str], version: str = "1.0.0") -> Path:
    src = tmp_path / f"src-{version}" / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Fleet App",
        "description": "reads the live target",
        "author": "tester",
        "permissions": {"api": api},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


def _installed(tmp_path: Path, api: list[str], *, enabled: bool = True) -> None:
    assert install_app(_source(tmp_path, api)).ok
    if enabled:
        assert enable_app(APP).ok
    token_auth_app_scope._app_perms_cache.clear()


def _claims(request: web.Request, identity: str) -> None:
    """What the token middleware publishes for each kind of caller."""
    if identity == "owner":
        request["app"] = ""
        request["user"] = OWNER
        request["is_dashboard_user"] = True
    elif identity == "teammate":
        publish_teammate(request)
    elif identity == "app":
        request["app"] = APP
        request["user"] = f"app:{APP}"
    elif identity == "internal":
        request["internal_auth"] = True
        request["user"] = "internal"
    elif identity == "other-session":
        request["app"] = ""
        request["user"] = "slack:U0123"
        request["is_dashboard_user"] = True


def _server(identity: str) -> web.Application:
    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        _claims(request, identity)
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = SimpleNamespace(owner_id=OWNER)
    routes.register(app)
    app.router.add_post("/api/restart", updates_apply.api_gateway_restart)
    return app


async def _call(
    identity: str, method: str, path: str, body: Any = None
) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(_server(identity))) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


def _rows(audit: _RecordingSel, operation: str) -> list[dict[str, Any]]:
    return [row for row in audit.rows if row.get("operation") == operation]


# ── the cutover: the machine owner's alone ─────────────────────────────────────


@pytest.mark.asyncio
async def test_the_cutover_answers_the_machine_owner(audit, make_live) -> None:
    status, body = await _call("owner", "POST", CUTOVER, {"path": "/wt/feat", "dry_run": True})
    assert status == 200 and body["ok"] is True
    make_live.assert_awaited_once_with("/wt/feat", True, expected_staged=None, undo=False)
    assert [row["outcome"] for row in _rows(audit, routes.CUTOVER_OPERATION)] == ["planned"]
    make_live.return_value = {"ok": True, "cutover": True}
    status, body = await _call("owner", "POST", CUTOVER, {"path": "/wt/feat"})
    assert (status, body) == (200, {"ok": True, "cutover": True})
    assert [row["outcome"] for row in _rows(audit, routes.CUTOVER_OPERATION)] == [
        "planned",
        "success",
    ]


@pytest.mark.asyncio
async def test_the_cutover_row_names_the_targets_repository(audit, make_live, monkeypatch) -> None:
    """The target may be a worktree of any repository, so the record says which one."""
    from kiro_crew.gateway_cutover import target

    monkeypatch.setattr(target, "repository_of", AsyncMock(return_value="/repos/other/.git"))
    await _call("owner", "POST", CUTOVER, {"path": "/wt/feat", "dry_run": True})
    make_live.return_value = {"ok": False, "code": "unknown_path", "error": "not a worktree"}
    await _call("owner", "POST", CUTOVER, {"path": "/wt/feat/docs"})
    monkeypatch.setattr(target, "repository_of", AsyncMock(return_value=""))
    await _call("owner", "POST", CUTOVER, {"path": "/nowhere"})
    assert [
        (row["outcome"], row["resources"]) for row in _rows(audit, routes.CUTOVER_OPERATION)
    ] == [
        ("planned", "/wt/feat repository=/repos/other/.git"),
        ("denied", "/wt/feat/docs repository=/repos/other/.git"),
        ("denied", "/nowhere repository=unknown"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["teammate", "app", "internal", "other-session"])
async def test_every_caller_but_the_machine_owner_is_refused_the_cutover(
    identity: str, audit, make_live, monkeypatch, tmp_path
) -> None:
    enable_teammates(monkeypatch)
    # The app even holds the cutover's own exact entry: declaring it admits the
    # token past the scope check and reaches nothing here.
    _installed(tmp_path, [f"={CUTOVER}"])
    status, body = await _call(identity, "POST", CUTOVER, {"path": "/wt/feat"})
    assert status == 403, body
    assert body["code"] == "owner_only"
    make_live.assert_not_awaited()
    denial = _rows(audit, routes.CUTOVER_OPERATION)
    assert [(row["outcome"], row["resources"]) for row in denial] == [("denied", "non_owner_block")]


def test_a_teammate_is_held_off_the_cutover_and_keeps_restart(monkeypatch) -> None:
    enable_teammates(monkeypatch)

    def _teammate(method: str, path: str) -> web.Request:
        request = make_mocked_request(method, path, app=web.Application())
        request.app["state"] = SimpleNamespace(owner_id=OWNER)
        publish_teammate(request)
        return request

    assert is_owner_only_for_teammates(_teammate("POST", CUTOVER))
    assert not is_owner_dashboard_request(_teammate("POST", CUTOVER))
    # The ruling keeps the teammate's restart as it is.
    assert not is_owner_only_for_teammates(_teammate("POST", "/api/restart"))
    assert is_owner_dashboard_request(_teammate("POST", "/api/restart"))
    assert _teammate("POST", "/api/restart")["user"] == TEAMMATE_SUBJECT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({}, "invalid_path"),
        ({"path": ""}, "invalid_path"),
        ({"path": "/wt/a", "dry_run": "yes"}, "invalid_dry_run"),
        ({"path": "/wt/a", "undo": 1}, "invalid_undo"),
        ({"path": "/wt/a", "expected_staged": "a\x00b"}, "invalid_expected_staged"),
        (
            {"path": "/wt/a", "undo": True, "expected_staged": "/wt/b"},
            "undo_conflicts_with_expected_staged",
        ),
    ],
)
async def test_a_malformed_cutover_is_refused_and_audited(body, code, audit, make_live) -> None:
    status, answer = await _call("owner", "POST", CUTOVER, body)
    assert (status, answer["code"]) == (400, code)
    make_live.assert_not_awaited()
    assert [row["outcome"] for row in _rows(audit, routes.CUTOVER_OPERATION)] == ["denied"]


@pytest.mark.asyncio
async def test_a_refused_cutover_keeps_its_code_and_writes_a_denial(audit, monkeypatch) -> None:
    refusal = {"ok": False, "code": "busy", "error": "a worktree removal is in progress"}
    monkeypatch.setattr(cutover, "make_live", AsyncMock(return_value=refusal))
    status, body = await _call("owner", "POST", CUTOVER, {"path": "/wt/feat"})
    assert (status, body) == (200, refusal)
    (row,) = _rows(audit, routes.CUTOVER_OPERATION)
    assert row["outcome"] == "denied" and "busy" in row["error"]


@pytest.mark.asyncio
async def test_a_live_lease_holds_the_real_cutover_off(audit, fresh_leases) -> None:
    token = cutover.acquire_removal_lease("/wt/being-removed")
    assert token is not None
    status, body = await _call("owner", "POST", CUTOVER, {"path": "/wt/other"})
    assert (status, body["code"]) == (200, "busy")
    leases.release_removal_lease(token)


# ── the restore: the machine owner's alone, the cutover's own gate ─────────────


@pytest.fixture
def restore(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    from kiro_crew.gateway_cutover import restore_installed

    stub = AsyncMock(return_value={"ok": True, "restored": True})
    monkeypatch.setattr(restore_installed, "_restore_installed", stub)
    return stub


@pytest.mark.asyncio
async def test_the_restore_answers_the_machine_owner_and_is_audited(audit, restore) -> None:
    status, body = await _call("owner", "POST", RESTORE, {"dry_run": True})
    assert (status, body["ok"]) == (200, True)
    restore.assert_awaited_once_with(True)
    await _call("owner", "POST", RESTORE, {})
    restore.assert_awaited_with(False)
    restore.return_value = {"ok": False, "code": "no_live_target", "error": "none set"}
    await _call("owner", "POST", RESTORE, {})
    rows = _rows(audit, routes.RESTORE_OPERATION)
    assert [row["outcome"] for row in rows] == ["planned", "success", "denied"]
    assert "no_live_target" in rows[-1]["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["teammate", "app", "internal", "other-session"])
async def test_every_caller_but_the_machine_owner_is_refused_the_restore(
    identity: str, audit, restore, monkeypatch, tmp_path
) -> None:
    enable_teammates(monkeypatch)
    _installed(tmp_path, [f"={RESTORE}"])
    status, body = await _call(identity, "POST", RESTORE, {})
    assert (status, body["code"]) == (403, "owner_only")
    restore.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_malformed_restore_is_refused_and_audited(audit, restore) -> None:
    status, answer = await _call("owner", "POST", RESTORE, {"dry_run": "yes"})
    assert (status, answer["code"]) == (400, "invalid_dry_run")
    restore.assert_not_awaited()
    assert [row["outcome"] for row in _rows(audit, routes.RESTORE_OPERATION)] == ["denied"]


def test_the_restore_keeps_its_action_and_is_owner_only_for_teammates() -> None:
    assert route_access.ROUTES[("POST", RESTORE)].action == "gateway.live_target.restore"
    request = make_mocked_request("POST", RESTORE, app=web.Application())
    assert is_owner_only_for_teammates(request)


def test_the_pin_tool_counts_the_restore_entry_at_level_117(monkeypatch, tmp_path) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    base = repository_manifest()
    manifest = repository_manifest(permissions={**base["permissions"], "api": [f"={RESTORE}"]})
    uses = tool._seam_level_uses(write_tree(tmp_path / "tree", manifest))
    assert {level for key, level in uses.items() if "/api/gateway/" in key} == {117}


# ── the pointer read and the lease: an app token holding the exact entry ──────


@pytest.mark.asyncio
async def test_the_pointer_answers_an_app_holding_its_exact_entry(
    audit, service_answer, monkeypatch, tmp_path
) -> None:
    _installed(tmp_path, [f"={POINTER}"])
    state = cutover.PointerState(
        live="/wt/main", staged="/wt/feat", staged_cancel_available=True, previous="/wt/old"
    )
    monkeypatch.setattr(cutover, "pointer_state", AsyncMock(return_value=state))
    status, body = await _call("app", "GET", f"{POINTER}?fresh=1")
    assert status == 200
    # The pointer state keeps every key and value it had; the service facts join it.
    assert set(body) == POINTER_STATE_KEYS | {"service"}
    assert {key: body[key] for key in POINTER_STATE_KEYS} == {
        "ok": True,
        "live": "/wt/main",
        "staged": "/wt/feat",
        "staged_cancel_available": True,
        "previous": "/wt/old",
        "live_verified": True,
        "pinned": False,
        "restore_restart_pending": False,
        "restorable": False,
    }
    assert body["service"] == SERVICE
    cutover.pointer_state.assert_awaited_once_with(fresh=True)
    # ``fresh`` skips the pointer caches only: the service facts take no argument.
    service_answer.assert_awaited_once_with()
    (row,) = _rows(audit, routes.POINTER_OPERATION)
    assert (row["outcome"], row["resources"], row["error"]) == ("read", POINTER, "")


def test_the_pointer_keeps_its_action_and_tier() -> None:
    assert route_access.ROUTES[("GET", POINTER)] == route_access.RouteAccess(
        "gateway.live_target.read", route_access.UNSTABLE
    )
    assert routes.POINTER_OPERATION == "gateway.live_target.read"


@pytest.mark.asyncio
async def test_the_service_facts_drop_a_start_identity_that_is_no_number(
    audit, monkeypatch, tmp_path
) -> None:
    """A token a probe printed where the start identity belongs never reaches the answer."""
    _installed(tmp_path, [f"={POINTER}"])
    planted = github_classic()
    monkeypatch.setattr(
        cutover,
        "pointer_state",
        AsyncMock(
            return_value=cutover.PointerState(live=None, staged=None, staged_cancel_available=False)
        ),
    )
    check = backends.RestartCheck(
        backend=SimpleNamespace(kind="systemd"), foreground=None, desktop_app=False
    )
    monkeypatch.setattr(service, "_gateway_backend", lambda: None)
    monkeypatch.setattr(service, "_live_user_unit_status", AsyncMock(return_value="ok"))
    monkeypatch.setattr(backends, "restart_check", AsyncMock(return_value=check))
    monkeypatch.setattr(service, "_cached_gateway_start_id", AsyncMock(return_value=planted))
    status, body = await _call("app", "GET", POINTER)
    assert status == 200
    assert body["service"] == {**SERVICE, "start_id": None}
    assert planted not in json.dumps(body)
    assert all(planted not in json.dumps(row) for row in audit.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["/api", "/api/*", "/api/gateway", "/api/gateway/*", "*"])
async def test_a_broad_entry_the_scope_check_admits_is_refused_on_the_pointer(
    entry: str, audit, service_answer, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Install now refuses a one-segment entry (``manifest.api_entry_errors``); an app
    # installed before that rule still holds one, so install as such an app did.
    monkeypatch.setattr(manifest_mod, "api_entry_errors", lambda _name, _entries: [])
    _installed(tmp_path, [entry])
    assert app_token_path_allowed(APP, POINTER), "the token check admits it"
    status, body = await _call("app", "GET", POINTER)
    assert (status, body["code"]) == (403, "exact_entry_required")
    assert "service" not in body
    service_answer.assert_not_awaited()
    assert [row["outcome"] for row in _rows(audit, routes.POINTER_OPERATION)] == ["denied"]


@pytest.mark.asyncio
async def test_a_disabled_or_unrecorded_app_is_refused_on_the_pointer(audit, tmp_path) -> None:
    _installed(tmp_path, [f"={POINTER}"])
    revoke_host_exec(APP)
    status, body = await _call("app", "GET", POINTER)
    assert (status, body["code"]) == (403, "exact_entry_required")
    assert disable_app(APP).ok
    status, body = await _call("app", "GET", POINTER)
    assert (status, body["code"]) == (403, "exact_entry_required")
    assert [row["outcome"] for row in _rows(audit, routes.POINTER_OPERATION)] == [
        "denied",
        "denied",
    ]


def test_an_exact_entry_an_update_adds_waits_for_the_owner(tmp_path) -> None:
    _installed(tmp_path, ["/api/sessions"])
    assert update_app(_source(tmp_path, ["/api/sessions", f"={POINTER}"], "2.0.0")).ok
    assert not app_holds_exact_entry(APP, POINTER)
    assert enable_app(APP, grants_consent={"api": [f"={POINTER}"], "events": []}).ok
    assert app_holds_exact_entry(APP, POINTER)


def test_an_exact_entry_holds_its_own_path_only(tmp_path) -> None:
    _installed(tmp_path, [f"={POINTER}"])
    assert app_holds_exact_entry(APP, POINTER)
    for path in OTHER_GATEWAY_PATHS:
        assert not app_holds_exact_entry(APP, path), path
    assert not app_holds_exact_entry("", POINTER)
    assert not app_holds_exact_entry("no-such-app", POINTER)


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["owner", "teammate", "internal", "other-session"])
async def test_a_caller_without_an_app_token_is_refused_the_pointer_and_lease(
    identity: str, audit, service_answer, monkeypatch, tmp_path
) -> None:
    enable_teammates(monkeypatch)
    for method, path, body in (
        ("GET", POINTER, None),
        ("POST", LEASE, {"path": "/wt/a"}),
        ("PUT", LEASE, {"token": "t"}),
        ("DELETE", LEASE, {"token": "t"}),
    ):
        status, answer = await _call(identity, method, path, body)
        assert (status, answer["code"]) == (403, "app_token_required"), (method, path)
        assert "service" not in answer
    service_answer.assert_not_awaited()
    outcomes = [
        row["outcome"]
        for row in audit.rows
        if row.get("operation") in (routes.POINTER_OPERATION, routes.LEASE_OPERATION)
    ]
    assert outcomes == ["denied"] * 4


@pytest.mark.asyncio
async def test_the_lease_is_taken_renewed_and_released_by_its_exact_entry(
    audit, fresh_leases, tmp_path
) -> None:
    _installed(tmp_path, [f"={LEASE}"])
    status, body = await _call("app", "POST", LEASE, {"path": "/wt/gone"})
    assert status == 200 and body["granted"] is True
    token = body["token"]
    assert leases.removal_in_progress()

    status, body = await _call("app", "PUT", LEASE, {"token": token})
    assert (status, body) == (200, {"ok": True, "renewed": True})
    status, body = await _call("app", "PUT", LEASE, {"token": "not-a-lease"})
    assert (status, body) == (200, {"ok": True, "renewed": False})
    status, body = await _call("app", "DELETE", LEASE, {"token": token})
    assert (status, body) == (200, {"ok": True})
    assert not leases.removal_in_progress()

    outcomes = [row["outcome"] for row in _rows(audit, routes.LEASE_OPERATION)]
    assert outcomes == ["granted", "renewed", "lapsed", "released"]
    assert all(token not in json.dumps(row) for row in audit.rows), "the token is never logged"


@pytest.mark.asyncio
async def test_a_lease_is_refused_while_a_cutover_has_committed(
    audit, fresh_leases, monkeypatch, tmp_path
) -> None:
    _installed(tmp_path, [f"={LEASE}"])
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
    status, body = await _call("app", "POST", LEASE, {"path": "/wt/gone"})
    assert (status, body) == (200, {"ok": True, "granted": False, "token": None})
    assert [row["outcome"] for row in _rows(audit, routes.LEASE_OPERATION)] == ["refused"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "body", "code"),
    [
        ("POST", {}, "invalid_path"),
        ("POST", {"path": "a\x00b"}, "invalid_path"),
        ("POST", {"path": "x" * 4097}, "invalid_path"),
        ("PUT", {"token": ""}, "invalid_token"),
        ("DELETE", {}, "invalid_token"),
    ],
)
async def test_a_malformed_lease_call_is_refused_and_audited(
    method, body, code, audit, fresh_leases, tmp_path
) -> None:
    _installed(tmp_path, [f"={LEASE}"])
    status, answer = await _call("app", method, LEASE, body)
    assert (status, answer["code"]) == (400, code)
    assert [row["outcome"] for row in _rows(audit, routes.LEASE_OPERATION)] == ["denied"]


# ── the exact entry cannot widen ──────────────────────────────────────────────


def test_the_pointers_exact_entry_admits_no_other_gateway_route(tmp_path) -> None:
    _installed(tmp_path, [f"={POINTER}"])
    assert app_token_path_allowed(APP, POINTER)
    for path in OTHER_GATEWAY_PATHS:
        assert not app_token_path_allowed(APP, path), path


def test_the_leases_exact_entry_admits_no_other_gateway_route(tmp_path) -> None:
    _installed(tmp_path, [f"={LEASE}"])
    assert app_token_path_allowed(APP, LEASE)
    for path in (POINTER, CUTOVER, "/api/gateway", f"{LEASE}/x", "/api/gateway/restart"):
        assert not app_token_path_allowed(APP, path), path


@pytest.mark.asyncio
async def test_a_token_holding_the_pointer_entry_is_refused_the_lease(audit, tmp_path) -> None:
    """Admitted past the scope check by some other entry, it still lacks the lease's own."""
    _installed(tmp_path, [f"={POINTER}", "/api/gateway/*"])
    status, body = await _call("app", "POST", LEASE, {"path": "/wt/a"})
    assert (status, body["code"]) == (403, "exact_entry_required")
    assert [row["outcome"] for row in _rows(audit, routes.LEASE_OPERATION)] == ["denied"]


# ── /api/restart: an app token is refused by the handler itself ───────────────


@pytest.mark.asyncio
async def test_an_app_token_is_refused_restart_server_side(audit, monkeypatch, tmp_path) -> None:
    """Even an app holding ``=/api/restart``, which the token check admits, restarts nothing."""
    _installed(tmp_path, ["=/api/restart"])
    assert app_token_path_allowed(APP, "/api/restart")
    started = AsyncMock()
    monkeypatch.setattr(updates_apply, "_start_gateway_restart", started)
    status, body = await _call("app", "POST", "/api/restart", {"force": True})
    assert (status, body["code"]) == (403, "owner_only")
    started.assert_not_awaited()
    assert [row["outcome"] for row in _rows(audit, "update.restart")] == ["denied"]


# ── the pin tool counts the routes at their level ─────────────────────────────


@pytest.mark.parametrize(
    "entry", [f"={POINTER}", f"={LEASE}", f"={CUTOVER}", "/api/gateway/live-target"]
)
def test_the_pin_tool_counts_a_live_target_entry_at_level_thirty_four(
    entry: str, monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    base = repository_manifest()
    manifest = repository_manifest(permissions={**base["permissions"], "api": [entry]})
    uses = tool._seam_level_uses(write_tree(tmp_path / "tree", manifest))
    # A prefix entry grants the restore too, which level 117 publishes.
    expected = {34, 117} if entry == "/api/gateway/live-target" else {34}
    assert {level for key, level in uses.items() if "/api/gateway/" in key} == expected


@pytest.mark.parametrize("entry", ["/api", "/api/*", "*", "/api/sessions"])
def test_a_broad_or_unrelated_entry_is_no_live_target_use(
    entry: str, monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    base = repository_manifest()
    manifest = repository_manifest(permissions={**base["permissions"], "api": [entry]})
    uses = tool._seam_level_uses(write_tree(tmp_path / "tree", manifest))
    assert not [key for key in uses if "/api/gateway/" in key]
