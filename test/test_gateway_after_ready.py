"""What a gateway does the moment its dashboard answers, and what waits for it.

The dashboard's address and the browser's auto-open are what a person at a terminal waits
for, so they come right after the ready line and the signal handlers, ahead of the memory,
cron, Slack and channel bring-up. The checks that only report or repair something beside
the running gateway (``_after_ready_steps``) start at the same moment and hold nothing.

Each order is asserted by making the later step wait for the earlier one: a start that has
them the other way round never finishes, and ``finished`` fails it by name.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_gateway_helpers import _make_orchestrator

from kiro_crew import late_imports, pre_exec_stops
from kiro_crew.dashboard import start_announcement
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import await_until, default_timeout, finished


def _orchestrator() -> GatewayOrchestrator:
    """An orchestrator whose services are doubles, so ``run`` is only its own order."""
    orch = _make_orchestrator(no_dashboard=False, no_open=True)
    for name in (
        "_init_services",
        "_start_embeddings",
        "_auto_migrate_memory",
        "_init_cron",
        "_init_heartbeat",
        "_init_autonudge",
        "_check_for_updates",
        "_shutdown",
    ):
        setattr(orch, name, AsyncMock())
    for name in ("_init_mcp_discovery", "_init_subagents", "_init_task_runner"):
        setattr(orch, name, MagicMock())
    orch.sessions = MagicMock()
    orch.sessions.start_pool = AsyncMock()

    async def _init_dash() -> None:
        orch._local_only = True
        orch._configured_host = None
        orch._dashboard_port = 6779

    orch._init_dashboard = _init_dash
    return orch


@contextlib.contextmanager
def _boot(**gateway_names: object) -> Iterator[None]:
    """Patch what ``run`` reaches outside the process; its last boot step gives the stop.

    A stop set up front would end the boot at its wait for the MCP probe. A module the boot
    imports late keeps the signal it finds, for every later test of the process, so all of
    them load before the patches.
    """
    late_imports.load()
    stop = asyncio.Event()

    async def _connect_slack(_orch: object) -> bool:
        stop.set()
        return False

    loop = asyncio.get_running_loop()
    gateway_names.setdefault("shutdown_event", stop)
    # What the announcement asks is patched where it reads it.
    announced = {"resolve_dashboard_host": lambda *_a, **_k: "127.0.0.1"}
    if "format_dashboard_urls" in gateway_names:
        announced["format_dashboard_urls"] = gateway_names.pop("format_dashboard_urls")
    patches = [
        patch.object(loop, "add_signal_handler"),
        patch("kiro_crew.shutdown_event", stop),
        patch("kiro_crew.slack.interactions.init"),
        patch("kiro_crew.slack.events.SeenCache"),
        patch("kiro_crew.session.cleanup_orphaned_sessions"),
        patch("os._exit"),
        patch.object(GatewayOrchestrator, "_connect_slack", _connect_slack),
        patch("kiro_crew.slack.gateway.platform_compat.raise_nofile_soft_limit"),
        *(patch(f"kiro_crew.slack.gateway.{name}", new) for name, new in gateway_names.items()),
        *(patch.object(start_announcement, name, new) for name, new in announced.items()),
    ]
    with contextlib.ExitStack() as stack:
        for one in patches:
            stack.enter_context(one)
        yield


@pytest.mark.asyncio
async def test_the_link_waits_for_neither_memory_nor_slack() -> None:
    """Memory preparation ends only once the link is out: behind it, the link never comes."""
    orch = _orchestrator()
    loop = asyncio.get_running_loop()
    announced = asyncio.Event()

    def _format(*_a: object, **_k: object) -> list[str]:
        loop.call_soon_threadsafe(announced.set)
        return ["url-line"]

    async def _memory_ready() -> bool:
        await announced.wait()
        return True

    orch._wait_for_memory_preparation = _memory_ready
    slack = AsyncMock()
    with (
        _boot(format_dashboard_urls=_format),
        patch("kiro_crew.slack.events.init_socket_mode", slack),
        patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
    ):
        await finished(orch.run(), "a start whose memory waits for the printed link")
    slack.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_page_opened_during_the_restore_is_announced_once_on_its_port(capsys) -> None:
    """``start_dashboard`` opens it before it returns, and with ``--port auto`` before the
    gateway has read the port back; the end of the start then announces nothing more."""
    orch = _orchestrator()
    orch._dashboard_port = 0
    listing = orch._announce_open_page
    ports: list[int] = []

    async def _init_dash() -> None:
        orch._local_only = True
        orch._configured_host = None
        listing(6779)
        # The restore goes on until the page is out: behind the start, it never is.
        await finished(asyncio.wait({orch._announcement}), "the early announcement")

    orch._init_dashboard = _init_dash
    with (
        _boot(format_dashboard_urls=lambda *_a, port, **_k: [ports.append(port) or "url-line"]),
        patch("kiro_crew.slack.events.init_socket_mode", AsyncMock()),
        patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
    ):
        await finished(orch.run(), "the gateway start")
    assert ports == [6779]
    assert capsys.readouterr().out.count("url-line") == 1


@pytest.mark.asyncio
async def test_a_slow_name_lookup_holds_only_the_link_and_the_line_after_it(capsys) -> None:
    """The link's own-name lookup can take the resolver's bound. Memory, cron and Slack
    go on meanwhile; the probe's line still prints after the link. The lookup here
    answers only once ``run`` waits for the announcement, so a ``run`` that did not would
    print the probe's line first."""
    orch = _orchestrator()
    release = threading.Event()
    order: list[str] = []
    real_wait = asyncio.wait

    def _format(*_a: object, **_k: object) -> list[str]:
        assert release.wait(default_timeout()), "run never waited for the announcement"
        order.append("link")
        return ["url-line"]

    async def _slack(*_a: object) -> None:
        order.append("slack")

    async def _wait(tasks, **kwargs):
        if any("_announce_dashboard" in repr(task) for task in tasks):
            release.set()
        return await real_wait(tasks, **kwargs)

    with (
        _boot(format_dashboard_urls=_format),
        patch("kiro_crew.slack.events.init_socket_mode", _slack),
        patch(
            "kiro_crew.dashboard.handlers._bg_mcp_probe",
            AsyncMock(side_effect=lambda *_a: order.append("probe")),
        ),
        patch("asyncio.wait", _wait),
    ):
        try:
            await finished(orch.run(), "the gateway start")
        finally:
            release.set()
    assert order == ["slack", "link", "probe"]
    out = capsys.readouterr().out
    assert out.index("url-line") < out.index("Probing MCP servers")


