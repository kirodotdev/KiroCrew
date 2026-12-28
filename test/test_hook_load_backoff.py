"""The hook reconciler retries an app whose ``on_startup`` keeps failing on a backoff.

An app whose hooks fail to load is left unrecorded, so the reconciler loads it
again on a later tick and a transient fault clears by itself. Retried on every
15 s tick, a fault that never clears would run the app's ``on_startup`` and
``on_shutdown``, write their audit rows and log a full traceback for the life of
the gateway, so the retries follow a backoff instead.

These tests drive ``reconcile_once`` on a manual clock through the real
``LifecycleDispatcher._invoke``, the code that runs the hook, logs its failure and
writes its audit row. ``on_app_enable`` is a double that wires the hook the way
the real one does: a failed startup runs the shutdown hook and leaves the app
unrecorded, a good one records it.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_owner_helpers import owner_claims

import kiro_crew.apps.hook_load_backoff as backoff
import kiro_crew.apps.hook_reconcile as hr
import kiro_crew.apps.hooks_integration as hi
import kiro_crew.apps.lifecycle as lifecycle_mod
from kiro_crew.apps.lifecycle import LifecycleDispatcher
from kiro_crew.testing.clock import ManualClock

APP = "boomstart"
STARTUP_HOOK = "backend.hooks:on_startup"
FAILURE = "the service this app needs is not configured"


def _app_info(*, enabled: bool = True, version: str = "1.0.0") -> dict[str, Any]:
    return {
        "name": APP,
        "enabled": enabled,
        "version": version,
        "manifest": {"backend": {"hooks": {"on_startup": STARTUP_HOOK}}, "permissions": {}},
    }


class _Health:
    def mark_degraded(self, _issue: str) -> None:
        pass


class _App:
    """One installed app, its ``on_startup`` and what each attempt left behind.

    ``failure`` is the message ``on_startup`` raises with, or ``None`` once it
    succeeds. ``startups`` holds the clock reading of every call.
    """

    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock
        self.info: dict[str, Any] | None = _app_info()
        self.failure: str | None = FAILURE
        self.startups: list[float] = []
        self.shutdowns = 0
        self.sel_rows: list[dict[str, Any]] = []
        self.dispatcher = LifecycleDispatcher()

    def on_startup(self, _ctx: Any) -> None:
        self.startups.append(self.clock.monotonic())
        if self.failure is not None:
            raise RuntimeError(self.failure)

    async def enable(self, name: str, app_info: dict[str, Any], **_kwargs: Any) -> None:
        """``on_app_enable`` for this app: run on_startup, record it or undo it."""
        ctx = SimpleNamespace(health=_Health())
        if await self.dispatcher._invoke(name, STARTUP_HOOK, ctx, phase="startup"):
            await hi.record_loaded_hook_signature(name, app_info)
            return
        self.shutdowns += 1
        hi.clear_loaded_hook_signature(name)

    async def tick(self) -> None:
        await hr.reconcile_once([self.info] if self.info is not None else [])

    def failed_rows(self) -> list[dict[str, Any]]:
        return [r for r in self.sel_rows if r.get("outcome") == "failed"]


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    """A throwaway data home and an empty loaded-signature registry per test."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    hi._loaded_hook_signatures.clear()
    hi._loaded_hook_manifests.clear()
    hr._inflight_app_tasks.clear()
    hr.pending_reload_cron_rollback.clear()
    hr._stopping = False
    yield
    hi._loaded_hook_signatures.clear()
    hi._loaded_hook_manifests.clear()
    hr._inflight_app_tasks.clear()
    hr.pending_reload_cron_rollback.clear()
    hr._stopping = False


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    """The clock the backoff reads, moved only by the test."""
    manual = ManualClock(monotonic_start=0.0)
    manual.install(monkeypatch, backoff)
    return manual


