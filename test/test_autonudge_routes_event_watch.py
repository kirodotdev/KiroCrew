"""The popover's requests against a gated pull request watch on MCP events.

Each request is the one ``website/src/components/AutoNudgePopover.tsx`` sends (open, pause,
resume, edit with the fingerprint, Run now, Clear), over the real ``/api/autonudge`` routes
and a real ``AutoNudgeService`` whose table holds an ``EventBridge`` over a real
``events.db``. Each answer is held to the one an old loop gets for the same request: the
same keys, codes and statuses, for the owner and for an app that does not own the chat.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_quiet_loops as quiet
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_events_watch_turn_limits import SLOT, _gated_defaults, _World  # noqa: F401

from kiro_crew import autonudge_authz as authz
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import event_bridge
from kiro_crew.dashboard.handlers import autonudge as handler
from kiro_crew.events import pr_watch

key, home = quiet.key, quiet.home
OLD_SLOT = "chat-2-456"


def _caller(app: str):
    @web.middleware
    async def middleware(request, handler):
        request["user"], request["app"] = "local-app", app
        return await handler(request)

    return middleware


def _app(slot: Any, *, app: str = "") -> web.Application:
    web_app = web.Application(middlewares=[_caller(app)])
    state = MagicMock()
    state.owner_id = ""
    tab = MagicMock(workspace="default", memory_mode="persistent", mode="chat", running=False)
    state._slots = {SLOT: tab, OLD_SLOT: tab}
    state.get_slot = MagicMock(return_value=slot)
    web_app["state"] = state
    web_app.router.add_get("/api/autonudge", handler.api_autonudge_list)
    web_app.router.add_get("/api/autonudge/slot/{slot_key}", handler.api_autonudge_get)
    web_app.router.add_patch("/api/autonudge/{loop_id}", handler.api_autonudge_update)
    web_app.router.add_delete("/api/autonudge/{loop_id}", handler.api_autonudge_delete)
    web_app.router.add_post("/api/autonudge/{loop_id}/fire", handler.api_autonudge_fire)
    return web_app


@pytest.fixture
def quiet_sel(monkeypatch: pytest.MonkeyPatch) -> None:
    sink = SimpleNamespace(
        log_tool_invocation=lambda **_kw: None, log_api_access=lambda **_kw: None
    )
    monkeypatch.setattr(authz, "sel", lambda: sink)
    monkeypatch.setattr(handler, "sel", lambda: sink)


async def _setup(
    tmp: Path, monkeypatch: pytest.MonkeyPatch, *, slot: Any = None, app: str = ""
) -> tuple[_World, AutoNudgeService, str, str, TestClient]:
    world = _World(tmp)
    gated = await world.arm_gated()
    svc = AutoNudgeService(base_dir=tmp / "nudges")
    bridge = await event_bridge.bind(svc, world.source)
    assert bridge is not None
    bridge._find = lambda: world.source
    monkeypatch.setattr(handler, "_autonudge_get", lambda: svc)
    old = await svc.add(slot_key=OLD_SLOT, message="check the build", idle_secs=3600)
    client = TestClient(TestServer(_app(slot or MagicMock(running=False), app=app)))
    await client.start_server()
    return world, svc, gated, old.id, client


async def _both(client: TestClient, method: str, new: str, old: str, **kw: Any):
    """The same request for the watch and for the old loop: ``(status, body)`` each."""
    out = []
    for target in (new, old):
        resp = await client.request(method, target, **kw)
        body = await resp.json() if resp.content_type == "application/json" else None
        out.append((resp.status, body))
    return out


def _seen(world: _World, svc: AutoNudgeService) -> None:
    """What the source's write hook tells the bridge: every row as stored now."""
    bridge = event_bridge.bridge_of(svc)
    assert bridge is not None
    bridge.seed(world.source._events.rows_of_kind("watch"))


