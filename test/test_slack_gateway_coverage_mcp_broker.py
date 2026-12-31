"""Coverage for ``kiro_crew.slack.gateway``: the MCP-gateway control plane.

``_init_mcp_gateway``'s broker startup, its early returns and the rewriter-failure
fallback; the retry after a failed start; ``_stop_mcp_broker``, ``_apply_mcp_stub`` and
``_wire_mcp_gateway_dashboard``; and the broker's refresh, prefetch and
approval-persist arms. No real broker socket.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import importlib
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_gateway_coverage_helpers import _make_orchestrator, _mock_dashboard_state

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import async_wait_until, await_until, finished

# ═════════════════════════════════════════════════════════════════════════
# MCP-gateway control plane
# ═════════════════════════════════════════════════════════════════════════


def _gateway_rewrite_inputs(tmp_path):
    def _inputs(_cfg, stubs):
        return {"socket_path": tmp_path / "gw.sock", "stub_servers": stubs}

    return _inputs


class TestInitMcpGateway:
    """Broker startup, its two early returns and the rewriter-failure fallback."""

    @pytest.mark.asyncio
    async def test_nothing_routed_returns_without_touching_platform_probe(self):
        """The shipped default: no stubbed server, so no broker and no probe."""
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = False
        orch._cfg.mcp_gateway.stub_servers = []
        with patch("kiro_crew.slack.gateway.is_gateway_supported") as probe:
            await orch._init_mcp_gateway()
        probe.assert_not_called()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_a_routed_server_starts_the_broker_with_sharing_off(self):
        """Sharing off must not keep the broker down for a stubbed server.

        A stubbed server needs its stub, and the stub needs the broker's socket.
        Sharing decides how that server's backend is acquired, so gating the
        broker on it would make stub-only — the useful state for a stateful
        server — unreachable.
        """
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = False
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        with patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=False) as probe:
            await orch._init_mcp_gateway()
        # The routed server reached the platform probe; the unsupported answer
        # is what keeps the broker down here.
        probe.assert_called_once_with()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_turning_sharing_off_restarts_rather_than_stops_when_routed(self):
        """The live-apply path must not strand MCP Apps.

        With sharing off and apps on, the broker must come back (a stop strands
        app render paths) and must RESTART: the rewriter reads the sharing flag at
        start, so only a restart re-emits stubs without ``--poolable``.

        The fixture names the SERVED set: a stub change waits for the next gateway
        start, so the configured list is not it.
        """
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = False
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        orch._mcp_gateway_manager = SimpleNamespace(
            socket_path="/nonexistent/gateway.sock"
        )  # a broker is currently up
        orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})  # serving that stub
        calls: list[str] = []

        async def _stop() -> None:
            calls.append("stop")
            orch._mcp_gateway_manager = None

        async def _init(stub_servers: frozenset[str] | None = None) -> None:
            calls.append("init")
            assert stub_servers == frozenset({"alpha-mcp"})

        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=orch._cfg):
            with (
                patch.object(orch, "_stop_mcp_broker", _stop),
                patch.object(orch, "_init_mcp_gateway", _init),
            ):
                await orch._apply_mcp_gateway_enabled(False)

        assert calls == ["stop", "init"]

    @pytest.mark.asyncio
    async def test_turning_sharing_off_with_apps_off_leaves_the_broker_down(self):
        """The guard must not leak the other way: with neither switch on, the
        broker stays stopped rather than being restarted for nothing."""
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = False
        orch._cfg.mcp_gateway.stub_servers = []
        orch._mcp_gateway_manager = SimpleNamespace(socket_path="/nonexistent/gateway.sock")
        calls: list[str] = []

        async def _stop() -> None:
            calls.append("stop")
            orch._mcp_gateway_manager = None

        async def _init() -> None:
            calls.append("init")

        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=orch._cfg):
            with (
                patch.object(orch, "_stop_mcp_broker", _stop),
                patch.object(orch, "_init_mcp_gateway", _init),
            ):
                await orch._apply_mcp_gateway_enabled(False)

        assert calls == ["stop"]

    @pytest.mark.usefixtures("runtime_fabric_on")
    @pytest.mark.asyncio
    async def test_a_stop_for_good_marks_open_kas_chats_to_re_send_their_servers(self):
        """An open KAS chat holds http elements on the front gatewayd served.

        Stopped for good, nothing answers that port, so each such chat re-sends its
        projection at its next turn (and keeps stubs). A chat that does not re-send
        is left alone: a relaunching one would restart its process for nothing.
        """
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = False
        orch._cfg.mcp_gateway.stub_servers = []
        orch._mcp_gateway_manager = SimpleNamespace(socket_path="/nonexistent/gateway.sock")
        kas = MagicMock(mcp_config_wire_reinject=True)
        other = MagicMock(mcp_config_wire_reinject=False, mcp_config_relaunch_reload=True)
        orch.sessions = MagicMock()
        orch.sessions.active_providers.return_value = [kas, other]
        orch.sessions.refresh_defaults = AsyncMock()

        async def _stop() -> None:
            orch._mcp_gateway_manager = None

        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=orch._cfg):
            with (
                patch.object(orch, "_stop_mcp_broker", _stop),
                patch.object(orch, "_init_mcp_gateway", AsyncMock()),
            ):
                await orch._apply_mcp_gateway_enabled(False)

        kas.mark_mcp_config_changed.assert_called_once_with()
        other.mark_mcp_config_changed.assert_not_called()

    @pytest.mark.asyncio
    async def test_unsupported_platform_returns_early(self):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        with patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=False):
            with patch("kiro_crew.slack.gateway.rewrite_agents") as rewriter:
                await orch._init_mcp_gateway()
        rewriter.assert_not_called()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_rewriter_failure_falls_back_to_per_session_mcp(self, tmp_path):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", side_effect=RuntimeError("bad spec")),
            patch("kiro_crew.slack.gateway.GatewayManager") as mgr_cls,
        ):
            await orch._init_mcp_gateway()
        mgr_cls.assert_not_called()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_successful_start_records_the_manager(self, tmp_path):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        # A stubbed server is what asks for a broker at all; sharing only decides
        # how that server's backend is acquired.
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch(
                "kiro_crew.slack.gateway.rewrite_agents",
                return_value=(None, {"MC_MCP_TARGET_X": "1"}),
            ),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway()
        assert orch._mcp_gateway_manager is manager

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [False, True])
    async def test_resource_subscription_restore_runs_only_after_readiness_when_enabled(
        self, tmp_path, enabled
    ):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = enabled
        orch._cfg.mcp_gateway.resource_subscriptions.wake_window_secs = 0.0
        orch._cfg.mcp_gateway.resource_subscriptions.wakes_per_day = 0
        orch.dashboard_state = MagicMock()
        orch.dashboard_state.open_slots_restored = False
        orch.dashboard_state.slot_exists.return_value = False
        orch.dashboard_state._slots = {}
        orch.sessions = MagicMock()
        orch.sessions.session_keys.return_value = frozenset()
        orch.dashboard_state.sessions = orch.sessions
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        manager.shutdown = AsyncMock()
        service_started = asyncio.Event()
        start_service = AsyncMock(side_effect=lambda *_args, **_kwargs: service_started.set())
        stop_service = AsyncMock()
        resource_imports: list[str] = []
        real_import = builtins.__import__
        feature_modules = (
            "kiro_crew.dashboard.resource_wakes",
            "kiro_crew.mcp_gateway.resource_subscriptions",
        )

        # Both modules are loaded before tracking starts (the patches below load
        # resource_subscriptions), so only the broker's own imports are recorded.
        importlib.import_module("kiro_crew.dashboard.resource_wakes")

        def track_import(name, globals_=None, locals_=None, fromlist=(), level=0):
            # ``from pkg import mod`` arrives as name="pkg", fromlist=("mod",).
            for candidate in (name, *(f"{name}.{item}" for item in fromlist or ())):
                if candidate in feature_modules:
                    resource_imports.append(candidate)
            return real_import(name, globals_, locals_, fromlist, level)

        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service",
                stop_service,
            ),
            patch("builtins.__import__", side_effect=track_import),
        ):
            await orch._init_mcp_gateway()
            start_service.assert_not_awaited()
            task = getattr(orch, "_mcp_resource_subscription_task", None)
            if enabled:
                assert task is not None
                assert resource_imports == []
                orch.dashboard_state.open_slots_restored = True
                orch._mcp_launch_approval_ready.set()
                await finished(service_started.wait(), "resource subscription restoration")
                assert resource_imports == list(feature_modules)
                start_service.assert_awaited_once()
                session_is_closed = start_service.await_args.kwargs["session_is_closed"]
                # Channel sessions get a runtime lazily, so at boot neither an open
                # tab nor a runtime is evidence about them: they are never closed here.
                assert await session_is_closed("slack:C1:1700000000.000100") is False
                assert await session_is_closed("cron:nightly-digest") is False
                metadata = orch.dashboard_state.conversation_log.get_metadata_status
                metadata.return_value = ({"closed": True}, True)
                workflow_slot = MagicMock(
                    key="workflow-run1", linked_session_key="dashboard:origin"
                )
                orch.dashboard_state._slots = {"workflow-run1": workflow_slot}
                assert await session_is_closed("dashboard:origin") is False
                orch.dashboard_state._slots = {}
                assert await session_is_closed("dashboard:closed") is True
                orch.dashboard_state.slot_exists.assert_called_with("closed")
                orch.dashboard_state.slot_exists.return_value = True
                assert await session_is_closed("dashboard:open") is False
                orch.dashboard_state.slot_exists.return_value = False
                orch.sessions.session_keys.return_value = frozenset({"dashboard:runtime"})
                assert await session_is_closed("dashboard:runtime") is False
                orch.sessions.session_keys.return_value = frozenset()
                orch.dashboard_state.open_slots_restored = False
                assert await session_is_closed("dashboard:unknown") is False
                orch.dashboard_state.open_slots_restored = True
                orch.dashboard_state.slot_exists.side_effect = RuntimeError("state unavailable")
                assert await session_is_closed("dashboard:unverifiable") is False
                orch.dashboard_state.slot_exists.side_effect = None
                orch.sessions.session_keys.side_effect = RuntimeError("sessions unavailable")
                assert await session_is_closed("dashboard:unverifiable") is False
                orch.sessions.session_keys.side_effect = None
                # Absent with no closure record is missing evidence, never closure.
                metadata.return_value = ({}, True)
                assert await session_is_closed("dashboard:absent") is False

                def reopened_during_read(_history_key: str) -> tuple[dict, bool]:
                    orch.dashboard_state.slot_exists.return_value = True
                    return {"closed": True}, True

                metadata.side_effect = reopened_during_read
                assert await session_is_closed("dashboard:reopened") is False
                metadata.side_effect = None
                orch.dashboard_state.slot_exists.return_value = False
                # The started service's events go to the wake dispatcher.
                from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher

                service = MagicMock()
                sink = start_service.await_args.args[2](service)
                dispatcher = sink.__self__
                assert isinstance(dispatcher, ResourceWakeDispatcher)
                assert sink.__func__ is ResourceWakeDispatcher.handle
                assert dispatcher._service is service
                # The dispatcher takes its setting from the config, not a constant.
                assert dispatcher._window == 0.0
                assert dispatcher._limit == 0
                # The listing reads the same budget off the service.
                assert service.wakes_per_day == 0
                assert (
                    start_service.await_args.kwargs["backend_spawn_wait_secs"]
                    == orch._cfg.mcp_gateway.spawn_queue_wait_secs
                )
            else:
                assert task is None
                assert resource_imports == []
            await orch._stop_mcp_broker()

        if enabled:
            # The broker stop ends the task, which closes the dispatcher.
            assert task.done() and dispatcher._closed
            stop_service.assert_awaited_once_with()
        else:
            stop_service.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("remote", [True, False])
    async def test_remote_subscriptions_start_with_no_stdio_server_routed(self, remote):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.stub_servers = []
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch._cfg.mcp_gateway.resource_subscriptions.remote_enabled = remote
        orch.dashboard_state = MagicMock()
        service_started = asyncio.Event()
        start_service = AsyncMock(side_effect=lambda *_args, **_kwargs: service_started.set())
        stop_service = AsyncMock()
        with (
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service",
                stop_service,
            ),
        ):
            await orch._init_mcp_gateway()
            assert orch._mcp_gateway_manager is None  # no broker
            task = getattr(orch, "_mcp_resource_subscription_task", None)
            if not remote:
                assert task is None
                return
            assert task is not None
            orch._mcp_launch_approval_ready.set()
            await finished(service_started.wait(), "remote-only subscription service")
            socket_path = start_service.await_args.args[0]
            assert socket_path() is None  # no broker socket: remote holders only
            assert start_service.await_args.kwargs["remote_only"] is True
            assert start_service.await_args.kwargs["remote_entry"] is not None
            await orch._stop_mcp_broker()
        assert task.done()
        stop_service.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_a_remote_only_service_serves_until_a_ready_broker_replaces_it(self, tmp_path):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.stub_servers = []
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch._cfg.mcp_gateway.resource_subscriptions.remote_enabled = True
        orch.dashboard_state = MagicMock()
        orch.dashboard_state._listener_bound_port = 0
        starts: list = []
        start_service = AsyncMock(side_effect=lambda *args, **_kw: starts.append(args[0]))
        stop_service = AsyncMock()
        manager = MagicMock()
        manager.start = AsyncMock(return_value=False)  # the stdio daemon does not come up
        manager.shutdown = AsyncMock()
        manager.socket_path = tmp_path / "gw.sock"
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service",
                stop_service,
            ),
            patch.object(type(orch), "_mcp_gateway_start_retry_delay", lambda *_a: 3600.0),
        ):
            await orch._init_mcp_gateway()
            orch._mcp_launch_approval_ready.set()
            await async_wait_until(lambda: len(starts) == 1)
            remote_only = orch._mcp_resource_subscription_task
            # The first stdio server is routed, and its daemon fails to start.
            await orch._init_mcp_gateway(stub_servers=frozenset({"alpha-mcp"}))
            assert orch._mcp_resource_subscription_task is remote_only
            assert not remote_only.done() and not stop_service.await_count
            # Its retry succeeds later: the broker's service replaces the remote-only one.
            orch._mark_mcp_broker_ready(
                manager, MagicMock(), manager.socket_path, frozenset(), False
            )
            await async_wait_until(lambda: len(starts) == 2)
            assert remote_only.done() and stop_service.await_count == 1
            assert starts[0]() is None and starts[1]() == manager.socket_path
            await orch._stop_mcp_broker()

    @pytest.mark.asyncio
    async def test_a_stop_during_a_service_handoff_still_ends_the_new_task(self):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch._cfg.mcp_gateway.resource_subscriptions.remote_enabled = True
        orch.dashboard_state = MagicMock()
        orch._mcp_launch_approval_ready.set()
        release, old_running, calls = asyncio.Event(), asyncio.Event(), []

        async def start_service(*_args, **_kwargs):
            calls.append(1)
            if len(calls) == 1:  # the remote-only service: slow to wind down
                old_running.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
                    raise

        with (
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch("kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service", AsyncMock()),
        ):
            orch._start_remote_only_subscriptions()
            await finished(old_running.wait(), "remote-only service start")
            orch._start_resource_subscriptions(lambda: None)  # a broker's replaces it
            new = orch._mcp_resource_subscription_task
            await asyncio.sleep(0)  # the handoff is now waiting on the old task
            stopping = asyncio.ensure_future(orch._stop_resource_subscriptions())
            await asyncio.sleep(0)
            release.set()
            await finished(stopping, "stop during a handoff")
        assert new.done() and len(calls) == 1  # the new service never started

    @pytest.mark.asyncio
    async def test_start_retires_a_dashboard_session_only_on_recorded_closure(self, tmp_path):
        """A tab past the restore budget or with an uncommitted close is not closed.

        Only a readable persisted ``closed`` flag retires its subscriptions at
        start.
        """
        from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
        from kiro_crew.dashboard.channel_slots import note_slot_closed
        from kiro_crew.mcp_gateway.resource_subscription_store import (
            HolderRecord,
            ResourceSubscriptionStore,
        )
        from kiro_crew.mcp_gateway.resource_subscriptions import (
            RecordingSink,
            ResourceSubscriptionService,
        )

        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch.dashboard_state = MagicMock()
        orch.dashboard_state.open_slots_restored = True
        orch.dashboard_state.slot_exists.return_value = False
        orch.dashboard_state._slots = {}
        orch.sessions = MagicMock()
        orch.sessions.has_session.return_value = False

        def metadata_status(history_key: str) -> tuple[dict, bool]:
            if "persisted" in history_key:
                return {"closed": True}, True
            if "unreadable" in history_key:
                return {"closed": True}, False
            if "raising" in history_key:
                raise OSError("metadata unavailable")
            return {}, True

        orch.dashboard_state.conversation_log.get_metadata_status.side_effect = metadata_status
        note_slot_closed(orch.dashboard_state, "tombstoned")
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        manager.shutdown = AsyncMock()
        service_started = asyncio.Event()
        start_service = AsyncMock(side_effect=lambda *_args, **_kwargs: service_started.set())
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch("kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service", AsyncMock()),
        ):
            await orch._init_mcp_gateway()
            orch._mcp_launch_approval_ready.set()
            await finished(service_started.wait(), "resource subscription start")
            session_is_closed = start_service.await_args.kwargs["session_is_closed"]

            store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
            names = ("budget-skipped", "persisted", "tombstoned", "unreadable", "raising")
            for name in names:
                store.put(
                    HolderRecord(
                        session_key=f"dashboard:{name}",
                        channel_id="",
                        server="fake",
                        register={"server_name": "fake"},
                        initialize={"method": "initialize", "params": {}},
                        uris=["crux://reviews/CR-1"],
                    )
                )
            service = ResourceSubscriptionService(
                store=store,
                socket_path=lambda: None,
                sink=RecordingSink(),
                settings=lambda: McpResourceSubscriptionsConfig(enabled=True),
                session_is_closed=session_is_closed,
            )
            started: list[str] = []
            service._start_holder = lambda record, **_kwargs: started.append(  # type: ignore[method-assign]
                record.session_key
            )
            try:
                await service.start()
            finally:
                await service.close()
            await orch._stop_mcp_broker()

        kept = [
            "dashboard:budget-skipped",
            "dashboard:raising",
            "dashboard:tombstoned",
            "dashboard:unreadable",
        ]
        assert sorted(r.session_key for r in ResourceSubscriptionStore(store.path).load()) == kept
        assert sorted(started) == kept

    @pytest.mark.asyncio
    async def test_a_failed_close_during_start_keeps_the_sessions_subscriptions(
        self, tmp_path, monkeypatch
    ):
        """A close tombstone cannot retire records before its history save commits."""
        from chat_test_helpers import _make_state
        from test_mcp_resource_subscription_cleanup import _Req

        from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
        from kiro_crew.dashboard import chat_handlers
        from kiro_crew.mcp_gateway.resource_subscription_store import (
            HolderRecord,
            ResourceSubscriptionStore,
        )
        from kiro_crew.mcp_gateway.resource_subscriptions import (
            RecordingSink,
            ResourceSubscriptionService,
        )

        name = "close-refused"
        session_key = f"dashboard:{name}"
        state = _make_state(tmp_path / "state")
        state.open_slots_restored = True
        state.sessions.has_session.return_value = False
        slot = state.get_or_create_slot(name)
        slot.append("user", "watch the review")
        slot.drain()

        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch.dashboard_state = state
        orch.sessions = state.sessions
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        manager.shutdown = AsyncMock()
        service_started = asyncio.Event()
        start_service = AsyncMock(side_effect=lambda *_args, **_kwargs: service_started.set())
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch("kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service", AsyncMock()),
        ):
            await orch._init_mcp_gateway()
            orch._mcp_launch_approval_ready.set()
            await finished(service_started.wait(), "resource subscription start")
            session_is_closed = start_service.await_args.kwargs["session_is_closed"]

            store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
            store.put(
                HolderRecord(
                    session_key=session_key,
                    channel_id="",
                    server="fake",
                    register={"server_name": "fake"},
                    initialize={"method": "initialize", "params": {}},
                    uris=["crux://reviews/CR-1"],
                )
            )
            service = ResourceSubscriptionService(
                store=store,
                socket_path=lambda: None,
                sink=RecordingSink(),
                settings=lambda: McpResourceSubscriptionsConfig(enabled=True),
                session_is_closed=session_is_closed,
            )
            service._start_holder = lambda _record, **_kwargs: None  # type: ignore[method-assign]

            async def fail_after_start(*_args, **_kwargs):
                await service.start()
                raise RuntimeError("disk wedged")

            monkeypatch.setattr(chat_handlers, "save_slot_off_loop", fail_after_start)
            try:
                response = await chat_handlers.api_chat_slot_delete(_Req(state, name))
            finally:
                await service.close()
                await orch._stop_mcp_broker()

        assert response.status == 500
        assert b'"code": "history_save_failed"' in response.body
        assert state._slots[name] is slot
        assert [r.session_key for r in ResourceSubscriptionStore(store.path).load()] == [
            session_key
        ]

    @pytest.mark.asyncio
    async def test_the_started_set_is_recorded_and_the_override_wins(self, tmp_path):
        """Two properties of the real start, both load-bearing for the sharing path.

        An explicit ``stub_servers`` beats the configured list, so an unrelated
        restart does not apply a stub change meant for the next gateway start. The
        served set is remembered because the sharing path re-emits it; unrecorded,
        that path would find nothing to serve and stop the broker.
        """
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp", "beta-mcp"]  # pending
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})) as rewriter,
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway(stub_servers=frozenset({"alpha-mcp"}))

        assert rewriter.call_args.kwargs["stub_servers"] == frozenset({"alpha-mcp"}), (
            "the configured list was used, so an unrelated restart would apply a "
            "stub change reported as pending"
        )
        assert orch._mcp_stub_servers_started == frozenset({"alpha-mcp"})

    @pytest.mark.asyncio
    async def test_the_start_pass_withholds_crewmate_vault_launches_from_auto(self, tmp_path):
        """The rewrite admits with ``auto`` but not a crewmate's ``secret://`` server."""
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.mcp_gateway.folder_use.mate_vault_stems", return_value={"MATE_GH"}),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})) as rewriter,
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway()

        approvals = rewriter.call_args.kwargs["approvals"]
        assert approvals.auto is True
        assert approvals.auto_withheld == {"MATE_GH"}

    @pytest.mark.asyncio
    async def test_the_ready_log_counts_the_served_set_not_the_configured_one(
        self, tmp_path, caplog
    ):
        """This line is read during "why is my stub not live?".

        Config and the served set diverge exactly when a stub change is waiting
        for the next gateway start, so counting the configured list here would
        answer that question wrongly -- claiming two routed servers beside a
        broker serving one.
        """
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp", "beta-mcp"]  # beta pending
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            with caplog.at_level(logging.INFO, logger="kiro_crew.slack.gateway"):
                await orch._init_mcp_gateway(stub_servers=frozenset({"alpha-mcp"}))

        ready = [r for r in caplog.records if "broker ready" in r.getMessage()]
        assert ready, "no broker-ready line was emitted"
        assert (
            "1 stubbed server(s)" in ready[0].getMessage()
        ), f"the ready line counted the configured set: {ready[0].getMessage()}"

    @pytest.mark.asyncio
    async def test_a_failed_start_still_records_the_set_so_a_retry_can_bring_it_up(self, tmp_path):
        """A start that fails leaves the broker down, and the set has to survive.

        Recording only on success would make a transient failure permanent: the
        next restart (the sharing toggle) would find nothing to serve. Whether a
        broker is up is ``_mcp_gateway_manager``'s answer, not the set's.
        """
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        manager = MagicMock()
        manager.start = AsyncMock(return_value=False)  # transient failure
        manager.shutdown = AsyncMock()
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway()

        assert orch._mcp_gateway_manager is None, "a failed start must leave no manager"
        assert orch._mcp_stub_servers_started == frozenset({"alpha-mcp"}), (
            "the failed start dropped the set, so a later restart would skip the "
            "broker instead of retrying it"
        )
        await finished(orch._stop_mcp_broker(), "the broker stop ending the start retry")

    @pytest.mark.asyncio
    async def test_failed_start_leaves_no_manager(self, tmp_path):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        manager = MagicMock()
        manager.start = AsyncMock(return_value=False)
        manager.shutdown = AsyncMock()
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway()
        assert orch._mcp_gateway_manager is None
        await finished(orch._stop_mcp_broker(), "the broker stop ending the start retry")


