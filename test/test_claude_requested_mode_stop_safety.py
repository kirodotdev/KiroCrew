"""Captured-process and callable-surface guards for requested-``auto`` stops.

Every requested-mode stop ends the process it captured through the client's own
teardown (``_claude_stop_session`` -> ``_kill_process_ending_leftovers`` ->
``_kill_process``), so the replacement a reset, a retry or a respawn publishes meanwhile
is never signalled, waited on or marked.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import types
import weakref
from unittest import mock

import pytest
from test_claude_requested_mode import _client, _harness, _main_kill_rig, _mode_report, _modes
from test_claude_requested_mode_start import _live_requested_auto_registry  # noqa: F401
from test_claude_requested_mode_start import (
    _Ceiling,
    _run_claude_trust_deny,
    _sel,
    _watch_live_client,
)

from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


@pytest.mark.asyncio
async def test_a_captured_stop_of_an_exited_root_records_no_kill_of_its_own(tmp_path, monkeypatch):
    """A root that already exited was not killed by Crew, so no forced-stop origin is
    recorded for its exit."""
    client = _client(tmp_path)
    process = mock.MagicMock(returncode=1)
    process.stdin = process.stdout = process.stderr = None
    signals = _main_kill_rig(monkeypatch, process)
    client._process = process
    client._kill_sent = None

    await asyncio.wait_for(
        client._claude_stop_session(process=process, start_time=None, child_pids={}),
        FALLBACK_TIMEOUT_SECS,
    )

    assert client._kill_sent is None
    assert signals == []
    process.kill.assert_not_called()


class _RegisteredStopRig:
    """A client whose captured adapter's child scan is held open, and a replacement."""

    def __init__(self, tmp_path, monkeypatch, *, gate_first_only=False, root_gone=False):
        from kiro_crew.acp import runtime_process_tree

        self.client = _client(tmp_path)
        self.old = self._process()
        self.replacement = self._process()
        self.signals = _main_kill_rig(monkeypatch, self.old, self.replacement, root_gone=root_gone)
        self.old_pid, self.replacement_pid = self.old.pid, self.replacement.pid
        self.client._process = self.old
        self.client._pid = self.old_pid
        self.client._start_time = "old-start"
        self.client._child_pids = {}
        self.client._session_id = "s-1"
        self.scan_entered = threading.Event()
        self.release_scan = threading.Event()
        self.scans: list[int] = []
        self.respawned = asyncio.Event()
        self.stops_done_at_respawn: list[list[bool]] = []

        def _scan(pid):
            self.scans.append(pid)
            if gate_first_only and len(self.scans) > 1:
                return []
            self.scan_entered.set()
            assert self.release_scan.wait(
                FALLBACK_TIMEOUT_SECS
            )  # flake-ok: holds the captured child scan open
            return []

        monkeypatch.setattr(runtime_process_tree, "_get_child_pids", _scan)

    @staticmethod
    def _process():
        process = mock.MagicMock(returncode=None)
        process.stdin = process.stdout = process.stderr = None
        process.wait = mock.AsyncMock(return_value=0)
        return process

    async def entered(self):
        await async_wait_until(self.scan_entered.is_set, describe=lambda: self.scans)

    def patch_respawn(self, monkeypatch):
        from kiro_crew.acp import client_claude_mode_seams as mode_seams

        async def _respawn(client) -> None:
            self.stops_done_at_respawn.append(
                [
                    task.done()
                    for task in (
                        getattr(client, "_claude_policy_stop_task", None),
                        getattr(client, "_claude_move_stop_task", None),
                    )
                    if task is not None
                ]
            )
            client._process = self.replacement
            client._pid = self.replacement_pid
            client._session_id = "replacement"
            self.respawned.set()

        monkeypatch.setattr(mode_seams._client_start, "ensure_ready", _respawn)
        monkeypatch.setattr(self.client, "_restore_claude_asking_mode_if_due", mock.AsyncMock())


def _fail_mode_move(client, monkeypatch, error=None):
    from kiro_crew.acp.transport_errors import AcpError

    async def _set_mode(_session_id, _mode_id):
        raise error if error is not None else AcpError("set mode failed")

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)


@pytest.mark.asyncio
async def test_readiness_waits_for_an_unexpected_mode_stop_before_respawning(tmp_path, monkeypatch):
    """A stop whose leftovers read sees the old adapter exit finishes before readiness
    may replace it, so its later kill cannot resolve against the replacement."""
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp import client_claude_mode_seams as mode_seams
    from kiro_crew.acp import runtime_tree_kill

    client = _client(tmp_path)
    old = mock.MagicMock(returncode=None)
    replacement = mock.MagicMock(returncode=None)
    signals = _main_kill_rig(monkeypatch, old, replacement)
    client._process = old
    client._start_time = "old-start"
    leftovers_entered = asyncio.Event()
    release_leftovers = asyncio.Event()
    respawned = asyncio.Event()
    stop_done_at_respawn: list[bool] = []

    async def _read_leftovers(_pid: int, _start_id: str):
        leftovers_entered.set()
        await asyncio.wait_for(release_leftovers.wait(), FALLBACK_TIMEOUT_SECS)
        return None

    async def _respawn(_client) -> None:
        stop_done_at_respawn.append(stop.done())
        _client._process = replacement
        _client._session_id = "replacement"
        respawned.set()

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read_leftovers)
    monkeypatch.setattr(mode_seams._client_start, "ensure_ready", _respawn)
    monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", mock.AsyncMock())

    stop = mode_mod._schedule_claude_stop(client, old, unexpected_mode="acceptEdits")
    assert stop is not None
    ready = None
    try:
        await asyncio.wait_for(leftovers_entered.wait(), FALLBACK_TIMEOUT_SECS)
        old.returncode = 0
        ready = asyncio.create_task(client.ensure_ready())
        done, _pending = await asyncio.wait({ready}, timeout=0)
        assert done == set()
        assert not respawned.is_set()
        assert not ready.done()
        release_leftovers.set()
        await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS)
        await asyncio.wait_for(ready, FALLBACK_TIMEOUT_SECS)
    finally:
        release_leftovers.set()
        if ready is not None and not ready.done():
            ready.cancel()

    assert respawned.is_set()
    assert stop_done_at_respawn == [True]
    assert client._process is replacement
    assert signals == []
    replacement.kill.assert_not_called()