@pytest.fixture
def app(clock, monkeypatch) -> _App:
    """The app the reconciler sees on disk, wired to the doubles above."""
    world = _App(clock)
    monkeypatch.setattr(hr, "on_app_enable", world.enable)
    monkeypatch.setattr(hr, "get_app", lambda _name: world.info)
    monkeypatch.setattr(hr, "hook_enable_denied", lambda _name: "")
    monkeypatch.setattr(hr, "app_enabled_state", lambda _name: world.info is not None)
    monkeypatch.setattr(world.dispatcher, "_resolve_hook", lambda *_a, **_k: world.on_startup)
    monkeypatch.setattr(
        lifecycle_mod,
        "sel",
        lambda: SimpleNamespace(log_api_access=lambda **row: world.sel_rows.append(row)),
    )
    return world


def _tracebacks(caplog) -> list[logging.LogRecord]:
    """The tracebacks logged about this app, wherever in the app code they came from."""
    return [
        r
        for r in caplog.records
        if r.name.startswith("kiro_crew.apps") and r.exc_info and APP in r.getMessage()
    ]


def _attempt_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == hr.__name__
        and r.levelno == logging.WARNING
        and "did not load" in r.getMessage()
    ]


def _gaps(stamps: list[float]) -> list[float]:
    return [later - earlier for earlier, later in zip(stamps, stamps[1:])]


def test_the_delay_doubles_from_the_poll_interval_to_the_cap():
    assert backoff.FIRST_RETRY_DELAY_SECS == hr.POLL_INTERVAL_SECS
    assert [backoff.retry_delay(n) for n in range(1, 9)] == [15, 30, 60, 120, 240, 480, 600, 600]
    assert backoff.retry_delay(10**9) == backoff.MAX_RETRY_DELAY_SECS


@pytest.mark.asyncio
async def test_an_always_failing_on_startup_runs_on_the_backoff_with_one_traceback(
    app, clock, caplog
):
    """Ticked every 15 s for 36 minutes, the hook runs 9 times, not 144."""
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.apps"):
        await app.tick()
        while clock.monotonic() < 2145:
            clock.advance(hr.POLL_INTERVAL_SECS)
            await app.tick()

    assert _gaps(app.startups) == [15, 30, 60, 120, 240, 480, 600, 600]
    assert len(_tracebacks(caplog)) == 1, [r.getMessage() for r in _tracebacks(caplog)]
    lines = _attempt_lines(caplog)
    assert len(lines) == len(app.startups) == 9
    assert lines[0].endswith("(attempt 1); next attempt in 15s"), lines[0]
    assert lines[-1].endswith("(attempt 9); next attempt in 600s"), lines[-1]
    # Every real attempt still runs both hooks and writes its audit row; a tick
    # that waits runs nothing and writes nothing.
    assert app.shutdowns == 9
    assert len(app.failed_rows()) == 9
    assert hi.loaded_hook_signature(APP) is None
    assert backoff.failed_loads(APP) == 9


@pytest.mark.asyncio
async def test_a_changed_hook_signature_starts_the_backoff_afresh(app, clock, caplog):
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.apps"):
        for at in (0, 15, 45):
            clock.advance(at - clock.monotonic())
            await app.tick()
        assert len(app.startups) == 3
        clock.advance(60 - clock.monotonic())
        await app.tick()
        assert len(app.startups) == 3, "the retry is not due until 105 s"

        app.info = _app_info(version="2.0.0")
        await app.tick()
        assert app.startups[-1] == 60, "new code is tried at once"
        assert backoff.failed_loads(APP) == 1
        assert _attempt_lines(caplog)[-1].endswith("(attempt 1); next attempt in 15s")
        # The new code's first failure is logged in full, though its error repeats.
        assert len(_tracebacks(caplog)) == 2

        clock.advance(hr.POLL_INTERVAL_SECS)
        await app.tick()
    assert app.startups[-1] == 75


@pytest.mark.asyncio
async def test_a_hook_that_fails_once_then_passes_is_loaded_and_its_backoff_gone(app, clock):
    await app.tick()
    assert backoff.failed_loads(APP) == 1

    app.failure = None
    clock.advance(hr.POLL_INTERVAL_SECS)
    await app.tick()

    assert hi.loaded_hook_signature(APP) is not None
    assert backoff.failed_loads(APP) == 0
    assert APP not in backoff.backed_off_apps()
    assert app.sel_rows[-1]["outcome"] == "ok"
    clock.advance(backoff.MAX_RETRY_DELAY_SECS)
    await app.tick()
    assert len(app.startups) == 2, "a loaded app is not started again"


