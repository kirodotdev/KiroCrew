"""An app teardown that ends cancelled must not end the app hook reconciler.

An app's ``on_shutdown`` that awaits a task it cancelled (``task.cancel(); await task``)
raises ``CancelledError`` into its own per-app reconcile task, which then ends
*cancelled*. ``reconcile_once`` read that task with ``task.exception()``, which
raises ``CancelledError`` for a cancelled task, so the error left the pass and the
loop's ``except asyncio.CancelledError: break`` ended the reconciler for the life of
the gateway.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

import pytest

import kiro_crew.apps.hook_reconcile as hr
import kiro_crew.apps.hooks_integration as hi
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until

_REGISTRIES = (
    hi._loaded_hook_signatures,
    hi._loaded_hook_manifests,
    hr._inflight_app_tasks,
    hr.pending_reload_cron_rollback,
)


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(hr, "_stopping", False)
    for reg in _REGISTRIES:
        reg.clear()
    yield
    for reg in _REGISTRIES:
        reg.clear()


def _app_info(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "enabled": True,
        "version": "1.0.0",
        "manifest": {
            "backend": {"hooks": {"on_startup": "backend.hooks:on_startup"}},
            "permissions": {},
        },
    }


class _Disk:
    """In-memory stand-in for the installed apps ``list_apps`` / ``get_app`` read."""

    def __init__(self) -> None:
        self.apps: dict[str, dict[str, Any]] = {}
        self.enabled: list[str] = []
        self.disabled: list[str] = []
        self.cancel_teardown_of: set[str] = set()
        self.raise_in_teardown_of: set[str] = set()

    def list_apps(self, **_: Any) -> list[dict[str, Any]]:
        return list(self.apps.values())

    def get_app(self, name: str) -> dict[str, Any] | None:
        return self.apps.get(name)


@pytest.fixture
def disk(monkeypatch) -> _Disk:
    disk = _Disk()

    async def fake_enable(name, app_info, **kwargs):
        disk.enabled.append(name)
        await hi.record_loaded_hook_signature(name, app_info)

    async def fake_disable(name, app_info, **kwargs):
        disk.disabled.append(name)
        if name in disk.cancel_teardown_of:
            # What the real ``_invoke`` lets out of an ``on_shutdown`` that awaits a
            # task it cancelled: ``except Exception`` there does not catch it.
            raise asyncio.CancelledError()
        if name in disk.raise_in_teardown_of:
            raise RuntimeError("teardown blew up")
        hi.clear_loaded_hook_signature(name)
        return {}

    monkeypatch.setattr(hr, "on_app_enable", fake_enable)
    monkeypatch.setattr(hr, "on_app_disable", fake_disable)
    monkeypatch.setattr(hr, "get_app", disk.get_app)
    monkeypatch.setattr(hr, "list_apps", disk.list_apps)
    monkeypatch.setattr(hr, "hook_enable_denied", lambda name: "")
    monkeypatch.setattr(hr, "refresh_frame_sources", lambda: None)
    monkeypatch.setattr(hr, "refresh_gate_app_trust", lambda: None)
    monkeypatch.setattr(hr, "POLL_INTERVAL_SECS", DEFAULT_INTERVAL_SECS)
    return disk


async def _returns(awaitable: Awaitable[None], what: str) -> None:
    """Await ``awaitable``; the bug shows as a ``CancelledError`` leaving it."""
    try:
        await awaitable
    except asyncio.CancelledError:
        pytest.fail(f"{what} let an app's cancelled teardown out as CancelledError")


async def _load_then_uninstall(name: str) -> None:
    """The app is loaded, then removed on disk: the next pass tears it down."""
    await hi.record_loaded_hook_signature(name, _app_info(name))


@pytest.mark.asyncio
async def test_reconcile_loop_survives_an_app_whose_teardown_ends_cancelled(disk):
    """Main case: one cancelled teardown, then a CLI install the loop must still see."""
    await _load_then_uninstall("boom")
    disk.cancel_teardown_of.add("boom")
    hr.init_hook_reconciler()
    loop_task = hr._reconcile_task
    try:
        await async_wait_until(lambda: "boom" in disk.disabled, describe=lambda: "teardown ran")
        # An app installed from the CLI after that failure.
        disk.apps["late"] = _app_info("late")
        await async_wait_until(
            lambda: "late" in disk.enabled,
            describe=lambda: "the loop picked up an app installed after the cancelled teardown",
        )
        assert not loop_task.done()
    finally:
        await _returns(hr.stop_hook_reconciler(), "stop_hook_reconciler")
    # The gateway's own stop still ends the loop.
    assert loop_task.done()


@pytest.mark.asyncio
async def test_a_real_shutdown_hook_that_awaits_its_cancelled_task_ends_the_teardown_cancelled(
    disk, monkeypatch
):
    """The injection is what the real dispatcher does: ``_invoke`` lets it out.

    ``await task`` in the shutdown phase re-raises the hook's ``CancelledError`` and
    ``except Exception`` there does not catch it, so ``on_app_disable`` and
    ``_reconcile_app`` end cancelled. The loop must still be running afterwards.
    """
    from kiro_crew.apps.lifecycle import LifecycleDispatcher

    async def on_shutdown(_ctx: Any) -> None:
        worker = asyncio.ensure_future(asyncio.sleep(3600))
        worker.cancel()
        await worker  # the common ``task.cancel(); await task`` stop routine

    dispatcher = LifecycleDispatcher()
    monkeypatch.setattr(dispatcher, "_resolve_hook", lambda *_a, **_k: on_shutdown)
    info = _app_info("boom")
    ctx = dispatcher._build_context(info, phase="shutdown")
    await hi.record_loaded_hook_signature("boom", info)

    async def real_disable(name, app_info, **kwargs):
        disk.disabled.append(name)
        await dispatcher._invoke(name, "backend.hooks:on_shutdown", ctx, phase="shutdown")
        hi.clear_loaded_hook_signature(name)
        return {}

    monkeypatch.setattr(hr, "on_app_disable", real_disable)
    hr.init_hook_reconciler()
    try:
        await async_wait_until(lambda: "boom" in disk.disabled, describe=lambda: "teardown ran")
        disk.apps["late"] = _app_info("late")
        await async_wait_until(
            lambda: "late" in disk.enabled,
            describe=lambda: "the loop picked up an app installed after the cancelled teardown",
        )
    finally:
        await _returns(hr.stop_hook_reconciler(), "stop_hook_reconciler")


@pytest.mark.asyncio
async def test_a_cancelled_teardown_is_retried_on_later_ticks(disk):
    """The app stays loaded, so each later tick tries its teardown again."""
    await _load_then_uninstall("boom")
    disk.cancel_teardown_of.add("boom")
    hr.init_hook_reconciler()
    try:
        await async_wait_until(
            lambda: disk.disabled.count("boom") >= 3,
            describe=lambda: "the cancelled teardown is retried on later ticks",
        )
        assert not hr._reconcile_task.done()
    finally:
        await _returns(hr.stop_hook_reconciler(), "stop_hook_reconciler")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["uninstall", "disable"])
async def test_a_cancelled_teardown_does_not_stop_the_other_apps_in_the_pass(disk, change):
    for name in ("boom", "other", "quiet"):
        await _load_then_uninstall(name)
        if change == "disable":
            disk.apps[name] = {**_app_info(name), "enabled": False}
    disk.cancel_teardown_of.update({"boom", "other"})
    await _returns(hr.reconcile_once([]), "reconcile_once")
    assert hi.loaded_hook_signature("quiet") is None  # settled in the same pass
    # Both cancelled apps stay recorded, so the next tick retries them.
    assert hi.loaded_hook_signature("boom") is not None
    assert hi.loaded_hook_signature("other") is not None


@pytest.mark.asyncio
async def test_a_cancelled_teardown_next_to_a_raising_one(disk):
    for name in ("boom", "crash", "quiet"):
        await _load_then_uninstall(name)
    disk.cancel_teardown_of.add("boom")
    disk.raise_in_teardown_of.add("crash")
    await _returns(hr.reconcile_once([]), "reconcile_once")
    assert hi.loaded_hook_signature("quiet") is None
    assert hi.loaded_hook_signature("boom") is not None
    assert hi.loaded_hook_signature("crash") is not None


@pytest.mark.asyncio
async def test_a_cancelled_teardown_in_the_final_drain_does_not_leave_stop(disk):
    """Failure during shutdown: the final drain pass must not raise out of stop."""
    await _load_then_uninstall("boom")
    disk.cancel_teardown_of.add("boom")
    hr.init_hook_reconciler()
    await _returns(hr.stop_hook_reconciler(), "stop_hook_reconciler")
