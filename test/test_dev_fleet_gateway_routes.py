"""Dev Fleet's in-gateway routes, and its backend's client of core's live-target routes.

Why the pointer stays out of the backend, in one paragraph: ``live_target.json``
decides which checkout the gateway ``execve``s into next, so it is bind-masked from
every sandboxed process. Dev Fleet's backend is one, and its ``npm ci`` / build
children share its namespace (a nested sandbox is denied by design) — a carve-out for
the backend was a carve-out for any worktree's lifecycle script. So the pointer stays
masked, the cutover is core's owner-only ``POST /api/gateway/live-target/cutover``,
and the backend reads pointer state through core's ``GET /api/gateway/live-target``
and holds removal leases through its lease route, with its App Kit token.

These tests pin the copy's side of that boundary: the in-gateway namespace serves only
the pod token, the release worktree, the pod buttons and the backend's pod relay, each
behind its own gate; the backend never serves a pointer route, its client speaks the
core routes, the gateway's lease registry is the one those routes hold, and a broker
outage is a loud refusal on the destructive paths rather than a silent "nothing is
live". The core routes themselves are pinned by ``test_gateway_cutover_routes.py``,
and the removal leases by ``test_dev_fleet_gateway_removal_leases.py``.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dev_fleet_host_fixtures import audit_rows_fixture  # noqa: F401 - fixture

from kiro_crew.apps.builtins import BUILTIN_NAMES
from kiro_crew.apps.builtins.dev_fleet import gateway_routes, live, pointer_broker, server
from kiro_crew.testing.wait import await_until

#: The copy's tree: ``app.json``, ``skills/`` and the modules, side by side.
_COPY = Path(live.__file__).parent


class TestRegistration:
    def test_the_hook_routes_carry_every_gateway_route(self) -> None:
        """``backend.hooks.routes`` is what mounts these routes in the gateway; the hook
        composes the agent pod routes with these gateway routes, so what is pinned is
        that the hook hands the registry every gateway route, made relative."""
        from kiro_crew.apps.builtins.dev_fleet import gateway_hooks

        assert "dev_fleet" in BUILTIN_NAMES
        manifest = json.loads((_COPY / "app.json").read_text("utf-8"))
        assert manifest["backend"]["hooks"]["routes"] == "gateway_hooks:register_routes"
        mounted = {
            (r.method, "/api/apps/dev-fleet" + r.path) for r in gateway_hooks.register_routes(None)
        }
        direct = web.Application()
        gateway_routes.register_routes(direct)
        expected = {
            (r.method, r.resource.canonical) for r in direct.router.routes() if r.method != "HEAD"
        }
        assert expected <= mounted, sorted(expected - mounted)

    def test_register_routes_mounts_exactly_these(self) -> None:
        """No cutover, restart, pointer read or lease of its own: those are core's.
        The pod buttons and the backend's pod relay run here because a pod is a user
        service the sandboxed backend cannot reach."""
        app = web.Application()
        gateway_routes.register_routes(app)
        mounted = sorted(
            (r.method, r.resource.canonical) for r in app.router.routes() if r.method != "HEAD"
        )
        assert mounted == [
            ("POST", "/api/apps/dev-fleet/create-release-worktree"),
            ("POST", "/api/apps/dev-fleet/pod-down"),
            ("POST", "/api/apps/dev-fleet/pod-relay"),
            ("POST", "/api/apps/dev-fleet/pod-restart"),
            ("POST", "/api/apps/dev-fleet/pod-token"),
            ("POST", "/api/apps/dev-fleet/pod-up"),
        ]

    @pytest.mark.asyncio
    async def test_the_startup_hook_makes_sure_the_record_exists(self, monkeypatch) -> None:
        """``backend.hooks.on_startup`` runs the pod trust baseline, so a first write that
        did not land is tried again before a pod start can read the record. The hook
        builds the gateway's thread pool first (stubbed here, so the test leaves no
        worker thread behind for a later fork)."""
        from kiro_crew.apps.builtins.dev_fleet import gateway_hooks, pod_trust, thread_pool

        manifest = json.loads((_COPY / "app.json").read_text("utf-8"))
        assert manifest["backend"]["hooks"]["on_startup"] == "gateway_hooks:on_startup"
        calls: list[str] = []

        async def _baseline() -> None:
            calls.append("baseline")

        monkeypatch.setattr(thread_pool, "start_blocking_executor", lambda: calls.append("pool"))
        monkeypatch.setattr(pod_trust, "ensure_baseline", _baseline)
        assert await gateway_hooks.on_startup(None) is None
        assert calls == ["pool", "baseline"]

    def test_the_app_keeps_no_lease_registry_of_its_own(self) -> None:
        """An agent's pod start runs in the gateway and must see the leases the backend
        takes on core's lease route, so the registry is that route's own and the copy
        holds none: the start reserves through the App Kit context instead.

        The holder's side of a lease is core's own ``gateway_cutover.leases`` here, an
        owner of the ``live`` facade, so a registry name ``live`` serves is that module's
        object; what is pinned is that no module of the copy binds one of its own, and
        that the acquisition is not reachable through the facade at all.
        """
        from kiro_crew.gateway_cutover import leases as gateway_leases

        names = {"_REMOVAL_LEASES", "_POD_STARTS", "acquire_removal_lease"}
        bound = []
        for path in sorted(_COPY.rglob("*.py")):
            tree = ast.parse(path.read_text("utf-8"), filename=str(path))
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    targets = {node.name}
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    nodes = node.targets if isinstance(node, ast.Assign) else [node.target]
                    targets = {t.id for t in nodes if isinstance(t, ast.Name)}
                else:
                    continue
                bound += [f"{path.relative_to(_COPY)}:{n}" for n in sorted(targets & names)]
        assert bound == []
        assert live._REMOVAL_LEASES is gateway_leases._REMOVAL_LEASES
        assert live._POD_STARTS is gateway_leases._POD_STARTS
        assert not hasattr(live, "acquire_removal_lease")

    def test_the_backend_no_longer_serves_the_pointer_routes(self) -> None:
        """The sandboxed backend must not carry a route that touches the pointer."""
        paths = {r.resource.canonical for r in server.create_app().router.routes()}
        assert "/api/make-live" not in paths
        assert "/api/restart-gateway" not in paths
        assert not hasattr(server.http_api, "api_dev_fleet_make_live")
        assert not hasattr(server.http_api, "api_dev_fleet_restart_gateway")


# --- a gateway stand-in: the token middleware's contract, not its implementation ---


#: The one Security Event Log row mounting the routes leaves on a fresh data home: the
#: empty pod-trust baseline, written through the app's sealed record.
_BASELINE_WRITE = ("app:dev-fleet", "dev-fleet.sealed_record.write", "allowed")


def _make_app(*, principal_app: str | None, user: str = "owner", owner_id: str = "owner"):
    """An aiohttp app with the routes mounted and ``request['app']`` / ``request['user']``
    pre-stamped the way ``token_auth_middleware`` does: ``""`` for a dashboard user,
    the app name for an app token, ABSENT when unauthenticated. Mounting them writes the
    pod-trust baseline (:data:`_BASELINE_WRITE`)."""

    @web.middleware
    async def _stamp(request: web.Request, handler):
        if principal_app is not None:
            request["app"] = principal_app
            request["user"] = user
        return await handler(request)

    app = web.Application(middlewares=[_stamp])

    class _State:
        pass

    state = _State()
    state.owner_id = owner_id  # type: ignore[attr-defined]
    app["state"] = state
    gateway_routes.register_routes(app)
    return app


@pytest.fixture
def enabled(monkeypatch):
    """The app is on, read through the context's own ``lifecycle`` for its own name."""
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda name: name == "dev-fleet")


