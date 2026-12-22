"""A restart of the gateway never overlaps a worktree removal or a cutover, either way round.

A restart re-execs the gateway and its successor reaps every app backend, so it must not
land mid ``git worktree remove`` or between a cutover's writes; and once one is under
way, neither a removal lease nor a cutover may start. Every in-gateway restart reads
``restart_pending.refusal()`` after its last await and holds the restart with no await
between; the lease grant and the cutover read ``restart_pending.held()``; both on the
one loop:

* ``POST /api/restart`` answers ``409 removal_in_progress`` or ``409 cutover_in_progress``
  with a denied ``update.restart`` row, and a lease or a cutover that gets in while it
  awaits its target check is still seen;
* once a restart is accepted, the lease route grants nothing and the cutover refuses
  ``restart_pending``, until the restart ends;
* ``_restart_gateway``'s own claim and Slack's ``/kirocrew restart`` meet the same
  checks;
* the plain ``POST /api/restart/when-idle`` read names a removal or a cutover's writes as
  ``held_off``, which ``kirocrew stop`` and the CLI's stop and spawn read before they end
  the gateway;
* ``POST /api/shutdown`` itself is not held off, for a person's Quit and the plain body
  alike; only a restart that names its claim is refused, once that claim has ended;
* ``POST /api/restart`` with ``desktop_stop`` makes the same check for the desktop app's
  own stop and respawn, takes the in-place restart's admission and app-update hold, and
  keeps all of it until the claim ends or that stop redeems it at ``/api/shutdown``;
* a hold taken on a loop that has closed holds nothing.

Owning specs: docs/system-specs/modules/learn-cron-dashboard.md (the restart's
refusals), docs/system-specs/modules/app-kit-platform.md § 52 (the cutover and the
leases) and docs/system-specs/modules/slack-gateway.md (``/kirocrew restart``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew
import kiro_crew.sel as sel_module
from kiro_crew import (
    gateway_shutdown_budget,
    kept_grants,
    quiescence,
    restart_admission,
    restart_pending,
)
from kiro_crew.apps import auto_update, core_route_grants
from kiro_crew.dashboard.handlers import core
from kiro_crew.dashboard.handlers import gateway_cutover as routes
from kiro_crew.dashboard.handlers import restart_gate, updates_apply
from kiro_crew.gateway_cutover import cutover, leases, target
from kiro_crew.slack import events
from kiro_crew.testing.wait import await_until, finished

OWNER = "owner-subject"
APP = "some-app"
REMOVAL = {
    "ok": False,
    "code": "removal_in_progress",
    "error": (
        "Cannot restart: a worktree removal is in progress. Restart again once it has finished."
    ),
}
CUTOVER = {
    "ok": False,
    "code": "cutover_in_progress",
    "error": "Cannot restart: a cutover is in progress. Restart again once it has finished.",
}


class _RecordingSel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, *args: Any, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    def log_tool_invocation(self, *args: Any, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture(autouse=True)
def fresh_state(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(restart_pending, "_HOLDERS", {})
    _floor_monkeypatch.setattr(leases, "_REMOVAL_LEASES", {})
    _floor_monkeypatch.setattr(leases, "_POD_STARTS", {})
    _floor_monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> _RecordingSel:
    recorder = _RecordingSel()
    monkeypatch.setattr(routes, "sel", lambda: recorder)
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    monkeypatch.setattr(events, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def restart_calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The restart's target resolves, and the restart task's own run is a stand-in that
    stays under way until the test sets ``release`` (or the gateway context cancels it),
    so every assertion made while it runs sees a restart under way."""
    monkeypatch.setattr(
        updates_apply, "_resolve_restart_target", AsyncMock(return_value=(None, "/py", None))
    )
    release = asyncio.Event()

    async def _restart(*_a: Any, **_k: Any) -> bool:
        await release.wait()
        return False

    run = AsyncMock(side_effect=_restart)
    monkeypatch.setattr(updates_apply, "_restart_gateway", run)
    monkeypatch.setattr(core_route_grants, "app_holds_exact_entry", lambda app, path: True)
    return SimpleNamespace(run=run, release=release)


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        owner_id=OWNER,
        _gateway_restart_in_progress=False,
        _gateway_restart_task=None,
        _background_tasks=set(),
    )


