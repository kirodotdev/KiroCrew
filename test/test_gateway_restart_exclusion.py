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
  alike;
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
from kiro_crew import kept_grants, quiescence, restart_pending
from kiro_crew.apps import core_route_grants
from kiro_crew.dashboard.handlers import core
from kiro_crew.dashboard.handlers import gateway_cutover as routes
from kiro_crew.dashboard.handlers import restart_gate, updates, updates_apply
from kiro_crew.gateway_cutover import cutover, leases, target
from kiro_crew.platform import governance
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
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")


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


@pytest.mark.asyncio
async def test_a_restore_waiting_on_a_restart_refuses_every_in_place_restart(
    monkeypatch,
) -> None:
    """Every in-place restart execs this process's own image, which a restore left on a
    worktree's interpreter, so the shared preflight refuses it with a code and says how
    to finish; a re-pinned pointer lifts the refusal."""
    monkeypatch.setattr(cutover, "_RESTORE_RESTART_PENDING", True)
    launcher, exe, refusal = await updates_apply._resolve_restart_target(lambda: "/py")
    assert (launcher, exe) == (None, None)
    assert refusal is not None and refusal[0] == "restore_pending"
    assert "installed build" in refusal[1]
    monkeypatch.setattr(cutover, "_RESTORE_RESTART_PENDING", False)
    monkeypatch.setattr(updates_apply, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(updates_apply.platform_compat, "execv_target_available", lambda _exe: True)
    assert (await updates_apply._resolve_restart_target(lambda: "/py"))[2] is None


@pytest.mark.asyncio
async def test_a_policy_file_that_cannot_be_read_refuses_the_restart(monkeypatch, tmp_path) -> None:
    """With the words of that start. A policy from another place is not judged."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv(governance._POLICY_ENV, raising=False)
    monkeypatch.setattr(governance, "last_composed_ceiling", lambda: None)
    monkeypatch.setattr(updates_apply, "resolve_restart_launcher", lambda: "/launcher")
    (tmp_path / "security_policy.json").write_text('{"version": 1,', encoding="utf-8")

    refusal = (await updates_apply._resolve_restart_target())[2]
    assert refusal is not None and refusal[0] == "restart_policy_unusable"
    assert "is unreadable: it is not valid JSON (line 1, column 15)" in refusal[1]
    assert await updates_apply.restart_can_run() is True

    # A key that only the new version knows is for that version to judge.
    later = '{"version": 1, "boot": {}, "a_later_key": 1}'
    (tmp_path / "security_policy.json").write_text(later, encoding="utf-8")
    assert (await updates_apply._resolve_restart_target())[2] is None

    (tmp_path / "security_policy.json").write_text("[1]", encoding="utf-8")
    assert (await updates_apply._resolve_restart_target())[2] is not None
    elsewhere = SimpleNamespace(tier=governance.TIER_ENV)
    monkeypatch.setattr(governance, "last_composed_ceiling", lambda: elsewhere)
    assert (await updates_apply._resolve_restart_target())[2] is None


@pytest.mark.asyncio
async def test_an_unreadable_policy_refuses_a_restart_another_process_makes(
    audit, slack_owner, monkeypatch, tmp_path
) -> None:
    """The service manager's (Slack) and the desktop app's (``GET /api/restart``)."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv(governance._POLICY_ENV, raising=False)
    monkeypatch.setattr(governance, "last_composed_ceiling", lambda: None)
    # Neither execs this image, so a restore that waits for a manual restart does not count.
    monkeypatch.setattr(cutover, "_RESTORE_RESTART_PENDING", True)
    assert (await updates_apply._resolve_restart_target(policy_only=True))[2] is None
    (tmp_path / "security_policy.json").write_text('{"version": 1,', encoding="utf-8")

    respond = AsyncMock()
    await finished(events._handle_restart(MagicMock(), "U_OWNER", "", respond), "Slack's restart")
    respond.assert_awaited_once()
    assert "is unreadable: it is not valid JSON" in respond.await_args.args[0]
    assert [(r["outcome"], r["resources"]) for r in audit.rows] == [
        ("denied", "user=U_OWNER,reason=restart_policy_unusable")
    ]
    assert not restart_pending.held()

    monkeypatch.setattr(updates, "require_owner_dashboard_request", AsyncMock(return_value=None))
    answer = await updates_apply.api_gateway_restart_census(MagicMock())
    body = json.loads(answer.body)
    assert (answer.status, body["code"]) == (409, "restart_policy_unusable")
    assert "is unreadable: it is not valid JSON" in body["error"]

    # The lookup itself fails: a folder on the way to the file cannot be searched.
    def denied() -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(governance, "_read_home_policy", denied)
    answer = await updates_apply.api_gateway_restart_census(MagicMock())
    body = json.loads(answer.body)
    assert (answer.status, body["code"]) == (409, "restart_policy_unusable")
    assert "security_policy.json is unreadable: [Errno 13] Permission denied" in body["error"]


@pytest.mark.asyncio
async def test_a_restore_finished_while_the_restart_awaits_its_target_refuses_it(
    audit, restart_calls, monkeypatch
) -> None:
    """The flag is read again after the restart's last await, so a restore that set it
    meanwhile, with the cutover lock already released, is seen before the 200."""

    async def resolve(*_a: Any, **_k: Any) -> tuple[None, str, None]:
        monkeypatch.setattr(cutover, "_RESTORE_RESTART_PENDING", True)
        return None, "/py", None

    monkeypatch.setattr(updates_apply, "_resolve_restart_target", resolve)
    state = _state()
    async with _gateway(state) as client:
        status, body = await _restart(client)
    assert (status, body["code"]) == (409, "restore_pending")
    assert state._gateway_restart_task is None
    restart_calls.run.assert_not_awaited()
