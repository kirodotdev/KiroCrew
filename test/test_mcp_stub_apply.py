"""A stub change applies at once by restarting the broker, never the gateway.

A routed server's target is in the daemon's environment, set at spawn, and the
agent overlays are written with it, so a changed set needs a new daemon. The
apply restarts the BROKER with the configured set and refreshes session defaults
so new chats read the new overlays; the gateway keeps running. Attached stubs
for retained targets reconnect to the new daemon (``stub.py``), except subscribed
stubs. Every broker restart resets open chats when idle so they replace those
stubs. Dropping a target also resets them. An unchanged set restarts only for a
new launch approval.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config.integration_sections import (
    MANAGED_STUB_LEADER,
    McpResourceSubscriptionsConfig,
)
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import finished, until_parked


def _cfg(stub: list[str]) -> SimpleNamespace:
    """A config whose read found both files whole, as ``live.load_last_valid`` checks."""
    return SimpleNamespace(
        mcp_gateway=SimpleNamespace(
            stub_servers=list(stub), resource_subscriptions=McpResourceSubscriptionsConfig()
        ),
        _base_unreadable=False,
        _overlay_unreadable=False,
    )


def _orch(stub: list[str]) -> GatewayOrchestrator:
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = _cfg(stub)
    orch._mcp_gateway_manager = None
    orch._mcp_gateway_pending = None
    orch.dashboard_state = SimpleNamespace(_mcp_gateway_manager=None)
    orch.sessions = SimpleNamespace(refresh_defaults=AsyncMock())
    return orch


def _pin_broker_calls(monkeypatch, orch: GatewayOrchestrator) -> list[tuple[str, frozenset]]:
    """Record the broker lifecycle calls the apply makes, and act like them."""
    calls: list[tuple[str, frozenset]] = []

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        calls.append(("init", frozenset(stub_servers or ())))
        orch._mcp_stub_servers_started = frozenset(stub_servers or ())
        orch._mcp_gateway_manager = MagicMock(name="new-broker", ping=AsyncMock(return_value=True))

    async def _stop() -> None:
        calls.append(("stop", frozenset()))
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )
    return calls


@pytest.mark.asyncio
async def test_stubbing_the_first_server_starts_the_broker_live(monkeypatch) -> None:
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset()
    calls = _pin_broker_calls(monkeypatch, orch)

    out = await orch._apply_mcp_stub()

    assert calls == [("init", frozenset({"alpha-mcp"}))]
    assert out == {
        "applied": True,
        "restart_required": False,
        "stub_servers": ["alpha-mcp"],
        "sessions_reset": 0,
    }
    assert orch.dashboard_state._mcp_gateway_manager is orch._mcp_gateway_manager
    orch.sessions.refresh_defaults.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_unstubbing_the_last_server_stops_the_broker(monkeypatch) -> None:
    orch = _orch([])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    calls = _pin_broker_calls(monkeypatch, orch)
    reset = AsyncMock(return_value=2)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sessions.reset_sessions", reset)

    out = await orch._apply_mcp_stub()

    assert calls == [("stop", frozenset())]
    assert orch._mcp_gateway_manager is None
    assert out["applied"] is True and out["restart_required"] is False
    assert out["sessions_reset"] == 2
    reset.assert_awaited_once_with(orch.dashboard_state)
    orch.sessions.refresh_defaults.assert_not_awaited()


@pytest.mark.asyncio
async def test_changing_the_set_restarts_the_broker_with_the_configured_set(monkeypatch) -> None:
    orch = _orch(["alpha-mcp", "beta-mcp"])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    calls = _pin_broker_calls(monkeypatch, orch)
    reset = AsyncMock(return_value=2)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sessions.reset_sessions", reset)

    out = await orch._apply_mcp_stub()

    reset.assert_awaited_once_with(orch.dashboard_state)
    assert out["sessions_reset"] == 2
    assert calls == [("stop", frozenset()), ("init", frozenset({"alpha-mcp", "beta-mcp"}))]
    assert out["stub_servers"] == ["alpha-mcp", "beta-mcp"]


@pytest.mark.asyncio
async def test_a_served_set_restarts_so_a_new_launch_reaches_the_daemon(monkeypatch) -> None:
    """The press may have approved a new launch for a name already routed."""
    orch = _orch(["alpha-mcp"])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    calls = _pin_broker_calls(monkeypatch, orch)
    reset = AsyncMock(return_value=2)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sessions.reset_sessions", reset)

    out = await orch._apply_mcp_stub(launch_approved=True)

    reset.assert_awaited_once_with(orch.dashboard_state)
    assert out["sessions_reset"] == 2
    assert [c[0] for c in calls] == ["stop", "init"]


@pytest.mark.asyncio
async def test_nothing_routed_before_or_after_restarts_nothing(monkeypatch) -> None:
    orch = _orch([])
    orch._mcp_stub_servers_started = frozenset()
    calls = _pin_broker_calls(monkeypatch, orch)

    out = await orch._apply_mcp_stub()

    assert calls == []
    assert out["applied"] is True
    orch.sessions.refresh_defaults.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_broker_that_fails_to_start_reports_a_restart_needed(monkeypatch) -> None:
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset()
    _pin_broker_calls(monkeypatch, orch)

    async def _init_fails(stub_servers: frozenset[str] | None = None) -> None:
        return None  # downgraded: no manager published

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init_fails)

    out = await orch._apply_mcp_stub()

    assert out["applied"] is False and out["restart_required"] is True


@pytest.mark.asyncio
async def test_the_response_names_the_routed_set_not_the_deprecated_key(monkeypatch) -> None:
    orch = _orch(["alpha-mcp"])
    _pin_broker_calls(monkeypatch, orch)

    out = await orch._apply_mcp_stub()

    assert "stub_servers" in out
    assert "poolable_servers" not in out


@pytest.mark.asyncio
async def test_a_missing_sessions_attribute_is_not_required(monkeypatch) -> None:
    """The callback is wired before the session manager exists on some boots."""
    orch = _orch(["alpha-mcp"])
    orch.sessions = None
    _pin_broker_calls(monkeypatch, orch)

    out = await orch._apply_mcp_stub()

    assert out["applied"] is True


@pytest.mark.asyncio
async def test_a_sharing_toggle_does_not_republish_a_pending_unstub(monkeypatch) -> None:
    """The factory's overlay decision is all-or-nothing on the CONFIGURED list.

    ``config.loader`` passes ``mcp_gateway_overlay`` only when ``stub_servers`` is
    non-empty and otherwise passes None, dropping the gateway out of the path. So
    refreshing session defaults right after the last server was unstubbed hands
    new sessions no overlay at all: they bypass the broker that is still serving
    that stub, and the change the operator was told is pending has taken effect.
    """
    orch = _orch([])  # last server unstubbed -- recorded, not applied
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})  # still served

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        pass

    # Mirrors the real stop, which clears the handle -- without that the manager
    # left behind is a bare MagicMock and the path's `await mgr.ping()` explodes
    # on a non-awaitable, which is a fixture artefact rather than a finding.
    async def _stop() -> None:
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    await orch._apply_mcp_gateway_enabled(True)

    orch.sessions.refresh_defaults.assert_not_awaited()


@pytest.mark.asyncio
async def test_turning_sharing_on_beside_a_pending_stub_reaches_new_sessions(
    monkeypatch, runtime_fabric_on
) -> None:
    """The switch starts the broker for Crew's own servers while a third-party stub waits
    for the restart: the factory built with no overlay must be rebuilt, or every new
    session launches its own copies beside the running broker."""
    orch = _orch(["alpha-mcp", "kirocrew-core"])  # alpha-mcp is pending
    calls = _pin_broker_calls(monkeypatch, orch)
    orch._mcp_stub_servers_started = frozenset()
    monkeypatch.setattr(MagicMock, "ping", AsyncMock(return_value=True), raising=False)

    out = await orch._apply_mcp_gateway_enabled(True)

    assert calls == [("init", frozenset({"kirocrew-core"}))]
    assert out["restart_required"] is True
    orch.sessions.refresh_defaults.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_sharing_toggle_still_refreshes_when_config_and_served_agree(monkeypatch) -> None:
    """The guard must suppress only the disagreeing case: with nothing pending the
    refresh is what lets a new session pick up the rebuilt factory."""
    orch = _orch(["alpha-mcp"])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        pass

    async def _stop() -> None:
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    await orch._apply_mcp_gateway_enabled(True)

    orch.sessions.refresh_defaults.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_sharing_toggle_does_not_apply_the_pending_stub_set(monkeypatch) -> None:
    """The sharing switch restarts the broker for its own reasons -- the rewriter
    reads the sharing flag at start -- and that restart must re-emit the set the
    broker is ALREADY serving.

    Consuming the configured set here would apply a stub change the operator was
    told is waiting for a restart, and it would do so on the broker cycle that
    cancels the in-flight tool calls of every attached session. The switch that
    was touched is not the one whose change lands, which is the worst version of
    this: the page says the stub change is pending, and it silently is not.
    """
    orch = _orch(["alpha-mcp", "beta-mcp"])  # config carries a PENDING addition
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})  # what is actually served
    started_with: list[frozenset[str]] = []

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        assert stub_servers is not None, "the sharing restart must name its set"
        started_with.append(stub_servers)

    async def _stop() -> None:
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    await orch._apply_mcp_gateway_enabled(True)

    assert started_with == [frozenset({"alpha-mcp"})], (
        "the sharing restart re-emitted the configured set, applying a stub "
        "change that was reported as pending"
    )


@pytest.mark.asyncio
async def test_a_sharing_toggle_starts_nothing_when_no_stub_is_served(monkeypatch) -> None:
    """A first stub is recorded, not applied, so there is no broker to share
    between yet. Starting one here would apply that pending stub early."""
    orch = _orch(["alpha-mcp"])
    orch._mcp_gateway_manager = None
    orch._mcp_stub_servers_started = frozenset()
    calls: list[str] = []

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        calls.append("init")

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    await orch._apply_mcp_gateway_enabled(True)

    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remaining,launch_approved",
    [
        (["beta-mcp"], False),
        ([], False),
        (["alpha-mcp", "beta-mcp", "gamma-mcp"], False),
        (["alpha-mcp", "beta-mcp"], True),
    ],
    ids=["drop", "drop-last", "add", "approve-launch"],
)
async def test_broker_restart_resets_live_sessions_when_idle(
    monkeypatch, remaining, launch_approved
):
    import asyncio

    orch = _orch(remaining)
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp", "beta-mcp"})
    calls = _pin_broker_calls(monkeypatch, orch)
    provider = SimpleNamespace(shutdown=AsyncMock())
    orch.sessions.count = 2
    orch.sessions.reload_provider_factory = AsyncMock()
    orch.sessions.drain_all_providers = AsyncMock(return_value=[provider])
    orch.sessions.drain_warm_pool = AsyncMock(return_value=[])
    orch.sessions.start_pool = AsyncMock()
    state = orch.dashboard_state
    state.sessions = orch.sessions
    state._background_tasks = set()
    state.broadcast_ws = MagicMock()
    state.push_refresh = MagicMock()
    state.push_slots_update = MagicMock()

    async def reload_factory(**kwargs):
        assert calls == [("stop", frozenset())] + (
            [("init", frozenset(remaining))] if remaining else []
        )
        assert state._mcp_gateway_manager is orch._mcp_gateway_manager

    orch.sessions.reload_provider_factory.side_effect = reload_factory
    out = await orch._apply_mcp_stub(launch_approved=launch_approved)
    if state._background_tasks:
        await asyncio.gather(*list(state._background_tasks))

    orch.sessions.reload_provider_factory.assert_awaited_once_with(defer_busy=True)
    orch.sessions.drain_all_providers.assert_awaited_once_with(keep_busy=True)
    orch.sessions.drain_warm_pool.assert_awaited_once_with()
    provider.shutdown.assert_awaited_once_with()
    assert out["sessions_reset"] == 2
    assert out["applied"] is True
    orch.sessions.refresh_defaults.assert_not_awaited()


@pytest.mark.asyncio
async def test_reapplying_an_unchanged_served_set_does_not_cycle_the_broker(monkeypatch):
    orch = _orch(["alpha-mcp"])
    manager = MagicMock()
    orch._mcp_gateway_manager = manager
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    calls = _pin_broker_calls(monkeypatch, orch)

    out = await orch._apply_mcp_stub()

    assert calls == []
    assert orch._mcp_gateway_manager is manager
    assert out["applied"] is True
    orch.sessions.refresh_defaults.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_sharing_toggle_says_a_server_marked_since_the_start_waits_for_a_restart(
    monkeypatch,
) -> None:
    """Sharing turned on for a server marked since the last start is not live for
    it, and only a restart makes it live. The answer says so, so the page shows
    the restart notice instead of reporting a fault."""
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset()
    monkeypatch.setattr(orch, "_init_mcp_gateway", AsyncMock())
    monkeypatch.setattr(orch, "_stop_mcp_broker", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    out = await orch._apply_mcp_gateway_enabled(True)

    assert out == {"enabled": True, "running": False, "ping_ok": False, "restart_required": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adopted", "targets", "restart"),
    [
        (False, [], False),
        (True, ["ALPHA_MCP"], False),
        (True, ["BETA_MCP"], True),
        (True, None, False),
    ],
    ids=["spawned", "adopted", "adopted-without-the-target", "adopted-target-ping-times-out"],
)
async def test_a_sharing_toggle_needs_no_restart_when_every_marked_server_is_served(
    monkeypatch, adopted: bool, targets: list[str] | None, restart: bool
) -> None:
    """A server unmarked since the start is still served until the next one, but
    that leaves no marked server waiting: sharing is live for every one of them.
    A start that adopted a daemon is as live as one that spawned it, unless that
    daemon lacks a marked server's target. A target ping that times out is a failed
    ping, never a missing target."""
    answers = targets is not None
    pong = {"type": "pong", "targets": targets} if answers else None
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp", "beta-mcp"})
    manager = SimpleNamespace(
        is_running=not adopted,
        _adopted=adopted,
        ping=AsyncMock(return_value=True),
        _ping_payload=AsyncMock(return_value=pong),
        _required_target_stems=lambda: {"ALPHA_MCP", "BETA_MCP"},
    )

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        orch._mcp_gateway_manager = manager

    async def _stop() -> None:
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    out = await orch._apply_mcp_gateway_enabled(True)

    assert (out["running"], out["ping_ok"]) == (answers, answers)
    assert out["restart_required"] is restart


@pytest.mark.asyncio
async def test_a_sharing_apply_answers_for_the_daemon_it_started(monkeypatch) -> None:
    """The next broker writer may take the lock the moment this apply lets it go
    and stop the daemon it just started (the declaration watch's stub apply, a
    few seconds after Apply & Restart). The answer judges this apply's own start,
    so the page does not report a restart that succeeded as failed."""
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    orch._mcp_overlay_refresh_lock = asyncio.Lock()

    async def _yield(*_a) -> bool:
        await asyncio.sleep(0)
        return True

    started = SimpleNamespace(is_running=True, ping=AsyncMock(side_effect=_yield))
    orch.sessions = SimpleNamespace(refresh_defaults=AsyncMock(side_effect=_yield))

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        orch._mcp_gateway_manager = started

    async def _stop() -> None:
        if orch._mcp_gateway_manager is not None:
            orch._mcp_gateway_manager.is_running = False
        orch._mcp_gateway_manager = None

    async def _next_writer() -> None:
        async with orch._mcp_overlay_refresh_lock:
            await _stop()

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    lock = orch._mcp_overlay_refresh_lock
    await lock.acquire()
    apply = asyncio.create_task(orch._apply_mcp_gateway_enabled(True))
    await until_parked(lock)  # the apply waits on the lock first
    writer = asyncio.create_task(_next_writer())
    await until_parked(lock, count=2)  # and the next writer queues behind it
    lock.release()
    out = await finished(apply, "the sharing apply")
    await finished(writer, "the next writer")

    assert started.is_running is False  # the next writer did stop it afterwards
    assert out["running"] is True
    assert out["ping_ok"] is True


@pytest.mark.asyncio
async def test_a_sharing_apply_restarts_the_set_served_once_it_holds_the_lock(
    monkeypatch,
) -> None:
    """The declaration watch's stub apply replaces the served set under the same
    lock. A sharing apply that queued behind it (an Apply & Restart press) must
    restart the set that apply left serving: restarting the one served before it
    waited would hand the broker the pre-edit set while config holds the new one,
    and nothing would correct it until the next gateway start."""
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    orch._mcp_gateway_manager = MagicMock(name="old-broker")
    orch._mcp_overlay_refresh_lock = asyncio.Lock()
    started_with: list[frozenset[str]] = []

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        started_with.append(frozenset(stub_servers or ()))
        orch._mcp_stub_servers_started = frozenset(stub_servers or ())
        orch._mcp_gateway_manager = SimpleNamespace(
            is_running=True, ping=AsyncMock(return_value=True)
        )

    async def _stop() -> None:
        orch._mcp_gateway_manager = None

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    lock = orch._mcp_overlay_refresh_lock
    await lock.acquire()
    apply = asyncio.create_task(orch._apply_mcp_gateway_enabled(True))
    await until_parked(lock)  # the apply waits on the lock
    # What the watch's stub apply leaves behind while it holds the lock: the
    # edited set in config, a broker it started, and that set served.
    orch._cfg = _cfg(["alpha-mcp", "beta-mcp"])
    orch._mcp_gateway_manager = MagicMock(name="watch-broker")
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp", "beta-mcp"})
    lock.release()
    out = await finished(apply, "the sharing apply")

    assert started_with == [
        frozenset({"alpha-mcp", "beta-mcp"})
    ], "the sharing apply restarted the set served before it waited on the lock"
    assert out["restart_required"] is False
    # The config is read under the lock too, so it agrees with the served set.
    orch.sessions.refresh_defaults.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_sharing_apply_publishes_a_broker_that_failed_to_start_as_down(
    monkeypatch,
) -> None:
    """A start the rewriter gave up on leaves the served set and neither a broker
    nor a retry. Apply & Restart reads that as a broker that is down, not as no
    broker, so the next press starts it again and the page keeps saying so."""
    monkeypatch.setattr("kiro_crew.slack.gateway.is_gateway_supported", lambda: True)
    orch = _orch(["alpha-mcp"])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    _pin_broker_calls(monkeypatch, orch)

    async def _rewriter_fails(stub_servers: frozenset[str] | None = None) -> None:
        orch._mcp_stub_servers_started = frozenset(stub_servers or ())

    monkeypatch.setattr(orch, "_init_mcp_gateway", _rewriter_fails)
    await orch._apply_mcp_gateway_enabled(True)

    assert orch._mcp_gateway_manager is None and orch._mcp_gateway_pending is None
    assert orch.dashboard_state._mcp_gateway_down is True

    started = SimpleNamespace(is_running=True, ping=AsyncMock(return_value=True))

    async def _comes_up(stub_servers: frozenset[str] | None = None) -> None:
        orch._mcp_stub_servers_started = frozenset(stub_servers or ())
        orch._mcp_gateway_manager = started

    monkeypatch.setattr(orch, "_init_mcp_gateway", _comes_up)
    await orch._apply_mcp_gateway_enabled(True)

    assert orch.dashboard_state._mcp_gateway_manager is started
    assert orch.dashboard_state._mcp_gateway_down is False


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("beside", [[], ["alpha-mcp"]])
@pytest.mark.parametrize("served", [True, False])
async def test_sharing_off_that_ends_the_broker_moves_every_open_session_off_it(
    monkeypatch, served, beside
) -> None:
    """Whether or not another server is still served (*beside*). A stub waits for a daemon that never comes, then fails each call. A chat that
    re-sends its servers does so at its next turn; any other session starts again."""
    orch = _orch(beside)
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset(
        {*beside, *([MANAGED_STUB_LEADER] if served else [])}
    )
    _pin_broker_calls(monkeypatch, orch)
    kas = MagicMock(mcp_config_wire_reinject=True, mcp_config_relaunch_reload=False)
    kiro = MagicMock(mcp_config_wire_reinject=False, mcp_config_relaunch_reload=True)
    other = MagicMock(mcp_config_wire_reinject=False, mcp_config_relaunch_reload=False)
    chats = {"dashboard:kas": kas, "dashboard:kiro": kiro, "dashboard:other": other}
    orch.sessions._sessions = {k: SimpleNamespace(provider=p) for k, p in chats.items()}
    orch.sessions.active_providers = lambda: list(chats.values())
    order: list[Any] = []
    orch.sessions.refresh_defaults = AsyncMock(side_effect=lambda: order.append("refreshed"))
    orch.sessions.reset_after_turns = AsyncMock(side_effect=order.append)

    await orch._apply_mcp_gateway_enabled(False)

    assert order == (["refreshed", ["dashboard:other"]] if served else ["refreshed"])
    assert kas.mark_mcp_config_changed.call_count == int(served or not beside)
    assert kiro.mark_mcp_config_changed.call_count == int(served)
    other.mark_mcp_config_changed.assert_not_called()


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_sharing_off_that_leaves_nothing_served_clears_the_served_set(
    monkeypatch,
) -> None:
    """Kiro Crew's own servers leave with sharing. When they were all that was
    served, nothing is served after the stop: the page must not read a broker that
    is down, and the next stub apply must not see a change and reset open chats."""
    from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS

    monkeypatch.setattr("kiro_crew.slack.gateway.is_gateway_supported", lambda: True)
    orch = _orch([])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS})
    calls = _pin_broker_calls(monkeypatch, orch)

    await orch._apply_mcp_gateway_enabled(False)

    assert calls == [("stop", frozenset())]
    assert orch._mcp_stub_servers_started == frozenset()
    assert orch.dashboard_state._mcp_gateway_down is False

    reset = AsyncMock(return_value=2)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sessions.reset_sessions", reset)
    out = await orch._apply_mcp_stub()

    assert calls == [("stop", frozenset())]
    reset.assert_not_awaited()
    assert out["sessions_reset"] == 0


#: The broker functions log through the gateway module's logger.
_BROKER_LOG = "kiro_crew.slack.gateway"


def _stop_reasons(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _BROKER_LOG and "stopping the gateway daemon" in r.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "serving", "launch_approved", "names"),
    [
        (["alpha-mcp", "beta-mcp"], {"alpha-mcp"}, False, "now routed: beta-mcp"),
        (["alpha-mcp"], {"alpha-mcp", "beta-mcp"}, False, "no longer routed: beta-mcp"),
        (["alpha-mcp"], {"alpha-mcp"}, True, "the launch of a routed server"),
    ],
    ids=["a-server-added", "a-server-dropped", "a-launch-approved"],
)
async def test_a_stub_change_that_stops_the_daemon_says_why(
    monkeypatch, caplog, configured, serving, launch_approved, names
) -> None:
    """The daemon's own log shows only that it stopped: the gateway names the cause."""
    orch = _orch(configured)
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset(serving)
    _pin_broker_calls(monkeypatch, orch)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sessions.reset_sessions", AsyncMock(return_value=0)
    )

    with caplog.at_level("WARNING", logger=_BROKER_LOG):
        await orch._apply_mcp_stub(launch_approved=launch_approved)

    (reason,) = _stop_reasons(caplog)
    assert names in reason


