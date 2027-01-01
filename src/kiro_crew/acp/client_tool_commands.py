"""``AcpClient``'s half of :mod:`kiro_crew.acp.tool_commands`.

A harness behind ``AcpClient`` can run each shell command in a session of its
own (opencode spawns it ``detached``). While the harness lives, a stop's walk
from the root still finds such a command. Once the harness has died the command
is reparented: no walk finds it and no group signal reaches it, so it keeps
running after the session and beside a respawned turn. The client records the
commands at each tool frame (``client_transport._read_message``) and ends the
ones still running when its reader sees the harness die, or when a stop finds
it dead or had to SIGKILL it.

The record (``_tool_commands``, ``_tool_command_scan``, ``_tool_command_wake``,
``_tool_command_end``) is kept by ``tool_commands``; the helpers below take the
client as a plain argument, so only the bound method reads ``self``.

Instance fields read: ``_pid``, ``_start_time``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.acp import tool_commands

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient


def _root_identity_holds(self: AcpClient) -> bool:
    """Whether the root is PROVEN to still be the process this client spawned."""
    pid = getattr(self, "_pid", None)  # pid-owner-ok: the client reads its own root
    recorded = getattr(self, "_start_time", None)
    if pid is None or recorded is None:
        return False
    return platform_compat.get_process_start_id(pid) == recorded


async def _end(client: AcpClient, process: Any) -> None:
    # getattr: a stand-in process in a test may carry no pid, and so no record.
    pid = getattr(process, "pid", None)
    if pid is not None:
        await tool_commands.end_tool_commands(client, pid, getattr(client, "_process_instance", ""))


async def end_after_death(client: AcpClient, process: Any) -> None:
    """End the recorded commands once the reader has seen *process* exit."""
    if process is not None and process is getattr(client, "_process", None):
        await _end(client, process)


async def end_after_stop(client: AcpClient, process: Any, died_first: bool) -> None:
    """End the recorded commands of *process* after a stop, unless it exited cleanly.

    A harness that died before the stop, or that the stop had to SIGKILL, ran no
    cleanup, so its commands are ended here. One that exited on its own or on
    the SIGTERM ended its own, so the record is only dropped. What could not be
    ended stays in the record for ``_reset_state`` to keep as a survivor. A
    *process* other than this client's current one has no record here.
    """
    if process is None or process is not getattr(client, "_process", None):
        return
    clean_exit = process.returncode in (0, -platform_compat.SIGTERM)
    if died_first or not clean_exit:
        await _end(client, process)
    else:
        await tool_commands.drop_tool_commands(client)


def retire(client: AcpClient) -> list[int]:
    """Forget the record with the process, returning the commands still running.

    Synchronous for ``_reset_state``: the scan is cancelled, not awaited, and
    finds no root to read once it runs.
    """
    # getattr: clients built without ``__init__`` in tests carry no record.
    scan = getattr(client, "_tool_command_scan", None)
    if scan is not None and not scan.done():
        scan.cancel()
    left = tool_commands._still_running(getattr(client, "_tool_commands", {}))
    client._tool_commands = {}
    return sorted(left)
