"""A broker or subscription setting restarts that part alone, never the whole gateway.

The MCP broker (every ``mcp_gateway.*`` setting the daemon or the rewriter reads at
its start, and ``mcp.extra_path_dirs``) restarts through the same stop-then-start a
Share press runs (``_apply_mcp_stub``): open chats relaunch with their conversation
kept (``reset_sessions``), and a running turn finishes first. The resource
subscription service (``event_service``, ``remote_enabled``) stops and starts again on
the broker's daemon; its store stays, so every subscription it holds resumes. A
setting MCP Management writes and applies by itself (the routed set, a server's
Share decision, its working-folder answers) restarts nothing a second time.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import part_restarters
from kiro_crew.config import component_restart
from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.dashboard import mcp_subscription_switches as switches
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import default_timeout

BROKER_FIELDS = (
    "mcp_gateway.forward_declared_env",
    "mcp_gateway.socket_path",
    "mcp_gateway.overlay_dir",
    "mcp_gateway.idle_timeout_secs",
    "mcp_gateway.max_backends",
    "mcp_gateway.spawn_concurrency_initial",
    "mcp_gateway.spawn_concurrency_min",
    "mcp_gateway.spawn_concurrency_max",
    "mcp_gateway.spawn_queue_wait_secs",
    "mcp_gateway.initialize_timeout_secs",
    "mcp_gateway.host_budget_max_procs",
    "mcp_gateway.host_budget_max_rss_mb",
    "mcp_gateway.host_budget_max_fds",
    "mcp_gateway.stub_servers",
    "mcp_gateway.poolable_servers",
    "mcp_gateway.stub_overrides",
    "mcp_gateway.cwd_use",
    "mcp_gateway.cwd_use_launch",
    "mcp_gateway.pool_identity_env",
    "mcp_gateway.prewarm_count",
    "mcp_gateway.keep_alive_servers",
    "mcp_gateway.read_buffer_limit_bytes",
    "mcp_gateway.response_spill_threshold_bytes",
    "mcp.extra_path_dirs",
)
SUBSCRIPTION_FIELDS = (
    "mcp_gateway.resource_subscriptions.event_service",
    "mcp_gateway.resource_subscriptions.remote_enabled",
)


def test_the_broker_and_subscription_settings_restart_their_part() -> None:
    assert set(component_restart.component_paths("mcp_broker")) == set(BROKER_FIELDS)
    assert set(component_restart.component_paths("mcp_subscriptions")) == set(SUBSCRIPTION_FIELDS)
    for path in BROKER_FIELDS + SUBSCRIPTION_FIELDS:
        assert not requires_restart(path), path


def _cfg(stub: list[str]) -> SimpleNamespace:
    """A config whose read found both files whole, as ``live.load_last_valid`` checks."""
    return SimpleNamespace(
        mcp_gateway=SimpleNamespace(
            stub_servers=list(stub), resource_subscriptions=McpResourceSubscriptionsConfig()
        ),
        _base_unreadable=False,
        _overlay_unreadable=False,
    )


def _broker_orch(monkeypatch: pytest.MonkeyPatch, *, start_fails: bool = False) -> Any:
    """A gateway serving ``alpha-mcp`` on a running broker, its lifecycle recorded."""
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = _cfg(["alpha-mcp"])
    old = MagicMock(name="old-broker")
    orch._mcp_gateway_manager = old
    orch._mcp_gateway_pending = None
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    orch.dashboard_state = SimpleNamespace(_mcp_gateway_manager=old)
    orch.sessions = SimpleNamespace(refresh_defaults=AsyncMock(), destroy=AsyncMock())
    calls: list[tuple[str, frozenset[str]]] = []

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        calls.append(("init", frozenset(stub_servers or ())))
        orch._mcp_stub_servers_started = frozenset(stub_servers or ())
        if not start_fails:
            orch._mcp_gateway_manager = MagicMock(name="new-broker")

    async def _stop() -> None:
        calls.append(("stop", frozenset()))
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    # The apply re-reads the saved config; this gateway's is the one above.
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )
    orch.calls = calls
    orch.reset = AsyncMock(return_value=3)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sessions.reset_sessions", orch.reset)
    return orch


def _change(*paths: str, new: Any = None) -> ConfigChange:
    return ConfigChange(old=KiroCrewConfig(), new=new or KiroCrewConfig(), changed=frozenset(paths))


@pytest.mark.asyncio
async def test_mcp_broker_restarts_alone_and_open_chats_survive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = _broker_orch(monkeypatch)
    old = orch._mcp_gateway_manager

    await part_restarters.RESTARTERS["mcp_broker"](orch, _change("mcp_gateway.max_backends"))

    # A new daemon on the set already served, read from the saved settings.
    assert orch.calls == [("stop", frozenset()), ("init", frozenset({"alpha-mcp"}))]
    assert orch._mcp_gateway_manager is not old
    assert orch.dashboard_state._mcp_gateway_manager is orch._mcp_gateway_manager
    # Each chat relaunches with its conversation (a running one once its turn ends);
    # none is destroyed.
    orch.reset.assert_awaited_once_with(orch.dashboard_state)
    orch.sessions.destroy.assert_not_awaited()


@pytest.mark.asyncio
async def test_mcp_broker_restart_failure_reports_and_retries_the_start(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One socket holds one daemon, so the old broker is gone before the new one
    starts; a start that does not come up is retried by the broker's own loop and
    reported, and the restarter does not stop it again every tick."""
    orch = _broker_orch(monkeypatch, start_fails=True)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.part_restarters"):
        await part_restarters.RESTARTERS["mcp_broker"](orch, _change("mcp_gateway.socket_path"))

    assert orch.calls == [("stop", frozenset()), ("init", frozenset({"alpha-mcp"}))]
    assert "the MCP broker" in caplog.text


