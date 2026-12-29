"""End a KAS start whose engine gets no answer from Kiro, and start once more.

At its start the engine asks Kiro who is signed in and what the account's organization
allows, and ``session/new`` waits for that. Now and then those calls get no answer. The
engine gives up on them after ten seconds, has no organization's settings, and the chat
fails and is started again in a new process: some twenty seconds in all.

The engine's view of its settings (``_kiro/configuration/getState``) waits for the call that
names the user. Crew asks for the view right after ``initialize``, so with no answer after
:data:`HUNG_AFTER_SECS` the start is ended there and run once more. The second try takes as
long as every start did before (``agent_sdk.start_patience``), so an engine on a slow line still
starts.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Awaitable, TypeVar

from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.agent_sdk.start_patience import PATIENT

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

#: Between the slowest answer on a line that works and the ten seconds after which the engine
#: gives up. The answer takes nine round trips and more: 6.1 s where one takes 0.56 s.
HUNG_AFTER_SECS = 7.0
_T = TypeVar("_T")


class KasStartHung(AcpRuntimeError):
    """The start was given up because the engine's first calls to Kiro got no answer."""

    transient = True
    #: A chat whose provider cannot start again itself is started once more by its claim.
    new_start_reads_again = True


async def unless_hung(
    runtime: AcpRuntime,
    start: Awaitable[_T],
    *,
    when: bool = True,
    admitted: asyncio.Event | None = None,
) -> _T:
    """Await *start*, the first session on *runtime*; :class:`KasStartHung` when it hangs.

    The engine is marked dead, so *start* fails and cleans up as it does when an engine died,
    and the caller's own cleanup ends the process. A start that waits its turn in the start
    queue is left to wait: *admitted* is set when it leaves it. A load answers ``None`` for a
    dead engine, which would lose the chat's own record, so its answer is not used. With
    *when* false the start is only awaited.
    """
    read = getattr(runtime, "_account_read_hung", None)
    if not when or PATIENT.get() or not isinstance(read, asyncio.Event):
        return await start
    hung: asyncio.Event = read
    ended = False

    async def end_when_hung() -> None:
        nonlocal ended
        if admitted is not None:
            await admitted.wait()
        await hung.wait()
        ended = True
        runtime._mark_dead("no answer from Kiro at its start", expected=True)

    watch = asyncio.ensure_future(end_when_hung())
    try:
        answer = await start
    except AcpRuntimeError:
        if not ended:
            raise
    finally:
        watch.cancel()
    if not ended:
        return answer
    raise KasStartHung(f"the engine got no answer from Kiro in {HUNG_AFTER_SECS:.0f} s")
