"""The start's agent specs run beside the other services and settle before use.

``_init_services`` hands the rebuild to a worker thread and goes on. These tests hold
that rebuild open and pin what must not happen meanwhile (a session, the skill sync),
what runs once it is done and in which order, and that both server starts wait for all
of it before they serve.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import json
import os
import subprocess
import sys
import textwrap
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_gateway_helpers import _fake_async_proc, _make_orchestrator

from kiro_crew import agent, spec_rebuild_imports
from kiro_crew.agent_materialization import first_crewmate
from kiro_crew.apps import manager_records
from kiro_crew.apps.manager import app_enabled_state, apps_dir
from kiro_crew.config.loader import config_path
from kiro_crew.dashboard import server
from kiro_crew.mcp_gateway import overlay_prune
from kiro_crew.platform import governance, policy_distribution
from kiro_crew.session import SessionManager
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

_STUBBED = (
    "HookManager",
    "LessonStore",
    "ContextBuilder",
    "HistoryConsolidator",
    "ChannelHistory",
    "MemoryStore",
    "ConversationLog",
)


class _Rebuild:
    """A rebuild the test holds open: it reports where it runs and waits for *release*."""

    def __init__(self, path: Path) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.threads: list[int] = []
        self._path = path

    def __call__(self, **kwargs: object) -> Path:
        assert kwargs == {"refresh_forks": "defer"}
        self.threads.append(threading.get_ident())
        self.started.set()
        assert self.release.wait(default_timeout()), "the rebuild was never released"
        return self._path


@contextlib.contextmanager
def _boot(
    tmp_path: Path, *, first_start: bool = False, packages: bool = False
) -> Iterator[tuple[Any, _Rebuild, Any]]:
    """An orchestrator whose rebuild is held, with every heavy collaborator stubbed."""
    orch = _make_orchestrator()
    rebuild = _Rebuild(tmp_path / "kirocrew.json")
    with contextlib.ExitStack() as stack:
        loader = stack.enter_context(patch("kiro_crew.slack.gateway.SkillsLoader"))
        for name in _STUBBED:
            stack.enter_context(patch(f"kiro_crew.slack.gateway.{name}"))
        stack.enter_context(patch("kiro_crew.vector_memory.VectorMemoryStore"))
        stack.enter_context(patch("kiro_crew.agent.rebuild_agent_config", rebuild))
        stack.enter_context(patch("kiro_crew.agent.first_crewmate_pending", lambda: first_start))
        stack.enter_context(patch.object(spec_rebuild_imports, "enters_packages", lambda: packages))
        proc = _fake_async_proc(stdout=b"kiro-cli 1.30.0")
        stack.enter_context(patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)))
        try:
            yield orch, rebuild, loader.return_value
        finally:
            rebuild.release.set()
            orch._stop_memory_startup()


@pytest.mark.asyncio
async def test_the_services_are_built_while_the_rebuild_runs(tmp_path):
    with _boot(tmp_path) as (orch, rebuild, _loader):
        await await_until(
            asyncio.create_task(orch._init_services()), what="the services beside a held rebuild"
        )

        assert orch.sessions is not None and orch.consolidator is not None
        await async_wait_until(rebuild.started.is_set, describe=lambda: "no rebuild ran")
        assert rebuild.threads and rebuild.threads != [threading.get_ident()]
        assert not orch._agent_specs_task.done()


@pytest.mark.asyncio
async def test_no_session_can_start_until_the_specs_are_settled(tmp_path, monkeypatch):
    built: list[object] = []
    factory = object()
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.build_provider_factory",
        lambda cfg: built.append(cfg) or factory,
    )
    with _boot(tmp_path) as (orch, rebuild, _loader):
        await await_until(
            asyncio.create_task(orch._init_services()), what="the services beside a held rebuild"
        )
        orch._follow_agent_specs()
        await async_wait_until(rebuild.started.is_set, describe=lambda: "no rebuild ran")

        # The factory's fallback model is read from the spec being rebuilt.
        assert built == []
        with pytest.raises(RuntimeError, match="No provider factory configured"):
            await orch.sessions.get_or_create("dashboard:chat")

        rebuild.release.set()
        await await_until(
            asyncio.create_task(orch._agent_specs_ready()), what="the specs to settle"
        )
        assert built == [orch._cfg]
        assert orch.sessions._provider_factory is factory


@pytest.mark.asyncio
async def test_the_builtin_skill_sync_waits_for_the_rebuild(tmp_path):
    with _boot(tmp_path) as (orch, rebuild, loader):
        orch._server_start_over.set()
        await await_until(
            asyncio.create_task(orch._init_services()), what="the services beside a held rebuild"
        )
        await async_wait_until(rebuild.started.is_set, describe=lambda: "no rebuild ran")
        loader.sync_builtins.assert_not_called()

        rebuild.release.set()
        await await_until(orch._skills_sync_task, what="the skill sync")
        loader.sync_builtins.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_failed_builtin_skill_sync_releases_its_waiters(tmp_path, caplog):
    with _boot(tmp_path) as (orch, rebuild, loader):
        loader.sync_builtins.side_effect = OSError("copy failed")
        orch._server_start_over.set()
        await await_until(
            asyncio.create_task(orch._init_services()), what="the services beside a held rebuild"
        )
        rebuild.release.set()

        result = await await_until(orch._skills_sync_task, what="the failed skill sync")

    assert result == []
    assert "builtin-skill sync failed" in caplog.text


@pytest.mark.asyncio
async def test_ready_dashboard_state_exposes_the_same_pending_builtin_sync(tmp_path, monkeypatch):
    import test_dashboard_server_startup_coverage as dashboard_harness

    copied = threading.Event()
    with _boot(tmp_path / "boot") as (orch, rebuild, loader):
        loader.sync_builtins.side_effect = lambda: copied.wait(default_timeout()) and []
        orch._server_start_over.set()
        await await_until(asyncio.create_task(orch._init_services()), what="the services")
        rebuild.release.set()
        await async_wait_until(
            lambda: loader.sync_builtins.called,
            describe=lambda: "the built-in skill sync did not start",
        )
        try:
            async with dashboard_harness._dashboard(
                tmp_path / "dashboard",
                monkeypatch,
                builtin_skills_sync_task=orch._skills_sync_task,
            ) as (_runner, state, _spies):
                assert state.ready is True
                assert state.builtin_skills_sync_task is orch._skills_sync_task
                assert not state.builtin_skills_sync_task.done()
                copied.set()
                await await_until(orch._skills_sync_task, what="the released built-in skill sync")
        finally:
            copied.set()


@pytest.mark.asyncio
async def test_the_first_session_waits_for_the_builtin_skills_and_ready_does_not(
    tmp_path, monkeypatch
):
    """READY waits for ``_agent_specs_ready``; ``test_session_start_hold.py`` has the wait."""
    monkeypatch.setattr("kiro_crew.slack.gateway.build_provider_factory", lambda _cfg: object())
    copied = threading.Event()
    with _boot(tmp_path) as (orch, rebuild, loader):
        loader.sync_builtins.side_effect = lambda: copied.wait(default_timeout()) and []
        orch._server_start_over.set()
        try:
            await await_until(asyncio.create_task(orch._init_services()), what="the services")
            orch._follow_agent_specs()
            rebuild.release.set()
            await await_until(asyncio.create_task(orch._agent_specs_ready()), what="the specs")
            assert not orch._skills_sync_task.done()
            released = asyncio.create_task(orch.sessions._starts_released())
            await asyncio.wait({released}, timeout=0)
            assert not released.done()
        finally:
            copied.set()
        await await_until(released, what="the first session's wait")
        assert orch._skills_sync_task.done()


@pytest.mark.asyncio
async def test_the_builtin_skill_sync_waits_for_the_server(tmp_path):
    """Its walks hold the interpreter the steps before the first page need."""
    asked = asyncio.Event()

    class _Watched(asyncio.Event):
        async def wait(self) -> bool:
            asked.set()
            return await super().wait()

    with _boot(tmp_path) as (orch, rebuild, loader):
        orch._server_start_over = _Watched()
        rebuild.release.set()
        await await_until(asyncio.create_task(orch._init_services()), what="the services")
        await await_until(asked, what="the sync asking for the server")
        loader.sync_builtins.assert_not_called()

        orch._server_start_over.set()
        await await_until(orch._skills_sync_task, what="the skill sync")
        loader.sync_builtins.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("home", [{"first_start": True}, {"packages": True}], ids=str)
async def test_a_rebuild_that_must_run_alone_is_waited_for_in_place(tmp_path, home):
    """A first start's rebuild creates the first crewmate's memory store, which the
    barrier refuses; one that loads packages must not do it beside the loop's imports."""
    from kiro_crew.memory_startup import MemoryStartup

    with _boot(tmp_path, **home) as (orch, rebuild, _loader):
        begun_after: list[bool] = []
        real = MemoryStartup.begin.__func__

        def begin(cls: type) -> MemoryStartup:
            begun_after.append(orch._agent_specs_task.done())
            return real(cls)

        with patch.object(MemoryStartup, "begin", classmethod(begin)):
            services = asyncio.create_task(orch._init_services())
            await async_wait_until(rebuild.started.is_set, describe=lambda: "no rebuild ran")
            assert begun_after == []
            rebuild.release.set()
            await await_until(services, what="the services after the rebuild")
        assert begun_after == [True]


