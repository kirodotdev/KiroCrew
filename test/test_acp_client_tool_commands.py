"""A shell command the harness ran ends with the harness behind ``AcpClient`` too.

A harness can run each shell command in a session of its own (pi, opencode and
deepseek spawn them ``detached``), so when the harness dies, or a stop SIGKILLs
its group, no group signal reaches the command and it keeps running. These tests
drive a real ``AcpClient`` over the same stand-in engine as the runtime's tests
(``test_acp_runtime_tool_commands``): the engine starts such a command and
announces it on its stdout as a ``tool_call`` frame, and an "MCP server" child of
the engine detaches a runner of its own, which must be left alone.
"""

from __future__ import annotations

import os
import secrets
import signal
import sys
from unittest.mock import AsyncMock

import pytest
from test_acp_runtime_tool_commands import (
    _group_running,
    _kill_group,
    _needs_pidfd,
    _reap_instance,
    _reap_session,
    _session_groups,
    _session_running,
    _start_engine,
)

from kiro_crew import platform_compat
from kiro_crew.acp import tool_commands
from kiro_crew.acp.client import AcpClient, AcpProcessDied
from kiro_crew.agent_sdk.backends import ACP_BACKEND_OPENCODE
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [
    pytest.mark.skipif(
        sys.platform != "linux", reason="the group vouch reads /proc environ, Linux only"
    ),
    # The runtime's tests share this group: one worker cold-starts these trees.
    pytest.mark.xdist_group(name="acp_runtime_tool_commands"),
]


@pytest.fixture
def _quick(monkeypatch):
    monkeypatch.setattr(tool_commands, "_FOLLOW_UPS_SECS", (0.0,))  # flake-ok: no wait bound


def _client(tmp_path, proc, instance: str) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    client._process = proc
    client._pid = proc.pid
    client._start_time = platform_compat.get_process_start_id(proc.pid)
    client._process_instance = instance
    client._child_pids = {}
    return client


async def _read_until_recorded(client: AcpClient, cmd: int) -> None:
    """Read the engine's frames until the tool frame has recorded *cmd*."""

    async def frame_read() -> bool:
        await client._read_message(timeout=0.2)  # flake-ok: one read; the wait bounds it
        return set(getattr(client, "_tool_commands", {})) == {cmd}

    await async_wait_until(frame_read)
    # The command's own job group exists before anything ends it.
    await async_wait_until(lambda: len(_session_groups(cmd)) >= 2, off_loop=True)


async def _read_until_dead(client: AcpClient) -> None:
    async def died() -> bool:
        try:
            await client._read_message(timeout=0.2)  # flake-ok: one read; the wait bounds it
        except AcpProcessDied:
            return True
        return False

    await async_wait_until(died)


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_dead_harness_shell_command_is_ended_and_a_detached_runner_kept(tmp_path):
    instance = secrets.token_hex(8)
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    try:
        client = _client(tmp_path, proc, instance)
        await _read_until_recorded(client, cmd)

        # The harness dies from outside, as an OOM kill ends it; the reader sees it.
        os.kill(proc.pid, signal.SIGKILL)
        await _read_until_dead(client)
        assert not _session_running(cmd)
        assert _group_running(runner)
    finally:
        _reap_instance(instance)
        _reap_session(cmd)
        _kill_group(proc.pid)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_stop_after_the_harness_died_ends_its_command(tmp_path):
    """The stop can come before any read saw the death: the stop ends the command."""
    instance = secrets.token_hex(8)
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    try:
        client = _client(tmp_path, proc, instance)
        await _read_until_recorded(client, cmd)
        os.kill(proc.pid, signal.SIGKILL)
        await finished(proc.wait(), "the engine reap")
        assert _session_running(cmd)

        await finished(client.shutdown(), "the shutdown")
        assert not _session_running(cmd)
        assert _group_running(runner)
        assert cmd not in client._unreaped_pids
        assert client._tool_commands == {}
    finally:
        _reap_instance(instance)
        _reap_session(cmd)
        _kill_group(proc.pid)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_respawn_ends_a_dead_harness_command_without_reading_eof(tmp_path, monkeypatch):
    instance = secrets.token_hex(8)
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    try:
        client = _client(tmp_path, proc, instance)
        await _read_until_recorded(client, cmd)
        os.kill(proc.pid, signal.SIGKILL)
        await finished(proc.wait(), "the engine reap")
        assert _session_running(cmd)

        async def spawn() -> None:
            # Cleanup must finish before a replacement can start its own work.
            assert client._process is None
            assert not _session_running(cmd)

        spawn_mock = AsyncMock(side_effect=spawn)
        monkeypatch.setattr(client, "_spawn", spawn_mock)
        monkeypatch.setattr(client, "_initialize_session", AsyncMock())
        monkeypatch.setattr(client, "_snapshot_process_tree", AsyncMock())

        await finished(client.ensure_ready(), "the respawn")
        spawn_mock.assert_awaited_once()
        assert not _session_running(cmd)
        assert _group_running(runner)
        assert cmd not in client._unreaped_pids
        assert client._tool_commands == {}
    finally:
        _reap_instance(instance)
        _reap_session(cmd)
        _kill_group(proc.pid)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_command_the_stop_could_not_end_is_a_survivor(tmp_path, monkeypatch):
    """A recorded command still running after the stop is kept for the next close retry."""
    instance = secrets.token_hex(8)
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    try:
        client = _client(tmp_path, proc, instance)
        await _read_until_recorded(client, cmd)
        os.kill(proc.pid, signal.SIGKILL)
        await finished(proc.wait(), "the engine reap")
        # The vouch is unavailable on this host: nothing is signalled.
        monkeypatch.setattr(tool_commands, "group_vouching_available", lambda: False)

        await finished(client.shutdown(), "the shutdown")
        assert _session_running(cmd)
        assert cmd in client._unreaped_pids
        assert not client.process_tree_confirmed_dead
        assert client._tool_commands == {}
    finally:
        _reap_instance(instance)
        _reap_session(cmd)
        _kill_group(proc.pid)
        await finished(proc.wait(), "the engine reap")
