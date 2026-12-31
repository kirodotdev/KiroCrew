"""The two MCP subscription switches and the resource wakes' timing apply with no restart.

``mcp_gateway.resource_subscriptions.enabled`` and ``mcp_gateway.event_subscriptions.enabled``
start and stop their service on the running broker's daemon, and a running resource
service takes a new ``wake_window_secs`` and ``wakes_per_day`` in place
(:mod:`kiro_crew.dashboard.mcp_subscription_switches`). With no broker up only the
remote-only resource service can start, and the next broker's ready step reads the
switches from the config in force.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.dashboard import mcp_subscription_switches as switches
from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscriptions_retire import set_active_service
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import default_timeout

_SUBSCRIPTION = GatewayOrchestrator._MCP_SUBSCRIPTIONS_SUBSCRIPTION


def _cfg(
    *, resource: bool = False, events: bool = False, window: float = 60.0, per_day: int = 48
) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.resource_subscriptions.enabled = resource
    cfg.mcp_gateway.resource_subscriptions.wake_window_secs = window
    cfg.mcp_gateway.resource_subscriptions.wakes_per_day = per_day
    cfg.mcp_gateway.event_subscriptions.enabled = events
    return cfg


def _change(old: KiroCrewConfig, new: KiroCrewConfig, *paths: str) -> ConfigChange:
    return ConfigChange(old=old, new=new, changed=frozenset(paths))


def _orch(boot: KiroCrewConfig, *, broker: bool = True) -> Any:
    ready = asyncio.Event()
    ready.set()
    return SimpleNamespace(
        _cfg=boot,
        _mcp_gateway_manager=(
            SimpleNamespace(socket_path=Path("/nonexistent/gw.sock")) if broker else None
        ),
        _mcp_launch_approval_ready=ready,
        _background_tasks=set(),
        _mcp_resource_subscription_task=None,
        _mcp_event_subscription_task=None,
        _mcp_resource_wake_sinks=(),
        _mcp_resource_wake_timing=(0.0, 0),
        _mcp_broker_stubs=frozenset({"files"}),
        dashboard_state=None,
    )


class _FakeService:
    def __init__(self) -> None:
        self.wakes_per_day: int | None = None


@pytest.fixture
def service_calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The resource service's start and stop, recorded; the start builds its sink and
    publishes the service as the process's active one, as the real start does."""
    calls: dict[str, Any] = {"started": asyncio.Event(), "stopped": 0, "service": None}

    async def start(socket_path: Any, settings: Any, sink: Any, **_: Any) -> Any:
        service = _FakeService()
        sink(service)
        set_active_service(service)  # type: ignore[arg-type]
        calls["service"] = service
        calls["started"].set()
        return service

    async def stop() -> None:
        set_active_service(None)
        calls["stopped"] += 1

    monkeypatch.setattr(rs, "start_active_service", start)
    monkeypatch.setattr(rs, "stop_active_service", stop)
    yield calls
    set_active_service(None)


@pytest.fixture
def event_calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The MCP event source's start, recorded, and the close of what it started."""
    from kiro_crew.dashboard import mcp_event_sink

    calls: dict[str, Any] = {"started": asyncio.Event(), "closed": asyncio.Event()}

    class _Source:
        async def close(self) -> None:
            calls["closed"].set()

    async def start(orch: Any, socket_path: Any, servers: Any, *, home: Path) -> Any:
        calls["servers"] = servers()
        calls["started"].set()
        return _Source()

    monkeypatch.setattr(mcp_event_sink, "start_mcp_events", start)
    return calls


async def _bounded(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), default_timeout())


def test_the_four_settings_are_live() -> None:
    for path in switches.PATHS:
        assert not requires_restart(path), path


def test_the_gateway_subscribes_the_four_settings() -> None:
    fake = SimpleNamespace(
        **{
            name: (lambda change: None)
            for name in (
                "_on_session_environment_config_change",
                "_on_channel_config_change",
                "_on_slack_config_change",
                "_on_default_agent_config_change",
                "_on_mcp_subscription_config_change",
                "_on_channel_servers_config_change",
            )
        },
        _SLACK_APPLIER_PREFIXES=GatewayOrchestrator._SLACK_APPLIER_PREFIXES,
        _CHANNEL_SERVERS_SUBSCRIPTION=GatewayOrchestrator._CHANNEL_SERVERS_SUBSCRIPTION,
        _MCP_SUBSCRIPTIONS_SUBSCRIPTION=_SUBSCRIPTION,
        _approval_mode=None,
        _no_dashboard=False,
    )
    GatewayOrchestrator._register_config_appliers(fake)  # type: ignore[arg-type]
    try:
        (sub,) = [s for s in fake._config_subs if s.name == _SUBSCRIPTION]
        assert sub.prefixes == switches.PATHS
    finally:
        for sub in fake._config_subs:
            sub.cancel()
    assert GatewayOrchestrator._on_mcp_subscription_config_change is not None