@contextlib.asynccontextmanager
async def _gateway(state: SimpleNamespace) -> AsyncIterator[TestClient]:
    """``POST /api/restart`` and the lease route on one app, so both see one state."""

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if request.headers.get("X-Test-Caller") == "app":
            request["app"] = APP
            request["user"] = f"app:{APP}"
        else:
            request["app"] = ""
            request["user"] = OWNER
            request["is_dashboard_user"] = True
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = state
    routes.register(app)
    app.router.add_post("/api/restart", updates_apply.api_gateway_restart)
    app.router.add_get("/api/restart", updates_apply.api_gateway_restart_census)
    async with TestClient(TestServer(app)) as client:
        try:
            yield client
        finally:
            task = state._gateway_restart_task
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await await_until(task, what="the cancelled restart task")


async def _restart(client: TestClient) -> tuple[int, dict[str, Any]]:
    resp = await client.post("/api/restart", json={"force": True})
    return resp.status, await resp.json()


async def _take_lease(client: TestClient) -> dict[str, Any]:
    resp = await client.post(
        routes.LEASE_PATH, json={"path": "/wt/feat"}, headers={"X-Test-Caller": "app"}
    )
    assert resp.status == 200
    return await resp.json()


def _denied(audit: _RecordingSel) -> list[str]:
    return [
        r["resources"]
        for r in audit.rows
        if r.get("operation") == "update.restart" and r.get("outcome") == "denied"
    ]


# ── a restart waits out a removal ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_restart_during_a_removal_is_refused_with_a_denied_row(
    audit, restart_calls
) -> None:
    token = cutover.acquire_removal_lease("/wt/rm-me")
    assert token is not None
    state = _state()
    async with _gateway(state) as client:
        assert await _restart(client) == (409, REMOVAL)
        assert state._gateway_restart_task is None
        restart_calls.run.assert_not_awaited()
        assert _denied(audit) == ["removal_in_progress"]
        assert [r["caller"] for r in audit.rows if r.get("operation") == "update.restart"] == [
            OWNER
        ]
        leases.release_removal_lease(token)
        assert await _restart(client) == (200, {"ok": True, "status": "restarting"})


@pytest.mark.asyncio
async def test_a_lease_taken_while_the_restart_awaits_its_target_refuses_the_restart(
    audit, restart_calls, monkeypatch
) -> None:
    """The check runs after the restart's last await, so a lease granted meanwhile is seen."""
    granted: list[str | None] = []

    async def resolve(*_a: Any, **_k: Any) -> tuple[None, str, None]:
        granted.append(cutover.acquire_removal_lease("/wt/feat"))
        return None, "/py", None

    monkeypatch.setattr(updates_apply, "_resolve_restart_target", resolve)
    state = _state()
    async with _gateway(state) as client:
        assert await _restart(client) == (409, REMOVAL)
    assert granted and granted[0] is not None
    assert state._gateway_restart_task is None


@pytest.mark.asyncio
async def test_no_lease_is_granted_while_a_restart_is_under_way(audit, restart_calls) -> None:
    state = _state()
    async with _gateway(state) as client:
        assert await _restart(client) == (200, {"ok": True, "status": "restarting"})
        assert restart_pending.held()
        assert await _take_lease(client) == {"ok": True, "granted": False, "token": None}
        assert not leases.removal_in_progress()
        # Only now does the stand-in restart end; the task gives its hold back.
        restart_calls.release.set()
        await await_until(state._gateway_restart_task, what="the released restart task")
        assert not restart_pending.held()
        assert (await _take_lease(client))["granted"] is True
    outcomes = [r["outcome"] for r in audit.rows if r.get("operation") == routes.LEASE_OPERATION]
    assert outcomes == ["refused", "granted"]