@pytest.mark.asyncio
async def test_a_new_error_is_logged_in_full_and_its_repeats_are_not(app, clock, caplog):
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.apps"):
        await app.tick()
        app.failure = "a different fault"
        for at in (15, 45, 105):
            clock.advance(at - clock.monotonic())
            await app.tick()

    assert len(app.startups) == 4
    tracebacks = _tracebacks(caplog)
    assert len(tracebacks) == 2
    assert [str(r.exc_info[1]) for r in tracebacks] == [FAILURE, "a different fault"]


@pytest.mark.asyncio
async def test_a_boot_failure_is_retried_on_the_next_tick_without_a_second_traceback(
    app, clock, caplog
):
    """The boot pass and the reconciler share the dedupe: one traceback, then lines."""
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.apps"):
        await app.enable(APP, _app_info())
        assert backoff.failed_loads(APP) == 0
        clock.advance(hr.POLL_INTERVAL_SECS)
        await app.tick()

    assert len(app.startups) == 2
    assert len(_tracebacks(caplog)) == 1
    assert backoff.failed_loads(APP) == 1


@pytest.mark.asyncio
async def test_disabling_a_backed_off_app_ends_its_backoff(app, clock):
    await app.tick()
    app.info = _app_info(enabled=False)
    await app.tick()
    assert APP not in backoff.backed_off_apps()

    app.info = _app_info()
    await app.tick()
    assert len(app.startups) == 2, "re-enabled, the app is tried at once"


@pytest.mark.asyncio
async def test_uninstalling_a_backed_off_app_ends_its_backoff(app, clock):
    await app.tick()
    app.info = None
    await app.tick()
    assert backoff.backed_off_apps() == []


@pytest.mark.asyncio
async def test_on_app_disable_ends_the_backoff(monkeypatch):
    monkeypatch.setattr(hi, "_lifecycle_dispatcher", None)
    monkeypatch.setattr(hi, "_route_registry", None)
    backoff.record_failed_load(APP, ("sig",))

    await hi.on_app_disable(APP, {"name": APP, "manifest": {}})

    assert backoff.backed_off_apps() == []


@pytest.mark.asyncio
async def test_stopping_the_reconciler_ends_every_backoff(monkeypatch):
    monkeypatch.setattr(hr, "_reconcile_task", None)
    backoff.record_failed_load(APP, ("sig",))
    await hr.stop_hook_reconciler()
    assert backoff.backed_off_apps() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("was_enabled", [False, True])
async def test_an_explicit_enable_from_the_dashboard_ends_the_backoff(was_enabled):
    """Off before or already on: either way the next attempt is not held back."""
    backoff.record_failed_load(APP, ("sig",))
    info = {"name": APP, "manifest": {}, "resources": "gateway", "enabled": True}
    with (
        patch("kiro_crew.apps.routes.get_app", return_value=info),
        patch("kiro_crew.apps.routes.app_enabled_state", return_value=was_enabled),
        patch(
            "kiro_crew.apps.routes.enable_app",
            return_value=MagicMock(ok=True, to_dict=lambda: {"ok": True}),
        ),
        patch("kiro_crew.apps.routes.register_app", return_value=MagicMock(to_dict=lambda: {})),
        patch("kiro_crew.apps.routes.start_app_backend", return_value=None),
        patch("kiro_crew.apps.routes.on_app_enable", new_callable=AsyncMock, return_value=None),
        patch("kiro_crew.apps.routes.sel", return_value=MagicMock()),
    ):
        from kiro_crew.apps.routes import handle_enable_app

        request = MagicMock()
        request.match_info = {"name": APP}
        request.app = {"state": MagicMock(owner_id="")}
        request.can_read_body = False
        owner_claims(request)

        await handle_enable_app(request)

    assert backoff.backed_off_apps() == []
