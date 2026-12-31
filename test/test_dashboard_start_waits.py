"""What a dashboard start waits for, and what runs beside it or after it.

The start reads its five record files side by side, leaves a current deploy-skill copy
alone, opens the watchdog's dump file and the Unix-socket site beside the credential
write, and makes the records of its own start off the loop once it is ready. Each overlap
is asserted by making one side wait for the other: a start that runs them in turn times
that wait out, and the test fails by name.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import deploy
from kiro_crew.dashboard import handlers_system
from kiro_crew.dashboard import server as srv
from kiro_crew.testing.wait import default_timeout, finished

# ── the record files ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_five_record_files_are_read_side_by_side(monkeypatch) -> None:
    """Each read ends only once all five are under way, and all end before the bind."""
    together = threading.Barrier(5, timeout=default_timeout())
    read: list[str] = []

    def _reader(name: str) -> Any:
        def _read() -> None:
            together.wait()
            read.append(name)

        return _read

    monkeypatch.setattr("kiro_crew.slack.handler.load_voice_reply_config", _reader("voice"))
    state = SimpleNamespace(
        load_folders=_reader("folders"),
        load_cron_folders=_reader("cron folders"),
        load_chat_pins=_reader("pins"),
        load_tags=_reader("tags"),
    )
    await finished(srv._load_dashboard_records(state), "the record reads")  # type: ignore[arg-type]
    assert sorted(read) == ["cron folders", "folders", "pins", "tags", "voice"]


@pytest.mark.asyncio
async def test_a_record_file_that_cannot_be_read_still_stops_the_start(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.slack.handler.load_voice_reply_config", lambda: None)
    state = SimpleNamespace(
        load_folders=lambda: None,
        load_cron_folders=lambda: None,
        load_chat_pins=MagicMock(side_effect=PermissionError("chat_pins.json")),
        load_tags=lambda: None,
    )
    with pytest.raises(PermissionError, match="chat_pins.json"):
        await srv._load_dashboard_records(state)  # type: ignore[arg-type]


# ── the deploy skills ─────────────────────────────────────────────────────────


@pytest.fixture
def installed(tmp_path: Path, monkeypatch) -> Path:
    """One deploy skill installed once from a stand-in package."""
    source = tmp_path / "package" / "deploy-x"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: deploy-x\n---\n", encoding="utf-8")
    (source / "scripts" / "run.sh").write_text("echo one\n", encoding="utf-8")
    home = tmp_path / "home"
    monkeypatch.setattr(deploy, "_SKILLS_DIR", source.parent)
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    deploy._register_core_skills()
    return home / "skills" / "deploy-x"


def test_a_current_deploy_skill_copy_is_neither_deleted_nor_copied(installed, monkeypatch) -> None:
    def _refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("an unchanged copy was made again")

    monkeypatch.setattr(deploy, "rmtree_force", _refuse)
    monkeypatch.setattr(deploy.shutil, "copytree", _refuse)
    deploy._register_core_skills()
    assert (installed / deploy._MANAGED_MARKER).is_file()


@pytest.mark.parametrize(
    "change",
    [
        lambda copy: (copy / "scripts" / "run.sh").write_text("echo two\n", encoding="utf-8"),
        lambda copy: (copy / "notes.md").write_text("mine\n", encoding="utf-8"),
        lambda copy: (copy / "scripts" / "run.sh").unlink(),
        lambda copy: (copy / "empty").mkdir(),
    ],
    ids=["same-size-edit", "added-file", "missing-file", "added-folder"],
)
def test_a_deploy_skill_copy_that_differs_is_made_again(installed, change) -> None:
    change(installed)
    deploy._register_core_skills()
    entries = sorted(p.relative_to(installed).as_posix() for p in installed.rglob("*"))
    assert entries == [deploy._MANAGED_MARKER, "SKILL.md", "scripts", "scripts/run.sh"]
    assert (installed / "scripts" / "run.sh").read_text(encoding="utf-8") == "echo one\n"


def test_a_new_build_replaces_the_copy(installed) -> None:
    (deploy._SKILLS_DIR / "deploy-x" / "scripts" / "run.sh").write_text("echo 2\n", "utf-8")
    deploy._register_core_skills()
    assert (installed / "scripts" / "run.sh").read_text(encoding="utf-8") == "echo 2\n"


# ── the whole start ───────────────────────────────────────────────────────────


@contextlib.asynccontextmanager
async def _started(tmp_path: Path, monkeypatch, *, unix_site: Any = None) -> Any:
    import test_dashboard_server_startup_coverage as harness

    runner, state, _spies = await finished(
        harness._start_dashboard(tmp_path, monkeypatch, unix_site=unix_site), "the dashboard start"
    )
    try:
        yield runner, state
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
        harness._release_process_handles(state)


@pytest.mark.asyncio
async def test_the_watchdog_and_the_unix_site_open_beside_the_credential_write(
    tmp_path: Path, monkeypatch
) -> None:
    """The credential write waits until both have begun, and the Unix site ends only once
    the credential is written: in turn, one of the two waits is never answered."""
    dump_opening, site_starting = threading.Event(), threading.Event()
    written = asyncio.Event()
    loop = asyncio.get_running_loop()
    answered: dict[str, bool] = {}
    real_open, real_write = srv.open_dump_file, srv._write_instance_credentials

    def _open() -> Any:
        dump_opening.set()
        return real_open()

    def _write(*args: Any) -> None:
        answered["watchdog"] = dump_opening.wait(default_timeout())
        answered["unix site"] = site_starting.wait(default_timeout())
        real_write(*args)
        loop.call_soon_threadsafe(written.set)

    async def _site(_runner: Any, _port: int) -> None:
        site_starting.set()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(written.wait(), timeout=default_timeout())
        answered["site waited out the write"] = written.is_set()

    monkeypatch.setattr(srv, "open_dump_file", _open)
    monkeypatch.setattr(srv, "_write_instance_credentials", _write)
    async with _started(tmp_path, monkeypatch, unix_site=_site) as (_runner, state):
        assert state._loop_watchdog is not None
    assert answered == {"watchdog": True, "unix site": True, "site waited out the write": True}


@pytest.mark.asyncio
async def test_a_start_whose_credential_cannot_be_written_unlinks_its_unix_socket(
    tmp_path: Path, monkeypatch
) -> None:
    """The cleanup reads the socket's path from the holder, so the site is waited for
    first: one still starting would leave its socket file behind."""
    import test_dashboard_server_startup_coverage as harness

    socket_file = tmp_path / "dashboard.sock"
    refused = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _write(*_args: Any) -> None:
        loop.call_soon_threadsafe(refused.set)
        raise OSError("read-only data home")

    async def _site(runner: Any, _port: int) -> Path:
        await refused.wait()
        runner.app["unix_socket_holder"]["path"] = socket_file
        return socket_file

    unlinked: list[Path] = []
    monkeypatch.setattr(srv, "_write_instance_credentials", _write)
    monkeypatch.setattr(srv, "_remove_stale_unix_socket", unlinked.append)
    try:
        with pytest.raises(OSError, match="read-only data home"):
            await finished(
                harness._start_dashboard(tmp_path, monkeypatch, unix_site=_site),
                "the refused start",
            )
        assert unlinked == [socket_file]
    finally:
        await harness._cancel_stray_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["dashboard", "headless"])
async def test_a_start_cut_during_its_credential_write_ends_behind_the_write(
    server: str, tmp_path: Path, monkeypatch
) -> None:
    """A thread goes on when the start is cancelled. The exit withdraws the credential of
    the port it was told, so it must be told before the write and come after it."""
    import test_dashboard_server_coverage as api_harness
    import test_dashboard_server_startup_coverage as harness

    asked, go_on = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    steps: list[str] = []
    held: list[Any] = []

    def _write(*_args: Any) -> None:
        loop.call_soon_threadsafe(asked.set)
        assert go_on.wait(default_timeout())
        steps.append("written")

    def _serving(runner: Any, state: Any, _port: int) -> None:
        steps.append("told")
        held.append((runner, state))

    monkeypatch.setattr(srv, "_write_instance_credentials", _write)
    begin = harness._start_dashboard if server == "dashboard" else api_harness._start_api
    if server == "headless":
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
    start = asyncio.create_task(begin(tmp_path, monkeypatch, on_serving=_serving))
    try:
        await finished(asked.wait(), "the credential write")
        start.cancel()
        loop.call_later(0, go_on.set)
        with pytest.raises(asyncio.CancelledError):
            await finished(start, "the cut start")
        assert steps == ["told", "written"]
    finally:
        go_on.set()
        start.cancel()
        for runner, state in held:
            await runner.cleanup()
            harness._release_process_handles(state)
        await harness._cancel_stray_tasks()


@pytest.mark.asyncio
async def test_ready_does_not_wait_for_the_metrics_recorder(tmp_path: Path, monkeypatch) -> None:
    """The recorder's lock can be held by the thread that is building it."""
    ready = threading.Event()
    recorded_after_ready: list[bool] = []
    monkeypatch.setattr(
        srv,
        "record_boot_to_ready",
        lambda *_a, **_k: recorded_after_ready.append(ready.wait(default_timeout())),
    )
    async with _started(tmp_path, monkeypatch) as (_runner, state):
        ready.set()
        records = [t for t in state._background_tasks if t.get_name() == "boot-to-ready"]
        await finished(asyncio.gather(*records), "the boot duration's record")
    assert recorded_after_ready == [True]