# ── a restart waits out a cutover ─────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["lock", "committed"])
async def test_a_restart_during_a_cutover_is_refused_with_a_denied_row(
    hold: str, audit, restart_calls, monkeypatch
) -> None:
    state = _state()
    async with contextlib.AsyncExitStack() as stack:
        if hold == "lock":
            await stack.enter_async_context(cutover._MAKE_LIVE_LOCK)
        else:
            monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
        client = await stack.enter_async_context(_gateway(state))
        assert await _restart(client) == (409, CUTOVER)
    assert state._gateway_restart_task is None
    restart_calls.run.assert_not_awaited()
    assert _denied(audit) == ["cutover_in_progress"]


# ── the desktop app's stop and respawn claims the restart first ───────────────


async def _post(client: TestClient, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    resp = await client.post("/api/restart", json=body)
    return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["removal", "lock", "committed"])
async def test_a_desktop_stop_is_refused_like_a_restart(
    hold: str, audit, restart_calls, monkeypatch
) -> None:
    """Forced, as after "Restart anyway": work that began while the dialog was open refuses."""
    refused = REMOVAL if hold == "removal" else CUTOVER
    async with contextlib.AsyncExitStack() as stack:
        if hold == "removal":
            assert cutover.acquire_removal_lease("/wt/rm-me") is not None
        elif hold == "lock":
            await stack.enter_async_context(cutover._MAKE_LIVE_LOCK)
        else:
            monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
        client = await stack.enter_async_context(_gateway(_state()))
        assert await _post(client, {"force": True, "desktop_stop": True}) == (409, refused)
    assert _denied(audit) == [refused["code"]]
    assert not restart_pending.held()


@pytest.mark.asyncio
async def test_a_desktop_stop_claim_holds_removals_and_cutovers_off_until_released(
    audit, restart_calls
) -> None:
    state = _state()
    async with _gateway(state) as client:
        status, first = await _post(client, {"force": False, "desktop_stop": True})
        assert (status, first["status"]) == (200, "claimed")
        _status, second = await _post(client, {"desktop_stop": True})
        assert (await _take_lease(client))["granted"] is False
        assert (restart_pending.cutover_refusal() or {})["code"] == "restart_pending"
        # One page's release leaves another page's claim, and an unknown one ends nothing.
        for claim in (second["claim"], "not-a-claim"):
            assert await _post(client, {"release": claim}) == (
                200,
                {"ok": True, "status": "released"},
            )
            assert restart_pending.held()
        await _post(client, {"release": first["claim"]})
        assert (await _take_lease(client))["granted"] is True
    restart_calls.run.assert_not_awaited()
    assert state._gateway_restart_task is None


@pytest.mark.asyncio
async def test_a_desktop_stop_asks_about_running_work_and_meets_the_other_refusals(
    audit, restart_calls
) -> None:
    state = _state()
    state._quiescence_probe = lambda **_k: quiescence.Quiescence(turns=1)
    async with _gateway(state) as client:
        status, body = await _post(client, {"force": False, "desktop_stop": True})
        assert (status, body["code"]) == (409, "work_in_flight")
        early = SimpleNamespace(admitted=False, reason="shutting_down", detail=lambda: "stopping")
        state._restart_preflight = lambda: early
        status, body = await _post(client, {"force": True, "desktop_stop": True})
        assert (status, body["code"]) == (409, "shutting_down")
        state._gateway_restart_in_progress = True
        status, body = await _post(client, {"force": True, "desktop_stop": True})
        assert (status, body["code"]) == (409, "restart_pending")
    assert not restart_pending.held()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"desktop_stop": "yes"},
        {"release": ""},
        {"release": 1},
        {"release": "x", "force": True},
    ],
)
async def test_a_malformed_desktop_stop_is_refused(body, audit, restart_calls) -> None:
    async with _gateway(_state()) as client:
        assert (await _post(client, body))[0] == 400
    restart_calls.run.assert_not_awaited()
    assert not restart_pending.held()