@pytest.mark.asyncio
async def test_open_reads_it_as_the_popover_reads_an_old_loop(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, svc, gated, old_id, client = await _setup(home, monkeypatch)
    try:
        new, old = await _both(
            client, "GET", f"/api/autonudge/slot/{SLOT}", f"/api/autonudge/slot/{OLD_SLOT}"
        )
        assert new[0] == old[0] == 200
        # A gated loop carries its pull request's monitor beside the plain loop's keys.
        assert set(new[1]["loop"]) ^ set(old[1]["loop"]) == {"monitor"}
        row = new[1]["loop"]
        assert row["id"] == gated and row["gate"] is True and row["goal_token"]
        listed = await (await client.get("/api/autonudge")).json()
        assert sorted(loop["id"] for loop in listed["loops"]) == sorted([gated, old_id])
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
async def test_pause_resume_and_edit_answer_as_for_an_old_loop(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, svc, gated, old_id, client = await _setup(home, monkeypatch)
    try:
        urls = (f"/api/autonudge/{gated}", f"/api/autonudge/{old_id}")
        paused = await _both(client, "PATCH", *urls, json={"active": False})
        for status, body in paused:
            assert status == 200 and body["loop"]["active"] is False
            assert body["loop"]["stopped_reason"] == "manual"
        assert set(paused[0][1]["loop"]) ^ set(paused[1][1]["loop"]) == {"monitor"}
        _seen(world, svc)
        resumed = await _both(client, "PATCH", *urls, json={"active": True})
        for status, body in resumed:
            assert status == 200 and body["loop"]["active"] is True
            assert body["loop"]["stopped_reason"] == ""
        _seen(world, svc)
        stale = await _both(
            client, "PATCH", *urls, json={"message": "x", "expect_fingerprint": "stale"}
        )
        assert [(s, b["code"]) for s, b in stale] == [(409, "goal_stale_baseline")] * 2
        token = resumed[0][1]["loop"]["goal_token"]
        resp = await client.patch(
            urls[0], json={"message": "check the tests", "expect_fingerprint": token}
        )
        body = await resp.json()
        assert resp.status == 200 and body["loop"]["message"] == "check the tests"
        assert world.loop(gated).message == "check the tests"
        assert body["loop"]["goal_token"] != token, "a new message is a new token"
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
async def test_run_now_and_clear_answer_as_for_an_old_loop(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, svc, gated, old_id, client = await _setup(home, monkeypatch)
    try:
        resp = await client.post(f"/api/autonudge/{gated}/fire")
        body = await resp.json()
        assert resp.status == 200 and body["ok"] is True and body["loop"]["id"] == gated
        cleared = await _both(
            client,
            "DELETE",
            f"/api/autonudge/{gated}?intent=clear",
            f"/api/autonudge/{old_id}?intent=clear",
        )
        assert cleared == [(200, {"ok": True})] * 2
        assert world.source._events.get(gated) is None
        event_bridge.bridge_of(svc).gone(gated)  # type: ignore[union-attr]
        missing = await _both(
            client, "POST", f"/api/autonudge/{gated}/fire", f"/api/autonudge/{old_id}/fire"
        )
        assert [(s, b["code"]) for s, b in missing] == [(404, "autonudge_not_found")] * 2
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
async def test_run_now_in_a_busy_chat_is_refused_as_for_an_old_loop(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, svc, gated, old_id, client = await _setup(
        home, monkeypatch, slot=MagicMock(running=True)
    )
    try:
        busy = await _both(
            client, "POST", f"/api/autonudge/{gated}/fire", f"/api/autonudge/{old_id}/fire"
        )
        assert [(s, b["code"]) for s, b in busy] == [(409, "session_busy")] * 2
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "kw"),
    [
        ("GET", "/api/autonudge/slot/{slot}", {}),
        ("PATCH", "/api/autonudge/{id}", {"json": {"active": False}}),
        ("POST", "/api/autonudge/{id}/fire", {}),
        ("DELETE", "/api/autonudge/{id}?intent=clear", {}),
    ],
)
async def test_an_app_that_does_not_own_the_chat_gets_what_it_gets_for_an_old_loop(
    key: None,
    home: Path,
    quiet_sel: None,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    kw: dict[str, Any],
) -> None:
    world, svc, gated, old_id, client = await _setup(home, monkeypatch, app="someone-else")
    try:
        new, old = await _both(
            client,
            method,
            path.format(slot=SLOT, id=gated),
            path.format(slot=OLD_SLOT, id=old_id),
            **kw,
        )
        assert new[0] == old[0], (new, old)
        assert (new[1] or {}).get("code") == (old[1] or {}).get("code")
        assert world.source._events.get(gated) is not None, "nothing changed on the watch"
    finally:
        await client.close()
        svc.stop()


async def _typed_setup(
    tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[_World, AutoNudgeService, str, TestClient]:
    world = _World(tmp)
    typed = await world.arm_typed()
    svc = AutoNudgeService(base_dir=tmp / "nudges")
    bridge = await event_bridge.bind(svc, world.source)
    assert bridge is not None
    bridge._find = lambda: world.source
    monkeypatch.setattr(handler, "_autonudge_get", lambda: svc)
    web_app = _app(MagicMock(running=False))
    web_app.router.add_get("/api/monitors/slot/{slot_key}", handler.api_monitor_slot_get)
    web_app.router.add_patch("/api/monitors/{monitor_id}", handler.api_monitor_update)
    web_app.router.add_post("/api/monitors/{monitor_id}/stop", handler.api_monitor_stop)
    web_app.router.add_post("/api/monitors/{monitor_id}/clear", handler.api_monitor_clear)
    web_app.router.add_post("/api/monitors/{monitor_id}/restart", handler.api_monitor_restart)
    client = TestClient(TestServer(web_app))
    await client.start_server()
    return world, svc, typed, client


@pytest.mark.asyncio
async def test_a_typed_watch_is_read_stopped_edited_cleared_and_restarted_as_a_monitor(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import session_directive_apply_monitor as applier
    from kiro_crew.monitoring.models import MonitorOutcome

    world, svc, typed, client = await _typed_setup(home, monkeypatch)
    rearmed: list[tuple[str, str]] = []

    async def rearm(
        _state: Any, made_by: str, monitor: Any, loop_id: str, interval: int, *_keys: Any
    ) -> str:
        # What the arm does for a Restart: the same row, armed again from now.
        rearmed.append((made_by, loop_id))
        row = world.row(loop_id)
        held = await world.source.subscribe(
            made_by,
            row["to"],
            row["source"]["server"],
            row["source"]["event"],
            {**row["source"]["arguments"], "interval_secs": interval},
            "",
            kind="watch",
            state={
                **pr_watch.new_state(
                    dataclasses.replace(monitor, outcome=None, cadence_secs=interval)
                ),
                "slot": SLOT,
            },
        )
        assert held["id"] == loop_id, "the same row"
        return "armed"

    monkeypatch.setattr(applier, "restart_events_watch", rearm)
    try:
        read = await (await client.get(f"/api/monitors/slot/{SLOT}")).json()
        assert read["monitor"]["id"] == typed
        edited = await client.patch(f"/api/monitors/{typed}", json={"cadence_secs": 120})
        assert edited.status == 200, await edited.text()
        assert world.watch(typed).cadence_secs == 120
        retarget = await client.patch(f"/api/monitors/{typed}", json={"target": "x"})
        assert retarget.status >= 400
        not_yet = await client.post(f"/api/monitors/{typed}/clear")
        assert not_yet.status == 409, "a running watch is stopped first"
        stopped = await client.post(f"/api/monitors/{typed}/stop")
        assert stopped.status == 200
        assert world.watch(typed).outcome is MonitorOutcome.USER_STOP
        event_bridge.bridge_of(svc).changed(world.row(typed))  # type: ignore[union-attr]
        restarted = await client.post(f"/api/monitors/{typed}/restart")
        assert restarted.status == 200, await restarted.text()
        assert rearmed == [(world.row(typed)["made_by"], typed)]
        assert world.watch(typed).outcome is None, "the same row runs again"
        assert world.watch(typed).cadence_secs == 120, "with its edited interval"
        await client.post(f"/api/monitors/{typed}/stop")
        event_bridge.bridge_of(svc).changed(world.row(typed))  # type: ignore[union-attr]
        cleared = await client.post(f"/api/monitors/{typed}/clear")
        assert cleared.status == 200
        assert world.source._events.get(typed) is None
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
async def test_a_restart_whose_first_reading_ends_it_gives_back_the_ended_watch(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A typed watch with an edited interval is restarted, and its first reading ends it
    at once: the answer is that ended watch, with the edited interval, never a 404."""
    from kiro_crew.dashboard import session_directive_apply_monitor as applier
    from kiro_crew.events.api import HEALTH_GONE
    from kiro_crew.monitoring.models import MonitorOutcome

    world, svc, typed, client = await _typed_setup(home, monkeypatch)

    async def rearm_and_end(
        _state: Any, made_by: str, monitor: Any, loop_id: str, interval: int, *_keys: Any
    ) -> str:
        row = world.row(loop_id)
        await world.source.subscribe(
            made_by,
            row["to"],
            row["source"]["server"],
            row["source"]["event"],
            {**row["source"]["arguments"], "interval_secs": interval},
            "",
            kind="watch",
            state={
                **pr_watch.new_state(
                    dataclasses.replace(
                        monitor,
                        outcome=MonitorOutcome.SUCCESS,
                        stopped_reason="review_ready",
                        cadence_secs=interval,
                    )
                ),
                "slot": SLOT,
            },
        )
        world.source._events.set_health(loop_id, HEALTH_GONE, "review_ready")
        return "armed"

    monkeypatch.setattr(applier, "restart_events_watch", rearm_and_end)
    try:
        edited = await client.patch(f"/api/monitors/{typed}", json={"cadence_secs": 120})
        assert edited.status == 200, await edited.text()
        await client.post(f"/api/monitors/{typed}/stop")
        event_bridge.bridge_of(svc).changed(world.row(typed))  # type: ignore[union-attr]
        restarted = await client.post(f"/api/monitors/{typed}/restart")
        assert restarted.status == 200, await restarted.text()
        body = await restarted.json()
        assert body["monitor"]["id"] == typed and body["monitor"]["active"] is False
        assert world.watch(typed).outcome is MonitorOutcome.SUCCESS, "ended on its reading"
        assert world.watch(typed).cadence_secs == 120, "with its edited interval"
        assert world.row(typed)["health"] == HEALTH_GONE, "and nothing polls it again"
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True])
async def test_a_switch_watch_restarts_where_this_gateway_routes_it(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch, switch: bool
) -> None:
    """A stopped watch armed under ``channel_servers.watches_on_events`` restarts on
    today's engine while this gateway does not route there, on the same pull request,
    and its stopped row goes; with the switch on it restarts on its own row."""
    from kiro_crew.dashboard import session_directive_apply_monitor as applier
    from kiro_crew.dashboard import watches_on_events

    world, svc, typed, client = await _typed_setup(home, monkeypatch)
    app_state = client.server.app["state"]  # type: ignore[attr-defined]
    app_state._slots[SLOT].is_closing = False
    app_state.get_slot.return_value = app_state._slots[SLOT]  # The arm's own tab.
    state = world.row(typed)["state"]
    world.source._events.set_state(typed, {**state, "under_switch": True, "chat_mode": True})
    monkeypatch.setattr(
        watches_on_events, "_facts", watches_on_events._Facts(switch=switch, events_path=True)
    )
    target = world.watch(typed).target
    rearmed: list[str] = []

    async def rearm(_state: Any, _made_by: str, _monitor: Any, loop_id: str, *_a: Any) -> str:
        rearmed.append(loop_id)
        raise AssertionError("armed on the Event service")

    monkeypatch.setattr(applier, "restart_events_watch", rearm)
    try:
        await client.post(f"/api/monitors/{typed}/stop")
        event_bridge.bridge_of(svc).changed(world.row(typed))  # type: ignore[union-attr]
        restarted = await client.post(f"/api/monitors/{typed}/restart")
        if switch:
            assert rearmed == [typed], "on its own row, as an opt-in watch restarts"
            return
        assert restarted.status == 200, await restarted.text()
        body = await restarted.json()
        assert body["monitor"]["id"] != typed and body["monitor"]["active"] is True
        own = svc._loops[body["monitor"]["id"]]
        assert own.slot_key == SLOT and own.monitor.target == target, "the same pull request"
        assert rearmed == [] and world.source._events.get(typed) is None, "its row went"
    finally:
        await client.close()
        svc.stop()


@pytest.mark.asyncio
async def test_a_switch_watch_restart_onto_todays_engine_leaves_the_chats_loop_alone(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat armed a loop on today's engine after the watch stopped: the Restart is
    refused with nothing changed, the loop still runs and the stopped watch stays."""
    from kiro_crew.dashboard import watches_on_events

    world, svc, typed, client = await _typed_setup(home, monkeypatch)
    app_state = client.server.app["state"]  # type: ignore[attr-defined]
    app_state._slots[SLOT].is_closing = False
    app_state.get_slot.return_value = app_state._slots[SLOT]
    state = world.row(typed)["state"]
    world.source._events.set_state(typed, {**state, "under_switch": True, "chat_mode": True})
    monkeypatch.setattr(
        watches_on_events, "_facts", watches_on_events._Facts(switch=False, events_path=True)
    )
    try:
        await client.post(f"/api/monitors/{typed}/stop")
        event_bridge.bridge_of(svc).changed(world.row(typed))  # type: ignore[union-attr]
        mine = await svc.add(
            slot_key=SLOT, message="check the build", idle_secs=3600, replace_existing=False
        )
        restarted = await client.post(f"/api/monitors/{typed}/restart")
        assert restarted.status == 409, await restarted.text()
        assert svc.get_by_id(mine.id) is not None and svc._loops[mine.id].active
        assert world.source._events.get(typed) is not None, "the stopped watch stays"
    finally:
        await client.close()
        svc.stop()
