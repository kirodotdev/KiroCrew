"""An app card's step that removes or switches an app is checked by the REAL route.

The card's own check reads the app before its first step; an App Store reinstall can
still land after that read and before the route takes ``app_lifecycle_lock``. So the
card's parent arms the fingerprint the card read (``change_cards_step_keys``) and the
uninstall, enable and disable routes compare it under the lock, before their first
write: an Undo against the read after its apply (``changed_since_apply``), an Apply
against its preview's read (``changed_since_preview``). A call nothing armed is
unchanged.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import manager, routes, routes_enable, routes_uninstall
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard

APP = "notes-pad"
#: The install the card read.
READ: dict[str, Any] = {
    "name": APP,
    "version": "1.2.0",
    "source": f"registry:{APP}",
    "installedAt": "2026-12-30T10:00:00Z",
    "enabled": True,
    "lifecycle": "gateway",
    "resources": "gateway",
    "manifest": {},
}
#: The App Store installed the app again after the card's own check.
REINSTALLED = {**READ, "installedAt": "2026-12-30T11:00:00Z"}

UNDO = undo_guard.REQ_CARD_UNDO_FINGERPRINT
PREVIEW = undo_guard.REQ_CARD_PREVIEW_FINGERPRINT


class _PastTheGuard(Exception):
    """Raised by the route's first step after the guard: the guard let the call by."""


def _arming(armed: tuple[str, str] | None):
    @web.middleware
    async def arm(request: web.Request, handler):
        # What the card's parent does for an admitted card step.
        if armed is not None:
            request[armed[0]] = armed[1]
        request["app"] = ""
        try:
            return await handler(request)
        except _PastTheGuard:
            return web.json_response({"past_the_guard": True}, status=299)

    return arm


def _call(monkeypatch, route: str, *, now: dict[str, Any], armed: tuple[str, str] | None):
    async def owner(request: web.Request, action: str, **_kw: Any) -> None:
        return None

    async def read(name: str) -> dict[str, Any]:
        return dict(READ)

    def past(*_a: Any, **_kw: Any) -> Any:
        raise _PastTheGuard

    async def past_async(*_a: Any, **_kw: Any) -> Any:
        raise _PastTheGuard

    from kiro_crew.apps import crew_api_grant

    monkeypatch.setattr(_shared, "require_owner_dashboard_request", owner)
    # Through the routes facade: it writes every owner that binds the name.
    monkeypatch.setattr(routes, "_get_app_or_refuse", read)
    # The guard's own read under the lock: the install on disk now.
    monkeypatch.setattr(manager, "get_app", lambda name, grant_rows=True: dict(now))
    # Each route's first step after the guard.
    monkeypatch.setattr(routes, "app_enabled_state", past)
    monkeypatch.setattr(routes, "_refuse_while_startup_hook_runs", past_async)
    monkeypatch.setattr(crew_api_grant, "installed_grant_id", past)

    async def main() -> tuple[int, dict[str, Any]]:
        app = web.Application(middlewares=[_arming(armed)])
        app.router.add_post("/api/apps/{name}/uninstall", routes_uninstall.handle_uninstall_app)
        app.router.add_post("/api/apps/{name}/enable", routes_enable.handle_enable_app)
        app.router.add_post("/api/apps/{name}/disable", routes_enable.handle_disable_app)
        async with TestClient(TestServer(app)) as client:
            r = await client.post(f"/api/apps/{APP}/{route}", json={})
            return r.status, await r.json()

    return asyncio.run(main())


ROUTES = ["uninstall", "enable", "disable"]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    ("key", "code"), [(UNDO, "changed_since_apply"), (PREVIEW, "changed_since_preview")]
)
def test_a_card_step_is_refused_under_the_lock_once_the_app_was_installed_again(
    monkeypatch, route, key, code
):
    armed = (key, undo_guard.app_fingerprint(READ) or "")
    status, body = _call(monkeypatch, route, now=REINSTALLED, armed=armed)
    assert (status, body.get("code")) == (409, code), body


@pytest.mark.parametrize("route", ROUTES)
def test_a_card_step_goes_on_while_the_app_is_as_the_card_read_it(monkeypatch, route):
    armed = (UNDO, undo_guard.app_fingerprint(READ) or "")
    assert _call(monkeypatch, route, now=READ, armed=armed) == (299, {"past_the_guard": True})


