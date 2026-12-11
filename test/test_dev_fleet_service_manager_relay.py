"""Dev Fleet's service-manager calls run in the gateway when its backend is sandboxed.

Kiro Crew's sandbox does not let a sandboxed process reach the user service manager,
and the Dev Fleet backend is sandboxed. So the fleet row's pod buttons are gateway
routes for the owner, and the backend's reads and pinned teardowns go through the
app's ``pod-relay`` route (``service_manager``). These tests pin both halves, and that
a relay that cannot answer is a pod error, never "no service manager", which a
removal would act on.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps.builtins.dev_fleet import (
    agent_pod_api,
    gateway_routes,
    pointer_broker,
    runtime,
    service_manager,
)


@pytest.fixture(autouse=True)
def _no_relay():
    service_manager.install_relay(None)
    yield
    service_manager.install_relay(None)


def _answering(answer: dict[str, Any], calls: list | None = None):
    def _relay(op: str, args: dict[str, Any]) -> dict[str, Any]:
        if calls is not None:
            calls.append((op, args))
        return answer

    return _relay


# --- the backend side ---------------------------------------------------------


def test_without_a_relay_each_call_is_the_runtime_call(monkeypatch):
    monkeypatch.setattr(runtime.rt, "active_names", lambda cfg: {"a"})
    monkeypatch.setattr(runtime.rt, "unit_state", lambda cfg, name: ("active", 2))
    assert service_manager.active_names(object()) == {"a"}
    assert service_manager.unit_state(object(), "a") == ("active", 2)


def test_a_relayed_call_asks_the_gateway_and_never_runs_here(monkeypatch):
    def _boom(cfg):
        raise AssertionError("ran in the sandboxed backend")

    monkeypatch.setattr(runtime.rt, "active_names", _boom)
    calls: list = []
    service_manager.install_relay(_answering({"ok": True, "value": ["a", "b"]}, calls))
    assert service_manager.active_names(object()) == {"a", "b"}
    assert calls == [("active_names", {})]


def test_only_the_gateways_own_answer_says_there_is_no_service_manager():
    service_manager.install_relay(_answering({"ok": False, "error_type": "absent", "error": "x"}))
    with pytest.raises(runtime.rt.PodBackendAbsent):
        service_manager.require_backend()
    service_manager.install_relay(
        _answering({"ok": False, "error_type": "relay", "error": "unreachable"})
    )
    with pytest.raises(runtime.rt.PodError) as caught:
        service_manager.require_backend()
    assert not isinstance(caught.value, runtime.rt.PodBackendAbsent)


def test_an_unexpected_answer_shape_is_a_pod_error():
    service_manager.install_relay(_answering({"ok": True, "value": "active"}))
    with pytest.raises(runtime.rt.PodError):
        service_manager.unit_state(object(), "a")
    service_manager.install_relay(_answering({"ok": True, "value": ["deleted", ""]}))
    with pytest.raises(runtime.rt.PodError):
        service_manager.reclaim(object(), "a", "/repo/.worktrees/a")


def test_the_teardown_is_relayed_whole():
    calls: list = []
    service_manager.install_relay(_answering({"ok": True, "value": ["reclaimed", ""]}, calls))
    assert service_manager.reclaim(
        object(), "a", "/repo/.worktrees/a", require_missing_checkout=True
    ) == ("reclaimed", "")
    assert calls == [
        (
            "reclaim",
            {
                "name": "a",
                "expected_checkout": "/repo/.worktrees/a",
                "require_missing_checkout": True,
            },
        )
    ]


@pytest.mark.asyncio
async def test_the_thread_relay_runs_on_the_loop_and_refuses_a_call_made_on_it():
    seen: list = []

    async def _call(op, args, timeout):
        seen.append((op, threading.current_thread() is threading.main_thread()))
        return {"ok": True, "value": []}

    loop = asyncio.get_running_loop()
    relay = service_manager.thread_relay(_call, loop)
    assert await loop.run_in_executor(None, relay, "active_names", {}) == {
        "ok": True,
        "value": [],
    }
    assert seen == [("active_names", True)]
    with pytest.raises(runtime.rt.PodError):
        relay("active_names", {})


@pytest.mark.asyncio
async def test_a_backend_pod_start_or_stop_is_refused(monkeypatch):
    from kiro_crew.apps.builtins.dev_fleet import live, worktree_ops

    monkeypatch.setattr(live, "running_in_backend", lambda: True)
    for result in (
        await worktree_ops._pod_up("a"),
        await worktree_ops._pod_restart("a"),
        await worktree_ops._pod_down("a"),
    ):
        assert result["ok"] is False and result["code"] == "wrong_process"


def _fake_gateway(relay_status: int, relay_body: Any) -> web.Application:
    async def _exchange(request: web.Request):
        return web.json_response({"token": "t1"})

    async def _relay(request: web.Request):
        assert request.query.get("token") == "t1"
        return web.json_response(relay_body, status=relay_status)

    app = web.Application()
    app.router.add_post("/api/apps/dev-fleet/token", _exchange)
    app.router.add_post(pointer_broker.POD_RELAY_ROUTE, _relay)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, body, expected",
    [
        (200, {"ok": True, "value": ["a"]}, {"ok": True, "value": ["a"]}),
        (
            200,
            {"ok": False, "error_type": "absent", "error": "none"},
            {"ok": False, "error_type": "absent", "error": "none"},
        ),
        # A route refusal is never the service manager's answer, whatever it carries.
        (404, {"ok": False, "error_type": "absent", "code": "app_not_enabled"}, "relay"),
        (200, {"ok": False, "error_type": "made-up"}, "relay"),
        (200, ["not", "an", "object"], "relay"),
    ],
)
async def test_the_broker_reads_only_the_gateways_own_answer(status, body, expected):
    client = TestClient(TestServer(_fake_gateway(status, body)))
    await client.start_server()
    broker = pointer_broker.GatewayPointerBroker(
        origin=f"http://127.0.0.1:{client.server.port}", app_secret="s"
    )
    try:
        answer = await broker.pod_relay("active_names", {}, 5)
    finally:
        await broker.aclose()
        await client.close()
    if expected == "relay":
        assert answer["ok"] is False and answer["error_type"] == "relay"
    else:
        assert answer == expected


# --- the gateway side ---------------------------------------------------------


@pytest.mark.parametrize(
    "op, args",
    [
        ("start", {"name": "a"}),
        ("unit_state", {"name": "../a"}),
        ("unit_state", {}),
        ("reclaim", {"name": "a", "expected_checkout": "rel", "require_missing_checkout": False}),
        ("reclaim", {"name": "a", "expected_checkout": "/x", "require_missing_checkout": "no"}),
        ("recent_journal", {"name": "a", "lines": 0}),
        ("show_units", {"names": ["a"], "props": ["Id; rm"]}),
        ("show_units", {"names": [], "props": ["Id"]}),
        ("show_units", {"names": ["a"], "props": ["ExecStart"]}),
        ("active_names", "not-an-object"),
        (None, {}),
    ],
)
def test_the_gateway_admits_only_the_listed_calls(op, args):
    with pytest.raises(service_manager.RelayRefused):
        service_manager.run_relayed(op, args, object())


def test_the_gateway_answers_the_runtime_error_by_its_kind(monkeypatch):
    def _absent():
        raise runtime.rt.PodBackendAbsent("no manager")

    monkeypatch.setattr(runtime.rt, "require_backend", _absent)
    assert service_manager.run_relayed("require_backend", {}, object()) == {
        "ok": False,
        "error_type": "absent",
        "error": "no manager",
    }


def test_a_process_with_a_relay_installed_does_not_serve_one():
    service_manager.install_relay(_answering({"ok": True, "value": []}))
    with pytest.raises(service_manager.RelayRefused):
        service_manager.run_relayed("active_names", {}, object())


class _NullSel:
    def log_api_access(self, **kwargs):
        pass


def _make_app(principal_app: str) -> web.Application:
    @web.middleware
    async def _stamp(request: web.Request, handler):
        request["app"] = principal_app
        request["user"] = "owner"
        return await handler(request)

    app = web.Application(middlewares=[_stamp])

    class _State:
        owner_id = "owner"

    app["state"] = _State()
    gateway_routes.register_routes(app)
    return app


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setattr(gateway_routes, "is_app_enabled", lambda name: name == "dev-fleet")
    monkeypatch.setattr(gateway_routes, "sel", lambda: _NullSel())
    monkeypatch.setattr(runtime, "_load_cfg", lambda: object())
    monkeypatch.setattr(runtime.rt, "active_names", lambda cfg: {"a"})


async def _post(principal_app: str, path: str, body: dict) -> tuple[int, dict]:
    client = TestClient(TestServer(_make_app(principal_app)))
    await client.start_server()
    try:
        resp = await client.post(path, json=body)
        return resp.status, await resp.json()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_the_relay_route_answers_dev_fleets_own_token(gateway):
    status, body = await _post(
        "dev-fleet", "/api/apps/dev-fleet/pod-relay", {"op": "active_names", "args": {}}
    )
    assert status == 200 and body == {"ok": True, "value": ["a"]}


@pytest.fixture
def fleet_record(monkeypatch, tmp_path):
    """The gateway's own worktree record for pod name ``a``."""
    own = tmp_path / "repo" / ".worktrees" / "a"
    own.mkdir(parents=True)

    async def _discovered():
        return None

    async def _retained(name):
        return (str(own), None) if name == "a" else (None, f"worktree not found: {name}")

    monkeypatch.setattr(gateway_routes.repository, "ensure_main_repo_discovered", _discovered)
    monkeypatch.setattr(gateway_routes.repository, "_find_retained_worktree_path", _retained)
    return own


