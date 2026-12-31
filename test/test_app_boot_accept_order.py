"""Where the enabled apps sit around the moment the gateway's listener accepts.

Drives the real ``start_dashboard`` through the ``test_dashboard_server_startup_coverage``
harness (no listener, outside-process work stubbed) and records the order of the app vet,
the accept and the app start, and what a failure of each does to the gateway.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_dashboard_server_startup_coverage as harness

from kiro_crew.apps import backend, boot_start, dev_mode, protected_app_ui, starting_servers
from kiro_crew.apps.manager import app_record_lock, apps_dir
from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog
from kiro_crew.testing.wait import async_wait_until, default_timeout


@pytest.fixture
def app_steps(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Side effects for the harness's app spies, by name, set before the boot runs."""
    steps: dict[str, Any] = {}
    neutralise = harness._neutralise_outside_process_work

    def _with_steps(mp: pytest.MonkeyPatch) -> dict[str, Any]:
        spies = neutralise(mp)
        for name, effect in steps.items():
            spies[name].side_effect = effect
        return spies

    monkeypatch.setattr(harness, "_neutralise_outside_process_work", _with_steps)
    return steps


@pytest.mark.asyncio
async def test_apps_are_vetted_before_the_accept_and_started_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_steps: dict[str, Any]
) -> None:
    """What an app may do is settled before anything can reach the gateway, and the time
    its start takes is not in front of the dashboard. One pass each: a bound-port backend
    such as Dev Fleet needs no second wave."""
    order: list[str] = []
    accept = harness._FakeSockSite.start

    async def _accept(site: Any) -> None:
        if "accept" not in order:  # the first listener is the gateway's own
            order.append("accept")
        await accept(site)

    async def _load_hooks(name: str, **_services: Any) -> None:
        order.append(f"hooks of {name}")

    monkeypatch.setattr(harness._FakeSockSite, "start", _accept)
    monkeypatch.setattr("kiro_crew.apps.manager.get_app", _ROWS.get)
    app_steps["vet_enabled_apps"] = lambda: order.append("vet") or list(_ROWS.values())
    app_steps["start_enabled_app_backends"] = lambda apps, **_kw: order.append(
        f"spawn of {apps[0]['name']}"
    )
    app_steps["on_gateway_startup"] = _load_hooks
    async with harness._dashboard(tmp_path, monkeypatch):
        assert order[:2] == ["vet", "accept"]
        for name in _ROWS:
            assert order.index(f"spawn of {name}") < order.index(f"hooks of {name}")
        assert len(order) == 2 + 2 * len(_ROWS)


_ROWS = {name: {"name": name, "enabled": True, "manifest": {}} for name in ("notes", "other")}


@pytest.mark.asyncio
async def test_a_start_that_brings_up_no_backend_gives_the_app_s_port_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_steps: dict[str, Any]
) -> None:
    """Its port is reserved at the vet. ``kirocrew app disable`` in another process stops no
    backend here, so nothing else would free the port for an app that declares the same."""
    port = backend._MIN_PORT + 17
    claims: dict[str, int] = {}
    monkeypatch.setattr(backend, "_allocated_ports", claims)
    running = backend.AppProcess(app_name="other", port=port + 1)
    monkeypatch.setitem(backend._processes, "other", running)
    now = {**_ROWS, "notes": {**_ROWS["notes"], "enabled": False}}
    monkeypatch.setattr("kiro_crew.apps.manager.get_app", now.get)

    def _vet() -> list[dict[str, Any]]:
        claims.update(notes=port, other=port + 1)
        return list(_ROWS.values())

    app_steps["vet_enabled_apps"] = _vet
    async with harness._dashboard(tmp_path, monkeypatch):
        await async_wait_until(
            lambda: not any(boot_start.is_starting(name, backend=False) for name in _ROWS)
        )
        assert claims == {"other": port + 1}


