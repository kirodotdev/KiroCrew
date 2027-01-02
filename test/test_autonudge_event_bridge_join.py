"""The auto-nudge service and the Event source of watch rows join whichever starts second.

Nothing orders the two at a gateway's start: the source binds from a background task
(``mcp_watch_turns.bind``) and the service starts later in the boot path
(``nudge_wiring``, then ``mcp_watch_turns.service_started``). Each order ends with one
bridge, one subscription and the rows read, so the popover, the Automations page,
``monitor_inspect``, the stop tools and ``person_stopped`` all see the watches. A source
that closes while it is being read leaves nothing read, and with none bound the answers
say the watches are not running, never "try again" without end, and the agent's arm over
a stop a person may have kept is held.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_quiet_loops as quiet
from aiohttp.test_utils import TestClient, TestServer
from test_autonudge_routes_event_watch import _app, quiet_sel  # noqa: F401
from test_events_watch_turn_limits import SLOT, _gated_defaults, _World  # noqa: F401

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import event_bridge
from kiro_crew.dashboard import mcp_wake_held, mcp_watch_turns
from kiro_crew.dashboard.handlers import automations
from kiro_crew.dashboard.handlers import autonudge as handler
from kiro_crew.dashboard.session_directive_apply import apply_session_directive

key, home = quiet.key, quiet.home


def _bridges(svc: AutoNudgeService) -> list[Any]:
    return [b for b in svc._bridges if isinstance(b, event_bridge.EventBridge)]


async def _inspect(monkeypatch: pytest.MonkeyPatch, svc: AutoNudgeService) -> dict[str, Any]:
    from test_autonudge_handlers_cov80 import _body, _mk

    monkeypatch.setattr(handler, "_autonudge_get", lambda: svc)
    monkeypatch.setattr(handler, "sel", lambda: MagicMock())
    request = _mk(
        "GET",
        "/api/autonudge/session-monitor",
        headers={"X-Session-Key": f"dashboard:{SLOT}"},
        internal_auth=True,
    )
    return dict(_body(await handler.api_session_monitor_get(request)))


@pytest.mark.asyncio
async def test_a_source_bound_before_the_service_is_joined_when_the_service_starts(
    key: None, home: Path, quiet_sel: None, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Source first: it binds while no service runs, so it joins nothing. The service's
    start joins it, and every reader sees the watches from then on."""
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    world = _World(home / "events")
    gated = await world.arm_gated()
    await world.bind()
    svc = AutoNudgeService(base_dir=home / "nudges")
    assert _bridges(svc) == [], "bound before the service: nothing joined yet"
    assert event_bridge.loading_note(svc) == event_bridge.LOADING_NOTE, "bound, not read"
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        await mcp_watch_turns.service_started(svc)
        (bridge,) = _bridges(svc)
        assert bridge.known and event_bridge.loading_note(svc) == ""
        # The popover's routes.
        monkeypatch.setattr(handler, "_autonudge_get", lambda: svc)
        client = TestClient(TestServer(_app(MagicMock(running=False))))
        await client.start_server()
        try:
            listed = await (await client.get("/api/autonudge")).json()
            assert [loop["id"] for loop in listed["loops"]] == [gated]
            read = await (await client.get(f"/api/autonudge/slot/{SLOT}")).json()
            assert read["loop"]["id"] == gated
        finally:
            await client.close()
        # The Automations page and monitor_inspect.
        assert [job["id"] for job in automations._autonudge_jobs(svc)] == [gated]
        assert (await _inspect(monkeypatch, svc))["autonudge_loop"]["id"] == gated
        # The stop tool reaches it.
        said = await apply_session_directive(
            object(), SimpleNamespace(key=SLOT, _app=""), f"dashboard:{SLOT}", "autonudge_stop", {}
        )
        assert gated in said and world.source._events.get(gated) is None
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_person_stopped_reads_a_watch_of_a_source_bound_first(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop a person kept on a watch is read once the service joined the source that
    bound first, so the agent's arm over it is refused."""
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    world = _World(home / "events")
    typed = await world.arm_typed()
    await world.bind()
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        assert event_bridge.person_stopped(svc, SLOT) is None and event_bridge.unread(svc)
        await mcp_watch_turns.service_started(svc)
        (bridge,) = _bridges(svc)
        bridge._find = lambda: world.source
        await bridge.stop_monitor(typed, by_agent=False)
        found = event_bridge.person_stopped(svc, SLOT)
        assert found is not None and found.id == typed and not event_bridge.unread(svc)
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_either_order_and_again_leave_one_bridge_and_one_subscription(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Service first, then the source; the service started again; the source bound again;
    a service put in place later: each join keeps one bridge and one subscription."""
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    world = _World(home / "events")
    gated = await world.arm_gated()
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    before = len(svc._observers)
    try:
        await mcp_watch_turns.service_started(svc)  # No source yet: nothing to join.
        assert _bridges(svc) == []
        await world.bind()  # Service first: the source joins it.
        await mcp_watch_turns.service_started(svc)
        await world.bind()
        (bridge,) = _bridges(svc)
        assert len(svc._observers) == before + 1, "one subscription"
        assert [v.id for v in event_bridge.with_watches(svc)] == [gated]
        later = AutoNudgeService(base_dir=home / "nudges2")  # Replaced, started late.
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: later)
        await mcp_watch_turns.service_started(later)
        assert [v.id for v in event_bridge.with_watches(later)] == [gated]
        later.stop()
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_source_that_closes_while_it_is_read_leaves_nothing_read(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    world = _World(home / "events")
    await world.arm_gated()
    svc = AutoNudgeService(base_dir=home / "nudges")
    read = world.source._events.rows_of_kind

    def closing(kind: str) -> Any:
        event_bridge.unbind(svc)  # The source went while its rows were read.
        return read(kind)

    monkeypatch.setattr(world.source._events, "rows_of_kind", closing)
    try:
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None and not bridge.known and bridge.views() == []
        assert event_bridge.loading_note(svc) == event_bridge.NOT_RUNNING_NOTE
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_source_that_never_starts_is_said_not_running(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the switch on and no source: the stop and update tools say the watches are
    not running (no "try again" without end, no "nothing to stop"), and monitor_inspect
    says unavailable. The agent's arm held then: ``test_monitor_watch_events``."""
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        slot = SimpleNamespace(key=SLOT, _app="")
        stop = await apply_session_directive(
            object(), slot, f"dashboard:{SLOT}", "autonudge_stop", {}
        )
        assert stop == event_bridge.NOT_RUNNING_NOTE
        update = await apply_session_directive(
            object(), slot, f"dashboard:{SLOT}", "monitor_update", {"patch": {"idle_secs": 90}}
        )
        assert update == event_bridge.NOT_RUNNING_NOTE
        inspected = await _inspect(monkeypatch, svc)
        assert inspected.get("event_watches_unavailable") is True
        assert "event_watches_loading" not in inspected
        assert event_bridge.unread(svc)
    finally:
        svc.stop()