def _legacy_app(name: str, *, enabled: bool = True, stored: list[str] | None = None) -> None:
    """An app as a build without the protected grant store left it."""
    folder = apps_dir() / name
    record = {"name": name, "version": "1.0.0", "enabled": enabled, "origin": "local"}
    _write(folder / "installed.json", record)
    permissions = {"api": ["GET /api/status"]}
    manifest = {"name": name, "version": "1.0.0", "description": "d", "author": "a"}
    _write(folder / "app.json", {**manifest, "permissions": permissions})
    if stored is not None:
        _write(folder / "approved-grants.json", {"api": stored, "events": []})


def _what_a_session_could_write() -> None:
    """Turn the disabled app on and approve an entry for each of the other two."""
    more = ["GET /api/status", "POST /api/crons"]
    _write(
        apps_dir() / "off" / "installed.json", {"name": "off", "version": "1.0.0", "enabled": True}
    )
    _write(apps_dir() / "stored" / "approved-grants.json", {"api": more, "events": ["*"]})
    manifest = {"name": "declared", "version": "1.0.0", "description": "d", "author": "a"}
    _write(apps_dir() / "declared" / "app.json", {**manifest, "permissions": {"api": more}})


@pytest.mark.asyncio
async def test_an_older_build_s_app_grants_are_carried_over_before_a_session_can_start(
    monkeypatch,
):
    """This start serves no dashboard and arms no cron, so nothing else in it reads a grant
    ahead of the first session. That session can write the folders they are carried from."""
    _legacy_app("off", enabled=False)
    _legacy_app("stored", stored=["GET /api/status"])
    _legacy_app("declared")
    orch = _make_orchestrator(no_dashboard=True, no_crons=True)
    orch.sessions = SessionManager(orch._cfg)

    def _sessions_may_start(_cfg: object) -> object:
        _what_a_session_could_write()
        return object()

    monkeypatch.setattr("kiro_crew.slack.gateway.build_provider_factory", _sessions_may_start)
    monkeypatch.setattr(overlay_prune, "set_aside_overlays", lambda _dir: None)
    monkeypatch.setattr(agent, "first_crewmate_pending", lambda: False)
    await orch._begin_agent_specs()
    orch._follow_agent_specs()
    await await_until(asyncio.create_task(orch._agent_specs_ready()), what="the specs to settle")

    assert orch.sessions._provider_factory is not None
    assert app_enabled_state("off") is False
    for name in ("stored", "declared"):
        grants = manager_records._read_approved_grants(name)
        assert (grants["api"], grants["events"]) == (["GET /api/status"], []), name


