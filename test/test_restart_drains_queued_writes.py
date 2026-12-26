"""Every restart drains the writes still queued in memory before it ends the image.

The dashboard restart (``_restart_gateway``) ends in ``os.execv`` and the Slack
``/kirocrew restart`` (``_handle_restart``) in ``os._exit``; neither runs ``atexit``
or the dashboard's cleanup hooks, where the session's log, queued trace spans and
the member event log drain otherwise. Each restart test here records those three
drains and the exec or exit, and requires the drains first, in the exit path's order;
one requires them to run with the default pool held. The dashboard restart also writes
the queued audit events and then the ``gateway.log`` tail right before its exec, the
tail through a flush that leaves the log listener running for a failed exec's own exit.
``test_gateway_exit_path.py`` pins the same drains on the exit path.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import QueueHandler
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from kiro_crew import cli, eventlog_hooks, platform_compat, pre_exec_stops, sel
from kiro_crew.connections import renewal_tasks
from kiro_crew.connections.crew_oauth import CrewOAuthError
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import chat as dashboard_chat
from kiro_crew.dashboard.handlers import updates
from kiro_crew.slack import events
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until
from kiro_crew.tracing import provider as tracing_provider


class _Restart:
    """One restart and the order of what it does."""

    def __init__(self) -> None:
        self.order: list[str] = []
        self.state = SimpleNamespace(
            _slots={},
            _gateway_restart_in_progress=False,
            push_update_progress=Mock(),
            sessions=SimpleNamespace(close_all=self.close_all),
        )

    async def close_all(self, *_args, **_kwargs) -> None:
        self.order.append("close_all")

    def end(self, label: str) -> Callable[..., object]:
        def _record(*_a, **_k) -> bool:
            self.order.append(label)
            return True

        return _record


def _dashboard_restart(restart: _Restart, monkeypatch) -> Awaitable[object]:
    monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(platform_compat, "execv_target_available", lambda _exe: True)
    monkeypatch.setattr(updates, "flush_breadcrumb_writes", lambda _timeout: None)
    monkeypatch.setattr(updates, "reexec_python_module", restart.end("exec"))
    return updates._restart_gateway(restart.state, resolver=lambda: "/python")


def _slack_restart(restart: _Restart, monkeypatch) -> Awaitable[object]:
    monkeypatch.setattr(events, "is_owner", lambda _caller: True)
    monkeypatch.setattr(events, "sel", lambda: MagicMock())
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    monkeypatch.setattr("kiro_crew.cli.drain_log_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(platform_compat, "hard_exit", restart.end("exit"))
    orch = SimpleNamespace(sessions=restart.state.sessions, dashboard_state=restart.state)
    return events._handle_restart(orch, "U1", "", AsyncMock())


@pytest.mark.parametrize(
    "run, ends_with",
    [
        pytest.param(_dashboard_restart, "exec", id="dashboard"),
        pytest.param(_slack_restart, "exit", id="slack"),
    ],
)
@pytest.mark.asyncio
async def test_a_restart_drains_the_queued_writes_before_it_ends(
    run, ends_with, monkeypatch
) -> None:
    restart = _Restart()
    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
    monkeypatch.setattr(crew_log_emit, "drain_for_shutdown", restart.end("session log"))
    monkeypatch.setattr(eventlog_hooks, "drain_for_shutdown", restart.end("member event log"))

    async def _flush_spans() -> None:
        restart.order.append("trace spans")

    monkeypatch.setattr(tracing_provider, "flush_for_exit", _flush_spans)

    async def _stop() -> None:
        restart.order.append("pre-exec stop")

    # Registered only for this test: the dashboard restart runs it, the Slack one
    # runs no pre-exec seam.
    monkeypatch.setattr(pre_exec_stops, "_stops", {"probe": _stop})

    await asyncio.wait_for(run(restart, monkeypatch), timeout=30)

    drains = ["session log", "trace spans", "member event log"]
    assert restart.order[-4:] == [*drains, ends_with], restart.order
    assert restart.order.index("close_all") < restart.order.index("session log"), restart.order
    if ends_with == "exec":
        assert restart.order.index("pre-exec stop") < restart.order.index("session log")


@pytest.mark.parametrize("run", [_dashboard_restart, _slack_restart], ids=["dashboard", "slack"])
@pytest.mark.asyncio
async def test_a_restart_called_off_after_its_drain_admits_renewals_again(run, monkeypatch) -> None:
    restart = _Restart()
    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
    monkeypatch.setattr(crew_log_emit, "drain_for_shutdown", lambda: True)
    monkeypatch.setattr(pre_exec_stops, "_stops", {})
    drained = asyncio.Event()

    async def _flush_spans() -> None:
        drained.set()
        await asyncio.Event().wait()  # held here until the restart is cancelled

    monkeypatch.setattr(tracing_provider, "flush_for_exit", _flush_spans)

    async def _renewal() -> str:
        return "renewed"

    task = asyncio.ensure_future(run(restart, monkeypatch))
    await await_until(drained)
    with pytest.raises(CrewOAuthError):
        await renewal_tasks.run_to_end(_renewal())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await renewal_tasks.run_to_end(_renewal()) == "renewed"


@pytest.mark.asyncio
async def test_the_drains_do_not_wait_behind_a_saturated_default_pool(monkeypatch) -> None:
    """Every ``to_thread`` in the process shares the default pool, and once wedged
    workers fill it an await queued there never resumes: ``/kirocrew restart`` would
    stop between ``close_all()`` and its exit with every session closed. With the
    pool's only worker held, both drains still run and the helper returns."""
    restart = _Restart()
    monkeypatch.setattr(crew_log_emit, "drain_for_shutdown", restart.end("session log"))
    monkeypatch.setattr(eventlog_hooks, "drain_for_shutdown", restart.end("member event log"))

    async def _flush_spans() -> None:
        restart.order.append("trace spans")

    monkeypatch.setattr(tracing_provider, "flush_for_exit", _flush_spans)
    loop = asyncio.get_running_loop()
    one_worker = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(one_worker)
    release = threading.Event()
    try:
        # Set in `finally`, so a regression fails the bounded wait below, not a hang.
        loop.run_in_executor(  # flake-ok: the held pool is the test
            None, release.wait, FALLBACK_TIMEOUT_SECS
        )
        await asyncio.wait_for(pre_exec_stops.drain_queued_writes(), timeout=30)
    finally:
        release.set()
        one_worker.shutdown(wait=False)

    assert restart.order == ["session log", "trace spans", "member event log"], restart.order


