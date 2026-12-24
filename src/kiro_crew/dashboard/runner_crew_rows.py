"""The rows that show, on this computer, the sessions a runner chat opened.

A runner chat's Kiro Crew runs in its lease on the runner
(:mod:`kiro_crew.connected_servers.runner_crew`). While it serves, this gateway keeps
one ``runner`` instance row for it, named after the chat and connected, so the
sidebar lists its sessions and opens them like any other crew's. Nobody adds or
edits these rows: they come with the chat, sleep when its runner does, and go when
its lease ends. Off when instances are off; the chat's tools run on the runner
either way.

A chat with a board or sessions it opened here keeps its tools here instead
(:meth:`RunnerCrewRows.keeps`), and has no row.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.connected_servers import runner_crew
from kiro_crew.connected_servers import session_host_contract as contract

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The refresh frame that makes open dashboards read the instance list again.
REFRESH_KIND = "instances"
_ENDED = ("ended", "failed")
#: The value of a choice row's ``tools``: the chat's tools are on its runner for good.
ON_RUNNER = "runner"


class RunnerCrewRows:
    """Keeps the ``runner`` rows of one gateway in step with its chats' leases."""

    def __init__(self, state: DashboardState) -> None:
        self.state = state
        self._lock = asyncio.Lock()
        #: Lease refs with a pass queued, so frames that repeat add none.
        self._queued: set[str] = set()

    def install(self) -> None:
        runner_crew.install(self.about, self.serving, self.keeps, self.rules)

    # -- what a chat says about itself --------------------------------------------------
    def _slot(self, session_key: str) -> Any:
        from kiro_crew.dashboard.chat_utils import effective_session_key

        for slot in list(self.state._slots.values()):
            if effective_session_key(slot) == session_key:
                return slot
        return None

    def about(self, session_key: str) -> Optional[dict[str, Any]]:
        """Its title, agent, approval mode and YOLO; ``None`` for a session with no chat here."""
        from kiro_crew.dashboard.approval_inheritance import held_posture
        from kiro_crew.dashboard.runner_approvals import yolo_seconds

        slot = self._slot(session_key)
        if slot is None:
            return None
        return {
            "title": slot.display_title or "",
            "agent": slot.agent or "",
            "mode": held_posture(slot),
            contract.CREW_YOLO: yolo_seconds(self.state, slot),
        }

    async def rules(self, session_key: str) -> Optional[dict[str, Any]]:
        """What its agent may do, when the runner can decide for it (``runner_chat_rules``)."""
        from kiro_crew.dashboard.runner_chat_rules import chat_rules

        slot, provider = self._slot(session_key), self.state.sessions.get_provider(session_key)
        if slot is None or provider is None:
            return None
        return await chat_rules(slot, provider, session_key)

    async def keeps(self, session_key: str, server_id: str, lease_id: str) -> bool:
        """Whether the chat's tools stay here, asked as each of its runtimes starts.

        Once they are on the runner they stay there, whatever the chat has done on
        this computer since.
        """
        from kiro_crew.session_environment import _choices

        slot = self._slot(session_key)
        if slot is None:
            return False
        choices = _choices()
        placement = await asyncio.to_thread(choices.placement, session_key)
        if placement.get("tools") == ON_RUNNER:
            return False
        try:
            here = await self._has_records(slot)
        except Exception:
            # Unread is not empty. Nothing is recorded, so the next start asks again.
            logger.warning("could not tell where %s keeps its board", slot.key, exc_info=True)
            here = True
        if here:
            await self.drop(runner_crew.lease_ref(server_id, lease_id))
        else:
            await asyncio.to_thread(choices.note, session_key, "tools", ON_RUNNER)
        return here

    async def _has_records(self, slot: Any) -> bool:
        """Whether this computer holds the chat's board, a session it opened, or the
        chat that opened it, which has the board it reports to."""
        from kiro_crew import work_ledger
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log import session_tree_projection as tree

        if slot._created_by or any(
            other._created_by == slot.key for other in list(self.state._slots.values())
        ):
            return True
        if await asyncio.to_thread(work_ledger.read_conductor, slot.key, strict=True) is not None:
            return True
        if not crew_log_emit.enabled():
            return False
        await asyncio.to_thread(tree.projection().ensure_seeded)
        return bool(tree.created_children(slot.key))

    async def drop(self, ref: str) -> None:
        """Remove the row of a Kiro Crew on the runner that no chat uses."""
        if getattr(self.state, "instances_manager", None) is None:
            return
        reg = self.state.instances_registry
        async with self._lock:
            row = next(
                (r for r in await asyncio.to_thread(reg.list) if r.runner_lease == ref), None
            )
            if row is None:
                return
            await self.state.instances_manager.disconnect(row.id)
            await asyncio.to_thread(reg.remove, row.id)
        self.state.push_refresh(REFRESH_KIND)

    # -- its row ------------------------------------------------------------------------
    def serving(self, session_key: str, server_id: str, lease_id: str) -> None:
        """The chat's own Kiro Crew answers: show it. Called on every state frame."""
        if getattr(self.state, "instances_manager", None) is None:
            return
        ref = runner_crew.lease_ref(server_id, lease_id)
        if ref in self._queued:
            return
        slot = self._slot(session_key)
        self._queued.add(ref)
        self._keep(self._show(ref, (slot.display_title if slot is not None else "") or ""))

    def _keep(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self.state._background_tasks.add(task)
        task.add_done_callback(self.state._background_tasks.discard)

    async def _show(self, ref: str, title: str) -> None:
        from kiro_crew.instances.registry import (
            INSTANCE_NAME_MAX,
            RUNNER_METHOD,
            InstanceDisabledError,
            InstancesError,
        )
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState

        reg, manager = self.state.instances_registry, self.state.instances_manager
        name = title.strip()[:INSTANCE_NAME_MAX]
        try:
            async with self._lock:
                rows = await asyncio.to_thread(reg.list)
                row = next((r for r in rows if r.runner_lease == ref), None)
                changed, added = False, row is None
                if row is None:
                    lease = ref.partition("/")[2]
                    new = await asyncio.to_thread(
                        reg.add,
                        name=name or lease,
                        connection_method=RUNNER_METHOD,
                        runner_lease=ref,
                        instance_id=_row_id(ref),
                    )
                    # Shown until the person disconnects it, also when this first
                    # connect fails.
                    row = await asyncio.to_thread(reg.update, new.id, was_connected=True)
                    changed = True
                elif name and row.name != name:
                    row = await asyncio.to_thread(reg.update, row.id, name=name)
                    changed = True
                assert row is not None
                now = manager.status(row.id)
                up = now is not None and now.state in (
                    TunnelState.CONNECTED,
                    TunnelState.CONNECTING,
                )
                if row.was_connected and not row.disabled and not up:
                    await manager.connect(row.id, only_if_intended=True)
                    changed = True
            if changed:
                self.state.push_refresh(REFRESH_KIND)
            if added:
                # A new lease is when an older one of the same chat has ended.
                await self._drop_ended()
        except (InstanceDisabledError, KeyError):
            pass
        except InstancesError as exc:
            logger.warning("could not list a runner chat's sessions: %s", exc)
        finally:
            self._queued.discard(ref)

    async def revive(self) -> None:
        """At startup: drop the rows whose lease ended, connect those on a runner now.

        A sleeping runner's row stays as it is. Its chat's next message brings the
        runner back, and :meth:`serving` then connects the row.
        """
        for ref in await self._drop_ended():
            if ref not in self._queued:
                self._queued.add(ref)
                await self._show(ref, "")

    async def _drop_ended(self) -> list[str]:
        """Remove the rows whose lease ended; the refs of those on a runner now."""
        from kiro_crew.instances.registry import RUNNER_METHOD

        reg = self.state.instances_registry
        rows = await asyncio.to_thread(reg.list)
        gone, active = False, []
        for row in (r for r in rows if r.connection_method == RUNNER_METHOD):
            state = await _lease_state(row.runner_lease)
            if state in _ENDED:
                await self.state.instances_manager.disconnect(row.id)
                await asyncio.to_thread(reg.remove, row.id)
                gone = True
            elif state == "active":
                active.append(row.runner_lease)
        if gone:
            self.state.push_refresh(REFRESH_KIND)
        return active


def _row_id(ref: str) -> str:
    """The row's id, the same for the same lease, so its sidebar state survives."""
    import hashlib

    return "runner-" + hashlib.sha256(ref.encode("utf-8")).hexdigest()[:16]


async def _lease_state(ref: str) -> str:
    """The lease's state on its server; ``""`` when the server cannot be asked."""
    from kiro_crew.connected_servers import pool_client, store
    from kiro_crew.connected_servers.client import ServerRefused

    server_id, _, lease_id = ref.partition("/")
    row = await asyncio.to_thread(store.server, server_id)
    conn = await asyncio.to_thread(store.connection, server_id)
    if row is None or conn is None:
        return ""
    try:
        return str((await pool_client.get_lease(row["url"], conn.token, lease_id)).get("state"))
    except ServerRefused as exc:
        return "ended" if exc.status == 404 else ""


__all__ = ["ON_RUNNER", "REFRESH_KIND", "RunnerCrewRows"]