@pytest.mark.asyncio
async def test_turning_resource_subscriptions_on_and_off_starts_and_stops_the_service(
    service_calls: dict[str, Any],
) -> None:
    off, on = _cfg(), _cfg(resource=True)
    orch = _orch(off)

    await switches.apply_switches(orch, _change(off, on, switches.RESOURCE_ENABLED))
    await _bounded(service_calls["started"])
    assert switches.resource_subscriptions_running(orch)
    assert service_calls["service"].wakes_per_day == 48

    await switches.apply_switches(orch, _change(on, off, switches.RESOURCE_ENABLED))
    assert not switches.resource_subscriptions_running(orch)
    assert orch._mcp_resource_subscription_task is None
    assert service_calls["stopped"] == 1


@pytest.mark.asyncio
async def test_a_new_window_and_daily_limit_reach_the_running_service(
    service_calls: dict[str, Any],
) -> None:
    off, on = _cfg(), _cfg(resource=True)
    orch = _orch(off)
    await switches.apply_switches(orch, _change(off, on, switches.RESOURCE_ENABLED))
    await _bounded(service_calls["started"])
    (dispatcher,) = orch._mcp_resource_wake_sinks
    assert isinstance(dispatcher, ResourceWakeDispatcher)
    assert (dispatcher._window, dispatcher._limit) == (60.0, 48)

    moved = _cfg(resource=True, window=5.0, per_day=3)
    await switches.apply_switches(
        orch, _change(on, moved, switches.WAKE_WINDOW, switches.WAKES_PER_DAY)
    )

    assert (dispatcher._window, dispatcher._limit) == (5.0, 3)
    assert service_calls["service"].wakes_per_day == 3
    # The service kept running: a retime is no restart.
    assert switches.resource_subscriptions_running(orch)
    assert service_calls["stopped"] == 0
    await switches.stop_resource_subscriptions(orch)