@pytest.mark.asyncio
async def test_stop_keeps_its_captured_process_when_client_process_changes(tmp_path, monkeypatch):
    """A leftovers scan cannot retarget its later kill to a replacement process."""
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp import runtime_tree_kill

    client = _client(tmp_path)
    old = mock.MagicMock(returncode=None)
    replacement = mock.MagicMock(returncode=None)
    signals = _main_kill_rig(monkeypatch, old, replacement)
    client._process = old
    client._start_time = "old-start"
    client._child_pids = {}
    scan_entered = asyncio.Event()
    release_scan = asyncio.Event()

    async def _read_leftovers(pid: int, start_id: str):
        assert (pid, start_id) == (old.pid, "old-start")
        scan_entered.set()
        await asyncio.wait_for(release_scan.wait(), FALLBACK_TIMEOUT_SECS)
        return None

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read_leftovers)

    stop = asyncio.create_task(
        mode_mod._stop_claude_auto_for_policy(client, old, unexpected_mode="acceptEdits")
    )
    try:
        await asyncio.wait_for(scan_entered.wait(), FALLBACK_TIMEOUT_SECS)
        client._process = replacement
        release_scan.set()
        await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS)
    finally:
        release_scan.set()
        if not stop.done():
            stop.cancel()

    assert {pid for pid, _sig in signals} == {old.pid}
    old.kill.assert_called_once_with()
    old.wait.assert_awaited()
    replacement.kill.assert_not_called()
    replacement.wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_replacement_swapped_in_mid_stop_gets_no_client_state_writes(tmp_path, monkeypatch):
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp import runtime_tree_kill

    client = _client(tmp_path)
    old = mock.MagicMock(returncode=None)
    replacement = mock.MagicMock(returncode=None)
    signals = _main_kill_rig(monkeypatch, old, replacement)
    client._process = old
    client._start_time = "old-start"
    client._child_pids = {}
    client._kill_sent = None
    cancel_idle = mock.Mock()
    read_entered = asyncio.Event()
    release_read = asyncio.Event()

    async def _read_leftovers(_pid, _start_id):
        read_entered.set()
        await asyncio.wait_for(release_read.wait(), FALLBACK_TIMEOUT_SECS)
        return None

    monkeypatch.setattr(client, "_cancel_idle_reader", cancel_idle)
    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read_leftovers)

    stop = asyncio.create_task(
        mode_mod._stop_claude_auto_for_policy(client, old, unexpected_mode="acceptEdits")
    )
    try:
        await asyncio.wait_for(read_entered.wait(), FALLBACK_TIMEOUT_SECS)
        client._process = replacement
        release_read.set()
        await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS)
    finally:
        release_read.set()
        if not stop.done():
            stop.cancel()

    cancel_idle.assert_not_called()
    assert client._kill_sent is None
    assert {pid for pid, _sig in signals} == {old.pid}
    old.kill.assert_called_once_with()
    replacement.kill.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arm",
    ["restore", "model-switch", "apply-unanswered", "apply-other-mode"],
)
async def test_requested_move_stop_blocks_readiness_through_captured_kill(
    tmp_path, monkeypatch, arm
):
    """Every requested-mode move registers its stop until captured teardown ends."""
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp import client_claude_mode_seams as mode_seams
    from kiro_crew.acp import client_lifecycle, runtime_process_tree
    from kiro_crew.acp.transport_errors import AcpError, AcpTimeoutError

    client = _client(tmp_path)
    old = mock.MagicMock(returncode=None)
    old.stdin = old.stdout = old.stderr = None
    replacement = mock.MagicMock(returncode=None)
    replacement.stdin = replacement.stdout = replacement.stderr = None
    signals = _main_kill_rig(monkeypatch, old, replacement)
    old_pid, replacement_pid = old.pid, replacement.pid
    client._process = old
    client._pid = old_pid
    client._start_time = "old-start"
    client._child_pids = {}
    client._session_id = "s-1"
    client._claude_settings_authored = True
    scan_entered = threading.Event()
    release_scan = threading.Event()
    respawned = asyncio.Event()
    stop_done_at_respawn: list[bool] = []

    async def _set_mode(_session_id, mode_id) -> None:
        if arm == "apply-unanswered" and mode_id == "auto":
            raise AcpTimeoutError("set mode timed out")
        if arm == "apply-other-mode" and mode_id == "auto":
            client._mcp_notifications.append(
                JsonRpcMessage(
                    method="session/update",
                    params={"sessionId": "s-1", "update": _mode_report("acceptEdits")},
                )
            )
            return
        raise AcpError("set mode failed")

    async def _direct_leftovers(_pid, _start_id, kill, _note_running) -> None:
        await kill()

    def _scan(pid):
        assert pid == old_pid
        scan_entered.set()
        assert release_scan.wait(FALLBACK_TIMEOUT_SECS)  # flake-ok: gates the real child scan
        return []

    async def _respawn(_client) -> None:
        stop = getattr(_client, "_claude_move_stop_task", None)
        stop_done_at_respawn.append(stop is not None and stop.done())
        _client._process = replacement
        _client._pid = replacement_pid
        _client._session_id = "replacement"
        respawned.set()

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)
    monkeypatch.setattr(client_lifecycle, "kill_ending_session_leftovers", _direct_leftovers)
    monkeypatch.setattr(runtime_process_tree, "_get_child_pids", _scan)
    monkeypatch.setattr(
        mode_mod,
        "_claude_auto_verdict_is_final",
        mock.AsyncMock(return_value=True),
    )
    monkeypatch.setattr(mode_mod, "_claude_auto_permitted", lambda: True)
    monkeypatch.setattr(mode_seams._client_start, "ensure_ready", _respawn)

    if arm == "restore":
        client._claude_confirmed_mode = "acceptEdits"
        client._claude_mode_watched = True
        client._claude_mode_restore_due = True
        move_coro = mode_mod._restore_claude_asking_mode_if_due(client)
    elif arm == "model-switch":
        client._claude_confirmed_mode = "auto"
        move_coro = client._leave_claude_approving_mode_for_model_switch()
    else:
        client._claude_confirmed_mode = "default"
        move_coro = client._apply_claude_requested_mode(
            {"sessionId": "s-1", "modes": _modes("default")}
        )

    move = asyncio.create_task(move_coro)
    ready = None
    try:
        await async_wait_until(scan_entered.is_set, describe=lambda: move.done())
        old.returncode = 0
        monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", mock.AsyncMock())
        ready = asyncio.create_task(client.ensure_ready())
        done, _pending = await asyncio.wait({ready}, timeout=0)
        assert done == set()
        assert not respawned.is_set()
        assert not move.done()
        release_scan.set()
        with pytest.raises(AcpError, match="session was stopped"):
            await asyncio.wait_for(move, FALLBACK_TIMEOUT_SECS)
        await asyncio.wait_for(ready, FALLBACK_TIMEOUT_SECS)
    finally:
        release_scan.set()
        if not move.done():
            move.cancel()
        if ready is not None and not ready.done():
            ready.cancel()

    assert respawned.is_set()
    assert stop_done_at_respawn == [True]
    assert [pid for pid, _sig in signals] == [old_pid]
    old.kill.assert_called_once_with()
    old.wait.assert_awaited_once_with()
    replacement.kill.assert_not_called()
    replacement.wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_requested_moves_share_one_captured_stop(tmp_path, monkeypatch):
    from kiro_crew.acp.transport_errors import AcpError

    rig = _RegisteredStopRig(tmp_path, monkeypatch)
    client = rig.client
    client._claude_confirmed_mode = "auto"
    _fail_mode_move(client, monkeypatch)
    first_move = asyncio.create_task(client._leave_claude_approving_mode_for_model_switch())
    await rig.entered()
    first_stop = client._claude_move_stop_task
    client._claude_confirmed_mode = "auto"
    second_move = asyncio.create_task(client._leave_claude_approving_mode_for_model_switch())
    await asyncio.wait({second_move}, timeout=0)
    same_stop = client._claude_move_stop_task is first_stop
    rig.release_scan.set()
    for move in (first_move, second_move):
        with pytest.raises(AcpError, match="session was stopped"):
            await asyncio.wait_for(move, FALLBACK_TIMEOUT_SECS)
    assert same_stop
    assert rig.scans == [rig.old_pid]
    rig.old.kill.assert_called_once_with()