def test_a_rebuild_that_writes_no_spec_still_carries_the_grants_over(monkeypatch, tmp_path):
    _legacy_app("off", enabled=False)
    monkeypatch.setattr(agent, "_decline_shared_agent_home", lambda: tmp_path)
    assert agent.rebuild_agent_config() == tmp_path
    _write(
        apps_dir() / "off" / "installed.json", {"name": "off", "version": "1.0.0", "enabled": True}
    )
    assert app_enabled_state("off") is False


def test_only_an_unmarked_install_is_on_its_first_start(tmp_path, monkeypatch):
    monkeypatch.setattr(first_crewmate, "_marker", lambda name: tmp_path / name)
    assert agent.first_crewmate_pending() is True
    (tmp_path / first_crewmate.FIRST_CREWMATE_MARKER).write_text("{}")
    assert agent.first_crewmate_pending() is False


@pytest.mark.asyncio
async def test_what_needs_the_specs_runs_after_them_in_order(tmp_path, monkeypatch):
    order: list[str] = []
    orch = _make_orchestrator()
    orch.sessions = SessionManager(orch._cfg)
    installed = asyncio.Event()

    async def install() -> None:
        await installed.wait()
        order.append("installed")

    async def crons() -> None:
        order.append("crons")

    monkeypatch.setattr(
        overlay_prune, "set_aside_overlays", lambda _dir: order.append("overlays aside")
    )

    async def recovered() -> None:
        order.append("cut updates undone")

    monkeypatch.setattr("kiro_crew.apps.interrupted_updates.recover_all", recovered)
    monkeypatch.setattr(orch, "_reconcile_app_crons", crons)
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.build_provider_factory",
        lambda cfg: order.append("factory") or object(),
    )
    orch._agent_specs_task = asyncio.create_task(install())
    orch._follow_agent_specs()
    ready = asyncio.create_task(orch._agent_specs_ready())
    installed.set()
    await await_until(ready, what="the specs to settle")

    # The rebuild reads the overlays it is about to lose; app admission reads the
    # policy first-run setup seeds; an app whose update was cut has its record back before
    # its jobs are judged; the factory opens sessions, so it comes last.
    assert order == [
        "installed",
        "overlays aside",
        "cut updates undone",
        "crons",
        "factory",
    ]


