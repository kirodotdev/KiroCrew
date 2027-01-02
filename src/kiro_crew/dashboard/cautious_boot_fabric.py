"""The start's own MCP handshake lets a person's first word go first (fabric only).

Once the saved chats are back, the start asks every configured MCP server for its tools.
That starts a process for every local one, and a person who writes as soon as the gateway
is ready shares the CPU with all of them: on four CPUs their first word comes two seconds
later. So this round asks no further server while a person waits for a first word, and goes
on where it was once that word is out. A chat just made counts as a message on its way, also
one the page makes by itself: with no message behind it, it holds the round for
:data:`NEW_CHAT_SECS`. A start with neither holds nothing, nor does one whose chats need the
answers (:func:`chats_need_the_answers`).

What ends the wait:

* the person's first word, or the end of their turn without one: the usual end;
* somebody who needs the answers, the MCP page or a caller that joins the round
  (:func:`readings_wanted`);
* a stop or a restart of the gateway, which asks no server it still held;
* :data:`HELD_MAX_SECS` after the first server was held.

A server no earlier start has heard from is never held, because nothing knows its tools
yet. Nor is any other round: a check somebody asked for runs at once.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
import weakref
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from kiro_crew import cpu_lane, mcp_discovery, mcp_tool_names_store, shutdown_event
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.mcp_discovery import McpServerInfo

logger = logging.getLogger(__name__)

#: The longest the round is held, counted from its first held server. It is above the
#: longest wait for a first word measured on a busy machine (9.1 s): the handshake costs
#: that turn most in its second half, and a bound of 3 s made the word later than no hold.
HELD_MAX_SECS = 10.0
#: The longest the start waits to learn whether its chats need the answers. The check reads the
#: hooks of project folders, and one can lie on a network drive that does not answer.
CHECK_MAX_SECS = 5.0
#: How long a chat just made counts as a message on its way. A person's first message comes
#: up to 1.5 s behind the create while the start still runs.
NEW_CHAT_SECS = 3.0

_now = time.monotonic

#: The start's own round, in the context of the tasks that run it and in no other.
_ROUND: contextvars.ContextVar[_Round | None] = contextvars.ContextVar(
    "kirocrew_start_mcp_round", default=None
)
#: Until when a chat made on this loop counts as a message on its way.
_NEW_CHAT_UNTIL: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, float] = (
    weakref.WeakKeyDictionary()
)


class _Round:
    """How long the servers of the start's own round are still held."""

    def __init__(self, sessions: Any, known: dict[str, list[str]]) -> None:
        self._sessions = sessions
        #: The servers an earlier start heard from, with their tools.
        self.known = known
        self._until: float | None = None
        #: Done once nothing is held any more: the gateway stops, or the answers are wanted.
        self.over: asyncio.Future[Any] = asyncio.ensure_future(self._may_be_held())

    async def _may_be_held(self) -> None:
        """Lasts as long as a server may be held: not at all where a chat needs the answers."""
        if await chats_can_do_without():
            await shutdown_event.wait()

    def left(self) -> float:
        """Seconds a server is held from now at most; 0 when it may be asked."""
        now, unanswered = _now(), cpu_lane.person_unanswered()
        new_chat = _NEW_CHAT_UNTIL.get(asyncio.get_running_loop(), now)
        if self.over.done() or not (unanswered or now < new_chat):
            return 0.0
        until = now + HELD_MAX_SECS if self._until is None else self._until
        return max(0.0, (until if unanswered else min(until, new_chat)) - now)

    async def person_first(self) -> bool:
        """Wait while a server is held; ``False`` when the gateway stops meanwhile."""
        # Here, not at the top: a process that only checks the servers loads no sessions.
        from kiro_crew.session import process_shutdown_requested

        while (left := self.left()) > 0:
            if self._until is None:
                self._until = _now() + HELD_MAX_SECS
                logger.info("MCP probe: waiting for a person's first word")
            await cpu_lane.window_change(left, self.over)
            if process_shutdown_requested(self._sessions):
                return False
        return True


def chats_need_the_answers() -> bool:
    """Whether a chat begun before the round is over can lack something for its life. BLOCKING.

    On Kiro Agent a hook or a deny rule on one tool can do that. Another harness may mount a
    server by what its last check since this start said (``acp.mcp_relay_launch``), so with one
    in any role the start waits as it does with the switch off.
    """
    from kiro_crew.acp.fabric_kas_hook_coverage import a_rule_reads_tool_lists
    from kiro_crew.agent_sdk.kas_bundle import kas_selected_for_every_role

    return not kas_selected_for_every_role() or a_rule_reads_tool_lists()


async def chats_can_do_without() -> bool:
    """Not :func:`chats_need_the_answers`, off the loop. ``False`` as well when that is not known
    after :data:`CHECK_MAX_SECS`: the start then waits for the answers, as with the switch off."""
    try:
        check = asyncio.to_thread(chats_need_the_answers)
        return not await asyncio.wait_for(check, CHECK_MAX_SECS)
    except TimeoutError:
        logger.warning("a hook or agent folder does not answer; the start waits for the MCP round")
        return False


async def person_goes_first(
    state: DashboardState, run_round: Callable[[DashboardState], Awaitable[None]]
) -> None:
    """Run *run_round*, the start's own round of the handshake, behind a person's turn."""
    start = _Round(state.sessions, await asyncio.to_thread(mcp_tool_names_store._load))
    _ROUND.set(start)
    try:
        await run_round(state)
    finally:
        start.over.cancel()


async def probe_in_turn(server: McpServerInfo, places: asyncio.Semaphore) -> McpServerInfo:
    """Ask *server* in one of *places*; in the start's own round, once no person waits."""
    start = _ROUND.get()
    while True:
        if start is not None and start.left() > 0:
            if not start.known.get(server.name):
                start = None
            elif not await start.person_first():
                return server
        async with mcp_discovery.same_process_lock(server), places:
            # A person may have written while this waited for its place. A held server
            # keeps none, so a new server and a check somebody asked for go past it.
            if start is None or start.left() <= 0:
                return await mcp_discovery.probe_server(server)


def readings_wanted(task: asyncio.Task[None] | None) -> None:
    """Somebody needs the answers of the round *task* runs: hold its servers no more."""
    start = task.get_context().get(_ROUND) if task is not None else None
    if start is not None:
        start.over.cancel()


def new_chat(request: web.Request) -> None:
    """A chat is being made: one from the owner's page counts as a message on its way."""
    from kiro_crew.dashboard.request_priority import owner_start_priority

    if owner_start_priority(request) is StartPriority.FOREGROUND:
        _NEW_CHAT_UNTIL[asyncio.get_running_loop()] = _now() + NEW_CHAT_SECS


async def sessions_may_start(sessions: Any) -> bool:
    """Wait until a session starts with the shared servers; ``False`` when the gateway stops.

    For the sessions the gateway starts by itself. The round is not what they wait for: one
    started before the share pass is applied runs its own copy of every shared server.
    """
    from kiro_crew.mcp_gateway.live_manager import wait_for_boot_apply
    from kiro_crew.session import process_shutdown_requested

    await wait_for_boot_apply("the background session")
    return not process_shutdown_requested(sessions)
