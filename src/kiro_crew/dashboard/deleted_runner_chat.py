"""A permanently deleted chat gives back the runner it borrowed from a server pool.

:func:`end_lease_of` runs in the delete's teardown, after the transcript is gone. It
ends the chat's workspace lease, and with it the folder on the runner, only when
nothing else can be using that lease:

* another chat's row names it, or a copy of its sandbox is still to be made from it;
* a sub-agent the chat started has not ended;
* the chat's own Kiro Crew on the runner has sessions of its own, or cannot be asked.

A lease left alone ends by the pool's idle, hold and snapshot limits. A shared
folder's lease is its folder's and never ended here.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Callable

from kiro_crew.connected_servers import runner_crew
from kiro_crew.connected_servers.hosted_sessions import SLOT_PREFIX

if TYPE_CHECKING:
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)


async def end_lease_of(
    state: "DashboardState", is_deleted: Callable[[str], bool], in_use: Callable[[str], bool]
) -> None:
    """Start ending the lease of the deleted chat. Never raises.

    ``is_deleted`` tells the deleted conversation's session keys, and ``in_use`` one a
    live chat holds again.
    """
    from kiro_crew.session_environment import _choices

    try:
        choices = _choices()
        keys = [k for k in await asyncio.to_thread(choices.pool_chats) if is_deleted(k)]
    except Exception:  # noqa: BLE001 -- the chat is gone; the pool's limits end the lease
        logger.warning("could not read a deleted chat's runner lease", exc_info=True)
        return
    for session_key in keys:
        # In the background: a server that is slow to answer does not hold up the delete.
        task = asyncio.ensure_future(_end(state, choices, session_key, in_use))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)


async def _end(
    state: "DashboardState",
    choices: "SessionEnvironmentChoices",
    session_key: str,
    in_use: Callable[[str], bool],
) -> None:
    from kiro_crew.connected_servers import pool_client, store
    from kiro_crew.connected_servers.client import ServerRefused
    from kiro_crew.dashboard.runner_crew_rows import ON_RUNNER, RunnerCrewRows

    try:
        held = await asyncio.to_thread(choices.sole_lease, session_key)
        if held is None:
            return
        server_id, lease_id = held
        ref = runner_crew.lease_ref(server_id, lease_id)
        placement = await asyncio.to_thread(choices.placement, session_key)
        if placement.get("tools") == ON_RUNNER and await _has_sessions(state, ref):
            logger.info("Lease %s outlives its deleted chat: sessions may run in it", lease_id)
            return
        row = await asyncio.to_thread(store.server, server_id)
        conn = await asyncio.to_thread(store.connection, server_id)
        if row is None or conn is None or in_use(session_key):
            return
        try:
            await pool_client.end_lease(row["url"], conn.token, lease_id)
        except ServerRefused as exc:
            if exc.status != 404:
                raise
        await asyncio.to_thread(choices.forget_lease, session_key, lease_id)
        await RunnerCrewRows(state).drop(ref)
    except Exception:  # noqa: BLE001 -- the chat is gone; the pool's limits end the lease
        logger.warning("could not end a deleted chat's runner lease", exc_info=True)


async def _has_sessions(state: "DashboardState", ref: str) -> bool:
    """Whether the lease's own Kiro Crew has, or may have, a session besides the chat."""
    from kiro_crew.dashboard.handlers_instances_peer import PeerSlotsUnavailable, read_peer_slots

    if getattr(state, "instances_manager", None) is None:
        # With no row to list them by, its sessions are known to nobody here.
        return True
    rows = await asyncio.to_thread(state.instances_registry.list)
    row = next((r for r in rows if r.runner_lease == ref), None)
    if row is None:
        # A row comes with the chat's Kiro Crew: this lease never had one.
        return False
    try:
        found = await read_peer_slots(state, row.id)
    except PeerSlotsUnavailable:
        return True
    return any(not str(slot.get("key") or "").startswith(SLOT_PREFIX) for slot in found.rows)


__all__ = ["end_lease_of"]