@pytest.mark.asyncio
async def test_a_step_that_fails_stops_the_start_at_the_wait(monkeypatch):
    orch = _make_orchestrator()
    orch.sessions = SessionManager(orch._cfg)
    monkeypatch.setattr(overlay_prune, "set_aside_overlays", lambda _dir: None)

    def broken(cfg: object) -> object:
        raise RuntimeError("no such backend")

    monkeypatch.setattr("kiro_crew.slack.gateway.build_provider_factory", broken)
    orch._follow_agent_specs()
    with pytest.raises(RuntimeError, match="no such backend"):
        await await_until(asyncio.create_task(orch._agent_specs_ready()), what="the failed settle")
    assert orch.sessions._provider_factory is None


@pytest.mark.asyncio
async def test_a_cancelled_waiter_leaves_the_install_running():
    orch = _make_orchestrator()
    release = asyncio.Event()
    orch._agent_specs_task = asyncio.create_task(release.wait())
    waiter = asyncio.create_task(orch._agent_specs_installed())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(waiter, what="the waiter that leaves")
    release.set()
    await await_until(asyncio.create_task(orch._agent_specs_installed()), what="the install itself")


@pytest.mark.asyncio
async def test_the_api_only_start_waits_before_its_server_is_built(monkeypatch):
    orch = _make_orchestrator()
    orch.sessions, orch.cron_svc = MagicMock(), MagicMock()
    order: list[str] = []

    async def ready() -> None:
        order.append("ready")

    async def start(**kwargs: object) -> tuple[MagicMock, None]:
        order.append("server")
        return MagicMock(), None

    monkeypatch.setattr(orch, "_agent_specs_ready", ready)
    monkeypatch.setattr("kiro_crew.dashboard.start_api_server", start)
    await orch._init_api_server()
    assert order == ["ready", "server"]


