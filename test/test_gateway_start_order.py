"""The order of a dashboard start's steps, from the settled specs to the MCP probe.

Two directions matter. Nothing that uses a spec, a grant or an app may come before the
step that settles it: the specs come first, then the first child and the first other
writer of the same files, then the app vet, and only then the accept. And nothing a
person does not wait for may come before the chats: the walks that grow with the home and
the MCP probe start once the chats are back.

Drives the real ``start_dashboard`` through the ``test_dashboard_server_startup_coverage``
harness (no listener, outside-process work stubbed).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import test_dashboard_server_startup_coverage as harness

from kiro_crew.dashboard import boot_tabs, cautious_boot
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard.cautious_boot import CautiousBootDecision
from kiro_crew.testing.wait import async_wait_until, await_until, finished


@pytest.mark.asyncio
async def test_a_start_settles_then_serves_then_restores_then_walks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def _note(step: str, answer: Any = None) -> Any:
        def _step(*_args: Any, **_kwargs: Any) -> Any:
            order.append(step)
            return answer

        return _step

    neutralise = harness._neutralise_outside_process_work

    def _with_notes(mp: pytest.MonkeyPatch) -> dict[str, Any]:
        spies = neutralise(mp)
        spies["vet_enabled_apps"].side_effect = _note("vet", [])
        spies["kiro_prerequisite"].warm_up.side_effect = _note("warm-up")
        mp.setattr(srv.handlers, "_bg_mcp_probe", AsyncMock(side_effect=_note("probe")))
        return spies

    monkeypatch.setattr(harness, "_neutralise_outside_process_work", _with_notes)
    monkeypatch.setattr(srv, "_apply_builtin_adoptions", AsyncMock(side_effect=_note("adoption")))
    accept, start_apps = harness._FakeSockSite.start, srv._kick_app_start
    read_tabs = boot_tabs.kick
    restore = srv._restore_dashboard_sessions

    async def _accept(site: Any) -> None:
        if "accept" not in order:  # the first listener is the gateway's own
            order.append("accept")
        await accept(site)

    def _read_tabs(state: Any) -> None:
        order.append("open tabs read")
        read_tabs(state)

    def _start_apps(*args: Any) -> None:
        order.append("apps start")
        start_apps(*args)

    async def _restore(*args: Any, **steps: Any) -> None:
        await restore(*args, **steps)
        order.append("chats restored")

    monkeypatch.setattr(harness._FakeSockSite, "start", _accept)
    monkeypatch.setattr(boot_tabs, "kick", _read_tabs)
    monkeypatch.setattr(srv, "_kick_app_start", _start_apps)
    monkeypatch.setattr(srv, "_restore_dashboard_sessions", _restore)
    # The passes that can still change a Bot's or a channel's chat, then the memory.
    monkeypatch.setattr(srv, "_converge_channel_transcripts", AsyncMock(side_effect=_note("merge")))
    monkeypatch.setattr(srv, "migrate_existing_crewmates", _note("Bot pass"))
    # Work that grows with the home, which waits for the chats.
    monkeypatch.setattr(srv, "_kick_session_search_index", _note("search index"))
    monkeypatch.setattr(srv, "_kick_knowledge_orphan_reclaim", _note("orphan reclaim"))
    monkeypatch.setattr(srv, "_kick_owner_only_sweep", _note("owner-only sweep"))

    async def _specs_settled() -> None:
        order.append("specs settled")

    marks_after: list[str] = []
    mark = srv._dispatch_healthy_boot_marker

    def _mark(state: Any, *, after: Any) -> None:
        marks_after.append(after.get_coro().__name__)
        mark(state, after=after)

    monkeypatch.setattr(srv, "_dispatch_healthy_boot_marker", _mark)

    async with harness._dashboard(
        tmp_path,
        monkeypatch,
        agent_specs_ready=_specs_settled,
        schedule_memory_preparation=_note("memory"),
    ) as (
        _runner,
        state,
        _spies,
    ):
        marker = [t for t in state._background_tasks if t.get_name() == "healthy-boot-marker"]
        await finished(asyncio.gather(*marker), "the marker")
    assert marks_after == ["_probe_mcp_servers"]
    assert order == [
        "specs settled",
        "warm-up",
        "adoption",
        "vet",
        "accept",
        "open tabs read",
        "merge",
        "Bot pass",
        "memory",
        "apps start",
        "chats restored",
        "search index",
        "orphan reclaim",
        "owner-only sweep",
        "probe",
    ]


@pytest.mark.asyncio
async def test_the_boot_is_not_marked_healthy_while_the_mcp_probe_runs(monkeypatch) -> None:
    """The marker takes the stagger off the next boot. The probe starts a child per server,
    so a stall it causes must not find the marker already written."""
    written: list[str] = []
    monkeypatch.setattr(srv, "record_healthy_boot", lambda: written.append("healthy"))
    may_end = asyncio.Event()
    probe = asyncio.create_task(may_end.wait())
    state = SimpleNamespace(_background_tasks=set())
    srv._dispatch_healthy_boot_marker(state, after=probe)  # type: ignore[arg-type]
    (marker,) = state._background_tasks
    # Until the marker waits for the probe, or is over without having done so.
    await async_wait_until(lambda: marker.done() or bool(probe._callbacks))  # type: ignore[attr-defined]
    assert written == []
    may_end.set()
    await await_until(marker, what="the marker")
    assert written == ["healthy"]


@pytest.mark.asyncio
async def test_a_caller_that_needs_a_pausing_group_waits_out_the_pause(monkeypatch) -> None:
    """``run`` waits for the boot probe. Asking for it while the dashboard's own probe task
    is still pausing would start it inside that pause."""
    slept: list[float] = []

    async def _sleep(secs: float) -> None:
        slept.append(secs)

    clock = SimpleNamespace(time=lambda: 100.0)
    monkeypatch.setattr(
        cautious_boot, "asyncio", SimpleNamespace(get_running_loop=lambda: clock, sleep=_sleep)
    )
    await cautious_boot.pauses_over()
    monkeypatch.setattr(cautious_boot, "_decision", CautiousBootDecision(True, 10.0, "recent dump"))
    await cautious_boot.pauses_over()
    assert slept == []
    await cautious_boot.pause_before("session restore")
    await cautious_boot.pause_before("MCP server probe")
    clock.time = lambda: 105.0
    await cautious_boot.pauses_over()
    assert slept == [10.0, 20.0, 15.0]


@pytest.mark.asyncio
async def test_run_asks_for_the_probe_only_once_no_group_is_pausing(monkeypatch) -> None:
    from test_gateway_after_ready import _boot, _orchestrator

    order: list[str] = []
    monkeypatch.setattr(
        cautious_boot, "pauses_over", AsyncMock(side_effect=lambda: order.append("pauses over"))
    )
    with (
        _boot(format_dashboard_urls=lambda *_a, **_k: ["url-line"]),
        patch("kiro_crew.slack.events.init_socket_mode", AsyncMock()),
        patch(
            "kiro_crew.dashboard.handlers._bg_mcp_probe",
            AsyncMock(side_effect=lambda *_a: order.append("probe")),
        ),
    ):
        await finished(_orchestrator().run(), "the gateway start")
    assert order == ["pauses over", "probe"]


@pytest.mark.asyncio
@pytest.mark.parametrize("held_in", ["pauses_over", "_bg_mcp_probe"])
async def test_a_stop_does_not_wait_for_the_boot_probe(monkeypatch, held_in: str) -> None:
    """The probe waits for the MCP servers of apps that are still starting, and only the
    shutdown that follows this wait releases that. A service manager kills a gateway that
    is slow to stop, and its app backends with their hooks unrun."""
    from test_gateway_after_ready import _boot, _orchestrator

    waiting, stop = asyncio.Event(), asyncio.Event()

    async def _never_ends(*_a: object) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cautious_boot, "pauses_over", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.handlers._bg_mcp_probe", AsyncMock())
    owner = "kiro_crew.dashboard." + ("cautious_boot" if held_in == "pauses_over" else "handlers")
    monkeypatch.setattr(f"{owner}.{held_in}", _never_ends)
    orch = _orchestrator()
    orch._shutdown_and_exit = AsyncMock()
    with (
        _boot(shutdown_event=stop, format_dashboard_urls=lambda *_a, **_k: ["url-line"]),
        patch("kiro_crew.slack.events.init_socket_mode", AsyncMock()),
    ):
        running = asyncio.create_task(orch.run())
        await await_until(waiting, what="the wait for the probe")
        stop.set()
        await finished(running, "the stopped start")
    orch._shutdown_and_exit.assert_awaited_once_with()
    orch.sessions.start_pool.assert_not_awaited()