@pytest.mark.asyncio
@pytest.mark.parametrize("stopping", [False, True])
async def test_an_abandoned_claim_ends_unless_the_gateway_is_stopping(
    stopping: bool, monkeypatch
) -> None:
    loop = asyncio.get_running_loop()
    timers: list[tuple[float, Any]] = []
    on_end = AsyncMock()
    with monkeypatch.context() as patched:
        patched.setattr(loop, "call_later", lambda secs, fire: timers.append((secs, fire)))
        token = restart_pending.hold_for(5.0, keep=lambda: stopping, on_end=on_end)
    [(secs, fire)] = timers
    assert secs == 5.0
    [claim] = restart_pending._HOLDERS
    fire()
    if not stopping:
        await await_until(claim.expiry, what="the expired claim's undo")
    assert restart_pending.held() is stopping
    assert on_end.await_count == (0 if stopping else 1)
    assert restart_pending.redeem(token) is stopping


# ── a claim keeps what the in-place restart takes before it commits ───────────


def _admission(state: SimpleNamespace, result: restart_admission.RestartAdmission) -> AsyncMock:
    """Wire *result* as the state's admission; the mock returned is its release."""
    state._restart_admission = AsyncMock(return_value=result)
    state._restart_release = AsyncMock()
    return state._restart_release


@pytest.mark.asyncio
async def test_a_claim_judges_running_work_once_admission_is_paused(audit, restart_calls) -> None:
    """The census before it found nothing: a turn that started since still asks."""
    state = _state()
    late = quiescence.Quiescence(turns=1)
    _admission(state, restart_admission.RestartAdmission(False, "work_in_flight", late))
    async with _gateway(state) as client:
        status, body = await _post(client, {"force": False, "desktop_stop": True})
        assert (status, body["code"], body["turns"]) == (409, "work_in_flight", 1)
        state._restart_admission.assert_awaited_once_with(force=False)
        _admission(state, restart_admission.RestartAdmission(False, "callbacks_not_drained"))
        status, body = await _post(client, {"force": True, "desktop_stop": True})
        assert (status, body["code"]) == (409, "callbacks_not_drained")
    assert not restart_pending.held()


@pytest.mark.asyncio
async def test_a_claim_keeps_admission_and_app_updates_held_until_given_back(
    audit, restart_calls
) -> None:
    state = _state()
    reopened = _admission(state, restart_admission.RestartAdmission(True))
    async with _gateway(state) as client:
        _status, body = await _post(client, {"force": True, "desktop_stop": True})
        reopened.assert_not_awaited()
        assert auto_update.restart_hold_reason()
        for _ in range(2):
            await _post(client, {"release": body["claim"]})
        reopened.assert_awaited_once_with()
        assert not auto_update.restart_hold_reason()
    assert not restart_pending.held()


@pytest.mark.asyncio
async def test_a_claim_is_refused_while_an_app_update_does_not_settle(
    audit, restart_calls, monkeypatch
) -> None:
    monkeypatch.setattr(auto_update, "_APPLYING", {APP})
    monkeypatch.setattr(gateway_shutdown_budget, "UPDATE_INSTALLER_STOP_SECS", 0.0)
    state = _state()
    reopened = _admission(state, restart_admission.RestartAdmission(True))
    async with _gateway(state) as client:
        status, body = await _post(client, {"force": True, "desktop_stop": True})
    assert (status, body["code"]) == (409, "app_update_in_progress")
    assert body["error"] == auto_update.RESTART_REFUSED_DETAIL
    reopened.assert_awaited_once_with()
    assert not auto_update.restart_hold_reason()
    assert not restart_pending.held()


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True])
async def test_the_shutdown_route_redeems_a_standing_claim_and_refuses_an_ended_one(
    ended: bool, monkeypatch
) -> None:
    stopped = asyncio.Event()
    monkeypatch.setattr(kiro_crew, "shutdown_event", stopped)
    monkeypatch.setattr(core, "_sel", _RecordingSel)
    on_end = AsyncMock()
    claim = restart_pending.hold_for(60.0, keep=stopped.is_set, on_end=on_end)
    if ended:
        await restart_pending.give_back(claim)
        assert cutover.acquire_removal_lease("/wt/rm-me") is not None
    app = web.Application()
    app.router.add_post("/api/shutdown", core.api_shutdown)
    app["local_secret"] = "local-secret"
    app["state"] = state = _state()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/shutdown",
            headers={"X-Local-Secret": "local-secret"},
            json={"restart": True, "restart_claim": claim},
        )
        if ended:
            assert (resp.status, (await resp.json())["code"]) == (409, "restart_claim_expired")
            assert not hasattr(state, "_shutdown_is_restart")
            assert not stopped.is_set()
            return
        assert resp.status == 200
        assert state._shutdown_is_restart is True
        # The claim is spent: a late release reopens nothing while the gateway stops.
        await restart_pending.give_back(claim)
        on_end.assert_not_awaited()
        assert restart_pending.held()
        assert not restart_pending.redeem(claim)
        assert await await_until(stopped, what="the shutdown event")


