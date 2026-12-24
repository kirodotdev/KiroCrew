"""A chat's Trust and YOLO reach the runner it works on, as they are now.

A runner chat's own Kiro Crew decides its tools in the lease
(:mod:`kiro_crew.connected_servers.runner_crew`), so it holds the approval mode the
chat has on this computer. Every prompt says that mode (:meth:`RunnerCrewRows.about`).
:class:`RunnerApprovals` says it between prompts too: a person who turns Trust or YOLO
off has it end on the runner at once, not with their next message.

A YOLO goes over as the time it has left, so it ends there on time with this computer
off. A runner that is asleep is not woken: nothing runs in it, and the message that
wakes it says the mode first.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.connected_servers import runner_crew
from kiro_crew.dashboard.runner_crew_rows import ON_RUNNER

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The waits before a runner that could not be reached is told again.
RETRY_SECONDS = (2.0, 10.0, 60.0, 300.0)


def yolo_seconds(state: DashboardState, slot: Any) -> int:
    """What is left of the YOLO that reaches *slot*, the gateway's or its own.

    ``contract.CREW_YOLO``: -1 without an end, 0 for none.
    """
    from kiro_crew.dashboard import chat_yolo, effective_mode
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.safety_override import safety_override

    now = effective_mode.effective_chat_mode(state, slot)
    if now.mode != effective_mode.MODE_YOLO:
        return 0
    if now.yolo_scope == effective_mode.YOLO_GATEWAY:
        return safety_override().remaining_secs()
    return chat_yolo.remaining_secs(effective_session_key(slot))


class RunnerApprovals:
    """Tells the runners of one gateway's chats when an approval mode changed."""

    def __init__(self, state: DashboardState) -> None:
        self.state = state
        self._loop: asyncio.AbstractEventLoop | None = None
        #: Counts the changes: an older one's retries stop when a newer one begins.
        self._change = 0

    def install(self) -> None:
        """Called on the gateway's loop, which the runners are told from."""
        self._loop = asyncio.get_running_loop()
        runner_crew.on_approvals_changed(self.changed)

    def changed(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._begin)

    def _begin(self) -> None:
        self._change += 1
        self._keep(self._tell_all(self._change))

    def _keep(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self.state._background_tasks.add(task)
        task.add_done_callback(self.state._background_tasks.discard)

    async def _tell_all(self, change: int) -> None:
        from kiro_crew.session_environment import _choices

        # One press can change several chats: they are told once, together.
        await asyncio.sleep(0)
        if change != self._change:
            return
        choices = _choices()

        def on_runners() -> list[tuple[str, str]]:
            rows = [(key, choices.placement(key)) for key in choices.pool_chats()]
            return [
                (key, runner_crew.lease_ref(row["server"], row["lease"]))
                for key, row in rows
                if row.get("tools") == ON_RUNNER and row.get("server") and row.get("lease")
            ]

        try:
            chats = await asyncio.to_thread(on_runners)
        except Exception:  # noqa: BLE001 -- each chat's next prompt says its mode
            logger.warning("could not tell which chats are on a runner", exc_info=True)
            return
        await asyncio.gather(*(self._tell(change, key, ref) for key, ref in chats))

    async def _tell(self, change: int, session_key: str, ref: str) -> None:
        """Tell one runner, again after a while when it cannot be reached."""
        for wait in (*RETRY_SECONDS, None):
            try:
                await self._say(session_key, ref)
                return
            except (runner_crew.LeaseAsleep, runner_crew.LeaseEnded):
                return
            except Exception as exc:  # noqa: BLE001 -- tried again, then left to the prompt
                logger.info("runner of %s not told its approval mode (%s)", session_key, exc)
            if wait is None:
                return
            await asyncio.sleep(wait)
            if change != self._change:
                return

    async def _say(self, session_key: str, ref: str) -> None:
        from kiro_crew.connected_servers.runner_session import session_key_wire

        channel = runner_crew.CrewChannel(ref)
        try:
            await channel.open()
            # Read once connected, so what is said is what holds now.
            about = runner_crew.about(session_key)
            if about is not None:
                await channel.tell(session_key_wire(session_key), about)
        finally:
            await channel.close()


__all__ = ["RETRY_SECONDS", "RunnerApprovals", "yolo_seconds"]