@pytest.fixture
def recorded(monkeypatch, audit_rows):
    """Record the repository discovery and keep the audit rows off the real log."""
    calls: dict[str, Any] = {}

    async def _ensure():
        calls["discovered"] = True

    monkeypatch.setattr(gateway_routes.repository, "ensure_main_repo_discovered", _ensure)
    return calls


async def _client(app) -> TestClient:
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


class TestADisabledApp:
    @pytest.mark.asyncio
    async def test_disabled_app_has_no_routes(self, recorded, audit_rows, monkeypatch) -> None:
        """A disabled app answers 404 on every gateway route — and each such answer is a
        refused access, so it leaves the same SEL record every other denial here does
        (an authenticated caller probing a disabled app is exactly what an audit reads)."""
        monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda name: False)
        rows = audit_rows
        client = await _client(_make_app(principal_app=""))
        try:
            r = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert r.status == 404 and (await r.json())["code"] == "app_not_enabled"
            r = await client.post("/api/apps/dev-fleet/create-release-worktree")
            assert r.status == 404
        finally:
            await client.close()
        assert [(r["operation"], r["outcome"], r["resources"]) for r in rows] == [
            (*_BASELINE_WRITE[1:], "dev-fleet.record.json bytes=2"),
            (
                "dev-fleet.dev_fleet_gateway_route_disabled",
                "denied",
                "/api/apps/dev-fleet/pod-token",
            ),
            (
                "dev-fleet.dev_fleet_gateway_route_disabled",
                "denied",
                "/api/apps/dev-fleet/create-release-worktree",
            ),
        ]
        assert {(r["caller"], r["source"]) for r in rows} == {("app:dev-fleet", "app")}
        assert "discovered" not in recorded


