"""Which of a Bot's running workers still run on the agent file as it was before a save.

A worker starts the MCP servers its Bot's file names when its session starts, so a save
reaches a running one only when that session ends. ``crewmate_worker_reload`` ends an idle
one at once and a busy one when its turn ends. This module says who is left after that, so
a route that removed a server does not answer that it has stopped while a worker runs it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any, Final

#: How long a save's answer waits for the idle workers to be reloaded.
RELOAD_WAIT_SECS: Final = 20.0


def running_workers(state: Any, member_id: str) -> dict[str, Any]:
    """``{session key: its provider}`` of the Bot's workers that run or are starting now.

    Known from memory alone (``members.crewmate_worker_member_id``), whether or not the
    worker has a chat. A session still starting has no provider yet: ``None``.
    """
    from kiro_crew.members import crewmate_worker_member_id

    sessions = getattr(state, "sessions", None)
    if sessions is None or not member_id:
        return {}
    return {
        key: sessions.get_provider(key)
        for key in sessions.session_keys()
        if crewmate_worker_member_id(key) == member_id
    }


async def end_chatless(state: Any, member_id: str) -> None:
    """End the Bot's workers that no chat shows: an idle one now, a busy one at its turn end.

    Its conversation is kept, and its next turn starts on the file as it is then.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key

    running = running_workers(state, member_id)
    if not running:
        return
    fold = state.sessions._fold_key
    shown = {fold(effective_session_key(slot)) for slot in list(state._slots.values())}
    if chatless := [key for key in running if key not in shown]:
        await state.sessions.reset_after_turns(chatless)


async def still_on_old_file(
    state: Any, held: dict[str, Any], reload: "asyncio.Task[Any] | None"
) -> int:
    """How many of the workers in *held* still run once *reload* is done, or its wait is over.

    *held* is :func:`running_workers` as it was when the save landed. A worker is counted
    until the very session it held then is gone, so one whose reload failed is counted too.
    """
    if reload is not None:
        await asyncio.wait({reload}, timeout=RELOAD_WAIT_SECS)
    if not held:
        return 0
    left = state.sessions.session_keys()
    return sum(
        1
        for key, provider in held.items()
        if key in left and (provider is None or state.sessions.get_provider(key) is provider)
    )


def all_ended(workers: Iterable[Any]) -> bool:
    """Whether every one of these workers' providers is known to have ended, its MCP servers too.

    A session leaves the registry before its processes are stopped, so this asks its
    agent process whether the whole tree was seen dead. Any other answer is "it may still
    run": a stop that is under way or failed, a worker that was still starting, or a
    process that other sessions use too.
    """
    return all(
        getattr(getattr(provider, "_client", None), "process_tree_confirmed_dead", False) is True
        for provider in workers
    )