@pytest.mark.asyncio
async def test_an_after_ready_step_starts_only_once_the_gateway_is_ready() -> None:
    orch = _orchestrator()
    order: list[str] = []
    bind = orch._init_dashboard

    async def _init_dash() -> None:
        await bind()
        order.append("dashboard")

    stepped = asyncio.Event()

    async def _step() -> None:
        order.append("step")
        stepped.set()

    async def _memory_ready() -> bool:
        await stepped.wait()  # behind the memory wait, the step never comes
        order.append("memory")
        return True

    orch._init_dashboard = _init_dash
    orch._install_shutdown_signal_handlers = lambda: order.append("signals")
    orch._wait_for_memory_preparation = _memory_ready
    orch._after_ready_steps.append(_step)
    with (
        _boot(format_dashboard_urls=lambda *_a, **_k: ["url-line"]),
        patch("kiro_crew.slack.events.init_socket_mode", AsyncMock()),
        patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
    ):
        await finished(orch.run(), "the gateway start")
    assert order == ["signals", "dashboard", "step", "memory"]


@pytest.mark.asyncio
async def test_the_configured_mcp_servers_are_listed_after_ready_and_off_the_loop() -> None:
    """A log line, from a read of every MCP config file. Memory waits for it here: listed
    ahead of the ready line, it is listed on the loop."""
    from kiro_crew.atomic_write import on_event_loop

    orch = _orchestrator()
    loop = asyncio.get_running_loop()
    listed = asyncio.Event()
    seen: list[tuple[str, bool]] = []
    bind = orch._init_dashboard

    async def _init_dash() -> None:
        await bind()
        seen.append(("dashboard", True))

    def _list() -> None:
        seen.append(("listed", on_event_loop()))
        loop.call_soon_threadsafe(listed.set)

    async def _memory_ready() -> bool:
        await listed.wait()
        return True

    orch._init_dashboard = _init_dash
    orch._init_mcp_discovery = _list
    orch._wait_for_memory_preparation = _memory_ready
    with (
        _boot(format_dashboard_urls=lambda *_a, **_k: ["url-line"]),
        patch("kiro_crew.slack.events.init_socket_mode", AsyncMock()),
        patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
    ):
        await finished(orch.run(), "the gateway start")
    assert seen == [("dashboard", True), ("listed", False)]