@pytest.mark.asyncio
async def test_first_deduped_move_stop_keeps_readiness_pending(tmp_path, monkeypatch):
    from kiro_crew.acp import client_claude_mode_seams as mode_seams
    from kiro_crew.acp.transport_errors import AcpError

    client = _client(tmp_path)
    process = mock.MagicMock(returncode=None)
    replacement = mock.MagicMock(returncode=None)
    client._process = process
    client._session_id = "s-1"
    client._claude_confirmed_mode = "auto"
    first_stop_entered = asyncio.Event()
    release_first_stop = asyncio.Event()
    second_request = asyncio.Event()
    stop_calls: list[object] = []
    requests = 0

    async def _set_mode(_session_id, _mode_id) -> None:
        nonlocal requests
        requests += 1
        if requests == 2:
            second_request.set()
        raise AcpError("set mode failed")

    async def _stop(*, process=None, start_time=None, child_pids=None) -> None:
        stop_calls.append(process)
        if len(stop_calls) == 1:
            first_stop_entered.set()
            await asyncio.wait_for(release_first_stop.wait(), FALLBACK_TIMEOUT_SECS)

    async def _respawn(_client) -> None:
        _client._process = replacement
        _client._session_id = "replacement"

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)
    monkeypatch.setattr(client, "_claude_stop_session", _stop)
    monkeypatch.setattr(mode_seams._client_start, "ensure_ready", _respawn)
    monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", mock.AsyncMock())

    first_move = asyncio.create_task(client._leave_claude_approving_mode_for_model_switch())
    await asyncio.wait_for(first_stop_entered.wait(), FALLBACK_TIMEOUT_SECS)
    first_stop = client._claude_move_stop_task
    client._claude_confirmed_mode = "auto"
    second_move = asyncio.create_task(client._leave_claude_approving_mode_for_model_switch())
    await asyncio.wait_for(second_request.wait(), FALLBACK_TIMEOUT_SECS)
    ready = asyncio.create_task(client.ensure_ready())
    done, _pending = await asyncio.wait({ready}, timeout=0)
    same_stop = client._claude_move_stop_task is first_stop
    release_first_stop.set()
    for move in (first_move, second_move):
        with pytest.raises(AcpError, match="session was stopped"):
            await asyncio.wait_for(move, FALLBACK_TIMEOUT_SECS)
    await asyncio.wait_for(ready, FALLBACK_TIMEOUT_SECS)
    assert done == set()
    assert same_stop
    assert stop_calls == [process]
    replacement.kill.assert_not_called()


@pytest.mark.asyncio
async def test_reset_during_move_stop_cannot_retarget_replacement(tmp_path, monkeypatch):
    from kiro_crew.acp import client_claude_mode as mode_mod

    rig = _RegisteredStopRig(tmp_path, monkeypatch)
    rig.patch_respawn(monkeypatch)
    caller = asyncio.create_task(
        mode_mod._stop_requested_mode_session(
            rig.client,
            rig.old,
            start_time="old-start",
            child_pids={},
        )
    )
    await rig.entered()
    rig.client._reset_state()
    assert rig.client._process is None
    ready = asyncio.create_task(rig.client.ensure_ready())
    await asyncio.wait_for(ready, FALLBACK_TIMEOUT_SECS)
    assert rig.respawned.is_set()
    rig.release_scan.set()
    await asyncio.wait_for(caller, FALLBACK_TIMEOUT_SECS)
    rig.old.kill.assert_called_once_with()
    rig.old.wait.assert_awaited_once_with()
    rig.replacement.kill.assert_not_called()
    rig.replacement.wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["stub-cleanup", "real-cleanup"])
async def test_cancelled_apply_cleanup_cannot_retarget_replacement(tmp_path, monkeypatch, cleanup):
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp import client_claude_mode_seams as mode_seams
    from kiro_crew.acp.transport_errors import AcpTimeoutError

    rig = _RegisteredStopRig(tmp_path, monkeypatch, gate_first_only=True)
    client = rig.client
    client._claude_settings_authored = True
    response = {"sessionId": "s-1", "modes": _modes("default")}
    client._track_claude_starting_mode(response)
    client._claude_start_response = response
    _fail_mode_move(client, monkeypatch, AcpTimeoutError("no answer"))
    monkeypatch.setattr(mode_mod, "_claude_auto_permitted", lambda: True)
    monkeypatch.setattr(
        mode_mod,
        "_claude_auto_verdict_is_final",
        mock.AsyncMock(return_value=True),
    )
    monkeypatch.setattr(mode_seams._client_transport, "_drain_notifications", mock.AsyncMock())

    async def _cleanup() -> None:
        rig.old.returncode = -9

    if cleanup == "stub-cleanup":
        monkeypatch.setattr(client, "_cleanup_failed_live_spawn", _cleanup)
    drain = asyncio.create_task(client._drain_notifications())
    await rig.entered()
    stop = client._claude_move_stop_task
    assert stop is not None and not stop.done()
    drain.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drain
    assert client._process is None
    rig.patch_respawn(monkeypatch)
    ready = asyncio.create_task(client.ensure_ready())
    await asyncio.wait_for(ready, FALLBACK_TIMEOUT_SECS)
    rig.release_scan.set()
    await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS)
    rig.replacement.kill.assert_not_called()
    rig.replacement.wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("root_gone", [True, False], ids=["root-gone", "root-alive"])
async def test_policy_stop_survives_shared_start_retry(tmp_path, monkeypatch, root_gone):
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp.transport_errors import AcpError

    rig = _RegisteredStopRig(tmp_path, monkeypatch, root_gone=root_gone)
    client = rig.client
    client._process = None
    client._pid = None
    client._session_id = None
    client._work_dir_ready = True
    spawned: list[object] = []
    policy: list[asyncio.Task] = []

    async def _spawn() -> None:
        process = rig.old if not spawned else rig.replacement
        spawned.append(process)
        client._process = process
        client._pid = process.pid
        client._start_time = "old-start" if process is rig.old else "new-start"

    async def _initialize() -> None:
        if client._process is rig.old:
            client._session_id = "s-1"
            client._claude_mode_watched = True
            client._claude_confirmed_mode = "auto"
            client._claude_policy_deny_due = True
            stop = mode_mod._schedule_claude_stop(client, rig.old)
            assert stop is not None
            policy.append(stop)
            await rig.entered()
            rig.old.returncode = 0
            raise AcpError("ACP process exited")
        client._session_id = "s-2"
        rig.release_scan.set()
        await asyncio.wait_for(policy[0], FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(client, "_spawn", _spawn)
    monkeypatch.setattr(client, "_initialize_session", _initialize)
    monkeypatch.setattr(client, "_snapshot_process_tree", mock.AsyncMock())
    monkeypatch.setattr(client, "_classify_failed_start", mock.AsyncMock(return_value=None))
    monkeypatch.setattr(client, "_cleanup_failed_live_spawn", mock.AsyncMock())
    monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", mock.AsyncMock())

    try:
        await asyncio.wait_for(client.ensure_ready(), FALLBACK_TIMEOUT_SECS)
    finally:
        rig.release_scan.set()
    assert client._process is rig.replacement
    assert len(spawned) == 2
    rig.old.kill.assert_called_once_with()
    rig.old.wait.assert_awaited_once_with()
    rig.replacement.kill.assert_not_called()
    rig.replacement.wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["exception", "cancelled"])