@pytest.mark.asyncio
async def test_with_no_broker_up_nothing_starts_and_the_next_ready_step_reads_the_live_switch(
    service_calls: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    off, on = _cfg(), _cfg(resource=True)
    orch = _orch(off, broker=False)

    await switches.apply_switches(orch, _change(off, on, switches.RESOURCE_ENABLED))
    assert not switches.resource_subscriptions_running(orch)

    # The broker comes up while the snapshot says on and the boot copy says off.
    monkeypatch.setattr(live, "snapshot", lambda: on)
    orch._mcp_gateway_manager = SimpleNamespace(socket_path=Path("/nonexistent/gw.sock"))
    switches.start_with_broker(orch, orch._mcp_gateway_manager)
    await _bounded(service_calls["started"])
    assert switches.resource_subscriptions_running(orch)
    await switches.stop_resource_subscriptions(orch)


@pytest.mark.asyncio
async def test_with_no_broker_up_the_switch_runs_the_remote_only_service(
    service_calls: dict[str, Any],
) -> None:
    """Remote (url) subscriptions need no broker socket, so the switch starts and
    stops their service with none up, and the event source still waits for one."""
    off = _cfg()
    on = _cfg(resource=True, events=True)
    on.mcp_gateway.resource_subscriptions.remote_enabled = True
    orch = _orch(off, broker=False)

    await switches.apply_switches(
        orch, _change(off, on, switches.RESOURCE_ENABLED, switches.EVENTS_ENABLED)
    )
    await _bounded(service_calls["started"])
    assert switches.resource_subscriptions_running(orch)
    assert orch._mcp_subscriptions_remote_only is True
    assert not switches.event_subscriptions_running(orch)

    await switches.apply_switches(orch, _change(on, off, switches.RESOURCE_ENABLED))
    assert not switches.resource_subscriptions_running(orch)
    assert orch._mcp_subscriptions_remote_only is False
    assert service_calls["stopped"] == 1


@pytest.mark.asyncio
async def test_a_ready_broker_replaces_the_remote_only_service(
    service_calls: dict[str, Any],
) -> None:
    on = _cfg(resource=True)
    on.mcp_gateway.resource_subscriptions.remote_enabled = True
    orch = _orch(on, broker=False)
    switches.start_remote_only_subscriptions(orch, on)
    await _bounded(service_calls["started"])
    remote_only = orch._mcp_resource_subscription_task

    service_calls["started"].clear()
    orch._mcp_gateway_manager = SimpleNamespace(socket_path=Path("/nonexistent/gw.sock"))
    switches.start_with_broker(orch, orch._mcp_gateway_manager)
    await _bounded(service_calls["started"])

    assert remote_only.done() and service_calls["stopped"] == 1
    assert orch._mcp_subscriptions_remote_only is False
    assert switches.resource_subscriptions_running(orch)
    await switches.stop_resource_subscriptions(orch)


@pytest.mark.asyncio
async def test_a_discarded_mcp_gateway_section_defers_and_keeps_the_service(
    service_calls: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    off, on = _cfg(), _cfg(resource=True)
    orch = _orch(off)
    await switches.apply_switches(orch, _change(off, on, switches.RESOURCE_ENABLED))
    await _bounded(service_calls["started"])

    torn = KiroCrewConfig(_degraded_sections=frozenset({"mcp_gateway"}))
    with pytest.raises(ConfigDeferred) as deferred:
        await switches.apply_switches(orch, _change(on, torn, switches.RESOURCE_ENABLED))
    assert deferred.value.paths == {switches.RESOURCE_ENABLED}
    assert switches.resource_subscriptions_running(orch)
    assert service_calls["stopped"] == 0

    # A broker restarted meanwhile reads the boot copy, never the discarded defaults.
    monkeypatch.setattr(live, "snapshot", lambda: torn)
    assert switches.config_in_force(orch) is orch._cfg
    await switches.stop_resource_subscriptions(orch)


@pytest.mark.asyncio
async def test_turning_event_subscriptions_on_and_off_starts_and_stops_the_event_source(
    event_calls: dict[str, Any],
) -> None:
    off, on = _cfg(), _cfg(events=True)
    orch = _orch(off)

    await switches.apply_switches(orch, _change(off, on, switches.EVENTS_ENABLED))
    await _bounded(event_calls["started"])
    # The broker's own stubbed set, the one its daemon serves.
    assert event_calls["servers"] == frozenset({"files"})
    assert switches.event_subscriptions_running(orch)

    await switches.apply_switches(orch, _change(on, off, switches.EVENTS_ENABLED))
    await _bounded(event_calls["closed"])
    assert not switches.event_subscriptions_running(orch)


@pytest.mark.asyncio
async def test_a_timing_change_leaves_the_event_source_alone(
    event_calls: dict[str, Any], service_calls: dict[str, Any]
) -> None:
    both = _cfg(resource=True, events=True)
    orch = _orch(both)
    switches.start_with_broker(orch, orch._mcp_gateway_manager)
    await _bounded(event_calls["started"])
    await _bounded(service_calls["started"])
    task = orch._mcp_event_subscription_task

    moved = _cfg(resource=True, events=True, per_day=1)
    await switches.apply_switches(orch, _change(both, moved, switches.WAKES_PER_DAY))

    assert orch._mcp_event_subscription_task is task and not task.done()
    await switches.stop_event_subscriptions(orch)
    await switches.stop_resource_subscriptions(orch)


@pytest.mark.asyncio
async def test_a_switch_apply_that_fails_on_the_queue_is_delivered_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The warning says the services keep their settings until a later try succeeds."""
    from kiro_crew.config.component_restart import PartRestarts
    from kiro_crew.slack.gateway_runtime import mcp_broker

    async def _fails(orch: Any, change: ConfigChange) -> None:
        raise RuntimeError("the broker went away")

    monkeypatch.setattr(switches, "apply_switches", _fails)
    stale: list[frozenset[str]] = []
    watcher = SimpleNamespace(_mark_stale=lambda sub, paths: stale.append(paths))
    orch = _orch(_cfg())
    orch._part_restarts = PartRestarts()
    orch._MCP_SUBSCRIPTIONS_SUBSCRIPTION = _SUBSCRIPTION
    orch._config_subs = [SimpleNamespace(name=_SUBSCRIPTION, _watch=watcher)]

    await mcp_broker._on_mcp_subscription_config_change(
        orch, _change(_cfg(), _cfg(events=True), switches.EVENTS_ENABLED)
    )
    tail = orch._part_restarts._tail
    assert tail is not None
    await asyncio.wait_for(tail, default_timeout())
    assert stale == [frozenset({switches.EVENTS_ENABLED})]


@pytest.mark.asyncio
async def test_a_queued_restart_starts_on_the_settings_saved_since(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restart that waited behind another starts on what is in force when it runs."""
    queued = _cfg(resource=True, per_day=48)
    newer = _cfg(resource=True, per_day=2)
    seen: list[int] = []

    def start(orch: Any, socket_path: Any, cfg: KiroCrewConfig) -> None:
        seen.append(cfg.mcp_gateway.resource_subscriptions.wakes_per_day)

    monkeypatch.setattr(switches, "start_resource_subscriptions", start)
    monkeypatch.setattr(live, "snapshot", lambda: newer)
    assert await switches.restart_resource_subscriptions(_orch(queued), queued)
    assert seen == [2]