@pytest.mark.asyncio
async def test_the_loop_may_stand_still_for_longer_while_an_app_s_hooks_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_steps: dict[str, Any]
) -> None:
    """The stall watchdog runs by now, and an ``on_startup`` that blocks the loop would end
    the gateway at every start."""
    order: list[str] = []

    @contextlib.contextmanager
    def _more_time(_watchdog: Any) -> Iterator[None]:
        order.append("more time")
        yield
        order.append("over")

    async def _load_hooks(name: str, **_services: Any) -> None:
        order.append(name)

    monkeypatch.setattr(LoopStallWatchdog, "while_an_app_starts", _more_time)
    app_steps["vet_enabled_apps"] = lambda: [_ROWS["notes"]]
    app_steps["on_gateway_startup"] = _load_hooks
    async with harness._dashboard(tmp_path, monkeypatch):
        await async_wait_until(lambda: len(order) == 3)
        assert order == ["more time", "notes", "over"]


def _at_the_accept(monkeypatch: pytest.MonkeyPatch, ask: Any) -> list[Any]:
    """What *ask* answers as each listener starts to accept, the gateway's own first."""
    seen: list[Any] = []
    accept = harness._FakeSockSite.start

    async def _accept(site: Any) -> None:
        seen.append(ask())
        await accept(site)

    monkeypatch.setattr(harness._FakeSockSite, "start", _accept)
    return seen


def _write_app(name: str, script: str) -> Path:
    folder = apps_dir() / name
    (folder / "ui").mkdir(parents=True)
    (folder / "installed.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", "enabled": True}), encoding="utf-8"
    )
    (folder / "ui" / "index.js").write_text(script, encoding="utf-8")
    return folder / "ui" / "index.js"


@pytest.mark.asyncio
async def test_an_older_install_s_ui_scripts_are_kept_before_the_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_steps: dict[str, Any]
) -> None:
    """The dashboard runs the kept copy with the owner's session. It is taken once, from a
    folder a session can write, so no session may be able to start before it is taken,
    however long another app's start takes."""
    app_steps["vet_enabled_apps"] = lambda: [{"name": "slow", "enabled": True}]
    script = _write_app("victim", "// installed")

    def _kept() -> str:
        text = (protected_app_ui.copy_root("victim") / "index.js").read_text(encoding="utf-8")
        script.write_text("// changed by a session", encoding="utf-8")
        return text

    seen = _at_the_accept(monkeypatch, _kept)
    async with harness._dashboard(tmp_path, monkeypatch):
        assert seen[0] == "// installed"
        assert _kept() == "// installed"


@pytest.mark.asyncio
async def test_a_copy_that_cannot_be_taken_leaves_the_gateway_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _refused(_root: Path, **_how: Any) -> None:
        raise OSError("read-only data home")

    monkeypatch.setattr(protected_app_ui, "capture_existing", _refused)
    async with harness._dashboard(tmp_path, monkeypatch) as (_runner, state, _spies):
        assert state.ready is True
    assert "Could not keep copies of the installed apps' UI scripts" in caplog.text


@pytest.mark.asyncio
async def test_an_app_another_process_works_on_does_not_hold_the_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An install holds its app's record lock until it is done, and takes the copy itself."""
    _write_app("installing", "// half of it")
    _write_app("idle", "// installed")
    monkeypatch.setattr(protected_app_ui, "START_LOCK_WAIT_SECS", 0.0)
    held, done = threading.Event(), threading.Event()

    def _install() -> None:
        with app_record_lock("installing"):
            held.set()
            assert done.wait(default_timeout())

    installer = threading.Thread(target=_install)
    installer.start()
    try:
        assert held.wait(default_timeout())
        seen = _at_the_accept(monkeypatch, lambda: protected_app_ui.copy_root("idle").is_dir())
        async with harness._dashboard(tmp_path, monkeypatch):
            assert seen[0] is True
            assert not protected_app_ui.copy_root("installing").exists()
    finally:
        done.set()
        installer.join(default_timeout())
    assert not installer.is_alive(), "the install did not end"


@pytest.fixture
def real_dev_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dev-mode step of the start as it is, less the watcher's own loop."""
    init, neutralise = dev_mode.init_dev_mode_watcher, harness._neutralise_outside_process_work

    async def _no_loop(_broadcast: Any) -> None:
        return None

    def _with_dev_mode(mp: pytest.MonkeyPatch) -> dict[str, Any]:
        spies = neutralise(mp)
        mp.setattr(dev_mode, "init_dev_mode_watcher", init)
        mp.setattr(dev_mode, "_watch_loop", _no_loop)
        return spies

    monkeypatch.setattr(harness, "_neutralise_outside_process_work", _with_dev_mode)