async def test_a_finished_stop_outcome_does_not_block_readiness(tmp_path, monkeypatch, outcome):
    """A completed stop outcome does not own readiness."""
    from kiro_crew.acp import client_claude_mode_seams as mode_seams

    client = _client(tmp_path)
    process = mock.MagicMock(returncode=1)
    replacement = mock.MagicMock(returncode=None)
    client._process = process
    respawned = asyncio.Event()

    async def _failed_stop() -> None:
        if outcome == "exception":
            raise RuntimeError("stop audit failed")
        await asyncio.Event().wait()

    stop = asyncio.create_task(_failed_stop())
    if outcome == "cancelled":
        stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
    else:
        with pytest.raises(RuntimeError, match="stop audit failed"):
            await stop
    client._claude_policy_stop_process = process
    client._claude_policy_stop_task = stop

    async def _respawn(_client) -> None:
        _client._process = replacement
        _client._session_id = "replacement"
        respawned.set()

    monkeypatch.setattr(mode_seams._client_start, "ensure_ready", _respawn)
    monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", mock.AsyncMock())

    await client.ensure_ready()

    assert respawned.is_set()
    assert client._process is replacement


@pytest.mark.asyncio
async def test_cancelled_move_retrieves_late_stop_failure(tmp_path, monkeypatch):
    client = _client(tmp_path)
    process = mock.MagicMock(returncode=None)
    client._process = process
    client._session_id = "s-1"
    client._claude_confirmed_mode = "auto"
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _stop(*, process=None, start_time=None, child_pids=None) -> None:
        entered.set()
        await asyncio.wait_for(release.wait(), FALLBACK_TIMEOUT_SECS)
        raise RuntimeError("captured stop failed")

    _fail_mode_move(client, monkeypatch)
    monkeypatch.setattr(client, "_claude_stop_session", _stop)
    move = asyncio.create_task(client._leave_claude_approving_mode_for_model_switch())
    await asyncio.wait_for(entered.wait(), FALLBACK_TIMEOUT_SECS)
    stop = client._claude_move_stop_task
    move.cancel()
    with pytest.raises(asyncio.CancelledError):
        await move
    release.set()
    await asyncio.wait_for(asyncio.wait({stop}), FALLBACK_TIMEOUT_SECS)

    assert stop.done()
    assert getattr(stop, "_log_traceback", True) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["zero-tools", "side-read-only"])
async def test_a_requested_auto_session_without_callable_tools_is_not_watched_or_stopped(
    tmp_path, monkeypatch, surface
):
    """A trust deny or approving report cannot stop a session with no callable tool."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    registry = weakref.WeakKeyDictionary()
    monkeypatch.setattr(mode_mod, "_live_requested_auto_clients", registry)
    client = _client(tmp_path, side_read_only=surface == "side-read-only")
    client._spec_zero_tools = surface == "zero-tools"
    client._session_id = "s-1"
    process = mock.MagicMock(returncode=None)
    client._process = process
    _sent, killed = _harness(client, monkeypatch)

    client._track_claude_starting_mode({"modes": _modes("default")})
    client._claude_mode_settling = False
    stop = client._note_claude_mode_report(
        JsonRpcMessage(
            method="session/update",
            params={"sessionId": "s-1", "update": _mode_report("acceptEdits")},
        )
    )
    mode_mod._on_claude_trust_denied(frozenset({"trust"}))
    await asyncio.sleep(0)

    assert client._claude_mode_watched is False
    assert client not in registry
    assert stop is None
    assert killed == []
    process.kill.assert_not_called()


def _teardown_rig(
    tmp_path, monkeypatch, *, gate: str, windows: bool = False, fail_first: bool = False
):
    """A captured adapter, its replacement, and a teardown held open at *gate*.

    ``gate`` is ``"leftovers"`` (the session read before the kill), ``"scan"`` (the
    kill's child scan) or ``"none"``. On Windows the handle drain is recorded instead
    of any POSIX signal. With ``fail_first`` the first teardown raises before it
    signals anything: its child scan on POSIX, its handle drain on Windows. The old
    adapter has one recorded child, ``old_child``; ``new_child`` is the replacement's.
    """
    from kiro_crew import platform_compat
    from kiro_crew.acp import runtime_process_tree, runtime_tree_kill

    rig = types.SimpleNamespace(
        client=_client(tmp_path),
        old=mock.MagicMock(returncode=None),
        new=mock.MagicMock(returncode=None),
        entered=threading.Event(),
        release=threading.Event(),
        drained=[],
        swept=[],
        reads=[],
        failures=[],
    )
    rig.old.stdin = rig.old.stdout = rig.old.stderr = None
    rig.new.stdin = rig.new.stdout = rig.new.stderr = None
    rig.signals = _main_kill_rig(monkeypatch, rig.old, rig.new)
    rig.old_child, rig.new_child = unallocatable_pids(2)
    client = rig.client
    client._process, client._pid, client._start_time = rig.old, rig.old.pid, "old-start"
    client._child_pids = {rig.old_child: mock.sentinel.old_child}
    client._session_id = "s-1"
    client._kill_sent = None

    def _fail_once(where: str) -> bool:
        if fail_first and not rig.failures:
            rig.failures.append(where)
            return True
        return False

    def _scan(pid):
        assert pid == rig.old.pid, pid
        if gate == "scan":
            rig.entered.set()
            assert rig.release.wait(FALLBACK_TIMEOUT_SECS)  # flake-ok: holds the child scan
        if _fail_once("scan"):
            raise RuntimeError("cannot schedule new futures after shutdown")
        return []

    async def _leftovers(pid, start_id):
        rig.reads.append((pid, start_id))
        if gate == "leftovers":
            rig.entered.set()
            await async_wait_until(rig.release.is_set, describe=lambda: "the release")
        return None

    async def _drain(process) -> bool:
        rig.drained.append(process)
        if _fail_once("drain"):
            raise OSError("Windows tree tracking retirement did not complete")
        return True

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", gate == "leftovers")
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _leftovers)
    monkeypatch.setattr(runtime_process_tree, "_get_child_pids", _scan)
    monkeypatch.setattr(
        runtime_process_tree, "_kill_escaped_children", lambda c: rig.swept.append(dict(c))
    )
    monkeypatch.setattr(platform_compat, "terminate_windows_asyncio_tree", _drain)
    return rig


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["leftovers", "scan"])
@pytest.mark.parametrize("stop", ["policy", "settled-report", "move"])
async def test_a_process_replaced_mid_teardown_is_never_reached_by_the_stop(
    tmp_path, monkeypatch, gate, stop
):
    """Each requested-mode stop ends the process it captured through the client's own
    teardown. A replacement published while that teardown awaits the session read or
    the child scan is not signalled, waited on or marked, keeps its idle reader, and
    its recorded children are not swept: the kill sweeps only the captured snapshot."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    rig = _teardown_rig(tmp_path, monkeypatch, gate=gate)
    client, old, new = rig.client, rig.old, rig.new
    cancel_idle = mock.Mock()
    monkeypatch.setattr(client, "_cancel_idle_reader", cancel_idle)
    if stop == "move":
        coro = mode_mod._stop_requested_mode_session(
            client, old, start_time="old-start", child_pids=dict(client._child_pids)
        )
    else:
        coro = mode_mod._stop_claude_auto_for_policy(
            client, old, unexpected_mode=None if stop == "policy" else "acceptEdits"
        )
    task = asyncio.create_task(coro)
    try:
        await async_wait_until(rig.entered.is_set, describe=lambda: task.done())
        cancel_idle.reset_mock()
        client._process, client._pid, client._start_time = new, new.pid, "new-start"
        client._child_pids = {rig.new_child: mock.sentinel.new_child}
        rig.release.set()
        await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)
    finally:
        rig.release.set()

    assert [pid for pid, _sig in rig.signals] == [old.pid]
    assert rig.swept == [{rig.old_child: mock.sentinel.old_child}]
    assert rig.reads == ([(old.pid, "old-start")] if gate == "leftovers" else [])
    old.kill.assert_called_once_with()
    new.kill.assert_not_called()
    new.wait.assert_not_awaited()
    assert client._kill_sent is None
    cancel_idle.assert_not_called()
    assert client._process is new