class TestFailedMcpBrokerStartIsRetried:
    """A failed broker start is retried for the gateway's life, and stops with it.

    ``GatewayManager`` arms its watchdog only on a start that spawned or adopted a
    daemon, so nothing inside it ever calls ``start`` again after a start that
    returned False. Without a retry here every stubbed server stays on per-session
    exec until the gateway itself restarts.
    """

    @staticmethod
    def _orchestrator():
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        orch.sessions = None
        return orch

    @staticmethod
    def _broker_seams(stack: contextlib.ExitStack, tmp_path, manager_cls) -> MagicMock:
        """Patch the rewrite and the manager class; return the overlay-refresher setter.

        The setter is patched so a test never leaves its orchestrator installed in
        the process-wide refresher slot.
        """
        stack.enter_context(
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True)
        )
        stack.enter_context(
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            )
        )
        stack.enter_context(
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {}))
        )
        stack.enter_context(patch("kiro_crew.slack.gateway.GatewayManager", manager_cls))
        return stack.enter_context(
            patch("kiro_crew.mcp_gateway.overlay_refresh.set_overlay_refresher")
        )

    @pytest.mark.asyncio
    async def test_a_failed_start_is_retried_until_the_broker_comes_up(self, tmp_path, caplog):
        """Two failed starts, then one that comes up: the third publishes the broker
        exactly as a boot start does, on the SAME manager, so its lifetime
        stand-down budget and election gates carry across the attempts."""
        orch = self._orchestrator()
        ds = _mock_dashboard_state()
        ds._mcp_gateway_manager = None
        orch.dashboard_state = ds
        manager = MagicMock()
        manager.start = AsyncMock(side_effect=[False, False, True])
        manager.shutdown = AsyncMock()
        manager_cls = MagicMock(return_value=manager)
        with contextlib.ExitStack() as stack:
            set_refresher = self._broker_seams(stack, tmp_path, manager_cls)
            stack.enter_context(
                patch.object(orch, "_mcp_gateway_start_retry_delay", return_value=0.0)
            )
            stack.enter_context(caplog.at_level(logging.INFO, logger="kiro_crew.slack.gateway"))

            await orch._init_mcp_gateway()
            assert orch._mcp_gateway_manager is None, "a failed start published a broker"
            retry = orch._mcp_gateway_start_retry
            assert retry is not None, "a failed start scheduled no retry"
            await await_until(retry, what="the start retry bringing the broker up")

            assert orch._mcp_gateway_manager is manager
            assert orch._mcp_gateway_pending is None
            assert manager.start.await_count == 3
            manager_cls.assert_called_once()
            assert ds._mcp_gateway_manager is manager, (
                "the dashboard was wired at boot with no broker and never saw the "
                "one the retry brought up"
            )
            set_refresher.assert_called_once()
            refresh, apply, targets = set_refresher.call_args.args
            assert (refresh, apply) == (orch._refresh_mcp_overlays, orch._apply_mcp_stub)
            # The third hook reads the launches the running broker serves.
            orch._mcp_target_env = {"X": "y"}
            assert targets() == {"X": "y"}
            messages = [r.getMessage() for r in caplog.records]
            assert sum("retrying on the L4 schedule" in m for m in messages) == 1
            assert any("broker ready" in m for m in messages)

            await finished(orch._stop_mcp_broker(), "the broker stop")
        manager.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_stop_cancels_a_pending_start_retry_and_shuts_its_manager_down(self, tmp_path):
        """A retry left running would start a daemon after the gateway stopped, and
        a daemon a cancelled attempt spawned is held by the pending manager."""
        orch = self._orchestrator()
        manager = MagicMock()
        manager.start = AsyncMock(return_value=False)
        manager.shutdown = AsyncMock()
        with contextlib.ExitStack() as stack:
            self._broker_seams(stack, tmp_path, MagicMock(return_value=manager))
            await orch._init_mcp_gateway()
            retry = getattr(orch, "_mcp_gateway_start_retry", None)
            await finished(orch._stop_mcp_broker(), "the broker stop")

        assert retry is None or retry.done(), "the stop left the start retry running"
        manager.shutdown.assert_awaited_once()
        assert manager.start.await_count == 1
        assert orch._mcp_gateway_manager is None
        assert getattr(orch, "_mcp_gateway_pending", None) is None
        assert getattr(orch, "_mcp_gateway_start_retry", None) is None

    @pytest.mark.asyncio
    async def test_a_stop_inside_the_first_start_ends_the_daemon_it_spawns(self, tmp_path):
        """A restart a few seconds into the start lands here. The start is not cut in
        the middle of its spawn, and its manager is known to the stop."""
        orch = self._orchestrator()
        lock, entered, stopping = asyncio.Lock(), asyncio.Event(), asyncio.Event()
        daemon: list[str] = []

        async def _start() -> bool:
            async with lock:
                entered.set()
                await stopping.wait()
                daemon.append("spawned")
                return True

        async def _shutdown() -> None:
            stopping.set()
            async with lock:
                daemon.append("ended")

        manager = MagicMock(start=_start, shutdown=_shutdown)
        with contextlib.ExitStack() as stack:
            self._broker_seams(stack, tmp_path, MagicMock(return_value=manager))
            orch._mcp_auto_share_task = asyncio.create_task(orch._init_mcp_gateway())
            await finished(entered.wait(), "the boot start reaching its spawn")
            await finished(orch._stop_mcp_broker_for_exit(), "the exit stop")

        assert daemon == ["spawned", "ended"]
        assert orch._mcp_gateway_manager is None and orch._mcp_gateway_pending is None

    @pytest.mark.asyncio
    async def test_stop_lets_an_in_flight_retry_start_finish_before_shutdown(self, tmp_path):
        """A start terminating its daemon has already cleared its process handle;
        cancelled there, it would skip the SIGKILL and reap and the shutdown after
        it would find nothing to stop. The fake shares one lock between start and
        shutdown, as ``GatewayManager``'s lifecycle lock does."""
        orch = self._orchestrator()
        events: list[str] = []
        lock = asyncio.Lock()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def _start() -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                return False
            async with lock:
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    events.append("start cancelled")
                    raise
                events.append("start finished")
                return False

        async def _shutdown() -> None:
            async with lock:
                events.append("shutdown")

        manager = MagicMock()
        manager.start = _start
        manager.shutdown = _shutdown
        with contextlib.ExitStack() as stack:
            self._broker_seams(stack, tmp_path, MagicMock(return_value=manager))
            stack.enter_context(
                patch.object(orch, "_mcp_gateway_start_retry_delay", return_value=0.0)
            )
            await orch._init_mcp_gateway()
            retry = orch._mcp_gateway_start_retry
            await await_until(entered, what="the retry's second start taking the lock")
            stop = asyncio.ensure_future(orch._stop_mcp_broker())
            await finished(asyncio.wait([retry]), "the stop cancelling the retry")
            release.set()
            await finished(stop, "the broker stop")

        assert events == ["start finished", "shutdown"]

    @pytest.mark.asyncio
    async def test_sharing_toggle_stops_a_pending_retry_before_restarting(self, tmp_path):
        """The toggle builds a fresh manager; a retry still driving the old one would
        leave two managers contending for one socket."""
        orch = self._orchestrator()
        events: list[str] = []
        old = MagicMock()
        old.start = AsyncMock(return_value=False)
        old.shutdown = AsyncMock(side_effect=lambda: events.append("old shutdown"))
        new = MagicMock()
        new.start = AsyncMock(return_value=True)
        new.shutdown = AsyncMock()
        new.is_running = False
        built = iter([old, new])

        def _build(_spec):
            events.append("construct")
            return next(built)

        with contextlib.ExitStack() as stack:
            self._broker_seams(stack, tmp_path, MagicMock(side_effect=_build))
            stack.enter_context(
                patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=orch._cfg)
            )
            await orch._init_mcp_gateway()
            await finished(orch._apply_mcp_gateway_enabled(False), "the sharing toggle")

            assert events == ["construct", "old shutdown", "construct"]
            assert orch._mcp_gateway_manager is new
            await finished(orch._stop_mcp_broker(), "the broker stop")
        old.start.assert_awaited_once()

    @staticmethod
    def _owner_port_manager(tmp_path, monkeypatch, orch, retry_gate: asyncio.Event):
        """A real ``GatewayManager`` whose boot start fails and whose retry comes up.

        The election is scripted: the retry's start waits for *retry_gate*. The
        daemon's end of the control socket records each frame, with whether the
        broker was already published when it arrived, and acknowledges it.
        """
        manager = GatewayManager(GatewaySpec(socket_path=tmp_path / "gw.sock"))
        attempts = 0

        async def start_locked() -> bool:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return False
            await retry_gate.wait()
            return True

        received: list[tuple[dict, bool]] = []

        async def roundtrip(frame: dict) -> dict:
            received.append((frame, orch._mcp_gateway_manager is manager))
            return {"type": "owner-port-set", "port": frame["port"]}

        monkeypatch.setattr(manager, "_start_locked", start_locked)
        monkeypatch.setattr(manager, "_control_roundtrip", roundtrip)
        monkeypatch.setattr("kiro_crew.mcp_gateway.manager.shared_crew_off", lambda: True)
        monkeypatch.setattr("kiro_crew.mcp_gateway.manager.ceiling_bundled", lambda: False)
        monkeypatch.setattr(manager, "shutdown", AsyncMock())
        return manager, received

    @pytest.mark.asyncio
    async def test_a_retry_after_the_wire_sends_the_port_the_wire_stored(
        self, tmp_path, monkeypatch
    ):
        """Boot: the start fails before the dashboard exists, so the wire finds the
        manager parked for the retry. It stores the port there, and the retry's own
        start sends it, before the broker is published."""
        orch = self._orchestrator()
        orch.dashboard_state = None
        wired = asyncio.Event()
        manager, received = self._owner_port_manager(tmp_path, monkeypatch, orch, wired)
        with contextlib.ExitStack() as stack:
            self._broker_seams(stack, tmp_path, MagicMock(return_value=manager))
            stack.enter_context(
                patch.object(orch, "_mcp_gateway_start_retry_delay", return_value=0.0)
            )
            await orch._init_mcp_gateway()
            assert orch._mcp_gateway_pending is manager
            ds = _mock_dashboard_state()
            ds._listener_bound_port = 47211
            orch.dashboard_state = ds
            orch._wire_mcp_gateway_dashboard()
            wired.set()
            await await_until(
                orch._mcp_gateway_start_retry, what="the retry bringing the broker up"
            )
            assert orch._mcp_gateway_manager is manager
            await finished(orch._stop_mcp_broker(), "the broker stop")
        assert received == [
            (
                {
                    "type": "owner-port",
                    "port": 47211,
                    "shared_crew_off": True,
                    "ceiling_bundled": False,
                },
                False,
            )
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bound_first", [False, True], ids=["before-the-dashboard", "between-bind-and-wire"]
    )
    async def test_a_retry_that_comes_up_before_the_wire_still_reaches_the_daemon(
        self, tmp_path, monkeypatch, bound_first
    ):
        """The other order. A retry that comes up before the dashboard exists
        leaves the announce to the wire; one that comes up after the bind, while
        the manager has no port, announces it itself."""
        orch = self._orchestrator()
        orch.dashboard_state = None
        retry_gate = asyncio.Event()
        manager, received = self._owner_port_manager(tmp_path, monkeypatch, orch, retry_gate)
        ds = _mock_dashboard_state()
        ds._listener_bound_port = 47211
        with contextlib.ExitStack() as stack:
            self._broker_seams(stack, tmp_path, MagicMock(return_value=manager))
            stack.enter_context(
                patch.object(orch, "_mcp_gateway_start_retry_delay", return_value=0.0)
            )
            await orch._init_mcp_gateway()
            if bound_first:
                orch.dashboard_state = ds
            retry_gate.set()
            await await_until(
                orch._mcp_gateway_start_retry, what="the retry bringing the broker up"
            )
            if not bound_first:
                assert received == [], "nothing to send before the bind"
                orch.dashboard_state = ds
                orch._wire_mcp_gateway_dashboard()
            await async_wait_until(lambda: received, describe=lambda: received)
            announces = [
                t for t in orch._background_tasks if t.get_name() == "mcp-gateway-owner-port"
            ]
            await finished(asyncio.gather(*announces), "the detached announce")
            await finished(orch._stop_mcp_broker(), "the broker stop")
        assert received == [
            (
                {
                    "type": "owner-port",
                    "port": 47211,
                    "shared_crew_off": True,
                    "ceiling_bundled": False,
                },
                True,
            )
        ]
        assert manager.owner_port == 47211