@pytest.mark.asyncio
async def test_the_dashboard_restart_writes_the_audit_and_log_tails_right_before_its_exec(
    monkeypatch,
) -> None:
    restart = _Restart()
    monkeypatch.setattr(dashboard_chat, "save_all_slots_to_history", lambda _state: None)
    monkeypatch.setattr(crew_log_emit, "drain_for_shutdown", restart.end("session log"))
    monkeypatch.setattr(eventlog_hooks, "drain_for_shutdown", restart.end("member event log"))
    monkeypatch.setattr(tracing_provider, "flush_for_exit", AsyncMock())

    async def _flush_log() -> None:
        restart.order.append("gateway.log tail")

    monkeypatch.setattr(cli, "flush_log_queue_before_exec", _flush_log)
    monkeypatch.setattr(sel, "flush_audit_queue", restart.end("audit queue"))

    await asyncio.wait_for(_dashboard_restart(restart, monkeypatch), timeout=30)

    assert restart.order[-3:] == ["audit queue", "gateway.log tail", "exec"], restart.order


def test_the_flush_writes_every_queued_record_and_keeps_the_listener(monkeypatch) -> None:
    """A slow disk still holds the queued records when the flush starts: it returns
    once they are written, and the listener goes on writing what comes after."""
    written: list[str] = []
    disk = threading.Event()

    class _SlowFile(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            disk.wait(FALLBACK_TIMEOUT_SECS)
            written.append(record.getMessage())

    records: queue.SimpleQueue = queue.SimpleQueue()
    listener = cli._FileLogQueueListener(records, _SlowFile())
    monkeypatch.setattr(cli, "_LOG_QUEUE_LISTENER", listener)
    producer = QueueHandler(records)
    listener.start()
    try:
        for text in ("before the exec", "last step"):
            producer.handle(logging.makeLogRecord({"msg": text}))
        flushed: list[tuple[bool, list[str]]] = []
        flusher = threading.Thread(
            target=lambda: flushed.append(
                (cli._flush_file_log_queue(FALLBACK_TIMEOUT_SECS), list(written))
            )
        )
        flusher.start()
        disk.set()
        flusher.join(FALLBACK_TIMEOUT_SECS)
        assert flushed == [(True, ["before the exec", "last step"])]

        producer.handle(logging.makeLogRecord({"msg": "a failed exec's line"}))
        assert cli._flush_file_log_queue(FALLBACK_TIMEOUT_SECS) is True
        assert written[-1] == "a failed exec's line"
    finally:
        disk.set()
        listener.stop()