@pytest.mark.asyncio
async def test_a_captured_stop_reads_the_session_of_its_captured_start_identity(
    tmp_path, monkeypatch
):
    """The session-leftovers read of a captured stop pairs the captured root with the
    start identity captured with it, not with the identity a replacement published."""
    from kiro_crew.acp import runtime_tree_kill

    rig = _teardown_rig(tmp_path, monkeypatch, gate="none")
    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    client, old, new = rig.client, rig.old, rig.new
    client._process, client._pid, client._start_time = new, new.pid, "new-start"

    await client._claude_stop_session(process=old, start_time="old-start", child_pids={})

    assert rig.reads == [(old.pid, "old-start")]
    assert [pid for pid, _sig in rig.signals] == [old.pid]
    new.kill.assert_not_called()


@pytest.mark.asyncio
async def test_a_captured_stop_without_a_start_identity_still_ends_its_live_root(
    tmp_path, monkeypatch
):
    """With no captured start identity a live POSIX root is still killed, as main's
    teardown kills its own callers' roots: no session-leftovers read runs, and the
    root's tree is signalled and waited on."""
    from kiro_crew import platform_compat
    from kiro_crew.acp import runtime_tree_kill

    rig = _teardown_rig(tmp_path, monkeypatch, gate="none")
    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    client, old = rig.client, rig.old
    client._start_time = None

    await client._claude_stop_session(process=old, start_time=None, child_pids={})

    assert rig.reads == []
    assert rig.signals == [(old.pid, int(platform_compat.SIGKILL))]
    old.kill.assert_called_once_with()
    old.wait.assert_awaited()


def _denial_records(monkeypatch) -> list[dict]:
    """The ``mode_change:claude_auto`` SEL records the client writes."""
    from kiro_crew.acp import client as client_mod

    records: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw):
            records.append(kw)

        def log_tool_invocation(self, **_kw):
            pass

    monkeypatch.setattr(client_mod, "sel", lambda: _Sel())
    return records


class _LoopThatNeverRuns:
    """A running owner loop whose queued callbacks this test never runs."""

    def __init__(self) -> None:
        self.queued: list[tuple] = []

    @staticmethod
    def is_closed() -> bool:
        return False

    @staticmethod
    def is_running() -> bool:
        return True

    def call_soon_threadsafe(self, callback, *args) -> None:
        self.queued.append((callback, args))


@pytest.mark.asyncio
@pytest.mark.parametrize("move", ["answered", "refused"])
@pytest.mark.parametrize("where", ["posix-scan", "windows-drain"])
@pytest.mark.parametrize("path", ["hook-task", "backstop"])
async def test_a_policy_stop_whose_teardown_raises_leaves_the_next_prompt_to_move_it(
    tmp_path, monkeypatch, path, where, move
):
    """The deny hook records the denial once. A policy stop whose teardown raises before
    it signals anything does not count the denial as handled, whether the hook's queued
    callback started that stop (``hook-task``) or the pre-prompt backstop starts it
    because the callback has not run yet (``backstop``). The restore, called directly
    under the same denying ceiling, writes no second record, sends ``set_mode``
    ``default`` and ends confirmed in ``default``; when that move is refused it stops
    the process through ``_claude_stop_session``. On Windows the failed drain also
    leaves ``_windows_tree_cleanup_failed`` set, which a real prompt's readiness check
    acts on before it reaches the restore."""
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp.transport_errors import AcpError

    records = _denial_records(monkeypatch)
    rig = _teardown_rig(
        tmp_path, monkeypatch, gate="none", windows=where == "windows-drain", fail_first=True
    )
    client, old = rig.client, rig.old
    client._claude_mode_watched = True
    client._claude_confirmed_mode = "auto"
    registry = weakref.WeakKeyDictionary()
    registry[client] = asyncio.get_running_loop() if path == "hook-task" else _LoopThatNeverRuns()
    monkeypatch.setattr(mode_mod, "_live_requested_auto_clients", registry)
    monkeypatch.setattr(mode_mod, "_claude_auto_permitted", lambda: False)
    monkeypatch.setattr(
        mode_mod, "_claude_auto_verdict_is_final", mock.AsyncMock(return_value=True)
    )
    sent: list[str] = []

    async def _set_mode(_session_id, mode_id) -> None:
        sent.append(mode_id)
        if move == "refused":
            raise AcpError("set mode refused")

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)

    mode_mod._on_claude_trust_denied(frozenset({"trust"}))
    assert [r["outcome"] for r in records] == ["approval_mode_denied_by_policy"]
    assert client._claude_policy_deny_due is True
    if path == "hook-task":
        await async_wait_until(
            lambda: getattr(client, "_claude_policy_stop_task", None) is not None,
            describe=lambda: client._claude_policy_deny_due,
        )
        stop = client._claude_policy_stop_task
        assert await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS) is False
        assert rig.failures == [where.split("-")[1]]
        assert rig.signals == []
        old.kill.assert_not_called()
    else:
        assert getattr(client, "_claude_policy_stop_task", None) is None

    if move == "answered":
        await client._restore_claude_asking_mode_if_due()
        assert client._claude_confirmed_mode == "default"
        old.kill.assert_not_called()
    else:
        with pytest.raises(AcpError, match="session was stopped"):
            await client._restore_claude_asking_mode_if_due()
        if where == "windows-drain":
            assert rig.drained == [old, old]
        else:
            assert [pid for pid, _sig in rig.signals] == [old.pid]
            old.kill.assert_called_once_with()
    assert rig.failures == [where.split("-")[1]]
    assert sent == ["default"]
    assert [r["outcome"] for r in records] == ["approval_mode_denied_by_policy"]
    # Only a drain that raised leaves the mark set; the refused move's second drain clears it.
    expected_mark = {"answered": True, "refused": False}[move] if where == "windows-drain" else None
    assert vars(client).get("_windows_tree_cleanup_failed") is expected_mark