class TestStopAndApplyMcpBroker:
    """``_stop_mcp_broker`` / ``_apply_mcp_stub`` / ``_wire_mcp_gateway_dashboard``."""

    @pytest.mark.asyncio
    async def test_stop_is_a_noop_without_a_broker(self):
        orch = _make_orchestrator()
        orch._mcp_gateway_manager = None
        await orch._stop_mcp_broker()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_stop_shuts_down_and_clears_the_handle(self):
        orch = _make_orchestrator()
        mgr = MagicMock()
        mgr.shutdown = AsyncMock()
        orch._mcp_gateway_manager = mgr
        await orch._stop_mcp_broker()
        mgr.shutdown.assert_awaited_once()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_remote_only_service_is_told_which_routed_servers_a_broker_may_serve(self):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch._cfg.mcp_gateway.resource_subscriptions.remote_enabled = True
        orch.dashboard_state = MagicMock()
        started = asyncio.Event()
        start_service = AsyncMock(side_effect=lambda *_a, **_k: started.set())
        with (
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch("kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service", AsyncMock()),
        ):
            orch._start_remote_only_subscriptions(frozenset({"local-docs"}))
            orch._mcp_launch_approval_ready.set()
            await finished(started.wait(), "remote-only subscription service")
            assert start_service.await_args.kwargs["pending_stdio"] == {"local-docs"}
            await orch._stop_resource_subscriptions()

    @pytest.mark.asyncio
    async def test_a_running_remote_only_service_learns_a_later_pending_server(self):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.resource_subscriptions.enabled = True
        orch._cfg.mcp_gateway.resource_subscriptions.remote_enabled = True
        orch.dashboard_state = MagicMock()
        started = asyncio.Event()
        start_service = AsyncMock(side_effect=lambda *_a, **_k: started.set())
        with (
            patch(
                "kiro_crew.mcp_gateway.resource_subscriptions.start_active_service",
                start_service,
            ),
            patch("kiro_crew.mcp_gateway.resource_subscriptions.stop_active_service", AsyncMock()),
        ):
            orch._start_remote_only_subscriptions()  # nothing routed yet
            orch._mcp_launch_approval_ready.set()
            await finished(started.wait(), "remote-only subscription service")
            given = start_service.await_args.kwargs["pending_stdio"]
            assert set(given) == set()
            # The first stdio server is routed and its broker start is retried.
            orch._start_remote_only_subscriptions(frozenset({"local-docs"}))
            assert start_service.await_count == 1  # the service is not restarted
            assert "local-docs" in given  # the running service reads the new name
            await orch._stop_resource_subscriptions()

    @pytest.mark.asyncio
    async def test_an_unsupported_platform_holds_remote_subscriptions_with_none_pending(self):
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["local-docs"]
        remote_only = MagicMock()
        orch._start_remote_only_subscriptions = remote_only
        with patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=False):
            await orch._init_mcp_gateway()
        # No broker can start here, so no stdio name is reported as still starting.
        remote_only.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_stop_swallows_a_shutdown_failure_but_still_clears(self):
        orch = _make_orchestrator()
        mgr = MagicMock()
        mgr.shutdown = AsyncMock(side_effect=RuntimeError("socket stuck"))
        orch._mcp_gateway_manager = mgr
        await orch._stop_mcp_broker()
        assert orch._mcp_gateway_manager is None

    @pytest.mark.asyncio
    async def test_a_boot_apply_with_nothing_routed_still_starts_remote_subscriptions(self):
        orch = _make_orchestrator()
        orch._mcp_gateway_manager = None
        orch._mcp_stub_servers_started = frozenset()  # unchanged: nothing routed before
        remote_only = MagicMock()
        orch._start_remote_only_subscriptions = remote_only
        orch._init_mcp_gateway = AsyncMock()
        cfg = KiroCrewConfig()
        cfg.mcp_gateway.stub_servers = []
        with patch.object(KiroCrewConfig, "load", return_value=cfg):
            await orch._apply_mcp_stub()
        remote_only.assert_called_once_with()
        orch._init_mcp_gateway.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_apply_stub_starts_the_broker_with_the_configured_set(self):
        """A stub change applies by starting the broker, never the gateway."""
        orch = _make_orchestrator()
        orch._mcp_gateway_manager = None
        orch._mcp_stub_servers_started = frozenset()
        started: list[frozenset[str]] = []
        new = MagicMock()

        async def _init(stub_servers: frozenset[str] | None = None) -> None:
            started.append(frozenset(stub_servers or ()))
            orch._mcp_gateway_manager = new

        orch._init_mcp_gateway = _init

        cfg = KiroCrewConfig()
        cfg.mcp_gateway.stub_servers = ["beta", "alpha"]
        with patch.object(KiroCrewConfig, "load", return_value=cfg):
            out = await orch._apply_mcp_stub()
        assert started == [frozenset({"alpha", "beta"})]
        assert out == {
            "applied": True,
            "restart_required": False,
            "stub_servers": ["alpha", "beta"],
            "sessions_reset": 0,
        }

    @pytest.mark.asyncio
    async def test_apply_stub_replaces_a_live_broker(self):
        """The old daemon holds the old targets in its environment, so it is stopped
        and a new one started; attached stubs reconnect to it (``stub.py``)."""
        orch = _make_orchestrator()
        old = MagicMock()
        old.shutdown = AsyncMock()
        orch._mcp_gateway_manager = old
        orch._mcp_stub_servers_started = frozenset({"alpha"})
        ds = _mock_dashboard_state()
        ds._mcp_gateway_manager = old
        orch.dashboard_state = ds
        new = MagicMock()

        async def _init(stub_servers: frozenset[str] | None = None) -> None:
            orch._mcp_gateway_manager = new

        orch._init_mcp_gateway = _init

        cfg = KiroCrewConfig()
        cfg.mcp_gateway.stub_servers = ["alpha", "gamma"]
        with patch.object(KiroCrewConfig, "load", return_value=cfg):
            out = await orch._apply_mcp_stub()

        old.shutdown.assert_awaited_once()
        assert orch._mcp_gateway_manager is new
        assert ds._mcp_gateway_manager is new
        assert out == {
            "applied": True,
            "restart_required": False,
            "stub_servers": ["alpha", "gamma"],
            "sessions_reset": 0,
        }

    def test_wire_dashboard_is_a_noop_without_dashboard_state(self):
        orch = _make_orchestrator()
        orch.dashboard_state = None
        orch._wire_mcp_gateway_dashboard()  # must not raise

    def test_wire_dashboard_publishes_broker_and_callbacks(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        mgr = MagicMock()
        orch._mcp_gateway_manager = mgr

        orch._wire_mcp_gateway_dashboard()

        assert ds._mcp_gateway_manager is mgr
        assert ds._mcp_gateway_apply == orch._apply_mcp_gateway_enabled
        assert ds._mcp_gateway_apply_stub == orch._apply_mcp_stub

    @pytest.mark.asyncio
    async def test_wire_dashboard_announces_the_port_the_listener_bound(self, monkeypatch):
        """The broker started before the bind, so this is where its daemon learns
        the port: from the listener's record, never the inherited environment."""
        monkeypatch.setenv("KIROCREW_PORT", "47299")
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "47299")
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        ds._listener_bound_port = 47211
        orch.dashboard_state = ds
        mgr = MagicMock()
        mgr.announce_owner_port = AsyncMock(return_value=True)
        orch._mcp_gateway_manager = mgr

        orch._wire_mcp_gateway_dashboard()
        await finished(asyncio.gather(*orch._background_tasks), "the announce task")

        mgr.announce_owner_port.assert_awaited_once_with(47211)

    @pytest.mark.parametrize("bound", [0, None, "47211"])
    def test_wire_dashboard_announces_nothing_without_a_bound_port(self, bound):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        ds._listener_bound_port = bound
        orch.dashboard_state = ds
        mgr = MagicMock()
        orch._mcp_gateway_manager = mgr

        orch._wire_mcp_gateway_dashboard()

        mgr.announce_owner_port.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bound", [47211, None], ids=["after-the-bind", "at-boot"])
    async def test_a_broker_started_after_the_bind_takes_the_listeners_port(
        self, tmp_path, monkeypatch, bound
    ):
        """A broker restart (the sharing toggle) builds a new manager; it learns the
        port from the same record, before ``start()`` spawns the daemon."""
        monkeypatch.setenv("KIROCREW_PORT", "47299")
        orch = _make_orchestrator()
        orch._cfg.mcp_gateway.enabled = True
        orch._cfg.mcp_gateway.stub_servers = ["alpha-mcp"]
        if bound is None:
            orch.dashboard_state = None
        else:
            orch.dashboard_state = _mock_dashboard_state()
            orch.dashboard_state._listener_bound_port = bound
        manager = MagicMock()
        manager.start = AsyncMock(return_value=True)
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch(
                "kiro_crew.slack.gateway.rewrite_kwargs",
                side_effect=_gateway_rewrite_inputs(tmp_path),
            ),
            patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway()

        calls = [name for name, _args, _kw in manager.method_calls]
        if bound is None:
            manager.set_owner_port.assert_not_called()
        else:
            manager.set_owner_port.assert_called_once_with(47211)
            assert calls.index("set_owner_port") < calls.index("start")


