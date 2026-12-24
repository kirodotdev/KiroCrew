"""Coverage tests for the residual branches of ``kiro_crew.dashboard.server``.

Route wiring is pinned elsewhere (``test_api_server.py`` and others); these are the
failure paths that keep a config hiccup, hostile symlink, unreachable SSH host or raising
inhibitor from crashing startup. Everything stays in ``tmp_path``, and ``SleepInhibitor``
is always replaced so no ``caffeinate`` / ``systemd-inhibit`` process starts.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from conftest import make_dir_link, requires_symlinks
from kiro_crew.dashboard import server as srv
from kiro_crew.instances.registry import InstanceDisabledError
from kiro_crew.platform_compat import unlink_link_or_junction
from kiro_crew.testing import wait
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

# ── helpers ─────────────────────────────────────────────────────────────


async def _sweep_once_released(path: Path, *, timeout: float | None = None) -> None:
    """Remove ``path`` once the server has let go of the file it served from it.

    ``web.FileResponse`` closes its file on an executor thread after the client has the
    body, and Windows refuses to unlink an open file (``[WinError 32]``), so this retries
    on ``PermissionError`` off the loop under a bounded deadline.
    """

    def _swept() -> bool:
        shutil.rmtree(path)
        return True

    await async_wait_until(
        _swept,
        timeout=timeout,
        ignoring=(PermissionError,),
        off_loop=True,
        describe=lambda: f"{path} exists={path.exists()}",
    )


@pytest.fixture
def virtual_wait_clock(monkeypatch):
    """Drive ``kiro_crew.testing.wait``'s deadline and evaluation bound in the test.

    The deadline runs on a :class:`ManualClock`; the real-clock per-evaluation bound is
    replaced with a plain await, so the verdict never depends on runner speed.
    """
    clock = ManualClock(monotonic_start=0.0)
    real_asyncio_sleep = asyncio.sleep

    async def virtual_asyncio_sleep(seconds: float) -> None:
        clock.sleep(seconds)
        await real_asyncio_sleep(0)

    async def run_to_completion(awaitable, bound, settle, predicate=None):
        return await awaitable

    monkeypatch.setattr(wait, "_monotonic", clock.monotonic)
    monkeypatch.setattr(wait, "_sleep", clock.sleep)
    monkeypatch.setattr(wait, "_asyncio_sleep", virtual_asyncio_sleep)
    monkeypatch.setattr(wait, "_bounded", run_to_completion)
    return clock


class _FakeInhibitor:
    """Stand-in for ``power.SleepInhibitor``.

    The real one shells out to ``caffeinate`` / ``systemd-inhibit``; this
    records the requested states instead so the poll's behaviour is observable
    without a subprocess. ``raise_on`` models an OS refusal.
    """

    def __init__(self, raise_on: bool | None = None) -> None:
        self.states: list[bool] = []
        self._raise_on = raise_on

    def set_active(self, active: bool) -> None:
        self.states.append(active)
        if self._raise_on is not None and active is self._raise_on:
            raise RuntimeError("inhibitor refused")


def _state(**kwargs: Any) -> Any:
    """A duck-typed DashboardState stand-in.

    Every helper under test reaches its collaborators through ``getattr`` with a
    default, so a namespace is a faithful stand-in and keeps the test away from
    ``DashboardState``'s real (config-dir touching) constructor.
    """
    kwargs.setdefault("_background_tasks", set())
    return SimpleNamespace(**kwargs)


def _cfg(*, prevent_sleep: bool = False) -> Any:
    return SimpleNamespace(dashboard=SimpleNamespace(prevent_sleep=prevent_sleep))


# ── _should_prevent_sleep ───────────────────────────────────────────────


class TestShouldPreventSleep:
    """Fail-closed contract: anything that goes wrong resolves to "allow sleep",
    because the failure mode of the opposite default is a laptop that never
    sleeps again."""

    @pytest.mark.asyncio
    async def test_config_read_failure_allows_sleep(self, monkeypatch) -> None:
        loader = MagicMock()
        loader.load.side_effect = RuntimeError("corrupt config")
        monkeypatch.setattr(srv, "KiroCrewConfig", loader)

        assert await srv._should_prevent_sleep(_state(sessions=MagicMock()), 0) is False

    @pytest.mark.asyncio
    async def test_opt_out_allows_sleep_without_consulting_sessions(self, monkeypatch) -> None:
        loader = MagicMock()
        loader.load.return_value = _cfg(prevent_sleep=False)
        monkeypatch.setattr(srv, "KiroCrewConfig", loader)
        sessions = MagicMock()

        assert await srv._should_prevent_sleep(_state(sessions=sessions), 0) is False
        assert not sessions.any_active_turn.called

    @pytest.mark.asyncio
    async def test_missing_session_manager_allows_sleep(self, monkeypatch) -> None:
        loader = MagicMock()
        loader.load.return_value = _cfg(prevent_sleep=True)
        monkeypatch.setattr(srv, "KiroCrewConfig", loader)

        assert await srv._should_prevent_sleep(_state(sessions=None), 0) is False

    @pytest.mark.asyncio
    async def test_active_turn_blocks_sleep(self, monkeypatch) -> None:
        loader = MagicMock()
        loader.load.return_value = _cfg(prevent_sleep=True)
        monkeypatch.setattr(srv, "KiroCrewConfig", loader)
        sessions = MagicMock(any_active_turn=MagicMock(return_value=True))

        assert await srv._should_prevent_sleep(_state(sessions=sessions), 0) is True

    @pytest.mark.asyncio
    async def test_active_turn_probe_failure_allows_sleep(self, monkeypatch) -> None:
        loader = MagicMock()
        loader.load.return_value = _cfg(prevent_sleep=True)
        monkeypatch.setattr(srv, "KiroCrewConfig", loader)
        sessions = MagicMock(any_active_turn=MagicMock(side_effect=RuntimeError("map busy")))

        assert await srv._should_prevent_sleep(_state(sessions=sessions), 0) is False


# ── _extra_frame_ancestors ──────────────────────────────────────────────


class TestExtraFrameAncestors:
    def test_out_of_range_stashed_port_is_rejected_not_trusted(self, monkeypatch) -> None:
        """A digits-only but out-of-range stashed claim must not become an origin.

        ``0`` and ``70000`` pass ``.isdigit()``, so only the range check stops
        them from being formatted straight into ``frame-ancestors``. The reader
        then falls through to the token path, which here yields nothing.
        """
        monkeypatch.setattr(srv, "token_embed_parent_port", lambda _token: None)
        for bogus in ("0", "70000"):
            request = make_mocked_request("GET", "/")
            request["embed_parent_port"] = bogus
            assert srv._extra_frame_ancestors(request, None) == []

    def test_no_request_yields_no_extra_ancestors(self) -> None:
        assert srv._extra_frame_ancestors(None) == []


# ── discover_app_window_entries / _window_entry_handler ─────────────────


def _windows_root(tmp_path: Path) -> Path:
    root = tmp_path / "dist" / "src" / "apps"
    root.mkdir(parents=True)
    return root


class TestDiscoverAppWindowEntries:
    def test_absent_root_yields_nothing(self, tmp_path) -> None:
        assert srv.discover_app_window_entries(tmp_path / "nope") == []

    def test_entries_are_routed_by_app_and_window_name(self, tmp_path) -> None:
        root = _windows_root(tmp_path)
        (root / "meetings").mkdir()
        (root / "meetings" / "board.html").write_text("<html></html>", encoding="utf-8")

        entries = srv.discover_app_window_entries(root)

        assert [route for route, _ in entries] == [
            f"/{srv.APP_WINDOW_URL_PREFIX}/meetings/board.html"
        ]
        assert entries[0][1] == (root / "meetings" / "board.html").resolve()

    @requires_symlinks
    def test_symlink_escaping_the_build_tree_is_refused(self, tmp_path, caplog) -> None:
        """A symlink planted inside dist/ must not be served.

        Every discovered path is handed to ``web.FileResponse`` — an
        unconditional read of whatever it points at — so the containment check
        is the only thing standing between a planted link and arbitrary file
        disclosure.
        """
        outside = tmp_path / "outside" / "secret.html"
        outside.parent.mkdir()
        outside.write_text("secret", encoding="utf-8")
        root = _windows_root(tmp_path)
        (root / "evil").mkdir()
        os.symlink(outside, root / "evil" / "leak.html")

        with caplog.at_level(logging.ERROR, logger=srv.logger.name):
            assert srv.discover_app_window_entries(root) == []
        assert "resolves outside the build tree" in caplog.text


class TestWindowEntryHandler:
    @pytest.mark.asyncio
    async def test_handler_serves_the_file_bound_at_registration(self, tmp_path) -> None:
        entry = tmp_path / "src" / "apps" / "papyrus" / "board.html"
        entry.parent.mkdir(parents=True)
        entry.write_text("<h1>board</h1>", encoding="utf-8")
        app = web.Application()
        app.router.add_get("/w.html", srv._window_entry_handler(tmp_path, "papyrus/board.html"))

        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/w.html")
            assert resp.status == 200
            assert await resp.text() == "<h1>board</h1>"

    @pytest.mark.asyncio
    async def test_handler_follows_a_re_pointed_dist(self, tmp_path) -> None:
        """A window route resolves the served dist per request, not at registration.

        Staging re-points ``static/dist`` at a fresh copy and sweeps the old one;
        a route pinned to the old copy at startup would 404 from then on.
        """
        for name, body in (("old", "<h1>old</h1>"), ("new", "<h1>new</h1>")):
            entry = tmp_path / name / "src" / "apps" / "papyrus" / "board.html"
            entry.parent.mkdir(parents=True)
            entry.write_text(body, encoding="utf-8")
        served = tmp_path / "served"
        make_dir_link(served, tmp_path / "old")
        app = web.Application()
        app.router.add_get("/w.html", srv._window_entry_handler(served, "papyrus/board.html"))

        async with TestClient(TestServer(app)) as client:
            assert await (await client.get("/w.html")).text() == "<h1>old</h1>"
            unlink_link_or_junction(served)
            make_dir_link(served, tmp_path / "new")
            await _sweep_once_released(tmp_path / "old")
            resp = await client.get("/w.html")
            assert resp.status == 200
            assert await resp.text() == "<h1>new</h1>"

    @pytest.mark.asyncio
    async def test_sweep_waits_out_a_handle_released_late(self, tmp_path, monkeypatch) -> None:
        """A sharing violation that clears is retried until the tree is gone."""
        old = tmp_path / "old"
        (old / "sub").mkdir(parents=True)
        (old / "sub" / "board.html").write_text("x", encoding="utf-8")
        real_rmtree = shutil.rmtree
        calls: list[Path] = []

        def held_twice(path, *args, **kwargs):
            calls.append(Path(path))
            if len(calls) <= 2:
                raise PermissionError(32, "being used by another process")
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", held_twice)

        await _sweep_once_released(old)

        assert not old.exists()
        assert calls == [old, old, old]

    @pytest.mark.asyncio
    async def test_sweep_fails_by_name_when_the_handle_is_never_released(
        self, tmp_path, monkeypatch, virtual_wait_clock
    ) -> None:
        """A handle that never closes is a leak: the sweep must not swallow it.

        The wait's deadline runs on a manual clock and each evaluation runs inline,
        so the only thing that decides the verdict is the always-raising ``rmtree``
        mock: the sweep reaches the deadline and fails with its "still false"
        message, chained to the ``PermissionError``, at no wall-clock cost.
        """
        old = tmp_path / "old"
        old.mkdir()

        def always_held(path, *args, ignore_errors=False, **kwargs):
            if not ignore_errors:
                raise PermissionError(32, "being used by another process")

        monkeypatch.setattr(shutil, "rmtree", always_held)

        with pytest.raises(AssertionError, match="still false") as excinfo:
            await _sweep_once_released(old, timeout=0.2)

        assert isinstance(excinfo.value.__cause__, PermissionError)
        assert old.exists()

    @pytest.mark.asyncio
    async def test_app_window_entries_are_registered_as_get_routes(self, tmp_path) -> None:
        """``_register_dist_static_routes`` must mount every discovered window.

        A missing mount is not a small failure: the request falls through to the
        SPA shell, so the window opens showing a whole dashboard instead of its
        own UI.
        """
        dist = tmp_path / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "app-assets").mkdir()
        root = dist / "src" / "apps"
        (root / "papyrus").mkdir(parents=True)
        (root / "papyrus" / "editor.html").write_text("<html></html>", encoding="utf-8")
        app = web.Application()

        srv._register_dist_static_routes(app, dist)

        canonical = {r.resource.canonical for r in app.router.routes() if r.resource}
        assert f"/{srv.APP_WINDOW_URL_PREFIX}/papyrus/editor.html" in canonical
        # App Store brand assets: without this mount the builtin app icons and
        # hero images fall through to the SPA shell and render as placeholders.
        assert "/app-assets/{tail}" in canonical


# ── _precompute_telemetry ────────────────────────


class TestPrecomputeTelemetry:
    """Telemetry is best-effort: no individual failure may abort startup."""

    def test_every_stage_failure_is_swallowed(self, monkeypatch, caplog) -> None:
        import kiro_crew.dashboard.handlers_system as hs

        monkeypatch.setattr(hs, "_get_owner_hash", MagicMock(side_effect=RuntimeError("no owner")))
        monkeypatch.setattr(
            hs, "_get_static_system_info", MagicMock(side_effect=RuntimeError("no os"))
        )
        telemetry = MagicMock()
        telemetry.record_event.side_effect = RuntimeError("sink down")
        monkeypatch.setattr(
            srv, "current_context", MagicMock(return_value=SimpleNamespace(telemetry=telemetry))
        )

        with caplog.at_level(logging.WARNING, logger=srv.logger.name):
            srv._precompute_telemetry(_state())  # must not raise

        telemetry.record_event.assert_called_once_with(
            "gateway_start", {"owner_id_hash": "unknown", "os_type": "", "arch": ""}
        )
        assert [r.getMessage() for r in caplog.records if r.name == srv.logger.name] == [
            "Failed to pre-compute owner hash",
            "Failed to pre-compute system info",
        ]

    def test_gateway_start_event_carries_the_precomputed_fields(self, monkeypatch) -> None:
        import kiro_crew.dashboard.handlers_system as hs

        monkeypatch.setattr(hs, "_get_owner_hash", MagicMock(return_value="hash-1"))
        monkeypatch.setattr(
            hs,
            "_get_static_system_info",
            MagicMock(return_value={"os": "linux", "arch": "x86_64"}),
        )
        telemetry = MagicMock()
        monkeypatch.setattr(
            srv, "current_context", MagicMock(return_value=SimpleNamespace(telemetry=telemetry))
        )

        srv._precompute_telemetry(_state())

        telemetry.record_event.assert_called_once_with(
            "gateway_start",
            {"owner_id_hash": "hash-1", "os_type": "linux", "arch": "x86_64"},
        )


# ── _write_secret_file ──────────────────────────────────────────────────


class TestWriteSecretFileDescriptorCleanup:
    """The ``finally`` arm closes the fd when the write never took ownership.

    ``test_write_secret_file.py`` covers the ``os.open`` failure (no fd yet);
    these cover a failure AFTER the fd exists, which is the only path that can
    leak a descriptor per failed gateway start.
    """

    def test_permission_hardening_failure_closes_fd_and_removes_file(
        self, tmp_path, monkeypatch
    ) -> None:
        secret_path = tmp_path / ".local_secret"
        monkeypatch.setattr(
            srv.platform_compat,
            "restrict_to_owner",
            MagicMock(side_effect=OSError("chmod denied")),
        )
        closed: list[int] = []
        real_close = os.close

        def _spy(fd: int) -> None:
            closed.append(fd)
            real_close(fd)

        with patch("kiro_crew.dashboard.server.os.close", _spy):
            with pytest.raises(OSError, match="chmod denied"):
                srv._write_secret_file(secret_path, "s")

        assert closed, "the open descriptor must be closed on the failure path"
        assert not secret_path.exists()

    def test_close_failure_does_not_mask_the_original_error(self, tmp_path, monkeypatch) -> None:
        secret_path = tmp_path / ".local_secret"
        monkeypatch.setattr(
            srv.platform_compat,
            "restrict_to_owner",
            MagicMock(side_effect=OSError("chmod denied")),
        )
        real_close = os.close

        def _close_then_fail(fd: int) -> None:
            real_close(fd)  # keep the descriptor from leaking in-process
            raise OSError("close failed")

        with patch("kiro_crew.dashboard.server.os.close", _close_then_fail):
            with pytest.raises(OSError, match="chmod denied"):
                srv._write_secret_file(secret_path, "s")

        assert not secret_path.exists()


# ── _claimed_dashboard_slots ────────────────────────────────────────────


class TestClaimedDashboardSlots:
    def test_only_dashboard_prefixed_keys_are_claimed(self) -> None:
        sessions = SimpleNamespace(
            _session_map=SimpleNamespace(
                _data={
                    "dashboard:slot-a": {},
                    "dashboard:slot-b": {},
                    "channel:C123": {},
                    "slack:U1": {},
                }
            )
        )

        assert srv._claimed_dashboard_slots(_state(sessions=sessions)) == frozenset(
            {"slot-a", "slot-b"}
        )

    def test_unreadable_map_yields_no_claims(self) -> None:
        sessions = SimpleNamespace(_session_map=SimpleNamespace(_data=None))
        assert srv._claimed_dashboard_slots(_state(sessions=sessions)) == frozenset()

    def test_raising_session_map_yields_no_claims(self) -> None:
        class _Boom:
            @property
            def _session_map(self) -> Any:
                raise RuntimeError("map unavailable")

        assert srv._claimed_dashboard_slots(_state(sessions=_Boom())) == frozenset()


# ── _apply_startup_yolo ─────────────────────────────────────────────────


def test_startup_yolo_survives_a_failing_duration_seed(monkeypatch, caplog) -> None:
    """A broken ``yolo_duration`` seed must not abort the rest of startup."""
    monkeypatch.setattr(
        srv, "apply_config_duration", MagicMock(side_effect=RuntimeError("bad policy"))
    )
    granted = MagicMock()
    monkeypatch.setattr(srv, "grant_declared_yolo", granted)
    cfg = SimpleNamespace(agent=SimpleNamespace(dangerously_skip_permissions=False))

    with caplog.at_level(logging.WARNING, logger=srv.logger.name):
        srv._apply_startup_yolo(_state(), cfg)

    # Opt-out config: the seed failure is logged, and no grant is attempted.
    assert [r.getMessage() for r in caplog.records if r.name == srv.logger.name] == [
        "Could not apply the configured YOLO duration"
    ]
    assert not granted.called


# ── _revive_intended_instances ──────────────────────────────────────────


class TestReviveIntendedInstances:
    @pytest.mark.asyncio
    async def test_no_intent_means_no_connect_attempt(self, caplog) -> None:
        registry = MagicMock(
            list=MagicMock(return_value=[SimpleNamespace(id="a", was_connected=False)])
        )
        manager = MagicMock(connect=AsyncMock())

        with caplog.at_level(logging.INFO, logger=srv.logger.name):
            await srv._revive_intended_instances(registry, manager)

        assert not manager.connect.called
        # No revive round is announced when nothing was left connected.
        assert [r.getMessage() for r in caplog.records if r.name == srv.logger.name] == []

    @pytest.mark.asyncio
    async def test_one_failing_host_does_not_abort_the_rest(self, caplog) -> None:
        """Per-instance isolation is the whole point: a down host must leave its
        own tab in an error state without stopping the other revivals."""
        registry = MagicMock(
            list=MagicMock(
                return_value=[
                    SimpleNamespace(
                        id="boom",
                        was_connected=True,
                        disabled=False,
                        cloud_stopped=False,
                        connection_method="ssh",
                    ),
                    SimpleNamespace(
                        id="degraded",
                        was_connected=True,
                        disabled=False,
                        cloud_stopped=False,
                        connection_method="ssh",
                    ),
                    SimpleNamespace(
                        id="ok",
                        was_connected=True,
                        disabled=False,
                        cloud_stopped=False,
                        connection_method="ssh",
                    ),
                ]
            )
        )
        results = {
            "boom": RuntimeError("ssh refused"),
            "degraded": SimpleNamespace(state=srv.TunnelState.ERROR, error="auth required"),
            "ok": SimpleNamespace(state=srv.TunnelState.CONNECTED, error=""),
        }

        async def _connect(inst_id: str, **_kwargs: Any) -> Any:
            outcome = results[inst_id]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        manager = MagicMock(connect=AsyncMock(side_effect=_connect))

        with caplog.at_level(logging.INFO, logger=srv.logger.name):
            await srv._revive_intended_instances(registry, manager)

        assert [c.args[0] for c in manager.connect.await_args_list] == [
            "boom",
            "degraded",
            "ok",
        ]
        # Each host's own outcome is reported, the failure included.
        logged = [r.getMessage() for r in caplog.records if r.name == srv.logger.name]
        assert logged == [
            "Auto-reconnecting 3 instance(s) on startup",
            "Startup auto-reconnect of boom failed",
            "Startup auto-reconnect of degraded did not connect (error): auth required",
            "Auto-reconnected instance ok",
        ]

    @staticmethod
    def _intended(*ids: str) -> MagicMock:
        rows = [
            SimpleNamespace(
                id=i,
                was_connected=True,
                disabled=False,
                cloud_stopped=False,
                connection_method="ssh",
            )
            for i in ids
        ]
        return MagicMock(list=MagicMock(return_value=rows))

    @pytest.mark.asyncio
    async def test_a_transient_failure_is_retried_after_every_other_host(self, caplog) -> None:
        manager = MagicMock(
            connect=AsyncMock(
                side_effect=[
                    SimpleNamespace(
                        state=srv.TunnelState.ERROR, error="Permission denied (publickey)."
                    ),
                    SimpleNamespace(state=srv.TunnelState.CONNECTED, error=""),
                    SimpleNamespace(state=srv.TunnelState.CONNECTED, error=""),
                ]
            )
        )

        with caplog.at_level(logging.INFO, logger=srv.logger.name):
            await srv._revive_intended_instances(
                self._intended("flaky", "ok"), manager, max_attempts=3, backoff_max_secs=0.0
            )

        assert [c.args[0] for c in manager.connect.await_args_list] == ["flaky", "ok", "flaky"]
        assert all(c.kwargs == {"only_if_intended": True} for c in manager.connect.await_args_list)
        assert [r.getMessage() for r in caplog.records if r.name == srv.logger.name] == [
            "Auto-reconnecting 2 instance(s) on startup",
            "Startup auto-reconnect of flaky did not connect (error): "
            "Permission denied (publickey).",
            "Auto-reconnected instance ok",
            "Retrying startup auto-reconnect of 1 instance(s) in 0s (attempt 2 of 3)",
            "Auto-reconnected instance flaky",
        ]

    @pytest.mark.asyncio
    async def test_a_failure_that_never_clears_stops_after_the_budget(self, caplog) -> None:
        manager = MagicMock(
            connect=AsyncMock(
                return_value=SimpleNamespace(state=srv.TunnelState.ERROR, error="refused")
            )
        )

        with caplog.at_level(logging.INFO, logger=srv.logger.name):
            await srv._revive_intended_instances(
                self._intended("down"), manager, max_attempts=3, backoff_max_secs=0.0
            )

        assert manager.connect.await_count == 3
        logged = [r.getMessage() for r in caplog.records if r.name == srv.logger.name]
        assert logged[-1] == "Startup auto-reconnect gave up after 3 attempts on: down"

    @pytest.mark.parametrize(
        "outcome",
        [
            InstanceDisabledError("crew 'parent', which 'child' rides, is disabled"),
            KeyError("no instance with id 'child'"),
            SimpleNamespace(state=srv.TunnelState.DISCONNECTED, error=""),
        ],
        ids=["disabled", "removed", "disconnected"],
    )
    @pytest.mark.asyncio
    async def test_a_crew_turned_off_since_the_revive_began_is_not_tried_again(
        self, outcome: object
    ) -> None:
        manager = MagicMock(connect=AsyncMock(side_effect=[outcome]))

        await srv._revive_intended_instances(
            self._intended("child"), manager, max_attempts=8, backoff_max_secs=0.0
        )

        manager.connect.assert_awaited_once_with("child", only_if_intended=True)

    @pytest.mark.asyncio
    async def test_a_shutdown_during_the_backoff_stops_the_retries(self) -> None:
        from kiro_crew import shutdown_event

        async def _fail_then_stop(*_args: Any, **_kwargs: Any) -> Any:
            shutdown_event.set()
            return SimpleNamespace(state=srv.TunnelState.ERROR, error="refused")

        manager = MagicMock(connect=AsyncMock(side_effect=_fail_then_stop))
        try:
            await srv._revive_intended_instances(
                self._intended("down"), manager, max_attempts=8, backoff_max_secs=0.0
            )
        finally:
            shutdown_event.clear()

        manager.connect.assert_awaited_once()


# ── _register_connections_warm_lifecycle ────────────────────────────────


class TestConnectionsWarmLifecycle:
    @pytest.mark.asyncio
    async def test_kick_tracks_scavenging_without_blocking_and_cleanup_retires_runtime(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from kiro_crew.connections import endpoint_migration, warm

        calls: list[str] = []
        scavenge_started = asyncio.Event()
        scavenge_release = asyncio.Event()

        def _scavenge() -> int:
            calls.append("scavenge")
            return 0

        async def _to_thread(func: Any, *args: Any) -> Any:
            scavenge_started.set()
            await scavenge_release.wait()
            return func(*args)

        async def _shutdown() -> None:
            calls.append("shutdown")

        # Patched on ``connections.warm``, which is where the deferred imports resolve both
        # names: the scavenge import happens inside the kick's worker thread and the
        # shutdown import inside the cleanup hook, to keep the warm dependency graph off
        # the gateway boot path, so this module's globals never hold them.
        monkeypatch.setattr(warm, "scavenge_warm_mint_artifacts", _scavenge)
        monkeypatch.setattr(warm, "shutdown_warm_mint", _shutdown)
        monkeypatch.setattr(
            endpoint_migration,
            "migrate_retired_endpoints",
            lambda: calls.append("migrate") or [],
        )
        monkeypatch.setattr(asyncio, "to_thread", _to_thread)
        app = web.Application()
        state = _state()
        srv._register_connections_warm_lifecycle(app, state)
        assert not any(
            hook.__name__.startswith("_connections_warm") for hook in app.on_startup
        ), "scavenging must not ride on_startup: those hooks run before the listener binds"
        cleanup = next(
            hook for hook in app.on_cleanup if hook.__name__ == "_connections_warm_shutdown"
        )

        srv._kick_connections_warm_scavenge(state)
        await scavenge_started.wait()

        assert calls == []
        assert len(state._background_tasks) == 1

        scavenge_release.set()
        await asyncio.gather(*state._background_tasks)
        await cleanup(app)

        # The migration runs first, in the same worker thread, so the warm pool
        # and the card read the current endpoint.
        assert calls == ["migrate", "scavenge", "shutdown"]

    def test_both_gateway_modes_register_the_same_lifecycle(self) -> None:
        registration = "_register_connections_warm_lifecycle(app, state)"
        kick = "_kick_connections_warm_scavenge(state)"
        for entrypoint in (srv.start_dashboard, srv.start_api_server):
            source = inspect.getsource(entrypoint)
            assert registration in source
            assert kick in source
            # The kick must run strictly AFTER the listener binds: an on_startup hook (or
            # any pre-bind call) puts the scavenge's deferred import in front of the bind,
            # which no-new-work-on-gateway-boot-path forbids. Both entrypoints serve their
            # pre-reserved socket via SockSite ("await site.start()").
            assert source.index("await site.start()") < source.index(kick)


# ── _register_prevent_sleep_shutdown ────────────────────────────────────


async def _run_cleanup(app: web.Application) -> None:
    """Dispatch the hooks the helpers appended, in registration order."""
    for hook in list(app.on_cleanup):
        await hook(app)


class TestPreventSleepShutdown:
    @pytest.mark.asyncio
    async def test_nothing_armed_is_a_clean_no_op(self) -> None:
        app = web.Application()
        state = _state()
        srv._register_prevent_sleep_shutdown(app, state)
        ran: list[str] = []

        async def _later_hook(_app: web.Application) -> None:
            ran.append("later")

        app.on_cleanup.append(_later_hook)

        await _run_cleanup(app)

        assert ran == ["later"]
        assert vars(state) == {"_background_tasks": set()}

    @pytest.mark.asyncio
    async def test_cancels_the_poll_and_releases_the_os_block(self) -> None:
        app = web.Application()
        inhibitor = _FakeInhibitor()

        async def _forever() -> None:
            await asyncio.Event().wait()

        task = asyncio.create_task(_forever())
        srv._register_prevent_sleep_shutdown(
            app, _state(_prevent_sleep_task=task, _sleep_inhibitor=inhibitor)
        )

        await _run_cleanup(app)
        await asyncio.gather(task, return_exceptions=True)

        assert task.cancelled()
        assert inhibitor.states == [False]

    @pytest.mark.asyncio
    async def test_a_refusing_inhibitor_does_not_break_shutdown(self) -> None:
        """``on_cleanup`` hooks run in sequence and a raise aborts the rest, so a
        stubborn OS inhibitor must never propagate."""
        app = web.Application()
        inhibitor = _FakeInhibitor(raise_on=False)
        srv._register_prevent_sleep_shutdown(app, _state(_sleep_inhibitor=inhibitor))
        ran: list[str] = []

        async def _later_hook(_app: web.Application) -> None:
            ran.append("later")

        app.on_cleanup.append(_later_hook)

        await _run_cleanup(app)

        assert inhibitor.states == [False]
        assert ran == ["later"]


# ── _arm_prevent_sleep_poll ─────────────────────────────────────────────


class TestArmPreventSleepPoll:
    """The poll is driven by an ``asyncio.Event`` the fake predicate sets, so
    every test finishes on a real signal rather than a timeout — no wall clock,
    no sleeps.
    """

    @staticmethod
    def _arm(monkeypatch, inhibitor: _FakeInhibitor, interval: Any = 0) -> Any:
        monkeypatch.setattr(srv, "SleepInhibitor", lambda: inhibitor)
        monkeypatch.setattr(srv, "_PREVENT_SLEEP_POLL_INTERVAL_SECS", interval)
        state = _state()
        srv._arm_prevent_sleep_poll(state, 0)
        return state

    @pytest.mark.asyncio
    async def test_poll_applies_the_predicate_then_releases_on_cancel(self, monkeypatch) -> None:
        polled = asyncio.Event()

        async def _should(_state_arg: Any, _port: int) -> bool:
            polled.set()
            return True

        monkeypatch.setattr(srv, "_should_prevent_sleep", _should)
        inhibitor = _FakeInhibitor()
        state = self._arm(monkeypatch, inhibitor)

        await polled.wait()
        assert state._sleep_inhibitor is inhibitor
        state._prevent_sleep_task.cancel()
        await asyncio.gather(state._prevent_sleep_task, return_exceptions=True)

        assert state._prevent_sleep_task.cancelled()
        assert True in inhibitor.states, "an active turn must request the OS block"
        assert inhibitor.states[-1] is False, "cancel must release the OS block"

    @pytest.mark.asyncio
    async def test_a_refusing_inhibitor_keeps_the_poll_alive(self, monkeypatch) -> None:
        polled = asyncio.Event()

        async def _should(_state_arg: Any, _port: int) -> bool:
            polled.set()
            return True

        monkeypatch.setattr(srv, "_should_prevent_sleep", _should)
        # Refuses only the acquire, so the cancel-path release still succeeds.
        inhibitor = _FakeInhibitor(raise_on=True)
        state = self._arm(monkeypatch, inhibitor)

        await polled.wait()
        task = state._prevent_sleep_task
        assert not task.done(), "a refused acquire must not kill the poll"
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_an_unexpected_poll_crash_is_reported_not_silent(
        self, monkeypatch, caplog
    ) -> None:
        """A poll that dies outside the guarded toggle must surface in the log.

        A non-numeric interval makes ``asyncio.sleep`` raise, which is the one
        way out of the loop that neither the inner guard nor the
        ``CancelledError`` arm handles — the case the done-callback exists for.
        """
        inhibitor = _FakeInhibitor()
        with caplog.at_level(logging.ERROR, logger=srv.logger.name):
            state = self._arm(monkeypatch, inhibitor, interval="not-a-number")
            result = await asyncio.gather(state._prevent_sleep_task, return_exceptions=True)
            await asyncio.sleep(0)  # let the done-callback run

        assert isinstance(result[0], TypeError)
        assert "prevent-sleep poll task exited unexpectedly" in caplog.text


# ── start_api_server residual paths ─────────────────────────────────────


async def _start_api(tmp_path: Path, monkeypatch, **kwargs: Any) -> Any:
    """Start the headless API server WITHOUT binding a real listener.

    ``data_home``, ``state.config_dir`` and ``loader.config_dir`` point into ``tmp_path``.
    Only the port reservation, the site serving it and the other loopback family's site
    (unless the caller already replaced it) are stubbed: AUTOSDE `no-test-side-effects`
    forbids starting a service even on ``port=0``, and every other path (e.g.
    ``runner.cleanup()``) still runs.
    """
    import test_dashboard_server_startup_coverage as startup

    import kiro_crew.config.loader as _loader
    import kiro_crew.dashboard.state as _st
    from kiro_crew.dashboard.server_runtime import listener

    monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
    monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        srv, "_reserve_dashboard_port", AsyncMock(return_value=startup._fake_reserved_socket())
    )
    monkeypatch.setattr(srv.web, "SockSite", startup._FakeSockSite)
    if srv._start_secondary_loopback_site is listener._start_secondary_loopback_site:
        monkeypatch.setattr(srv, "_start_secondary_loopback_site", AsyncMock(return_value=None))

    return await srv.start_api_server(
        sessions=MagicMock(count=0),
        crons=MagicMock(
            list_jobs=MagicMock(return_value=[]),
            list_jobs_async=AsyncMock(return_value=[]),
            status=MagicMock(return_value={}),
        ),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        port=0,
        **kwargs,
    )


class TestStartApiServerResidualPaths:
    @pytest.mark.asyncio
    async def test_the_headless_gateway_serves_the_port_it_reserved(
        self, tmp_path, monkeypatch
    ) -> None:
        """The headless gateway binds through the same reservation as start_dashboard.

        On Windows that reservation holds the port exclusively, so another process cannot
        bind 127.0.0.1 on it beside a widened bind and answer loopback clients.
        """
        import test_dashboard_server_startup_coverage as startup

        served: list[Any] = []

        class _Recorded(startup._FakeSockSite):
            def __init__(self, runner: Any, sock: Any) -> None:
                super().__init__(runner, sock)
                served.append(sock)

        monkeypatch.setattr(startup, "_FakeSockSite", _Recorded)
        runner, _state_obj = await _start_api(tmp_path, monkeypatch)
        try:
            reserve = srv._reserve_dashboard_port
            assert isinstance(reserve, AsyncMock)
            reserve.assert_awaited_once_with(srv.bind_address_for(True), 0)
            assert served == [reserve.return_value]
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_secret_persistence_failure_tears_the_listener_down(
        self, tmp_path, monkeypatch
    ) -> None:
        """A failed ``.local_secret`` write must not leave the port bound.

        The write is deliberately deferred until after the bind, so this arm is
        the only thing that stops a half-started gateway from holding the port
        that the next start would then have to reclaim.
        """
        runners: list[Any] = []
        real_builder = srv.build_hardened_runner

        def _spy(app: web.Application, **kw: Any) -> Any:
            runner = real_builder(app, **kw)
            runners.append(runner)
            return runner

        monkeypatch.setattr(srv, "build_hardened_runner", _spy)
        monkeypatch.setattr(
            srv,
            "_write_secret_file",
            MagicMock(side_effect=OSError("read-only filesystem")),
        )

        with pytest.raises(OSError, match="read-only filesystem"):
            await _start_api(tmp_path, monkeypatch)

        assert runners, "the runner must have been built before the write"
        assert not runners[0].addresses, "cleanup must have removed the bound site"

    @pytest.mark.asyncio
    async def test_a_raising_handler_is_audited_as_an_error_and_re_raised(
        self, tmp_path, monkeypatch
    ) -> None:
        """The SEL audit middleware must record a crashed MCP call, not swallow it.

        An unhandled handler exception is exactly the event an audit log needs;
        the middleware logs ``outcome=error`` and re-raises so aiohttp still
        answers 500.
        """
        audit = MagicMock()
        monkeypatch.setattr(srv, "sel", MagicMock(return_value=audit))
        subagents = MagicMock()
        subagents.spawn.side_effect = RuntimeError("spawn exploded")
        from kiro_crew.execution_context import bind_session_execution, execution_for_store

        # Admit a real captured caller so the identity and privacy gates reach
        # the crashing spawn; the body must claim that same authenticated caller.
        session_key = "dashboard:audit-crash"
        await asyncio.to_thread(bind_session_execution, session_key, execution_for_store(""))
        # The caller also has to PROVE the key it declares, the way its production
        # counterpart does, or the identity gate answers ahead of the spawn and the
        # crash under test never happens.
        from kiro_crew import member_memory_auth

        monkeypatch.setattr(
            member_memory_auth,
            "verify_session_token",
            lambda token: token.removeprefix("signed:"),
        )

        runner, _state_obj = await _start_api(tmp_path, monkeypatch, subagents=subagents)
        try:
            secret = (tmp_path / ".local_secret").read_text(encoding="utf-8").strip()
            # Drive the app through the in-process harness rather than the
            # production listener: the audit middleware is installed on the app,
            # so the same stack runs, and no host port is bound (AUTOSDE
            # no-test-side-effects is blocking and forbids starting a service).
            async with TestClient(TestServer(runner.app)) as client:
                resp = await client.post(
                    "/api/spawn",
                    json={"task": "noop", "parent_session": session_key},
                    headers={
                        "X-Internal-Secret": secret,
                        "X-Session-Key": session_key,
                        "X-Session-Token": f"signed:{session_key}",
                    },
                )
                assert resp.status == 500
        finally:
            await runner.cleanup()

        subagents.spawn.assert_called_once()
        errors = [
            call.kwargs
            for call in audit.log_api_access.call_args_list
            if call.kwargs.get("outcome") == "error"
            and call.kwargs.get("resources") == "/api/spawn"
        ]
        assert errors, "the crashed MCP call must be audited"
        assert "spawn exploded" in errors[-1]["error"]

    @pytest.mark.asyncio
    async def test_a_successful_api_call_is_audited_as_ok(self, tmp_path, monkeypatch) -> None:
        """The success arm of the audit must record the call, not only failures.

        (The middleware's non-``/api/`` pass-through is unreachable on this
        server: every route it mounts is under ``/api/``, and anything else is
        denied by token auth before the audit runs.)
        """
        audit = MagicMock()
        monkeypatch.setattr(srv, "sel", MagicMock(return_value=audit))

        runner, _state_obj = await _start_api(tmp_path, monkeypatch)
        try:
            secret = (tmp_path / ".local_secret").read_text(encoding="utf-8").strip()
            # In-process harness, not the production listener -- see the sibling
            # test above for why.
            async with TestClient(TestServer(runner.app)) as client:
                resp = await client.get("/api/crons", headers={"X-Internal-Secret": secret})
                assert resp.status == 200
        finally:
            await runner.cleanup()

        audited = {
            call.kwargs.get("resources"): call.kwargs.get("outcome")
            for call in audit.log_api_access.call_args_list
        }
        assert audited.get("/api/crons") == "ok"


class TestSttHooks:
    """The idle sweep and the model release, for both server modes.

    Registered by one helper because the two copies were byte-identical, and an
    event-loop-blocking import in them therefore had to be found and fixed twice.
    """

    @pytest.mark.asyncio
    async def test_the_engine_is_imported_off_the_event_loop(self, monkeypatch) -> None:
        """169 ms of numpy and native binding must not run inline on the loop.

        Asserted on the THREAD the import runs in: a blocked loop also blocks the test's
        own timing assertions, so elapsed time cannot tell the two apart.
        """
        import threading

        seen: list[str] = []

        def _spy() -> Any:
            seen.append(threading.current_thread().name)
            return SimpleNamespace(idle_sweep_loop=AsyncMock())

        monkeypatch.setattr(srv, "_STT_SWEEP_BOOT_DELAY_SECS", 0)
        monkeypatch.setattr(srv, "_import_stt_engine", _spy)

        await srv._stt_idle_sweep()

        assert seen, "the engine was never imported"
        assert (
            seen[0] != threading.main_thread().name
        ), f"the import ran on {seen[0]}, i.e. inline on the event loop"

    @pytest.mark.asyncio
    async def test_shutdown_does_not_build_an_engine_that_never_existed(self, monkeypatch) -> None:
        """Closing STT on a gateway that never transcribed must not import the engine.

        `stt.session` imports numpy and its `shared_engine()` creates an engine on demand.
        """
        import sys

        app = web.Application()
        srv._register_stt_hooks(app)
        # A fresh Application already carries aiohttp's own cleanup context, so this
        # checks that OUR pair landed rather than counting the signals.
        names = {h.__name__ for h in app.on_startup} | {h.__name__ for h in app.on_cleanup}
        assert {"_stt_startup", "_stt_shutdown"} <= names, names

        # No sweep task was ever created, and nothing imported the engine.
        monkeypatch.delitem(sys.modules, "kiro_crew.stt.engine", raising=False)
        for hook in app.on_cleanup:
            await hook(app)
        assert (
            "kiro_crew.stt.engine" not in sys.modules
        ), "shutdown imported the recogniser to release a model that cannot exist"