@pytest.mark.asyncio
async def test_a_cancelled_policy_stop_counts_as_not_handled_before_the_next_prompt(
    tmp_path, monkeypatch
):
    """A policy stop task that was cancelled may not have ended its process, so the next
    prompt's restore does not raise its ``CancelledError``: under a denying ceiling it
    moves the session to ``default``."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    client = _client(tmp_path)
    process = mock.MagicMock(returncode=None)
    client._process = process
    client._session_id = "s-1"
    client._claude_mode_watched = True
    client._claude_confirmed_mode = "auto"
    cancelled = asyncio.create_task(asyncio.Event().wait())
    await asyncio.sleep(0)
    cancelled.cancel()
    await asyncio.wait({cancelled})
    client._claude_policy_stop_task = cancelled
    client._claude_policy_stop_process = process
    client._claude_policy_stop_is_policy = True
    monkeypatch.setattr(mode_mod, "_claude_auto_permitted", lambda: False)
    monkeypatch.setattr(
        mode_mod, "_claude_auto_verdict_is_final", mock.AsyncMock(return_value=True)
    )
    monkeypatch.setattr(mode_mod, "_audit_claude_requested_auto_off_loop", mock.AsyncMock())
    sent: list[str] = []

    async def _set_mode(_session_id, mode_id) -> None:
        sent.append(mode_id)

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)

    await client._restore_claude_asking_mode_if_due()
    await client._restore_claude_asking_mode_if_due()

    assert sent == ["default"]
    assert client._claude_confirmed_mode == "default"
    process.kill.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["policy", "move"])
async def test_a_windows_stop_drains_its_captured_tree_after_the_root_exited(
    tmp_path, monkeypatch, stop
):
    """On Windows the client's own teardown drains the captured process's tree by its
    handle even once the root has exited, kills no root and leaves a replacement alone."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    rig = _teardown_rig(tmp_path, monkeypatch, gate="none", windows=True)
    client, old, new = rig.client, rig.old, rig.new
    if stop == "policy":
        real_stop = client._claude_stop_session

        async def _root_exits_then_stop(**captured) -> None:
            old.returncode = 0
            client._process = new
            await real_stop(**captured)

        monkeypatch.setattr(client, "_claude_stop_session", _root_exits_then_stop)
        await mode_mod._stop_claude_auto_for_policy(client, old)
    else:
        old.returncode = 0
        client._process = new
        await mode_mod._stop_requested_mode_session(client, old, start_time=None, child_pids={})

    assert rig.drained == [old]
    assert rig.signals == []
    old.kill.assert_not_called()
    new.kill.assert_not_called()
    assert "_windows_tree_cleanup_failed" not in vars(client)


@pytest.mark.asyncio
async def test_a_cancelled_pre_prompt_backstop_still_ends_the_approving_root(tmp_path, monkeypatch):
    """The pre-prompt backstop stops a deny-marked approving process through the
    registered policy stop, so a prompt cancelled meanwhile leaves that stop running to
    the end and the deny mark is cleared only after it."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    rig = _teardown_rig(tmp_path, monkeypatch, gate="scan")
    client, old = rig.client, rig.old
    client._claude_mode_watched = True
    client._claude_confirmed_mode = "auto"
    client._claude_policy_deny_due = True
    backstop = asyncio.create_task(mode_mod._finish_policy_stop_if_due(client))
    try:
        await async_wait_until(rig.entered.is_set, describe=lambda: backstop.done())
        backstop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await backstop
        assert client._claude_policy_deny_due is True
        rig.release.set()
        await asyncio.wait_for(client._claude_policy_stop_task, FALLBACK_TIMEOUT_SECS)
    finally:
        rig.release.set()

    assert [pid for pid, _sig in rig.signals] == [old.pid]
    old.kill.assert_called_once_with()
    assert client._claude_policy_deny_due is False


@pytest.mark.asyncio
async def test_a_failed_pin_move_stops_the_process_it_held_before_set_mode(tmp_path, monkeypatch):
    """The starting-mode pin's failed move stops, through ``_claude_stop_session``, the
    process it read before sending ``set_mode``, even if the client holds another one
    by the time the answer fails."""
    from kiro_crew.acp.client_claude_starting_mode import _set_claude_pinned_mode_or_stop
    from kiro_crew.acp.transport_errors import AcpError

    rig = _teardown_rig(tmp_path, monkeypatch, gate="none")
    client, old, new = rig.client, rig.old, rig.new

    async def _set_mode(_session_id, _mode_id) -> None:
        client._process, client._pid, client._start_time = new, new.pid, "new-start"
        raise AcpError("set mode failed")

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)

    with pytest.raises(AcpError, match="the session was stopped"):
        await _set_claude_pinned_mode_or_stop(client, "s-1", "the session was stopped")

    assert [pid for pid, _sig in rig.signals] == [old.pid]
    old.kill.assert_called_once_with()
    new.kill.assert_not_called()
    assert client._kill_sent is None


def _approving_client_on(tmp_path, monkeypatch, loop, process, *, start_time=None):
    """A requested-``auto`` client confirmed in ``auto`` and registered on *loop*."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    client = _client(tmp_path)
    client._process = process
    client._start_time = start_time
    client._session_id = "s-1"
    client._claude_mode_watched = True
    client._claude_confirmed_mode = "auto"
    registry = weakref.WeakKeyDictionary()
    registry[client] = loop
    monkeypatch.setattr(mode_mod, "_live_requested_auto_clients", registry)
    return client