@pytest.mark.asyncio
async def test_a_teardown_of_another_checkout_is_refused(
    gateway, fleet_record, monkeypatch, tmp_path
):
    """The caller's path is a selector: another repository's pinned checkout buys nothing."""

    def _no_reclaim(*args, **kwargs):
        raise AssertionError("tore down a pod that is not this fleet's")

    monkeypatch.setattr(service_manager, "reclaim", _no_reclaim)
    other = tmp_path / "other-repo" / ".worktrees" / "a"
    other.mkdir(parents=True)
    status, body = await _post(
        "dev-fleet",
        "/api/apps/dev-fleet/pod-relay",
        {
            "op": "reclaim",
            "args": {
                "name": "a",
                "expected_checkout": str(other),
                "require_missing_checkout": False,
            },
        },
    )
    assert status == 403 and body["code"] == "not_this_fleets_worktree"


@pytest.mark.asyncio
async def test_a_teardown_of_this_fleets_checkout_runs(gateway, fleet_record, monkeypatch):
    calls: list = []

    def _reclaim(cfg, name, checkout, *, require_missing_checkout=False):
        calls.append((name, checkout, require_missing_checkout))
        return "reclaimed", ""

    monkeypatch.setattr(service_manager, "reclaim", _reclaim)
    status, body = await _post(
        "dev-fleet",
        "/api/apps/dev-fleet/pod-relay",
        {
            "op": "reclaim",
            "args": {
                "name": "a",
                "expected_checkout": str(fleet_record),
                "require_missing_checkout": True,
            },
        },
    )
    assert status == 200 and body == {"ok": True, "value": ["reclaimed", ""]}
    assert calls == [("a", str(fleet_record), True)]