class TestThePodTokenRoute:
    """``POST pod-token`` mints through the gateway's ``ctx.pods``, for the machine
    owner only.

    The backend's app token is readable by its build children, so the app's owner gate
    refuses every app token; the seam gates the request again and mints for the host
    owner alone, so a Shared Crew member who is not the host owner is refused as well.
    """

    @pytest.fixture
    def minted(self, monkeypatch, enabled, recorded):
        from kiro_crew.apps.builtins.dev_fleet import worktree_ops

        calls: list[str] = []

        async def _pod_token(name, request):
            calls.append(name)
            return {"ok": True, "token": "SECRET", "url": "http://127.0.0.1:9/?token=SECRET"}

        monkeypatch.setattr(worktree_ops, "_pod_token", _pod_token)
        return calls

    @pytest.mark.asyncio
    async def test_owner_human_gets_the_token(self, minted, recorded) -> None:
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status == 200
            body = await resp.json()
            assert body["ok"] is True and body["url"].endswith("?token=SECRET")
            assert minted == ["feat"]
            assert recorded["discovered"] is True, "the gateway must discover the repo first"
        finally:
            await client.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("principal", ["dev-fleet", "md-notebook"])
    async def test_any_app_token_is_refused(self, minted, principal) -> None:
        client = await _client(_make_app(principal_app=principal))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status == 403
            assert minted == []
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_a_non_owner_human_is_refused(self, minted) -> None:
        client = await _client(_make_app(principal_app="", user="guest", owner_id="owner"))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status in (401, 403)
            assert minted == []
        finally:
            await client.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["", "a\x00b", 7, "x" * 201])
    async def test_a_malformed_name_is_refused_before_the_mint(self, minted, bad) -> None:
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": bad})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_name"
            assert minted == []
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_the_audit_row_never_carries_the_token(self, minted, audit_rows) -> None:
        rows = audit_rows
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status == 200
        finally:
            await client.close()
        assert [(r["caller"], r["operation"], r["outcome"]) for r in rows] == [
            _BASELINE_WRITE,
            ("app:dev-fleet", "dev-fleet.dev_fleet_pod_token", "success"),
        ]
        assert "SECRET" not in json.dumps(rows)

    @pytest.mark.asyncio
    async def test_an_unconfigured_checkout_is_a_409(self, enabled, recorded, monkeypatch) -> None:
        from kiro_crew.apps.builtins.dev_fleet import worktree_ops

        async def _raise(name, request):
            raise gateway_routes.repository.RepoNotConfigured("no checkout configured")

        monkeypatch.setattr(worktree_ops, "_pod_token", _raise)
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status == 409
            assert (await resp.json())["code"] == "repo_not_configured"
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_pod_token_refuses_a_shared_crew_member(
        self, enabled, recorded, monkeypatch, tmp_path
    ) -> None:
        """A member the app's owner gate lets in is still no host owner: the real seam
        refuses with no pod config read and nothing minted."""
        from unittest.mock import AsyncMock

        from kiro_crew.apps import pods_sdk
        from kiro_crew.apps.builtins.dev_fleet import repository, worktree_ops
        from kiro_crew.pod import runtime as rt
        from kiro_crew.pod.config import PodConfig
        from kiro_crew.shared_crew import teammate_access

        reached: list[str] = []

        def _never(*_a: Any, **_k: Any) -> Any:
            reached.append("mint")
            raise AssertionError("the seam reached the mint")

        monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda _r: True)
        monkeypatch.setattr(pods_sdk, "grant_refusal", lambda _app: "")
        monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
        monkeypatch.setattr(
            repository, "_find_worktree", AsyncMock(return_value=({"path": str(tmp_path)}, None))
        )
        monkeypatch.setattr(PodConfig, "load", _never)
        monkeypatch.setattr(rt, "mint_token", _never)
        client = await _client(_make_app(principal_app="", user="member", owner_id="owner"))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status == 403
            body = await resp.json()
            assert body["ok"] is False and body["code"] == "not_owner"
            assert "token" not in body
        finally:
            await client.close()
        assert reached == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("code", "status"),
        [
            ("not_declared", 403),
            ("not_approved", 403),
            ("not_enabled", 403),
            ("invalid_argument", 400),
            ("checkout_mismatch", 409),
            ("no_request", 403),
            ("app_token", 403),
            ("not_owner", 403),
            ("ownership_unproven", 409),
            ("pod_failed", 409),
        ],
    )
    async def test_each_mint_refusal_answers_its_code_and_status(
        self, enabled, recorded, monkeypatch, tmp_path, code, status
    ) -> None:
        """The seam's code reaches the page as it is, with the status ``pods_seam`` gives."""
        from unittest.mock import AsyncMock

        from kiro_crew.apps.builtins.dev_fleet import pods_seam, repository, worktree_ops
        from kiro_crew.apps.pods_sdk import AppPodFailed, AppPodRefused

        error = AppPodFailed("no answer") if code == "pod_failed" else AppPodRefused(code)

        class _Seam:
            Refused, Failed = AppPodRefused, AppPodFailed

            async def mint_token(self, name, *, expected_checkout, request):
                raise error

        monkeypatch.setattr(pods_seam, "seam", lambda: _Seam())
        monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
        monkeypatch.setattr(
            repository, "_find_worktree", AsyncMock(return_value=({"path": str(tmp_path)}, None))
        )
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-token", json={"name": "feat"})
            assert resp.status == status
            assert await resp.json() == {
                "ok": False,
                "code": code,
                "error": pods_seam.failure(error)["error"],
            }
        finally:
            await client.close()


#: Each fleet-row pod button, and the operation its owner-gate denial is audited under.
_POD_BUTTONS = {
    "up": "dev_fleet_page_pod_up",
    "restart": "dev_fleet_page_pod_restart",
    "down": "dev_fleet_page_pod_down",
}
_RELAY = "/api/apps/dev-fleet/pod-relay"
#: A call the relay carries: the backend's pod listing.
_READ = {"args": ["ls", "--json"], "timeout": 30}


@pytest.fixture
def owner_denials(monkeypatch) -> list[dict]:
    """Every row the host's owner gate (``require_owner_dashboard_request``) writes."""
    rows: list[dict] = []

    class _Log:
        def log_api_access(self, **kw: object) -> None:
            rows.append(kw)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Log())
    return rows