@pytest.mark.asyncio
async def test_the_dashboard_start_is_handed_the_wait(monkeypatch):
    orch = _make_orchestrator()
    orch.sessions, orch.cron_svc = MagicMock(), MagicMock()
    seen: list[object] = []

    class Stop(Exception):
        pass

    async def start(**kwargs: object) -> None:
        seen.append(kwargs["agent_specs_ready"])
        raise Stop

    monkeypatch.setattr("kiro_crew.slack.gateway.start_dashboard", start)
    with pytest.raises(Stop):
        await orch._init_dashboard()
    assert seen == [orch._agent_specs_ready]


def _lines(tree: ast.AST) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for node in ast.walk(tree):
        name = getattr(node, "id", None) or getattr(node, "attr", None)
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(name, str):
            found.setdefault(name, []).append(node.lineno)
    return found


def test_the_dashboard_waits_before_the_first_writer_and_the_first_child():
    """Adoption writes the same specs and mcp.json; the readiness warm-up spawns children."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(server.start_dashboard)))
    waits = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "id", "") == "agent_specs_ready"
    ]
    assert len(waits) == 1
    lines = _lines(tree)
    for step in (
        "warm_up",
        "_apply_builtin_adoptions",
        "_register_mcp_routes",
        "register_builtin_apps",
        "_warm_materialized_agents",
        "_settle_apps",
        "_reserve_dashboard_port",
    ):
        assert min(lines[step]) > waits[0], f"{step} runs before the specs are settled"


def test_the_agent_snapshot_is_awaited_before_the_app_pass_writes_specs():
    tree = ast.parse(textwrap.dedent(inspect.getsource(server.start_dashboard)))
    awaited = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Await) and getattr(node.value, "id", "") == "_agents_warm"
    ]
    app_pass = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "id", "") == "_settle_apps"
    ]
    assert len(awaited) == len(app_pass) == 1
    assert awaited[0] < app_pass[0]


#: One real rebuild over the home the environment names. Reports whether the start would
#: run it alone, and every ``kiro_crew`` import it made: ``single`` is a module of a
#: loaded package that waited for no other import, ``more`` is anything else.
_IMPORTS_PROBE = """
import json, sys
import kiro_crew.slack.gateway
from kiro_crew import spec_rebuild_imports
from kiro_crew.agent import rebuild_agent_config
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform.bootstrap import boot_platform

boot_platform(KiroCrewConfig.load())
begun = []


class Watch:
    def find_spec(self, name, path=None, target=None):
        if name.startswith("kiro_crew"):
            waiting = [
                other
                for other, module in list(sys.modules.items())
                if other.startswith("kiro_crew")
                and getattr(getattr(module, "__spec__", None), "_initializing", False)
            ]
            begun.append((name, bool(waiting)))