@pytest.mark.parametrize("route", ROUTES)
def test_a_call_no_card_armed_is_unchanged(monkeypatch, route):
    assert _call(monkeypatch, route, now=REINSTALLED, armed=None) == (
        299,
        {"past_the_guard": True},
    )


@pytest.mark.parametrize("route", ROUTES)
def test_a_step_armed_without_a_recorded_read_fails_closed(monkeypatch, route):
    status, body = _call(monkeypatch, route, now=READ, armed=(UNDO, undo_guard.FINGERPRINT_MISSING))
    assert (status, body.get("code")) == (409, "changed_since_apply"), body


def test_the_fingerprint_covers_which_install_it_is_and_whether_it_is_on():
    fp = undo_guard.app_fingerprint
    assert fp(READ) == fp(dict(READ))
    assert fp(READ) != fp(REINSTALLED)
    assert fp(READ) != fp({**READ, "enabled": False})
    assert fp(READ) != fp({**READ, "version": "1.3.0"})
    # An uninstall's Undo gives the approvals back, so a revoke after the read counts.
    granted = {**READ, "approvedGrants": {"agentTools": ["notes", "search"]}}
    assert fp(granted) != fp({**READ, "approvedGrants": {"agentTools": ["notes"]}})
    assert fp(granted) == fp({**READ, "approvedGrants": {"agentTools": ["search", "notes"]}})
    # What the card shows of the app, its manifest, is not which install it is.
    assert fp(READ) == fp({**READ, "manifest": {"name": APP}})
    assert fp(None) is None


# ── the arming: which card step carries which read ──


@pytest.mark.parametrize(
    ("kind", "op", "plan_step", "field"),
    [
        ("app.install", "undo", ("POST", f"/api/apps/{APP}/uninstall"), "after"),
        ("app.uninstall", "apply", ("POST", f"/api/apps/{APP}/uninstall"), "before"),
        ("app.enable", "apply", ("POST", f"/api/apps/{APP}/enable"), "before"),
        ("app.enable", "undo", ("POST", f"/api/apps/{APP}/disable"), "after"),
        ("app.disable", "apply", ("POST", f"/api/apps/{APP}/disable"), "before"),
        ("app.disable", "undo", ("POST", f"/api/apps/{APP}/enable"), "after"),
        ("plugin.import", "undo", ("POST", f"/api/apps/{APP}/uninstall"), "after"),
        ("skill.install", "undo", ("DELETE", "/api/skills/fakeprov/fake-skill"), "after"),
        ("skill.remove", "apply", ("DELETE", "/api/skills/fakeprov/fake-skill"), "before"),
    ],
)
def test_each_step_that_removes_or_switches_arms_the_read_its_route_compares(
    kind, op, plan_step, field
):
    from kiro_crew.dashboard.handlers import change_cards_step_keys as step_keys

    key = UNDO if op == "undo" else PREVIEW
    step = {"method": plan_step[0], "path": plan_step[1]}
    for recorded, armed in (({"fingerprint": "f1"}, "f1"), ({}, undo_guard.FINGERPRINT_MISSING)):
        request: dict[str, Any] = {}
        rec = {"id": "c1", "kind": kind, "params": {"name": APP}, field: recorded}
        step_keys._arm_card_undo_cron_guard(request, rec, op, step)
        assert request[key] == armed
        assert ({UNDO, PREVIEW} - {key}).isdisjoint(request)


@pytest.mark.parametrize(
    ("kind", "op", "plan_step"),
    [
        # An enable's Undo takes its approvals back on the enable route: that only narrows.
        ("app.enable", "undo", ("POST", f"/api/apps/{APP}/enable")),
        # An update's enable runs after the update changed the install it read.
        ("app.update", "apply", ("POST", f"/api/apps/{APP}/enable")),
        ("app.uninstall", "undo", ("POST", f"/api/apps/{APP}/enable")),
    ],
)
def test_a_step_after_another_write_or_one_that_only_narrows_arms_nothing(kind, op, plan_step):
    from kiro_crew.dashboard.handlers import change_cards_step_keys as step_keys

    request: dict[str, Any] = {}
    rec = {
        "id": "c1",
        "kind": kind,
        "params": {"name": APP},
        "before": {"fingerprint": "f1"},
        "after": {"fingerprint": "f1"},
    }
    step = {"method": plan_step[0], "path": plan_step[1]}
    step_keys._arm_card_undo_cron_guard(request, rec, op, step)
    assert UNDO not in request and PREVIEW not in request