def _gate_rows(rows: list[dict]) -> list[dict]:
    """The owner gate's own denials among *rows*."""
    return [r for r in rows if r.get("resources") == "non_owner_block"]


class TestThePodButtonsAndTheRelayAreGated:
    """The fleet row's Up, Restart and Down (``pod-up``, ``pod-restart``, ``pod-down``)
    run a checkout's code outside the sandbox, so each is the dashboard owner's alone:
    every app token is refused, Dev Fleet's own included, because that token is readable
    by every build child in the backend's namespace; and with the owner's enable gone
    (the host-exec grant a disable removes) none runs, for anyone. ``pod-relay`` runs
    only the backend's pod reads and pinned stops (``pod_cli.relayable``), so Dev
    Fleet's own token may call it beside the owner; another app's may not, and a call
    it does not carry is a 400 with nothing run. Every request meets the host's real
    owner gate and enable reads, through the context the suite binds."""

    @pytest.fixture
    def verbs(self, monkeypatch, recorded) -> list[tuple[str, dict[str, Any]]]:
        """The owner's enable stands, and each button's verb records the call it got."""
        from kiro_crew.apps.builtins.dev_fleet import agent_pod_api

        monkeypatch.setattr(
            "kiro_crew.apps.host_exec_grants.host_exec_granted", lambda name: name == "dev-fleet"
        )
        calls: list[tuple[str, dict[str, Any]]] = []
        # The page's Restart has a verb of its own: the agent tool's refuses on Windows.
        responses = {
            "up": "pod_up_response",
            "restart": "page_pod_restart_response",
            "down": "pod_down_response",
        }
        for verb, attr in responses.items():

            async def _respond(body: dict[str, Any], verb: str = verb) -> web.Response:
                calls.append((verb, body))
                return web.json_response({"ok": True})

            monkeypatch.setattr(agent_pod_api, attr, _respond)
        return calls

    @pytest.fixture
    def spawned(self, monkeypatch, enabled, recorded) -> list[tuple[list[str], int]]:
        """The app is on, and the relay's pod CLI call records what it would run."""
        from kiro_crew.apps.builtins.dev_fleet import pod_cli

        calls: list[tuple[list[str], int]] = []

        async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
            calls.append((args, timeout))
            return 0, "[]", ""

        monkeypatch.setattr(pod_cli, "spawn_here", _here)
        return calls

    @staticmethod
    async def _post(path: str, body: dict[str, Any], **app: Any) -> tuple[int, dict[str, Any]]:
        client = await _client(_make_app(**app))
        try:
            resp = await client.post(path, json=body)
            return resp.status, await resp.json()
        finally:
            await client.close()

    async def _press(self, verb: str, **app: Any) -> tuple[int, dict[str, Any]]:
        return await self._post(f"/api/apps/dev-fleet/pod-{verb}", {"name": "wt-a"}, **app)

    # -- the pod buttons --

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", list(_POD_BUTTONS))
    async def test_the_owner_presses_each_pod_button(self, verbs, owner_denials, verb) -> None:
        status, body = await self._press(verb, principal_app="")
        assert (status, body) == (200, {"ok": True})
        assert verbs == [(verb, {"worktree": "wt-a"})]
        assert _gate_rows(owner_denials) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", list(_POD_BUTTONS))
    async def test_a_non_owner_is_refused_each_pod_button(self, verbs, owner_denials, verb) -> None:
        status, _body = await self._press(verb, principal_app="", user="guest", owner_id="owner")
        assert status in (401, 403)
        assert verbs == []
        assert [(r["operation"], r["outcome"]) for r in _gate_rows(owner_denials)] == [
            (f"dev-fleet.{_POD_BUTTONS[verb]}", "denied")
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", list(_POD_BUTTONS))
    @pytest.mark.parametrize("principal", ["dev-fleet", "md-notebook"])
    async def test_every_app_token_is_refused_each_pod_button(
        self, verbs, owner_denials, verb, principal
    ) -> None:
        """Dev Fleet's own token as much as another app's, told the actual reason."""
        status, body = await self._press(verb, principal_app=principal)
        assert (status, body["code"]) == (403, "forbidden")
        assert body["error"] == gateway_routes._APP_TOKEN_REFUSAL
        assert verbs == []
        assert [(r["operation"], r["app"]) for r in _gate_rows(owner_denials)] == [
            (f"dev-fleet.{_POD_BUTTONS[verb]}", principal)
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", list(_POD_BUTTONS))
    @pytest.mark.parametrize("principal", ["", "dev-fleet"])
    async def test_a_disabled_app_refuses_each_pod_button(
        self, verbs, owner_denials, monkeypatch, verb, principal
    ) -> None:
        """No grant, no pod: refused for the owner too, before the owner gate is asked."""
        monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda name: False)
        status, body = await self._press(verb, principal_app=principal)
        assert (status, body["code"]) == (403, "app_not_enabled")
        assert verbs == []
        assert _gate_rows(owner_denials) == []

    # -- the backend's pod relay --

    @pytest.mark.asyncio
    async def test_the_relay_admits_dev_fleets_own_token(self, spawned, owner_denials) -> None:
        """Its own token never meets the owner gate: nothing it relays starts a pod."""
        status, body = await self._post(_RELAY, _READ, principal_app="dev-fleet")
        assert (status, body) == (200, {"rc": 0, "stdout": "[]", "stderr": ""})
        assert spawned == [(["ls", "--json"], 30)]
        assert _gate_rows(owner_denials) == []

    @pytest.mark.asyncio
    async def test_the_relay_admits_the_owner(self, spawned, owner_denials) -> None:
        status, body = await self._post(_RELAY, _READ, principal_app="")
        assert (status, body["rc"]) == (200, 0)
        assert spawned == [(["ls", "--json"], 30)]
        assert _gate_rows(owner_denials) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("principal", "user"), [("md-notebook", "owner"), ("", "guest")], ids=["app", "human"]
    )
    async def test_the_relay_refuses_another_apps_token_and_a_non_owner(
        self, spawned, owner_denials, principal, user
    ) -> None:
        status, _body = await self._post(_RELAY, _READ, principal_app=principal, user=user)
        assert status in ((403,) if principal else (401, 403))
        assert spawned == []
        assert [(r["operation"], r["app"]) for r in _gate_rows(owner_denials)] == [
            ("dev-fleet.dev_fleet_pod_relay", principal)
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("principal", ["dev-fleet", ""])
    @pytest.mark.parametrize(
        ("args", "timeout"),
        [
            (["up", "wt-a", "--json"], 60),
            (["restart", "wt-a", "--json"], 60),
            (["token", "wt-a"], 30),
            (["down", "wt-a", "--json"], 60),
            (["ls", "--json"], 0),
        ],
        ids=["up", "restart", "token", "unpinned-down", "no-timeout"],
    )
    async def test_a_call_the_relay_does_not_carry_is_a_400_with_nothing_run(
        self, spawned, principal, args, timeout
    ) -> None:
        status, body = await self._post(
            _RELAY, {"args": args, "timeout": timeout}, principal_app=principal
        )
        assert (status, body["code"]) == (400, "not_relayable")
        assert spawned == []

    @pytest.mark.asyncio
    async def test_a_disabled_app_has_no_relay(self, spawned, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda name: False)
        status, body = await self._post(_RELAY, _READ, principal_app="dev-fleet")
        assert (status, body["code"]) == (404, "app_not_enabled")
        assert spawned == []


#: A ``service`` object as Kiro Crew's ``GET /api/gateway/live-target`` answers it.
_SERVICE = {
    "manager": "systemd",
    "active": True,
    "start_id": "123456789",
    "reason": None,
    "manual_restart_command": "kirocrew restart",
}
_PARSED_SERVICE = live.GatewayService(
    manager="systemd",
    active=True,
    start_id="123456789",
    reason=None,
    manual_restart_command="kirocrew restart",
)


class TestTheBackendClient:
    """``GatewayPointerBroker`` against a fake gateway: token exchange, caching,
    re-exchange on a refused token, and loud failure."""

    @staticmethod
    def _fake_gateway(*, tokens: list[str], refuse_first_get: bool = False):
        seen: dict[str, Any] = {"exchanges": 0, "gets": []}

        async def token(request: web.Request):
            seen["exchanges"] += 1
            if request.headers.get("X-App-Secret") != "s3cret":
                return web.json_response({"error": "invalid secret"}, status=403)
            return web.json_response({"token": tokens[min(seen["exchanges"] - 1, len(tokens) - 1)]})

        async def state(request: web.Request):
            seen["gets"].append(dict(request.query))
            if refuse_first_get and len(seen["gets"]) == 1:
                return web.json_response({"error": "expired"}, status=401)
            if request.query.get("token") not in tokens:
                return web.json_response({"error": "bad"}, status=403)
            return web.json_response(
                {
                    "ok": True,
                    "live": "/wt/live",
                    "staged": None,
                    "staged_cancel_available": False,
                    "service": _SERVICE,
                }
            )

        app = web.Application()
        app.router.add_post("/api/apps/dev-fleet/token", token)
        app.router.add_get(pointer_broker.POINTER_ROUTE, state)
        return app, seen

    @pytest.mark.asyncio
    async def test_exchanges_once_and_caches(self) -> None:
        app, seen = self._fake_gateway(tokens=["t1"])
        client = await _client(app)
        try:
            broker = pointer_broker.GatewayPointerBroker(
                origin=f"http://127.0.0.1:{client.server.port}", app_secret="s3cret"
            )
            first = await broker(False)
            second = await broker(False)
            expected = live.PointerState("/wt/live", None, False, service=_PARSED_SERVICE)
            assert first == second == expected
            assert seen["exchanges"] == 1
            assert len(seen["gets"]) == 1, "the second read must come from the cache"
            fresh = await broker(True)
            assert fresh.live == "/wt/live"
            assert seen["gets"][-1].get("fresh") == "1"
            await broker.aclose()
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_reexchanges_once_when_the_token_is_refused(self) -> None:
        app, seen = self._fake_gateway(tokens=["t1", "t2"], refuse_first_get=True)
        client = await _client(app)
        try:
            broker = pointer_broker.GatewayPointerBroker(
                origin=f"http://127.0.0.1:{client.server.port}", app_secret="s3cret"
            )
            state = await broker(False)
            assert state.live == "/wt/live"
            assert seen["exchanges"] == 2
            await broker.aclose()
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_wrong_secret_is_an_outage_not_none(self) -> None:
        app, _seen = self._fake_gateway(tokens=["t1"])
        client = await _client(app)
        try:
            broker = pointer_broker.GatewayPointerBroker(
                origin=f"http://127.0.0.1:{client.server.port}", app_secret="wrong"
            )
            with pytest.raises(live.PointerUnavailable):
                await broker(False)
            await broker.aclose()
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_unreachable_gateway_is_an_outage(self) -> None:
        broker = pointer_broker.GatewayPointerBroker(
            origin="http://127.0.0.1:1", app_secret="s3cret"
        )
        with pytest.raises(live.PointerUnavailable):
            await broker(True)
        await broker.aclose()

    def test_no_origin_is_refused(self) -> None:
        with pytest.raises(ValueError):
            pointer_broker.GatewayPointerBroker(origin="", app_secret="s")

    @pytest.mark.asyncio
    async def test_unconfigured_provider_reports_the_reason(self) -> None:
        provider = pointer_broker.unconfigured_provider("no port")
        with pytest.raises(live.PointerUnavailable, match="no port"):
            await provider(False)

    @pytest.mark.asyncio
    async def test_live_verified_crosses_the_broker(self) -> None:
        """A pointer-only live row must reach the backend as unverified, or the
        fleet view would badge it "live" as if the gateway ran from it."""
        state = pointer_broker._parse_state(
            {"live": "/wt/live", "staged": None, "live_verified": False}
        )
        assert state.live == "/wt/live"
        assert state.live_verified is False

    @pytest.mark.asyncio
    async def test_live_verified_defaults_to_true_when_absent(self) -> None:
        assert pointer_broker._parse_state({"live": "/wt/live"}).live_verified is True

    @pytest.mark.asyncio
    async def test_a_non_bool_live_verified_is_an_outage(self) -> None:
        with pytest.raises(live.PointerUnavailable, match="live_verified"):
            pointer_broker._parse_state({"live": "/wt/live", "live_verified": "no"})

    def test_parse_state_reads_the_service_object(self) -> None:
        state = pointer_broker._parse_state({"live": "/wt/live", "service": dict(_SERVICE)})
        assert state.service == _PARSED_SERVICE

        manual = {
            **_SERVICE,
            "manager": None,
            "active": False,
            "start_id": None,
            "reason": "the gateway does not run as a systemd --user service",
        }
        state = pointer_broker._parse_state({"live": None, "service": manual})
        assert state.service == live.GatewayService(
            manager=None,
            active=False,
            start_id=None,
            reason="the gateway does not run as a systemd --user service",
            manual_restart_command="kirocrew restart",
        )

    def test_parse_state_without_a_service_object(self) -> None:
        assert pointer_broker._parse_state({"live": "/wt/live"}).service is None

    @pytest.mark.parametrize(
        "service",
        [
            None,
            "active",
            ["systemd"],
            {**_SERVICE, "manager": 1},
            {**_SERVICE, "active": "yes"},
            {**_SERVICE, "active": None},
            {**_SERVICE, "start_id": 123456789},
            {**_SERVICE, "reason": ["manual"]},
            {**_SERVICE, "manual_restart_command": None},
            {k: v for k, v in _SERVICE.items() if k != "active"},
        ],
    )
    def test_parse_state_with_a_malformed_service_object(self, service: object) -> None:
        """A service object of another shape is an unknown service, never an outage: the
        live and staged rows the removal guards read keep working."""
        state = pointer_broker._parse_state(
            {"live": "/wt/live", "staged": "/wt/next", "service": service}
        )
        assert state.service is None
        assert (state.live, state.staged) == ("/wt/live", "/wt/next")


class TestThePinnedGatewaysServiceObject:
    """The ``service`` object of the pinned Kiro Crew crosses the broker as it answers it.

    Calls the pinned gateway's own ``gateway_service_facts.facts()``, the function its
    pointer route answers ``service`` with, with its probes stubbed, and reads the dict
    through ``_parse_state``. The stubs name private names of the pinned commit on
    purpose: a pin move that renames them fails here first.
    """

    @staticmethod
    def _stub_probes(monkeypatch, *, backend: object, status: str, start_id: str | None) -> None:
        from kiro_crew import gateway_service_facts
        from kiro_crew.gateway_cutover import service

        async def _status() -> str:
            return status

        async def _start_id() -> str | None:
            return start_id

        monkeypatch.setattr(gateway_service_facts, "_VERDICT", None)
        monkeypatch.setattr(gateway_service_facts, "_VERDICT_INFLIGHT", None)
        monkeypatch.setattr(service, "_gateway_backend", lambda: backend)
        monkeypatch.setattr(service, "_foreground_backend", lambda: None)
        monkeypatch.setattr(service, "_live_user_unit_status", _status)
        monkeypatch.setattr(service, "_cached_gateway_start_id", _start_id)

    @pytest.mark.asyncio
    async def test_a_manual_restart_crosses_with_its_reason(self, monkeypatch) -> None:
        from kiro_crew import gateway_service_facts

        self._stub_probes(monkeypatch, backend=None, status="no_systemd", start_id="123")
        facts = await gateway_service_facts.facts()

        state = pointer_broker._parse_state({"live": None, "service": facts})
        assert state.service is not None
        assert state.service.active is False
        assert state.service.manager is None
        assert state.service.start_id == "123"
        assert state.service.reason == facts["reason"]
        assert isinstance(state.service.reason, str) and state.service.reason
        assert state.service.manual_restart_command == "kirocrew restart"

    @pytest.mark.asyncio
    async def test_an_automatic_restart_crosses_with_its_manager(self, monkeypatch) -> None:
        from types import SimpleNamespace

        from kiro_crew import gateway_service_facts

        backend = SimpleNamespace(kind="systemd")
        self._stub_probes(monkeypatch, backend=backend, status="ok", start_id="987654321")
        facts = await gateway_service_facts.facts()

        state = pointer_broker._parse_state({"live": "/wt/main", "service": facts})
        assert state.service == live.GatewayService(
            manager="systemd",
            active=True,
            start_id="987654321",
            reason=None,
            manual_restart_command="kirocrew restart",
        )


class TestLiveModuleSeam:
    """``live`` reads the pointer through the backend's provider, and refuses without one."""

    @pytest.mark.asyncio
    async def test_reads_route_through_the_installed_provider(self, monkeypatch) -> None:
        calls: list[bool] = []

        async def provider(fresh: bool) -> live.PointerState:
            calls.append(fresh)
            return live.PointerState(live="/wt/a", staged="/wt/b", staged_cancel_available=True)

        live.install_pointer_provider(provider)
        try:
            assert await live._live_worktree_path(fresh=True) == "/wt/a"
            assert await live._staged_target_resolved() == "/wt/b"
            assert (await live.pointer_state()).staged_cancel_available is True
            assert live._POINTER_PROVIDER is not None
        finally:
            live.install_pointer_provider(None)
        assert calls == [True, False, False]

    @pytest.mark.asyncio
    async def test_refuses_without_a_provider_and_never_reads_the_file(self, monkeypatch) -> None:
        """A process with no provider (the gateway, which reads no pointer) is refused as
        an outage, never answered from the pointer file in the provider's place."""
        from kiro_crew.service import live_target

        def _no_read(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("the pointer file must not be read")

        for name in ("pointer_path", "read_target", "read_target_reason", "read_previous_target"):
            monkeypatch.setattr(live_target, name, _no_read)
        assert live._POINTER_PROVIDER is None
        for read in (live.pointer_state, live._live_worktree_path, live._staged_target_resolved):
            with pytest.raises(live.PointerUnavailable, match="no live-target provider"):
                await read()

    def test_no_backend_module_imports_the_pointer_file_reader(self) -> None:
        """Only Kiro Crew reads ``live_target.json``: no module of the copy imports
        ``kiro_crew.service.live_target``, so neither process of this app can."""
        root = _COPY
        offenders = []
        for path in sorted(root.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text("utf-8"), filename=str(path))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
                else:
                    continue
                if "kiro_crew.service.live_target" in names:
                    offenders.append(f"{path.relative_to(root)}:{node.lineno}")
        assert offenders == []


def test_pointer_state_payload_is_json_shaped() -> None:
    state = live.PointerState(live=None, staged=None, staged_cancel_available=False)
    assert json.loads(json.dumps(state.__dict__)) == {
        "live": None,
        "staged": None,
        "staged_cancel_available": False,
        "previous": None,
        "live_verified": True,
        "service": None,
    }


class TestFleetViewDegradesWithRowsDuringAnOutage:
    def test_gateway_service_reason_treats_an_unavailable_pointer_as_unknown(self) -> None:
        """An outage is "unknown", not "no worktree": it reads as manual with its own
        reason and no hint, and no payload field raises out of it."""
        reason = live._gateway_service_reason(None)
        assert isinstance(reason, str) and reason
        assert "could not be read" in reason
        assert "does not belong to any known worktree" not in reason
        assert live._gateway_service_active(None) is False
        assert live._manual_restart_command(None) is None

    @pytest.mark.asyncio
    async def test_fleet_payload_takes_one_pointer_snapshot(self, monkeypatch) -> None:
        """All three pointer-derived fields come from ONE broker read, so a gateway that
        goes away mid-build cannot fail a later field (a second read for any of them
        would be unguarded)."""
        from kiro_crew.apps.builtins.dev_fleet import fleet_state

        calls: list[bool] = []

        async def provider(fresh: bool) -> live.PointerState:
            calls.append(fresh)
            if len(calls) > 1:
                raise live.PointerUnavailable("gone after the first read")
            return live.PointerState(
                live="/wt/live", staged="/wt/staged", staged_cancel_available=True
            )

        live.install_pointer_provider(provider)
        try:
            src = inspect.getsource(fleet_state._build_fleet)
        finally:
            live.install_pointer_provider(None)
        # Structural pin (the full payload needs a git repo): exactly one pointer read,
        # and the cancel flag is taken from that snapshot rather than probed again.
        assert src.count("live.pointer_state()") == 1
        assert "pointer.staged_cancel_available" in src
        # The service facts come from that snapshot too, and from no stand-in.
        assert "read_pointer = pointer if live_state_known else None" in src
        for field in (
            "_gateway_service_active",
            "_gateway_service_reason",
            "_manual_restart_command",
        ):
            assert f"live.{field}(read_pointer)" in src, field
        assert "await live._staged_cancel_available()" not in src
        assert "await live._live_worktree_path()" not in src
        assert "await live._staged_target_resolved()" not in src


class TestCreateReleaseWorktreeRouteIsOwnerOnly:
    """POST /create-release-worktree is a dashboard-owner action, like the pod token.

    The checkout reads the repo's own config and follows ``include.path``, so it has
    to run at the gateway's strict tier; an app token (readable by the backend's
    build children) must never drive it. The action itself is exercised in
    ``test_dev_fleet_release_worktree.py`` -- here we pin only the route's gate, that
    it reaches the action when the owner calls it, and that a cancelled request still
    leaves its SEL record.
    """

    @pytest.fixture
    def _action(self, monkeypatch, audit_rows):
        import kiro_crew.apps.builtins.dev_fleet.release_worktree as release_worktree

        calls: dict[str, Any] = {}

        async def _create():
            calls["created"] = True
            return {
                "ok": True,
                "path": "/wt/release-channel-stable",
                "name": "release-channel-stable",
                "version": "0.12.0",
                "ref": "refs/tags/v0.12.0",
                "oid": "a" * 40,
            }

        async def _ensure():
            calls["discovered"] = True

        monkeypatch.setattr(release_worktree, "create_release_worktree", _create)
        monkeypatch.setattr(gateway_routes.repository, "ensure_main_repo_discovered", _ensure)
        return calls

    @pytest.mark.asyncio
    async def test_owner_human_can_create_and_the_repo_is_discovered_first(
        self, enabled, _action
    ) -> None:
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/create-release-worktree", json={})
            assert resp.status == 200
            body = await resp.json()
            assert body["ok"] is True and body["version"] == "0.12.0"
            assert _action["created"] is True
            assert _action["discovered"] is True, "the gateway must discover the repo first"
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_an_app_token_is_refused_and_never_reaches_the_action(
        self, enabled, _action
    ) -> None:
        """A non-dashboard caller (here Dev Fleet's own app token) is refused 403, and
        the checkout action is never entered."""
        client = await _client(_make_app(principal_app="dev-fleet"))
        try:
            resp = await client.post("/api/apps/dev-fleet/create-release-worktree", json={})
            assert resp.status == 403
            assert "created" not in _action
        finally:
            await client.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("code", "status"),
        [("sandbox_unavailable", 503), ("unresolved", 409), ("name_taken", 409)],
    )
    async def test_a_missing_sandbox_is_a_503_and_every_other_refusal_a_409(
        self, enabled, _action, monkeypatch, code, status
    ) -> None:
        """A step refused for lack of an OS sandbox backend is a failure of this request's
        own machinery (503); any other refusal is a state the operator can change (409).
        The body is passed through so the page shows the worded reason either way."""
        import kiro_crew.apps.builtins.dev_fleet.release_worktree as release_worktree

        async def _refuse():
            return {"ok": False, "code": code, "error": "the worded reason"}

        monkeypatch.setattr(release_worktree, "create_release_worktree", _refuse)
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/create-release-worktree", json={})
            assert resp.status == status
            body = await resp.json()
            assert body == {"ok": False, "code": code, "error": "the worded reason"}
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_a_request_cancelled_mid_checkout_still_leaves_its_audit_record(
        self, enabled, _action, audit_rows, monkeypatch
    ) -> None:
        """A gateway restart or shutdown cancels this handler. The checkout settles before
        the cancellation lands (``_run_uninterruptible``), so the tree can exist with no
        reply sent; the route still writes the request's SEL record, then lets the
        cancellation propagate."""
        from aiohttp.test_utils import make_mocked_request

        import kiro_crew.apps.builtins.dev_fleet.release_worktree as release_worktree
        from kiro_crew.apps.builtins.dev_fleet import runtime

        records = audit_rows

        async def _owner(_request, _operation):
            return None

        started = asyncio.Event()
        finish = asyncio.Event()
        settled: list[str] = []

        async def _checkout():
            started.set()
            await finish.wait()
            settled.append("checked out")

        async def _create():
            await runtime._run_uninterruptible(_checkout())
            return {"ok": True, "ref": "refs/tags/v0.12.0"}

        monkeypatch.setattr(gateway_routes, "require_owner", _owner)
        monkeypatch.setattr(release_worktree, "create_release_worktree", _create)
        request = make_mocked_request("POST", "/api/apps/dev-fleet/create-release-worktree")
        request["app"] = ""
        request["user"] = "owner"

        handler = asyncio.ensure_future(gateway_routes.handle_create_release_worktree(request))
        await await_until(started, what="the checkout to start")
        handler.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(handler, what="the cancelled handler to settle")

        assert settled == ["checked out"], "the checkout settles before the cancellation lands"
        audited = [
            r for r in records if r["operation"] == "dev-fleet.dev_fleet_create_release_worktree"
        ]
        assert len(audited) == 1, records
        assert audited[0]["outcome"] == "cancelled"
        assert audited[0]["caller"] == "app:dev-fleet"

    @pytest.mark.asyncio
    async def test_a_disabled_app_has_no_create_route(self, _action, monkeypatch) -> None:
        """Like every builtin route: the app being off is a 404, not a live endpoint."""
        monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda name: False)
        client = await _client(_make_app(principal_app=""))
        try:
            resp = await client.post("/api/apps/dev-fleet/create-release-worktree", json={})
            assert resp.status == 404
            assert "created" not in _action
        finally:
            await client.close()