def test_a_trust_deny_on_an_open_loop_that_is_not_running_kills_now_and_queues_the_stop(
    tmp_path, monkeypatch, caplog
):
    """An owner loop that is open but not running cannot run the queued stop now, so the
    hook kills the captured root from the installing thread at once; the normal stop is
    queued as well, and its teardown finishes when the loop runs again."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    records = _denial_records(monkeypatch)
    process = mock.MagicMock(returncode=None)
    process.stdin = process.stdout = process.stderr = None
    signals = _main_kill_rig(monkeypatch, process)
    loop = asyncio.new_event_loop()
    try:
        client = _approving_client_on(tmp_path, monkeypatch, loop, process)
        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            mode_mod._on_claude_trust_denied(frozenset({"trust"}))

        process.kill.assert_called_once_with()
        assert signals == []
        assert [r["outcome"] for r in records] == ["approval_mode_denied_by_policy"]
        assert [r.getMessage() for r in caplog.records if "not running" in r.getMessage()] == [
            "the event loop of a requested-auto claude session is not running; the policy "
            "denial is recorded and Crew killed its root process if it was still running; "
            "its process group could not be vouched for"
        ]

        loop.run_until_complete(asyncio.sleep(0))
        stop = client._claude_policy_stop_task
        assert stop is not None
        assert loop.run_until_complete(stop) is True
        assert [pid for pid, _sig in signals] == [process.pid]
        assert [r["outcome"] for r in records] == ["approval_mode_denied_by_policy"]
    finally:
        loop.close()


@pytest.mark.parametrize(
    ("vouched", "windows", "group_signalled"),
    [(True, False, True), (False, False, False), (True, True, False)],
    ids=["posix-vouched", "posix-not-vouched", "windows"],
)
def test_a_loopless_kill_signals_the_root_group_only_when_its_identity_vouches_for_it(
    tmp_path, monkeypatch, vouched, windows, group_signalled
):
    """With no running owner loop the hook kills the root's process group only when
    ``process_identity.isolated_group_of`` vouches for it with the captured start
    identity, then the root through its process object. Without that vouch, and on
    Windows, only the root process is killed."""
    from kiro_crew import platform_compat, process_identity
    from kiro_crew.acp import client_claude_mode as mode_mod

    _denial_records(monkeypatch)
    process = mock.MagicMock(returncode=None)
    (process.pid,) = unallocatable_pids(1)
    asked: list[tuple[int, str | None]] = []
    groups: list[tuple[int, int]] = []

    def _isolated_group_of(pid, start_id):
        asked.append((pid, start_id))
        return pid if vouched else None

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(process_identity, "isolated_group_of", _isolated_group_of)
    monkeypatch.setattr(
        platform_compat,
        "kill_process_group",
        lambda group, sig: groups.append((group, sig)) or True,
    )
    closed = asyncio.new_event_loop()
    closed.close()
    client = _approving_client_on(
        tmp_path, monkeypatch, closed, process, start_time="captured-start"
    )

    mode_mod._on_claude_trust_denied(frozenset({"trust"}))

    assert asked == ([] if windows else [(process.pid, "captured-start")])
    assert groups == ([(process.pid, platform_compat.SIGKILL)] if group_signalled else [])
    process.kill.assert_called_once_with()
    assert client._claude_policy_deny_due is True


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc start identities")
def test_a_loopless_kill_reaches_the_adapter_below_a_launcher_shaped_root(tmp_path, monkeypatch):
    """On Crew's default Linux spawn the root is the sandbox launcher, which forks the
    adapter and keeps running in the same process group. A deny that finds the owner
    loop closed kills the vouched process group, so the adapter-shaped grandchild ends
    with the root. The root is spawned here in its own session, as Crew's spawn is, and
    its process object is the one ``kill()`` and ``pid`` are read from."""
    from spawn_test_helpers import (
        LONG_CHILD_WITH_GRANDCHILD,
        await_gone,
        await_pids,
        kill_leftovers,
    )

    from kiro_crew import platform_compat
    from kiro_crew.acp import client_claude_mode as mode_mod

    _denial_records(monkeypatch)
    pidfile = tmp_path / "pids"
    process = subprocess.Popen(
        [sys.executable, "-c", LONG_CHILD_WITH_GRANDCHILD, str(pidfile)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(tmp_path),
        start_new_session=True,
    )
    pids: tuple[int, ...] = ()
    try:
        pids = await_pids(pidfile)
        root, adapter = pids
        assert root == process.pid
        start_time = platform_compat.get_process_start_id(root)
        assert start_time is not None
        closed = asyncio.new_event_loop()
        closed.close()
        client = _approving_client_on(tmp_path, monkeypatch, closed, process, start_time=start_time)

        hook = threading.Thread(
            target=mode_mod._on_claude_trust_denied, args=(frozenset({"trust"}),)
        )
        hook.start()
        hook.join(FALLBACK_TIMEOUT_SECS)
        assert not hook.is_alive()

        assert await_gone(adapter), f"the adapter-shaped grandchild {adapter} still runs"
        assert await_gone(root), f"the launcher-shaped root {root} still runs"
        assert client._claude_policy_deny_due is True
    finally:
        kill_leftovers(pids)
        process.kill()
        process.wait(FALLBACK_TIMEOUT_SECS)


def test_the_denial_record_marker_is_read_and_set_under_one_lock():
    """The deny hook's thread and the client loop cannot both claim one process's record."""
    from kiro_crew.acp import client_claude_mode as mode_mod

    lock = mode_mod._policy_denial_record_lock

    class _Client:
        _marker: object = None

        @property
        def _claude_policy_denial_recorded_for(self) -> object:
            assert lock.locked(), "the marker was read outside the record lock"
            return self._marker

        @_claude_policy_denial_recorded_for.setter
        def _claude_policy_denial_recorded_for(self, value: object) -> None:
            assert lock.locked(), "the marker was set outside the record lock"
            self._marker = value

    client = _Client()
    first, replacement = object(), object()

    assert mode_mod._record_policy_denial_once(client, first) is True
    assert mode_mod._record_policy_denial_once(client, first) is False
    assert mode_mod._record_policy_denial_once(client, replacement) is True
    assert not lock.locked()


def _settled_requested_auto(tmp_path, monkeypatch, *, permits_trust: bool, confirmed: str):
    """A settled requested-``auto`` client confirmed in *confirmed*, under a ceiling that
    permits ``trust`` or not, whose stops run the client's own kill on a mock process."""
    from kiro_crew import approval_mode_policy

    monkeypatch.setattr(
        approval_mode_policy,
        "session_mode_permitted",
        lambda mode: mode != "trust" or permits_trust,
    )
    _denial_records(monkeypatch)
    client = _client(tmp_path)
    process = mock.MagicMock(returncode=None)
    process.stdin = process.stdout = process.stderr = None
    signals = _main_kill_rig(monkeypatch, process)
    client._process = process
    client._session_id = "s-1"
    client._track_claude_starting_mode({"modes": _modes(confirmed)})
    client._claude_mode_settling = False
    return client, process, signals


def _report_frame(mode: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update", params={"sessionId": "s-1", "update": _mode_report(mode)}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permits_trust", "withdrawn", "excluded", "stops"),
    [
        (True, False, False, False),
        (True, True, False, True),
        (False, False, False, True),
        (True, False, True, True),
    ],
    ids=["permitted", "withdrawn", "denied", "excluded"],
)
async def test_a_settled_plan_cycle_back_to_auto_stops_only_an_auto_the_session_may_not_hold(
    tmp_path, monkeypatch, permits_trust, withdrawn, excluded, stops
):
    """A settled requested-``auto`` session reports ``plan`` and then ``auto``, as an
    ``EnterPlanMode`` cycle ending in an approved plan does. In a governed session under
    a ceiling that permits ``trust`` the ``auto`` is the mode it requested and may hold,
    so no stop is scheduled and the process keeps running. An ``auto`` Crew withdrew,
    one under a ceiling that does not permit ``trust``, and one in a session that left a
    foreign ``settings.local.json`` out (which cannot keep ``auto`` and whose unasked
    calls get no SEL row) are stopped through the captured teardown."""
    client, process, signals = _settled_requested_auto(
        tmp_path, monkeypatch, permits_trust=permits_trust, confirmed="auto"
    )
    client._claude_auto_withdrawn = withdrawn
    client._claude_settings_authored = not excluded
    client._claude_local_settings_excluded = excluded
    assert client._claude_session_excludes_local() is excluded

    assert client._note_claude_mode_report(_report_frame("plan")) is None
    assert client._claude_confirmed_mode == "plan"
    stop = client._note_claude_mode_report(_report_frame("auto"))

    assert client._claude_confirmed_mode == "auto"
    assert client._claude_mode_restore_due is (withdrawn or excluded)
    if not stops:
        assert stop is None
        assert getattr(client, "_claude_policy_stop_task", None) is None
        assert signals == []
        process.kill.assert_not_called()
        return
    assert stop is not None and stop is client._claude_policy_stop_task
    assert await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS) is True
    assert [pid for pid, _sig in signals] == [process.pid]
    process.kill.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", ["acceptEdits", "bypassPermissions"])