@pytest.mark.asyncio
async def test_a_routed_set_change_alone_is_the_share_press_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = _broker_orch(monkeypatch)
    apply = AsyncMock(return_value={"applied": True})
    monkeypatch.setattr(orch, "_apply_mcp_stub", apply)

    await part_restarters.RESTARTERS["mcp_broker"](orch, _change("mcp_gateway.stub_servers"))

    # The running daemon may take an added or dropped server in place, with no restart.
    apply.assert_awaited_once_with(restart=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "mcp_gateway.stub_servers",
        "mcp_gateway.poolable_servers",
        "mcp_gateway.stub_overrides.alpha-mcp",
        "mcp_gateway.cwd_use.alpha-mcp",
        "mcp_gateway.cwd_use_launch.alpha-mcp",
    ],
)
async def test_a_setting_a_share_press_writes_stops_no_broker_and_resets_no_chat(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    # The press has applied what it wrote; the restarter that follows on the next
    # tick must not stop the broker a second time and reset every chat.
    orch = _broker_orch(monkeypatch)
    old = orch._mcp_gateway_manager

    await part_restarters.RESTARTERS["mcp_broker"](orch, _change(path))

    assert orch.calls == []
    assert orch._mcp_gateway_manager is old
    orch.reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_share_press_setting_beside_a_daemon_setting_restarts_the_broker_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = _broker_orch(monkeypatch)

    await part_restarters.RESTARTERS["mcp_broker"](
        orch, _change("mcp_gateway.cwd_use.alpha-mcp", "mcp_gateway.idle_timeout_secs")
    )

    assert orch.calls == [("stop", frozenset()), ("init", frozenset({"alpha-mcp"}))]
    orch.reset.assert_awaited_once_with(orch.dashboard_state)


def _served_answers(orch: Any, answers: dict[str, str]) -> AsyncMock:
    """The broker serves *answers*; its ``_apply_mcp_stub`` is recorded."""
    orch._mcp_rewrite_inputs = {"cwd_answers": dict(answers), "cwd_bindings": {}}
    apply = AsyncMock(return_value={"applied": True})
    orch._apply_mcp_stub = apply
    return apply


@pytest.mark.asyncio
async def test_a_hand_edited_folder_answer_names_its_server_to_the_broker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Clearing ``not_used`` keeps the server in the routed set; its target still moves.
    orch = _broker_orch(monkeypatch)
    apply = _served_answers(orch, {"alpha-mcp": "not_used"})

    await part_restarters.RESTARTERS["mcp_broker"](
        orch, _change("mcp_gateway.cwd_use.alpha-mcp", new=KiroCrewConfig())
    )

    # In place first, the broker restarted when the daemon cannot take it.
    apply.assert_awaited_once_with(restart=False, servers=["alpha-mcp"], launch_approved=True)


@pytest.mark.asyncio
async def test_a_folder_answer_the_broker_serves_already_names_no_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A Share press applied its answer before the watcher saw it.
    orch = _broker_orch(monkeypatch)
    apply = _served_answers(orch, {"alpha-mcp": "not_used"})
    new = KiroCrewConfig()
    new.mcp_gateway.cwd_use = {"alpha-mcp": "not_used"}

    await part_restarters.RESTARTERS["mcp_broker"](
        orch, _change("mcp_gateway.cwd_use.alpha-mcp", new=new)
    )

    apply.assert_awaited_once_with(restart=False)


@pytest.mark.asyncio
async def test_a_broker_restart_runs_off_the_watchers_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop that drains past the applier bound finishes, and the start follows."""
    from kiro_crew.config import live

    live.reset_for_tests()
    monkeypatch.setattr(live, "APPLIER_TIMEOUT_SECS", 0.0)
    orch = _broker_orch(monkeypatch)
    orch._background_tasks = set()
    draining = asyncio.Event()
    drained = asyncio.Event()
    stop = orch._stop_mcp_broker

    async def _slow_stop() -> None:
        draining.set()
        await drained.wait()
        await stop()

    monkeypatch.setattr(orch, "_stop_mcp_broker", _slow_stop)
    subs = part_restarters.register_restarters(orch)
    try:
        await live.watch()._dispatch(_change("mcp_gateway.max_backends"))
        await asyncio.wait_for(draining.wait(), timeout=default_timeout())
        assert orch.calls == []
        drained.set()
        await asyncio.wait_for(asyncio.gather(*orch._background_tasks), timeout=default_timeout())
        assert orch.calls == [("stop", frozenset()), ("init", frozenset({"alpha-mcp"}))]
        orch.reset.assert_awaited_once_with(orch.dashboard_state)
        assert not live.watch()._stale
    finally:
        for sub in subs:
            sub.cancel()
        live.reset_for_tests()


@pytest.mark.asyncio
async def test_with_nothing_routed_the_next_broker_reads_the_new_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = _broker_orch(monkeypatch)
    orch._cfg = _cfg([])
    orch._mcp_gateway_manager = None
    orch._mcp_stub_servers_started = frozenset()

    await part_restarters.RESTARTERS["mcp_broker"](orch, _change("mcp_gateway.idle_timeout_secs"))

    assert orch.calls == []
    orch.reset.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("section", ["mcp_gateway", "mcp"])
async def test_a_degraded_section_restarts_no_broker(
    monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    orch = _broker_orch(monkeypatch)
    degraded = KiroCrewConfig(_degraded_sections=frozenset({section}))
    with pytest.raises(ConfigDeferred):
        await part_restarters.RESTARTERS["mcp_broker"](
            orch, _change("mcp_gateway.max_backends", "mcp.extra_path_dirs", new=degraded)
        )
    assert orch.calls == []


def _subscriptions_orch(*, running: bool = True) -> Any:
    orch = SimpleNamespace(
        _mcp_gateway_manager=MagicMock(name="broker"),
        _mcp_resource_subscription_task=None,
        _mcp_resource_wake_sinks=(),
        _background_tasks=set(),
    )
    if running:
        orch._mcp_resource_subscription_task = asyncio.get_running_loop().create_future()
    return orch


def _subscriptions_on(**fields: Any) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.resource_subscriptions.enabled = True
    for name, value in fields.items():
        setattr(cfg.mcp_gateway.resource_subscriptions, name, value)
    return cfg


@pytest.fixture
def held_service(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record each subscription service start and stop, as the switches run them."""
    events: list[Any] = []

    def start(orch: Any, socket_path: Any, cfg: Any, **kwargs: Any) -> None:
        events.append(("start", socket_path(), cfg, kwargs.get("remote_only", False)))
        orch._mcp_resource_subscription_task = asyncio.get_running_loop().create_future()

    async def stop(orch: Any) -> None:
        events.append(("stop",))
        orch._mcp_resource_subscription_task = None

    monkeypatch.setattr(switches, "start_resource_subscriptions", start)
    monkeypatch.setattr(switches, "stop_resource_subscriptions", stop)
    return events


_REMOTE = "mcp_gateway.resource_subscriptions.remote_enabled"
_EVENTS = "mcp_gateway.resource_subscriptions.event_service"


@pytest.mark.asyncio
async def test_mcp_subscriptions_restarts_alone_and_open_chats_survive(
    held_service: list[Any],
) -> None:
    orch = _subscriptions_orch()
    new = _subscriptions_on(remote_enabled=True)

    await part_restarters.RESTARTERS["mcp_subscriptions"](orch, _change(_REMOTE, new=new))

    # The same broker; the service starts again on the new settings, and the store it
    # restores its subscriptions from stays.
    assert held_service == [("stop",), ("start", orch._mcp_gateway_manager.socket_path, new, False)]


@pytest.mark.asyncio
async def test_mcp_subscriptions_restart_failure_reports_and_starts_on_the_retry(
    held_service: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service stops before its successor starts, as at a broker restart; a start
    that raises is reported by the watcher, whose retry starts the service."""
    orch = _subscriptions_orch()
    new = _subscriptions_on(event_service=True)
    recorded = switches.start_resource_subscriptions

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(switches, "start_resource_subscriptions", refuse)
    with pytest.raises(RuntimeError):
        await part_restarters.RESTARTERS["mcp_subscriptions"](orch, _change(_EVENTS, new=new))
    assert held_service == [("stop",)]

    monkeypatch.setattr(switches, "start_resource_subscriptions", recorded)
    await part_restarters.RESTARTERS["mcp_subscriptions"](orch, _change(_EVENTS, new=new))
    assert held_service == [("stop",), ("start", orch._mcp_gateway_manager.socket_path, new, False)]


@pytest.mark.asyncio
async def test_with_the_switch_off_or_no_broker_nothing_starts(held_service: list[Any]) -> None:
    off = _subscriptions_orch(running=False)
    await part_restarters.RESTARTERS["mcp_subscriptions"](off, _change(_EVENTS))
    no_broker = _subscriptions_orch(running=False)
    no_broker._mcp_gateway_manager = None
    await part_restarters.RESTARTERS["mcp_subscriptions"](
        no_broker, _change(_EVENTS, new=_subscriptions_on())
    )
    assert held_service == []


@pytest.mark.asyncio
async def test_with_no_broker_the_service_restarts_for_remote_subscriptions_alone(
    held_service: list[Any],
) -> None:
    """With no broker up, the remote-only service is stopped and started again on the
    new values, still told which routed stdio servers a broker may serve."""
    orch = _subscriptions_orch()
    orch._mcp_gateway_manager = None
    orch._mcp_pending_stdio = {"local-docs"}
    new = _subscriptions_on(remote_enabled=True, event_service=True)

    await part_restarters.RESTARTERS["mcp_subscriptions"](orch, _change(_EVENTS, new=new))

    assert held_service == [("stop",), ("start", None, new, True)]
    assert orch._mcp_subscriptions_remote_only is True
    assert orch._mcp_pending_stdio == {"local-docs"}


@pytest.mark.asyncio
async def test_turning_remote_subscriptions_off_with_no_broker_stops_the_service(
    held_service: list[Any],
) -> None:
    orch = _subscriptions_orch()
    orch._mcp_gateway_manager = None

    await part_restarters.RESTARTERS["mcp_subscriptions"](
        orch, _change(_REMOTE, new=_subscriptions_on(remote_enabled=False))
    )

    assert held_service == [("stop",)]
    assert orch._mcp_resource_subscription_task is None


@pytest.mark.asyncio
async def test_a_degraded_section_restarts_no_subscription_service(
    held_service: list[Any],
) -> None:
    degraded = KiroCrewConfig(_degraded_sections=frozenset({"mcp_gateway"}))
    with pytest.raises(ConfigDeferred):
        await part_restarters.RESTARTERS["mcp_subscriptions"](
            _subscriptions_orch(), _change(_EVENTS, new=degraded)
        )
    assert held_service == []


@pytest.mark.asyncio
async def test_the_started_service_routes_wakes_by_the_event_service_it_is_handed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route is read from the config the start is handed, not the boot copy."""
    routed: list[bool] = []
    started = asyncio.Event()

    async def through_events(orch: Any, wake_sink: Any, sinks: Any, **_: Any) -> Any:
        routed.append(True)
        return wake_sink

    async def start_active_service(*args: Any, **kwargs: Any) -> None:
        started.set()

    monkeypatch.setattr("kiro_crew.dashboard.resource_event_sink.through_events", through_events)
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service", start_active_service
    )
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service", AsyncMock()
    )
    ready = asyncio.Event()
    ready.set()
    orch = SimpleNamespace(
        _cfg=KiroCrewConfig(),  # the boot copy: event_service off
        _mcp_launch_approval_ready=ready,
        _background_tasks=set(),
        dashboard_state=None,
    )
    switches.start_resource_subscriptions(orch, MagicMock(), _subscriptions_on(event_service=True))
    await asyncio.wait_for(started.wait(), timeout=default_timeout())
    await switches.stop_resource_subscriptions(orch)
    assert routed == [True]