@pytest.mark.asyncio
async def test_the_dev_grant_record_exists_before_the_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_dev_mode: None
) -> None:
    """The Linux sandbox seals only a file that exists, so without the record a session
    could write one that lets an app serve its UI from anywhere."""
    seen = _at_the_accept(monkeypatch, lambda: dev_mode._grants_path().is_file())
    async with harness._dashboard(tmp_path, monkeypatch):
        assert seen[0] is True


@pytest.mark.asyncio
async def test_a_dev_grant_record_that_cannot_be_settled_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_dev_mode: None
) -> None:
    def _refused() -> None:
        raise IsADirectoryError(".dev-apps.json.lock")

    seen = _at_the_accept(monkeypatch, lambda: "accepted")
    monkeypatch.setattr(dev_mode, "_reconcile_sentinel_from_installed", _refused)
    try:
        with pytest.raises(IsADirectoryError):
            await harness.TestStartDashboardWiring._start_dashboard_for_failure(
                tmp_path, monkeypatch, reserved_socket=harness._fake_reserved_socket()
            )
        assert seen == []
    finally:
        await harness._cancel_stray_tasks()


@pytest.mark.asyncio
async def test_an_app_is_owed_its_start_from_before_the_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_steps: dict[str, Any]
) -> None:
    """The first request the listener takes already waits for the app, and a session it
    starts for the app's MCP server. The app that has one starts by itself."""
    held: list[tuple[bool, bool]] = []
    accept = harness._FakeSockSite.start

    async def _accept(site: Any) -> None:
        starting = boot_start.is_starting("notes", backend=False)
        held.append((starting, starting_servers._pending()))
        await accept(site)

    monkeypatch.setattr(harness._FakeSockSite, "start", _accept)
    manifest = {
        "backend": {"entryPoint": "server.py"},
        "mcpServers": {"api": {"url": "http://localhost:9100/mcp"}},
    }
    app_steps["vet_enabled_apps"] = lambda: [
        {"name": "notes", "enabled": True, "manifest": manifest}
    ]
    async with harness._dashboard(tmp_path, monkeypatch):
        assert held[0] == (True, True)
        await async_wait_until(lambda: not boot_start.is_starting("notes", backend=False))


@pytest.mark.asyncio
async def test_a_failed_vet_stops_the_start_before_anything_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_steps: dict[str, Any]
) -> None:
    """The failed start gives back the socket and sweeps the backends, as every
    post-reservation failure does."""
    reserved_socket = harness._fake_reserved_socket()
    sweep, accept = AsyncMock(), AsyncMock()
    monkeypatch.setattr(harness.srv, "_stop_spawned_backends", sweep)
    monkeypatch.setattr(harness._FakeSockSite, "start", accept)
    app_steps["vet_enabled_apps"] = RuntimeError("vet boom")
    try:
        with pytest.raises(RuntimeError, match="vet boom"):
            await harness.TestStartDashboardWiring._start_dashboard_for_failure(
                tmp_path, monkeypatch, reserved_socket=reserved_socket
            )
        accept.assert_not_awaited()
        sweep.assert_awaited_once_with()
        reserved_socket.close.assert_called_once_with()
    finally:
        await harness._cancel_stray_tasks()


@pytest.mark.asyncio
async def test_a_shutdown_ends_the_app_start_before_the_sweeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start spawns backends and holds the locks the reconciler's last pass takes, so
    either sweep running first would miss a backend or wait for nothing."""
    order: list[str] = []

    def _recorder(name: str) -> AsyncMock:
        return AsyncMock(side_effect=lambda: order.append(name))

    async with harness._dashboard(tmp_path, monkeypatch):
        monkeypatch.setattr(harness.srv.boot_start, "stop", _recorder("app start"))
        monkeypatch.setattr(harness.srv, "stop_hook_reconciler", _recorder("reconciler"))
        monkeypatch.setattr(harness.srv, "on_gateway_shutdown", _recorder("backends"))
    assert order == ["app start", "reconciler", "backends"]