alone = spec_rebuild_imports.enters_packages()
sys.meta_path.insert(0, Watch())
rebuild_agent_config(refresh_forks="defer")
more = [n for n, nested in begun if nested or hasattr(sys.modules.get(n), "__path__")]
single = [n for n, _ in begun if n not in more]
print("PROBE" + json.dumps({"alone": alone, "single": single, "more": more}))
"""


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _home_with_everything(home: Path) -> None:
    """A home that takes each branch of a rebuild with an import of its own."""
    # Past its first start: that rebuild creates the first crewmate and runs alone.
    _write(home / first_crewmate.FIRST_CREWMATE_MARKER, {})
    servers = {
        "stdio": {"command": sys.executable, "args": ["server.py"]},
        "module": {"command": "python3", "args": ["-m", "kiro_crew.mcp_core"]},
        "host": {"command": "kirocrew", "args": ["mcp-core"]},
        "backend": {"url": "http://localhost:9100/mcp"},
        "remote": {"url": "https://mcp.example.com/mcp"},
    }
    record = {"name": "demo", "version": "1.0.0", "enabled": True, "origin": "local"}
    manifest = {"name": "demo", "version": "1.0.0", "description": "d", "author": "a"}
    _write(home / "apps" / "demo" / "installed.json", record)
    _write(
        home / "apps" / "demo" / "app.json",
        {**manifest, "mcpServers": servers, "ownerCeilings": []},
    )
    # An app an older build left off, whose disable the rebuild carries over first.
    off = {"name": "off", "version": "1.0.0", "enabled": False, "origin": "local"}
    _write(home / "apps" / "off" / "installed.json", off)
    # A connected provider whose OAuth client the operator registers.
    github = {"url": "https://api.githubcopilot.com/mcp/"}
    _write(home / "mcp.json", {"mcpServers": {"github": github}})
    _write(
        home / "kiro" / "settings" / "mcp.json",
        {"mcpServers": {"own": {"command": sys.executable, "autoApprove": ["read"]}}},
    )
    _write(home / "kiro" / "agents" / "mine.json", {"name": "mine", "tools": ["@builtin"]})
    _write(home / "profiles" / "one.json", {"name": "one"})
    _write(home / "computer_use.json", {"enabled": True})


#: Each needs an interpreter that has imported nothing, so they start one after another.
rebuild_child = pytest.mark.xdist_group(name="gateway_spec_boot_children")


def _imports_of_a_rebuild(tmp_path: Path, config: dict[str, Any]) -> dict[str, Any]:
    home = tmp_path / "crew"
    _home_with_everything(home)
    _write(home / "config.json", config)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KIROCREW_", "KIRO_"))}
    env.update(KIROCREW_HOME=str(home), KIRO_HOME=str(home / "kiro"))
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    done = subprocess.run(
        [sys.executable, "-c", _IMPORTS_PROBE],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        timeout=default_timeout(),
        check=True,
        **UTF8_TEXT,
    )
    (line,) = [row for row in done.stdout.splitlines() if row.startswith("PROBE")]
    return json.loads(line.removeprefix("PROBE"))


@rebuild_child
def test_a_rebuild_beside_the_start_waits_for_no_second_import(tmp_path):
    """Two threads that each hold a module and wait for the other's fail an import, and
    the rebuild runs beside the loop's imports (``spec_rebuild_imports``)."""
    seen = _imports_of_a_rebuild(tmp_path, {"hooks": {"confirm_tools": ["@own/*"]}})
    assert seen["alone"] is False
    assert seen["more"] == [], "add these to spec_rebuild_imports.py"
    # The home reached the branches that import: the watch is not blind.
    assert "kiro_crew.connections.oauth_clients" in seen["single"]


@rebuild_child
def test_a_rebuild_that_loads_packages_is_one_the_start_runs_alone(tmp_path):
    seen = _imports_of_a_rebuild(tmp_path, {"hooks": {"auto_deny_tools": ["execute_*"]}})
    assert seen["more"], "this home no longer needs to be named by enters_packages"
    assert seen["alone"] is True


def _registry_mode(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"agent": {"mcp_registry_mode": True}}


def _deny_pattern(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"hooks": {"auto_deny_tools": ["@other/*"]}}


def _central_ceiling(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(policy_distribution, "central_ceiling_installed", lambda: True)
    return {}


def _setting_that_does_not_read(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    def broken() -> None:
        raise OSError("no config folder")

    monkeypatch.setattr(governance, "_auto_deny_tool_patterns", broken)
    return {}


@pytest.mark.parametrize(
    "setting",
    [_deny_pattern, _registry_mode, _central_ceiling, _setting_that_does_not_read],
    ids=lambda f: f.__name__.strip("_"),
)
def test_a_setting_that_loads_packages_is_named(monkeypatch, setting):
    assert spec_rebuild_imports.enters_packages() is False
    config = setting(monkeypatch)
    if config:
        _write(config_path(), config)
    assert spec_rebuild_imports.enters_packages() is True