class TestMcpBrokerRefreshPrefetchAndPersistArms:
    """The broker's refresh, prefetch and approval-persist arms nothing else reaches.

    Each seam is patched on the gateway module, which is also what proves the moved
    broker code still reads those names from the facade's globals.
    """

    @pytest.mark.asyncio
    async def test_a_refresh_before_any_broker_start_reports_no_targets(self):
        orch = _make_orchestrator()
        orch._mcp_target_env = {}
        orch._prefetch_mcp_resolutions = AsyncMock()
        fresh = KiroCrewConfig()
        with patch.object(gw.KiroCrewConfig, "load", return_value=fresh):
            result = await orch._refresh_mcp_resolutions()
        assert result == {"ok": False, "reason": "no_targets", "resolved": {}}
        assert orch._cfg is fresh
        orch._prefetch_mcp_resolutions.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_refresh_forces_a_pass_and_names_the_ready_packages(self):
        orch = _make_orchestrator()
        orch._mcp_target_env = {"KIROCREW_MCP_TARGET_A": "npx a"}
        outcomes = {"b": "failed", "a": "ready"}
        orch._prefetch_mcp_resolutions = AsyncMock(return_value=outcomes)
        with patch.object(gw.KiroCrewConfig, "load", return_value=KiroCrewConfig()):
            result = await orch._refresh_mcp_resolutions()
        assert result == {"ok": True, "resolved": outcomes, "ready": ["a"]}
        orch._prefetch_mcp_resolutions.assert_awaited_once_with(
            {"KIROCREW_MCP_TARGET_A": "npx a"}, force=True
        )

    @pytest.mark.asyncio
    async def test_a_failed_prefetch_pass_is_logged_and_reports_nothing(self, caplog):
        orch = _make_orchestrator()
        failing = AsyncMock(side_effect=RuntimeError("registry unreachable"))
        with patch.object(gw, "resolve_prefetch", failing):
            with caplog.at_level(logging.ERROR, logger="kiro_crew.slack.gateway"):
                assert await orch._prefetch_mcp_resolutions({"K": "v"}) == {}
        failing.assert_awaited_once()
        assert "pre-resolve pass failed" in caplog.text

    @pytest.mark.asyncio
    async def test_a_cancelled_prefetch_pass_is_not_swallowed(self):
        orch = _make_orchestrator()
        with patch.object(gw, "resolve_prefetch", AsyncMock(side_effect=asyncio.CancelledError())):
            with pytest.raises(asyncio.CancelledError):
                await orch._prefetch_mcp_resolutions({"K": "v"})

    @pytest.mark.asyncio
    async def test_a_failed_approval_persist_is_logged_and_its_task_released(self, caplog):
        orch = _make_orchestrator()
        orch._background_tasks = set()
        with patch.object(gw, "save_pass", side_effect=OSError("disk full")):
            with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
                orch._schedule_mcp_launch_approval_persist(MagicMock())
                (task,) = orch._background_tasks
                orch._mcp_launch_approval_ready.set()
                await await_until(task, what="the approval persist task finishing")
                # flake-ok: pre-existing zero yield that lets the finished persist task's done-callback leave the background set; moved verbatim, tracked for a de-flake pass
                await asyncio.sleep(0)
        assert "could not persist the approval store" in caplog.text
        assert orch._background_tasks == set()

    @pytest.mark.asyncio
    async def test_the_exit_stop_cancels_a_broker_start_the_auto_share_task_is_inside(self):
        """A stop that lands mid-start must not leave the start to spawn gatewayd after it."""
        orch = _make_orchestrator()
        orch._mcp_gateway_manager = None
        entered = asyncio.Event()
        spawned: list[str] = []

        async def _slow_boot_start() -> None:
            entered.set()
            # flake-ok: stands in for the multi-second rewrite before manager.start(); cancelled by the stop
            await asyncio.Event().wait()
            spawned.append("gatewayd")

        task = asyncio.create_task(_slow_boot_start())
        orch._mcp_auto_share_task = task
        await finished(entered.wait(), "the boot start reaching its slow step")

        try:
            await finished(orch._stop_mcp_broker_for_exit(), "the exit stop")
            # Done before the broker stop returned: nothing is left to spawn after it.
            assert task.cancelled()
            assert spawned == []
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await finished(task, "the boot start task ending")

    @pytest.mark.asyncio
    async def test_the_dashboard_restart_stop_is_the_exit_stop(self):
        """The in-app restart execs without ``_shutdown``: it must cancel the task too."""
        orch = _make_orchestrator()
        orch.dashboard_state = MagicMock()
        orch.dashboard_state._listener_bound_port = 0
        orch._wire_mcp_gateway_dashboard()

        assert orch.dashboard_state._mcp_gateway_stop == orch._stop_mcp_broker_for_exit

    @pytest.mark.asyncio
    async def test_stopping_the_broker_cancels_an_in_flight_prefetch(self):
        orch = _make_orchestrator()
        orch._mcp_gateway_manager = None
        started = asyncio.Event()

        async def _pending_install() -> None:
            started.set()
            # flake-ok: pre-existing unbounded wait in the stubbed install; stopping the broker cancels it; moved verbatim, tracked for a de-flake pass
            await asyncio.Event().wait()

        task = asyncio.create_task(_pending_install())
        # flake-ok: pre-existing unbounded wait for the stubbed install to start; the task sets started on its first step; moved verbatim, tracked for a de-flake pass
        await started.wait()
        orch._mcp_resolve_prefetch = task
        await finished(orch._stop_mcp_broker(), "the broker stop cancelling the prefetch")
        assert task.cancelled()
        assert orch._mcp_resolve_prefetch is None