@pytest.mark.asyncio
async def test_the_restart_census_goes_on_during_a_removal(audit, restart_calls) -> None:
    """Settings → About's restart reads it, and goes on during a removal as Quit does."""
    assert cutover.acquire_removal_lease("/wt/rm-me") is not None
    async with _gateway(_state()) as client:
        resp = await client.get("/api/restart")
        assert (resp.status, await resp.json()) == (200, {"ok": True, "busy": 0})
    assert _denied(audit) == []


# ── a stop from outside the gateway reads the same refusal ────────────────────


def _idle_read() -> MagicMock:
    """A plain ``POST /api/restart/when-idle`` from the CLI on this host."""
    request = MagicMock(remote="127.0.0.1", transport=None, headers={}, can_read_body=False)
    request.get = {"internal_auth": True}.get
    request.app = {"state": SimpleNamespace(_quiescence_probe=lambda **_k: quiescence.Quiescence())}
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hold", "code"),
    [("removal", "removal_in_progress"), ("lock", "cutover_in_progress"), ("committed", None)],
)
async def test_the_idle_read_names_the_work_a_stop_would_cut(
    hold: str, code: str | None, monkeypatch
) -> None:
    """A committed cutover has finished its writes: it still holds a restart off, and a
    stop cuts nothing of it."""
    async with contextlib.AsyncExitStack() as stack:
        if hold == "removal":
            token = cutover.acquire_removal_lease("/wt/rm-me")
            assert token is not None
            stack.callback(leases.release_removal_lease, token)
        elif hold == "lock":
            await stack.enter_async_context(cutover._MAKE_LIVE_LOCK)
        else:
            monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
            assert restart_pending.refusal() == (CUTOVER["code"], CUTOVER["error"])
        held = json.loads((await restart_gate.api_restart_when_idle(_idle_read())).body)
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)
    clear = json.loads((await restart_gate.api_restart_when_idle(_idle_read())).body)

    assert (held["idle"], held.get("held_off")) == (True, code)
    assert clear["idle"] is True and "held_off" not in clear
    assert not restart_pending.held()


@pytest.mark.asyncio
@pytest.mark.parametrize("user_stop", [True, False])
@pytest.mark.parametrize("hold", ["removal", "lock"])
async def test_the_shutdown_route_goes_on_during_a_removal_or_a_cutover(
    hold: str, user_stop: bool, monkeypatch
) -> None:
    """``POST /api/shutdown`` is not held off, for a person's Quit (``user_stop``) and for
    the plain body alike: a caller that must not cut the work asks ``held_off`` first."""
    stopped = asyncio.Event()
    monkeypatch.setattr(kiro_crew, "shutdown_event", stopped)
    monkeypatch.setattr(core, "_sel", _RecordingSel)
    monkeypatch.setattr(kept_grants, "mark_user_stop", lambda _source: None)
    app = web.Application()
    app.router.add_post("/api/shutdown", core.api_shutdown)
    app["local_secret"] = "local-secret"
    async with contextlib.AsyncExitStack() as stack:
        if hold == "removal":
            token = cutover.acquire_removal_lease("/wt/rm-me")
            assert token is not None
            stack.callback(leases.release_removal_lease, token)
        else:
            await stack.enter_async_context(cutover._MAKE_LIVE_LOCK)
        assert restart_pending.refusal(committed=False) is not None
        client = await stack.enter_async_context(TestClient(TestServer(app)))
        resp = await client.post(
            "/api/shutdown",
            headers={"X-Local-Secret": "local-secret"},
            json={"user_stop": True} if user_stop else None,
        )
        assert (resp.status, await resp.json()) == (200, {"ok": True, "shutting_down": True})
        assert await await_until(stopped, what="the shutdown event")


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_a_cutover_during_a_pending_restart_is_refused(
    dry_run: bool, audit, restart_calls, monkeypatch
) -> None:
    check = AsyncMock(side_effect=AssertionError("no target is judged while a restart is pending"))
    monkeypatch.setattr(target, "verify_cutover_target", check)
    state = _state()
    async with _gateway(state) as client:
        assert (await _restart(client))[0] == 200
        result = await cutover.make_live("/wt/feat", dry_run)
        assert (result["ok"], result["code"]) == (False, "restart_pending")
        restart_calls.release.set()
        await await_until(state._gateway_restart_task, what="the released restart task")
    check.assert_not_awaited()
    assert not restart_pending.held()