@pytest.mark.asyncio
async def test_a_teardown_runs_against_the_gateways_record_not_the_callers_path(
    gateway, fleet_record, monkeypatch, tmp_path
):
    """A link that resolves to the record at the check could be retargeted before the
    teardown; the teardown names the record's own path, so the link is never read again."""
    link = tmp_path / "link"
    try:
        link.symlink_to(fleet_record, target_is_directory=True)
    except OSError as exc:  # an unelevated Windows account may not make links
        pytest.skip(f"this account cannot create a directory link: {exc}")
    calls: list = []

    def _reclaim(cfg, name, checkout, *, require_missing_checkout=False):
        calls.append(checkout)
        return "reclaimed", ""

    monkeypatch.setattr(service_manager, "reclaim", _reclaim)
    status, _ = await _post(
        "dev-fleet",
        "/api/apps/dev-fleet/pod-relay",
        {
            "op": "reclaim",
            "args": {
                "name": "a",
                "expected_checkout": str(link),
                "require_missing_checkout": False,
            },
        },
    )
    assert status == 200 and calls == [str(fleet_record)]


def test_orphan_and_health_reads_are_relayed(monkeypatch):
    def _boom(*args):
        raise AssertionError("ran in the sandboxed backend")

    monkeypatch.setattr(runtime.rt, "orphan_homes", _boom)
    monkeypatch.setattr(runtime.rt, "health", _boom)
    calls: list = []
    service_manager.install_relay(_answering({"ok": True, "value": ["x"]}, calls))
    assert service_manager.orphan_homes(object()) == ["x"]
    service_manager.install_relay(_answering({"ok": True, "value": 200}, calls))
    assert service_manager.health(object(), "a", 7100, 2) == 200
    assert calls == [("orphan_homes", {}), ("health", {"name": "a", "port": 7100, "timeout": 2})]


@pytest.mark.parametrize(
    "args", [{"name": "a", "port": 0, "timeout": 2}, {"name": "a", "port": 80, "timeout": 60}]
)
def test_a_health_read_is_bounded(args):
    with pytest.raises(service_manager.RelayRefused):
        service_manager.run_relayed("health", args, object())


# --- the gateway's own service state, read in the backend ----------------------