@pytest.mark.asyncio
async def test_an_apply_that_stops_no_daemon_logs_no_stop(monkeypatch, caplog) -> None:
    orch = _orch(["alpha-mcp"])
    orch._mcp_stub_servers_started = frozenset()
    _pin_broker_calls(monkeypatch, orch)

    with caplog.at_level("WARNING", logger=_BROKER_LOG):
        await orch._apply_mcp_stub()

    assert _stop_reasons(caplog) == []


@pytest.mark.asyncio
async def test_a_sharing_toggle_that_stops_the_daemon_says_why(monkeypatch, caplog) -> None:
    orch = _orch(["alpha-mcp"])
    orch._mcp_gateway_manager = MagicMock()
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})

    async def _stop() -> None:
        orch._mcp_gateway_manager = None

    async def _init(stub_servers: frozenset[str] | None = None) -> None:
        pass

    monkeypatch.setattr(orch, "_init_mcp_gateway", _init)
    monkeypatch.setattr(orch, "_stop_mcp_broker", _stop)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", staticmethod(lambda: orch._cfg)
    )

    with caplog.at_level("WARNING", logger=_BROKER_LOG):
        await orch._apply_mcp_gateway_enabled(False)

    (reason,) = _stop_reasons(caplog)
    assert "sharing was turned off" in reason