class _PastTheVersionCheck(BaseException):
    """Ends ``_init_services`` at the step after the kiro-cli version check."""


@pytest.mark.asyncio
async def test_the_kiro_cli_version_check_is_left_for_after_ready(monkeypatch) -> None:
    """It runs a child that can take ten seconds, only to print a warning."""
    from kiro_crew import project_mcp_approvals

    monkeypatch.setattr(project_mcp_approvals, "begin_boot_migration", lambda: None)
    check = AsyncMock()
    stub = SimpleNamespace(
        _slack_enabled=False,
        _background_tasks=set(),
        _after_ready_steps=[],
        _warn_if_kiro_cli_outdated=check,
        _check_missing_deps=AsyncMock(side_effect=_PastTheVersionCheck),
    )
    with pytest.raises(_PastTheVersionCheck):
        await GatewayOrchestrator._init_services(stub)  # type: ignore[arg-type]
    check.assert_not_awaited()
    assert stub._after_ready_steps == [check]


@pytest.fixture
def stops(monkeypatch) -> dict[str, pre_exec_stops.PreExecStop]:
    registered: dict[str, pre_exec_stops.PreExecStop] = {}
    monkeypatch.setattr(pre_exec_stops, "_stops", registered)
    return registered


@pytest.mark.asyncio
async def test_a_failing_step_is_logged_and_ends_nothing_else(stops, caplog) -> None:
    orch = _orchestrator()
    orch._announce_dashboard = AsyncMock()
    ran = asyncio.Event()

    async def _fails() -> None:
        raise RuntimeError("no launchd here")

    async def _runs() -> None:
        ran.set()

    orch._after_ready_steps = [_fails, _runs]
    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
        await finished(asyncio.wait({orch._start_after_ready()}), "the announcement")
        await await_until(ran, what="the step after the failing one")
        await finished(pre_exec_stops.run_pre_exec_stops(occasion="exit"), "the stop")
    assert "An after-ready step failed" in caplog.text
    assert orch._background_tasks == set()


@pytest.mark.asyncio
async def test_a_step_still_running_is_ended_before_the_process_goes(stops) -> None:
    """The exit and the in-place restart both run the registered stops: the step is
    cancelled and its own cleanup, which stops the child it started, is waited for."""
    orch = _orchestrator()
    orch._announce_dashboard = AsyncMock()
    started = asyncio.Event()
    cleaned: list[str] = []

    async def _installs() -> None:
        started.set()
        try:
            await asyncio.get_running_loop().create_future()
        finally:
            await asyncio.to_thread(cleaned.append, "child stopped")

    orch._after_ready_steps = [_installs]
    orch._start_after_ready()
    await await_until(started, what="the step")
    await finished(pre_exec_stops.run_pre_exec_stops(occasion="exit"), "the stop")
    assert cleaned == ["child stopped"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ending", "begins"),
    [(None, True), (OSError("the port is taken"), True), (asyncio.CancelledError(), False)],
    ids=["serves", "fails", "stopped"],
)
async def test_the_skill_sync_begins_once_the_servers_start_is_over(ending, begins) -> None:
    """The sync waits for this event for ever and says nothing (``_sync_builtin_skills``). A
    stop leaves it waiting: the exit must not end a walk that rewrites skill folders."""
    orch = _orchestrator()
    serve = orch._init_dashboard

    async def _init_dash() -> None:
        assert not orch._server_start_over.is_set()
        if ending is not None:
            raise ending
        await serve()

    orch._init_dashboard = _init_dash
    raises = pytest.raises(type(ending)) if ending is not None else contextlib.nullcontext()
    with (
        _boot(format_dashboard_urls=lambda *_a, **_k: ["url-line"]),
        patch("kiro_crew.slack.events.init_socket_mode", AsyncMock()),
        patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
        raises,
    ):
        await finished(orch.run(), "the gateway start")
    assert orch._server_start_over.is_set() is begins