@pytest.mark.asyncio
async def test_the_backend_reads_the_gateways_service_state_from_the_gateway(monkeypatch):
    from kiro_crew.apps.builtins.dev_fleet import live

    async def _no_local_probe(*args):
        raise AssertionError("probed the service manager in the sandboxed backend")

    monkeypatch.setattr(live, "_gateway_service_active", _no_local_probe)
    monkeypatch.setattr(live, "_gateway_service_reason", _no_local_probe)
    monkeypatch.setattr(live, "_cached_gateway_start_id", _no_local_probe)
    asked: list[bool] = []

    async def _facts(fresh):
        asked.append(fresh)
        return {"manager": "systemd", "active": True, "start_id": "123", "reason": None}

    service_manager.install_gateway_facts(_facts)
    try:
        assert await service_manager.gateway_service_active() is True
        assert await service_manager.gateway_service_reason() is None
        assert await service_manager.gateway_start_id() == "123"
    finally:
        service_manager.install_gateway_facts(None)
    assert asked == [False, False, True], "the restart handshake reads a fresh identity"


@pytest.mark.asyncio
async def test_an_unreadable_gateway_is_not_a_drivable_service():
    async def _down(fresh):
        raise RuntimeError("gateway gone")

    service_manager.install_gateway_facts(_down)
    try:
        assert await service_manager.gateway_service_active() is False
        assert await service_manager.gateway_service_reason()
        assert await service_manager.gateway_start_id() is None
    finally:
        service_manager.install_gateway_facts(None)


# --- the gateway's own unit calls keep the user service manager ----------------


@pytest.mark.asyncio
async def test_the_gateways_own_unit_calls_keep_the_service_manager():
    from kiro_crew.service import gateway_backends

    seen: list[tuple[list[str], dict]] = []

    async def _run(cmd, **kwargs):
        seen.append((cmd, kwargs))
        return 0, "", ""

    systemd = gateway_backends.backend(
        _run,
        unit=lambda: "kirocrew.service",
        label=lambda: "x",
        platform="linux",
        which=lambda name: "/usr/bin/systemctl",
        dropin_path=lambda: Path("/nonexistent"),
        dropin_content=lambda a, b: "",
    )
    assert systemd is not None
    await systemd.active()
    await systemd.restart_detached()
    assert seen and all(kw.get("keep_session_services") is True for _cmd, kw in seen)


@pytest.mark.asyncio
async def test_the_relay_route_refuses_another_apps_token(gateway):
    status, _ = await _post(
        "other-app", "/api/apps/dev-fleet/pod-relay", {"op": "active_names", "args": {}}
    )
    assert status in (401, 403)


@pytest.mark.asyncio
async def test_the_relay_route_refuses_a_start(gateway):
    status, body = await _post(
        "dev-fleet", "/api/apps/dev-fleet/pod-relay", {"op": "up", "args": {"name": "a"}}
    )
    assert status == 400 and body["code"] == "not_relayable"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["pod-up", "pod-restart", "pod-down"])
async def test_the_page_pod_buttons_refuse_an_app_token(gateway, route):
    status, _ = await _post("dev-fleet", f"/api/apps/dev-fleet/{route}", {"name": "a"})
    assert status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route, action",
    [("pod-up", "_pod_up"), ("pod-restart", "_pod_restart"), ("pod-down", "_pod_down")],
)
async def test_the_page_pod_buttons_run_the_pod_verb_for_the_owner(
    gateway, monkeypatch, route, action
):
    from kiro_crew.apps.builtins.dev_fleet import worktree_ops

    async def _granted():
        return None

    async def _run_op(op):
        return await op()

    calls: list[str] = []

    async def _verb(name):
        calls.append(name)
        # A start's handle carries the pod's dashboard token; the page's answer must not.
        return {"ok": True, "error": None, "token": "T", "link_ttl_secs": 300, "port": 7100}

    monkeypatch.setattr(agent_pod_api, "enabled_refusal", _granted)
    monkeypatch.setattr(agent_pod_api, "_run_op", _run_op)
    monkeypatch.setattr(worktree_ops, action, _verb)
    status, body = await _post("", f"/api/apps/dev-fleet/{route}", {"name": "a"})
    assert status == 200 and body == {"ok": True, "error": None, "port": 7100}
    assert calls == ["a"]


@pytest.mark.asyncio
async def test_the_page_pod_buttons_need_the_host_exec_grant(gateway, monkeypatch):
    async def _refused():
        return web.json_response({"ok": False, "code": "app_not_enabled"}, status=403)

    monkeypatch.setattr(agent_pod_api, "enabled_refusal", _refused)
    status, body = await _post("", "/api/apps/dev-fleet/pod-up", {"name": "a"})
    assert status == 403 and body["code"] == "app_not_enabled"
