"""Ending a force-ended run's own command on an engine other sessions share.

The run's session closes and the engine stays, so ``run_kill`` sends the engine no signal.
What the run's command left running is ended here, by the process tree read before the
reset. Fabric-only: ``run_kill`` imports it inside its switch-on branches.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import session_tool_tree_fabric as tool_tree
from kiro_crew.runtime_ownership import table

if TYPE_CHECKING:
    from kiro_crew.process_identity import ProcessHandle

logger = logging.getLogger("kiro_crew.cron")

#: Bounds the walk of one engine's processes, and ending a tree (3 s of grace inside it).
_WALK_SECS = 10.0

#: Engine pid -> the run's command there, by process identity, leaf first.
RunningCommands = dict[int, "list[tool_tree.Identity]"]


async def read_commands(
    pairs: list[tuple[Any, ProcessHandle]], session_key: str
) -> RunningCommands:
    """The process trees of the commands *session_key*'s run has in flight on shared engines.

    Read before the reset, which ends the calls that name them. Such an engine takes no new
    session from here on: a process the run detached is in no tree and ends only with the
    engine, so the engine must end once its present sessions leave. Never raises.
    """
    found: RunningCommands = {}
    for session, _handle in pairs:
        try:
            calls = tool_tree.shell_calls(getattr(session, "provider", None))
            if calls is None or not table().lease_keys_on_pid(calls.runtime_pid) - {session_key}:
                continue
            table().close_to_joins(calls.runtime_pid)
            tree = await asyncio.wait_for(asyncio.to_thread(tool_tree.capture, calls), _WALK_SECS)
        except Exception:  # noqa: BLE001 - the reset must still run
            logger.warning("could not read the running command of %s", session_key, exc_info=True)
            continue
        if tree:
            found.setdefault(calls.runtime_pid, []).extend(tree)
    return found


async def end_commands(commands: RunningCommands) -> str | None:
    """End what the reset left of *commands*; the kill failure, or None. Never raises."""
    left: list[int] = []
    for engine_pid, tree in commands.items():
        try:
            left += await asyncio.wait_for(
                asyncio.to_thread(tool_tree.end, engine_pid, tree), _WALK_SECS
            )
        except Exception:  # noqa: BLE001 - reported below, the run is still recorded
            logger.warning("ending a force-ended run's command failed", exc_info=True)
            left += [pid for pid, _start in tree]
    if not left:
        return None
    return f"the run's command is still running (pid {', '.join(map(str, left))})"