@pytest.mark.asyncio
async def test_deploy_skills_that_cannot_be_installed_do_not_stop_the_start(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    refused = MagicMock(side_effect=OSError("no space left on device"))
    monkeypatch.setattr(srv, "_register_deploy_skills", refused)
    async with _started(tmp_path, monkeypatch) as (_runner, state):
        assert state.ready is True
    refused.assert_called_once_with()
    assert "deploy skills could not be installed" in caplog.text


# ── the records of the start itself ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_boot_duration_is_the_one_measured_at_ready(monkeypatch) -> None:
    """Measured by the call itself, whenever a worker thread comes to record it."""
    measured: list[str] = []

    class _Start:
        """The start's instant: every clock read taken against it is 2.5 s later."""

        def __rsub__(self, _now: float) -> float:
            measured.append(threading.current_thread().name)
            return 2.5

    recorded: list[tuple[float, str]] = []
    monkeypatch.setattr(
        srv, "record_boot_to_ready", lambda ms, *, server: recorded.append((ms, server))
    )
    monkeypatch.setattr(srv, "_precompute_telemetry", lambda _state: None)
    state = SimpleNamespace(start_time=_Start(), _background_tasks=set(), _owner_hash="known")
    srv._kick_ready_records(state, server="api")  # type: ignore[arg-type]
    assert measured == [threading.current_thread().name]
    await finished(asyncio.gather(*state._background_tasks), "the two records")
    assert recorded == [(2500.0, "api")]
    assert len(measured) == 1


@pytest.mark.asyncio
async def test_the_gateway_start_event_is_built_on_the_loop_from_reads_made_off_it(
    monkeypatch,
) -> None:
    """On macOS the static system read starts two children; a telemetry provider is
    called on the loop, as everywhere else."""
    from kiro_crew.atomic_write import on_event_loop

    on_loop: list[tuple[str, bool]] = []

    def _note(what: str) -> Any:
        return lambda *_a: on_loop.append((what, on_event_loop()))

    monkeypatch.setattr(handlers_system, "_get_owner_hash", _note("owner"))
    monkeypatch.setattr(handlers_system, "_get_static_system_info", _note("system"))
    monkeypatch.setattr(srv, "record_boot_to_ready", lambda *_a, **_k: None)
    monkeypatch.setattr(srv, "_precompute_telemetry", _note("event"))
    state = SimpleNamespace(start_time=0.0, _background_tasks=set())
    srv._kick_ready_records(state, server="dashboard")  # type: ignore[arg-type]
    await finished(asyncio.gather(*state._background_tasks), "the two records")
    assert on_loop == [("owner", False), ("system", False), ("event", True)]


@pytest.mark.asyncio
async def test_a_status_request_before_the_static_read_makes_it_off_the_loop(
    monkeypatch, tmp_path: Path
) -> None:
    import json

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from test_handlers_system_meminfo_unavailable import _status_state

    from kiro_crew.atomic_write import on_event_loop

    state = _status_state(monkeypatch, tmp_path)
    on_loop: list[bool] = []

    def _read() -> dict[str, object]:
        on_loop.append(on_event_loop())
        return {"os": "Plan 9", "mem_total_gb": 4.0}

    monkeypatch.setattr(handlers_system, "_STATIC_SYSTEM_INFO", None)
    monkeypatch.setattr(handlers_system, "_get_static_system_info", _read)
    app = web.Application()
    app["state"] = state
    response = await handlers_system.api_status(make_mocked_request("GET", "/api/status", app=app))
    body = json.loads(response.body.decode())
    assert (body["os_type"], body["mem_total_gb"]) == ("Plan 9", 4.0)
    assert on_loop == [False]


@pytest.mark.asyncio
async def test_the_headless_start_opens_its_unix_site_beside_the_credential_write(
    tmp_path: Path, monkeypatch
) -> None:
    import test_dashboard_server_coverage as api_harness
    import test_dashboard_server_startup_coverage as harness

    site_starting = threading.Event()
    written = asyncio.Event()
    loop = asyncio.get_running_loop()
    answered: list[bool] = []
    real_write = srv._write_instance_credentials

    def _write(*args: Any) -> None:
        answered.append(site_starting.wait(default_timeout()))
        real_write(*args)
        loop.call_soon_threadsafe(written.set)

    async def _site(_runner: Any, _port: int) -> None:
        site_starting.set()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(written.wait(), timeout=default_timeout())
        answered.append(written.is_set())

    monkeypatch.setattr(srv, "_start_unix_site", _site)
    monkeypatch.setattr(srv, "_write_instance_credentials", _write)
    runner, _state = await finished(
        api_harness._start_api(tmp_path, monkeypatch), "the headless start"
    )
    try:
        assert answered == [True, True]
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
