"""Ready comes with the chats on screen; what works without a person waits for every chat."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_dashboard_server_startup_coverage as harness
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from restore_window_helpers import A, B, C, HeldFile, registry_keys, restore, saved_home

import kiro_crew
from kiro_crew.dashboard import (
    chat_persistence,
    owed_tabs,
    quiet_queue,
    restart_resume,
)
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import (
    subagent_replay_scope,
    tab_restore,
)
from kiro_crew.dashboard.handlers import core, kas_workflows
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


#: What the server starts behind the last chat.
_AFTER = (
    "_spawn_watchdog_reasons",
    "_kick_session_search_index",
    "_kick_knowledge_orphan_reclaim",
    "_kick_owner_only_sweep",
    "_dispatch_healthy_boot_marker",
)


@pytest.fixture
def started_after(monkeypatch) -> list[str]:
    """The steps behind the barrier, as they start."""
    started: list[str] = []

    def _noted(name: str):
        def _step(*_args: Any, **_kwargs: Any) -> None:
            started.append(name)

        return _step

    monkeypatch.setattr(srv, "_spawn_watchdog_reasons", _noted("_spawn_watchdog_reasons"))
    monkeypatch.setattr(srv, "_kick_session_search_index", _noted("_kick_session_search_index"))
    monkeypatch.setattr(
        srv, "_kick_knowledge_orphan_reclaim", _noted("_kick_knowledge_orphan_reclaim")
    )
    monkeypatch.setattr(srv, "_kick_owner_only_sweep", _noted("_kick_owner_only_sweep"))
    monkeypatch.setattr(
        srv, "_dispatch_healthy_boot_marker", _noted("_dispatch_healthy_boot_marker")
    )
    monkeypatch.setattr(
        restart_resume, "schedule_resume_after_restart", _noted("resume the cut chats")
    )
    neutralise = harness._neutralise_outside_process_work

    def _with_probe(mp: pytest.MonkeyPatch) -> dict[str, Any]:
        spies = neutralise(mp)
        mp.setattr(srv.handlers, "_bg_mcp_probe", AsyncMock(side_effect=_noted("probe")))
        return spies

    monkeypatch.setattr(harness, "_neutralise_outside_process_work", _with_probe)
    return started


@contextlib.asynccontextmanager
async def _served_while_c_is_held(home, monkeypatch, **kwargs: Any):
    """A gateway that is ready while the chats after the one on screen still come back."""
    held = HeldFile(monkeypatch, at=C)
    try:
        async with harness._dashboard(
            home,
            monkeypatch,
            conversation_log=_make_state(home / "sessions").conversation_log,
            restore_in_background=True,
            **kwargs,
        ) as (runner, state, _spies):
            await held.reached()
            yield runner, state, held
    finally:
        held.answer()


@pytest.mark.asyncio
async def test_ready_opens_only_the_chats_on_screen(home, monkeypatch, started_after):
    read: list[str] = []
    real = chat_persistence._prefetch_open_slot_inputs

    def _noted(log, history_key, **kwargs):
        read.append(history_key.removeprefix("dashboard:"))
        return real(log, history_key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _noted)
    async with _served_while_c_is_held(home, monkeypatch) as (_runner, state, held):
        assert state.ready is True
        # The file being read is the first of the chats behind the screen, the newest one.
        assert (list(state._slots), read) == ([A], [A])
        # Nobody's work starts yet, a job of the quiet queue included.
        ran: list[str] = []

        async def _job() -> None:
            ran.append("job")

        job = quiet_queue.run_when_quiet(state, quiet_queue.MEMBER_LOGS, _job)
        for _ in range(5):
            await asyncio.sleep(0)
        assert (started_after, ran) == ([], [])
        job.cancel()
        held.answer()
        over = asyncio.create_task(tab_restore.wait_until_over(state, asyncio.Event()))
        assert await await_until(over, what="the barrier") == tab_restore.DONE
        assert set(state._slots) == {A, B, C}
        await async_wait_until(lambda: "probe" in started_after)
        assert set(started_after) == {*_AFTER, "resume the cut chats", "probe"}


@pytest.mark.asyncio
async def test_a_caller_that_asks_for_no_background_gets_every_chat(
    home, monkeypatch, started_after
):
    async with harness._dashboard(
        home, monkeypatch, conversation_log=_make_state(home / "sessions").conversation_log
    ) as (_runner, state, _spies):
        assert state.ready is True
        assert set(state._slots) == {A, B, C}
        assert set(_AFTER) <= set(started_after)
        assert await tab_restore.wait_until_over(state, asyncio.Event()) == tab_restore.DONE


@pytest.mark.asyncio
async def test_a_stop_in_the_window_keeps_every_chat_for_the_next_start(
    home, monkeypatch, started_after
):
    async with _served_while_c_is_held(home, monkeypatch) as (_runner, state, _held):
        new = state.get_or_create_slot("", agent="").key
        waiting = asyncio.create_task(owed_tabs.wait_for_tab(state, B, 60))
        await async_wait_until(lambda: owed_tabs.asked_for(state, B))
        await await_until(asyncio.create_task(tab_restore.stop(state)), what="the stop")
        assert await await_until(waiting, what="the waiter") == owed_tabs.LOADING
        await asyncio.to_thread(state._persist_open_slots)
        assert set(registry_keys(home)) == {A, B, C, new}
        assert started_after == []


# ── What a caller is told meanwhile ──


async def _ready_payload(state: Any, *, local: bool = True) -> dict[str, Any]:
    app = MagicMock()
    app.get = {"state": state, "allowed_hosts": {"127.0.0.1"}}.get
    request = make_mocked_request("GET", "/api/ready", headers={"Host": "127.0.0.1"}, app=app)
    with (
        patch.object(core, "check_host", return_value=True),
        patch.object(core, "is_direct_local_request", return_value=local),
    ):
        return json.loads((await core.api_ready(request)).body)


@pytest.mark.asyncio
async def test_a_local_script_can_wait_for_every_chat(home):
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()
    state.ready = True
    told = await _ready_payload(state)
    assert (told["ready"], told["restoring"]) == (True, True)
    # It says that the home has saved chats, so nobody else is told.
    assert "restoring" not in await _ready_payload(state, local=False)
    await restore(state)
    assert "restoring" not in await _ready_payload(state)


@pytest.mark.asyncio
async def test_a_socket_opened_after_ready_still_waits_for_its_chats(home):
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()
    state.ready = True
    assert subagent_replay_scope.startup_restore_wait(state) is not None
    await restore(state)
    assert subagent_replay_scope.startup_restore_wait(state) is None


@pytest.mark.asyncio
async def test_interrupted_workflows_reconnect_only_once_every_chat_is_back(home, monkeypatch):
    from kiro_crew.kas_workflows import router as router_mod

    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()
    monkeypatch.setattr(kas_workflows, "boot_recovery_enabled", lambda _cfg: True)
    asked: list[bool] = []
    router = SimpleNamespace(recover_on_boot=AsyncMock(return_value=[]))
    router.recover_on_boot.side_effect = lambda *_a, **_k: asked.append(owed_tabs.over(state)) or []
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    recovering = asyncio.create_task(
        kas_workflows.recover_runs_on_boot(state, sleep=AsyncMock(), load_config=lambda: None)
    )
    from kiro_crew.testing.wait import until_parked

    await until_parked(owed_tabs._owed_of(state).ended, describe=lambda: recovering)
    assert asked == []
    await restore(state)
    await await_until(recovering, what="the recovery")
    assert asked == [True]


# ── The gateway's own barrier ──


class _RunEnded(BaseException):
    """Ends ``run()`` where a real exit would end the process."""


def _booting(monkeypatch, start_dashboard) -> tuple[Any, list[str]]:
    """An orchestrator whose services are doubles, and what it starts, in order."""
    from test_slack_gateway_run import _make_orchestrator

    orch = _make_orchestrator()
    started: list[str] = []

    def _noted(name: str, answer: Any = None):
        def _step(*_args: Any, **_kwargs: Any) -> Any:
            started.append(name)
            return answer

        return _step

    for name in ("_init_services", "_start_embeddings", "_init_cron"):
        setattr(orch, name, AsyncMock())
    for name in ("_init_mcp_discovery", "_init_subagents", "_init_task_runner"):
        setattr(orch, name, MagicMock())
    orch._announce_cron_quarantine = MagicMock()
    orch._init_dashboard = start_dashboard(orch)
    orch._start_announcement = MagicMock()
    # What starts behind the barrier, each by its own name.
    orch._auto_share_mcp_servers = AsyncMock(side_effect=_noted("MCP share pass"))
    orch._schedule_console_script_repair = _noted("install repair")
    orch._schedule_session_start_sizing = _noted("session sizing")
    orch._ensure_subagent_coordinator = AsyncMock(side_effect=_noted("sub-agents"))
    orch._start_cron_after_memory_ready = AsyncMock(side_effect=_noted("schedules"))
    orch._init_heartbeat = AsyncMock(side_effect=_noted("heartbeat"))
    orch._init_autonudge = AsyncMock(side_effect=_noted("loops"))
    orch._start_channel_transports = AsyncMock(side_effect=_noted("channels"))
    orch._run_update_checks = AsyncMock(side_effect=_noted("updates"))
    mine, freeze = threading.get_ident(), _noted("the collector")
    monkeypatch.setattr("gc.freeze", lambda: threading.get_ident() == mine and freeze())
    return orch, started


@contextlib.contextmanager
def _run_doubles(exit_codes: list[int]):
    def _exit(code: int) -> None:
        exit_codes.append(code)
        raise _RunEnded

    loop = asyncio.get_running_loop()
    with (
        patch.object(loop, "add_signal_handler"),
        patch("kiro_crew.platform_compat.raise_nofile_soft_limit"),
        patch("kiro_crew.slack.events.init_socket_mode"),
        patch("kiro_crew.slack.interactions.init"),
        patch("kiro_crew.slack.events.SeenCache"),
        patch("kiro_crew.session.cleanup_orphaned_sessions"),
        patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
        patch("os._exit", side_effect=_exit),
    ):
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["done", "failed", "stopped"])
async def test_nothing_that_works_alone_starts_before_the_last_chat(home, monkeypatch, ends):
    state = _make_state(home / "sessions")
    go, reached = asyncio.Event(), asyncio.Event()

    async def _restore(on_screen) -> None:
        on_screen()
        await go.wait()
        if ends == "failed":
            raise OSError("the disk")

    def _start(orch):
        async def _init_dashboard() -> None:
            tab_restore.start(state, _restore)
            await tab_restore.wait_for_screen(state)
            orch.dashboard_state = state
            tab_restore.serving(state, lambda: None)

        return _init_dashboard

    orch, started = _booting(monkeypatch, _start)
    stops: list[str] = []
    orch._shutdown = AsyncMock(side_effect=lambda: stops.append("shutdown"))
    real_wait = tab_restore.wait_until_over

    async def _wait(st, stop):
        reached.set()
        return await real_wait(st, stop)

    monkeypatch.setattr(tab_restore, "wait_until_over", _wait)
    exit_codes: list[int] = []
    kiro_crew.shutdown_event.clear()
    with _run_doubles(exit_codes):
        run = asyncio.create_task(orch.run())
        try:
            await await_until(asyncio.create_task(reached.wait()), what="the barrier")
            for _ in range(5):
                await asyncio.sleep(0)
            assert started == []
            if ends == "stopped":
                kiro_crew.shutdown_event.set()
            else:
                go.set()
            if ends == "done":
                await async_wait_until(lambda: "channels" in started or run.done())
                assert started.index("the collector") < started.index("schedules")
                assert {
                    "MCP share pass",
                    "install repair",
                    "session sizing",
                    "sub-agents",
                    "schedules",
                    "heartbeat",
                    "loops",
                    "channels",
                } <= set(started)
                kiro_crew.shutdown_event.set()
            with pytest.raises(_RunEnded):
                await await_until(run, what="the end of run()")
        finally:
            kiro_crew.shutdown_event.clear()
            run.cancel()
            go.set()
    assert stops == ["shutdown"]
    if ends == "failed":
        assert (started, exit_codes) == ([], [tab_restore.RESTORE_FAILED_EXIT_CODE])
    else:
        assert exit_codes == [0]
    if ends == "stopped":
        assert started == []


@pytest.mark.asyncio
async def test_the_gateway_stops_the_restore_before_it_saves_the_chats(home, monkeypatch):
    """A chat built after the save would miss it, and the record of the cut turns too."""
    order: list[str] = []
    monkeypatch.setattr(tab_restore, "stop", AsyncMock(side_effect=lambda _s: order.append("stop")))
    monkeypatch.setattr(
        restart_resume,
        "record_running_slots",
        AsyncMock(side_effect=lambda *_a, **_k: order.append("record")),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat.save_all_slots_to_history", lambda _s: order.append("save")
    )
    from test_slack_gateway_run import _make_orchestrator

    orch = _make_orchestrator()
    orch.dashboard_state = _make_state(home / "sessions")
    with contextlib.suppress(Exception):
        await GatewayOrchestrator._shutdown(orch)
    assert order[:3] == ["stop", "record", "save"]