async def test_a_settled_report_of_a_mode_never_requested_stops_even_where_auto_is_permitted(
    tmp_path, monkeypatch, reported
):
    """``acceptEdits`` and ``bypassPermissions`` approve calls on their own and were never
    requested, so a settled report of either stops the process even under a ceiling
    that permits ``trust``: an agent-started turn would otherwise run tools in it."""
    client, process, signals = _settled_requested_auto(
        tmp_path, monkeypatch, permits_trust=True, confirmed="auto"
    )

    stop = client._note_claude_mode_report(_report_frame(reported))

    assert stop is not None
    assert await asyncio.wait_for(stop, FALLBACK_TIMEOUT_SECS) is True
    assert [pid for pid, _sig in signals] == [process.pid]
    process.kill.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("move", ["answered", "refused"])
@pytest.mark.parametrize("failure", ["raises", "cancelled"])
async def test_an_excluded_session_whose_settled_stop_fails_is_moved_back_before_the_next_prompt(
    tmp_path, monkeypatch, failure, move
):
    """A session that left a foreign ``settings.local.json`` out cannot keep a settled
    ``auto``. When the stop scheduled for that report raises or is cancelled, the report
    has still marked the restore due, so the next prompt's restore sends ``set_mode``
    ``default`` and ends confirmed in ``default``; a refused move stops the process."""
    from kiro_crew.acp import client_claude_mode as mode_mod
    from kiro_crew.acp.transport_errors import AcpError

    client, process, signals = _settled_requested_auto(
        tmp_path, monkeypatch, permits_trust=True, confirmed="auto"
    )
    client._claude_settings_authored = False
    client._claude_local_settings_excluded = True
    assert client._claude_session_excludes_local() is True
    monkeypatch.setattr(
        mode_mod, "_claude_auto_verdict_is_final", mock.AsyncMock(return_value=True)
    )
    stops: list[object] = []

    async def _stop_session(**captured) -> None:
        stops.append(captured.get("process"))
        if len(stops) == 1:
            if failure == "cancelled":
                raise asyncio.CancelledError
            raise RuntimeError("teardown failed")

    client._claude_stop_session = _stop_session
    sent: list[str] = []

    async def _set_mode(_session_id, mode_id) -> None:
        sent.append(mode_id)
        if move == "refused":
            raise AcpError("set mode refused")

    monkeypatch.setattr(client, "_claude_set_mode", _set_mode)

    assert client._note_claude_mode_report(_report_frame("plan")) is None
    stop = client._note_claude_mode_report(_report_frame("auto"))
    assert stop is not None
    await asyncio.wait([stop], timeout=FALLBACK_TIMEOUT_SECS)
    assert stop.done()
    assert stops == [process]
    assert client._claude_confirmed_mode == "auto"
    assert client._claude_mode_restore_due is True

    if move == "answered":
        await client._restore_claude_asking_mode_if_due()
        assert client._claude_confirmed_mode == "default"
        assert stops == [process]
    else:
        with pytest.raises(AcpError, match="session was stopped"):
            await client._restore_claude_asking_mode_if_due()
        assert stops == [process, process]
    assert sent == ["default"]
    assert signals == []


@pytest.mark.asyncio
async def test_the_idle_reader_dispatches_an_agent_turn_after_a_permitted_plan_cycle(
    tmp_path, monkeypatch
):
    """Through the real idle reader: a settled requested-``auto`` session under a ceiling
    that permits ``trust`` reads ``plan``, then ``auto``, then an agent-started turn
    frame. The turn is dispatched, nothing is stopped and no mode request is sent."""
    client, process, signals = _settled_requested_auto(
        tmp_path, monkeypatch, permits_trust=True, confirmed="auto"
    )
    turns: list[object] = []
    client._install_idle_reader()
    reader = asyncio.StreamReader()
    process.stdout = reader
    client.on_agent_turn = turns.append
    monkeypatch.setattr(
        client,
        "_send_request",
        mock.AsyncMock(side_effect=AssertionError("a permitted report sends no mode request")),
    )
    turn_frame = {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": "s-1",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "starting a tool"},
            },
        },
    }
    frames = [
        {"jsonrpc": "2.0", "method": "session/update", "params": _report_frame(mode).params}
        for mode in ("plan", "auto")
    ] + [turn_frame]

    client._maybe_start_idle_reader()
    try:
        for frame in frames:
            reader.feed_data((json.dumps(frame) + "\n").encode())
        await async_wait_until(
            lambda: bool(turns) or getattr(client, "_claude_policy_stop_task", None) is not None,
            describe=lambda: {"turns": len(turns), "mode": client._claude_confirmed_mode},
        )
    finally:
        client._cancel_idle_reader()

    assert turns == [client]
    assert getattr(client, "_claude_policy_stop_task", None) is None
    assert client._claude_confirmed_mode == "auto"
    assert signals == []
    process.kill.assert_not_called()


def _tool_frame(update: str, call_id: str, **fields) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "s-1",
            "update": {"sessionUpdate": update, "toolCallId": call_id, **fields},
        },
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_live_requested_auto_registry")
async def test_a_policy_stop_on_the_send_message_path_settles_only_the_turn_in_flight(
    tmp_path, monkeypatch
):
    """``send_message`` reads each turn through ``_read_prompt_response``. A call an
    earlier turn observed and recorded belongs to that turn, so a policy stop in the next
    turn writes no ``interrupted_by_policy`` row for it; the call the turn in flight left
    open gets one."""
    rows, _mode_changes = _sel(monkeypatch)
    ceiling = _Ceiling(monkeypatch, permits_trust=True)
    client = _client(tmp_path)
    _watch_live_client(client, "auto")
    _sent, killed = _harness(client, monkeypatch)

    async def _first_turn(req_id, timeout):
        yield "update", _tool_frame("tool_call", "tc-turn1", title="Read", kind="read")
        yield "update", _tool_frame(
            "tool_call_update",
            "tc-turn1",
            status="completed",
            content=[{"content": {"type": "text", "text": "ok"}}],
        )
        yield "complete", JsonRpcMessage(id=req_id, result={"stopReason": "end_turn"})

    async def _second_turn(req_id, timeout):
        yield "update", _tool_frame("tool_call", "tc-turn2", title="Bash", kind="execute")
        ceiling.permits_trust = False
        await _run_claude_trust_deny()
        await async_wait_until(lambda: killed, describe=lambda: killed)
        await asyncio.wait_for(client._claude_policy_stop_task, FALLBACK_TIMEOUT_SECS)
        yield "complete", JsonRpcMessage(id=req_id, result={"stopReason": "end_turn"})

    monkeypatch.setattr(client, "_prompt_loop", _first_turn)
    await client._read_prompt_response(1, 5.0)
    assert [(row["request_id"], row["outcome"]) for row in rows] == [("tc-turn1", "auto_approved")]

    monkeypatch.setattr(client, "_prompt_loop", _second_turn)
    await client._read_prompt_response(2, 5.0)

    assert killed == [True]
    interrupted = rows[1:]
    assert [(row["request_id"], row["outcome"]) for row in interrupted] == [
        ("tc-turn2", "interrupted_by_policy")
    ]
    assert interrupted[0]["metadata"]["decided_by"] == "claude_unattributed"