# ── the restart's own claim, for the callers that skip the route ──────────────


@pytest.mark.asyncio
async def test_the_restarts_own_claim_refuses_during_a_removal_and_lets_go() -> None:
    token = cutover.acquire_removal_lease("/wt/rm-me")
    assert token is not None
    progress: list[tuple[str, str]] = []
    state = SimpleNamespace(
        _gateway_restart_in_progress=False,
        push_update_progress=lambda step, detail="": progress.append((step, detail)),
    )
    assert await finished(updates_apply._restart_gateway(state), "the restart's claim") is False
    assert progress == [("error", REMOVAL["error"])]
    assert state._gateway_restart_in_progress is False
    assert not restart_pending.held()


# ── Slack's /kirocrew restart ─────────────────────────────────────────────────


@pytest.fixture
def slack_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "is_owner", lambda user: user == "U_OWNER")
    monkeypatch.setenv("INVOCATION_ID", "unit-test")


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", ["removal", "cutover"])
async def test_slacks_restart_is_refused_during_a_removal_or_a_cutover(
    overlap: str, audit, slack_owner, monkeypatch
) -> None:
    if overlap == "removal":
        assert cutover.acquire_removal_lease("/wt/rm-me") is not None
        expected = REMOVAL
    else:
        monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
        expected = CUTOVER
    respond = AsyncMock()
    await finished(events._handle_restart(MagicMock(), "U_OWNER", "", respond), "Slack's restart")
    respond.assert_awaited_once_with(f"⛔ {expected['error']}")
    assert [(r["outcome"], r["resources"]) for r in audit.rows] == [
        ("denied", f"user=U_OWNER,reason={expected['code']}")
    ]
    assert not restart_pending.held()


@pytest.mark.asyncio
async def test_slacks_restart_holds_the_restart_until_it_exits(
    audit, slack_owner, monkeypatch
) -> None:
    """While Slack's restart tears down no lease is granted and no cutover starts; a
    teardown that raises instead of exiting gives the hold back."""
    from kiro_crew import cron

    seen: list[tuple[bool, str | None]] = []

    async def teardown_step(*_a: Any) -> None:
        seen.append((restart_pending.held(), cutover.acquire_removal_lease("/wt/feat")))
        raise RuntimeError("the teardown failed before the exit")

    monkeypatch.setattr(cron, "stop_cron_before_restart", teardown_step)
    orch = MagicMock()
    orch.dashboard_state = None
    with pytest.raises(RuntimeError):
        await finished(events._handle_restart(orch, "U_OWNER", "", AsyncMock()), "Slack's restart")
    assert seen == [(True, None)]
    assert [r["outcome"] for r in audit.rows] == ["approved"]
    assert not restart_pending.held()


# ── a hold belongs to its loop ────────────────────────────────────────────────


def test_a_hold_taken_on_a_loop_that_closed_holds_nothing() -> None:
    first = asyncio.new_event_loop()

    async def take() -> bool:
        restart_pending.hold("left behind")
        return restart_pending.held()

    try:
        assert first.run_until_complete(take()) is True
    finally:
        first.close()
    second = asyncio.new_event_loop()
    try:
        assert second.run_until_complete(_held()) is False
    finally:
        second.close()
    assert restart_pending._HOLDERS == {}


async def _held() -> bool:
    return restart_pending.held()
