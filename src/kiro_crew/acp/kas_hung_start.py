"""End a KAS start whose engine gets no answer from Kiro, and start again at once.

At its start the engine asks Kiro who is signed in and what the account's organization
allows, and ``session/new`` waits for that. Now and then those calls get no answer. The
engine ends each call after ten seconds and goes on without what it asked for, so the chat
has no organization's settings and fails; or it waits on, for minutes.

The engine's view of its settings (``_kiro/configuration/getState``) waits for the call that
names the user. Crew asks for the view right after ``initialize``, so with no answer after
:data:`HUNG_AFTER_SECS` the start is ended there and run again in a new process. Every try
has a limit, the last one :data:`LAST_HUNG_AFTER_SECS` (:class:`AccountRead`). A provider makes two tries
(``agent_sdk.start_tries``), and a chat's claim one more.

The next try does not wait for the engine that was given up (:func:`end_given_up`).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Awaitable, Callable, Iterator, TypeVar

from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger(__name__)

#: Above the slowest answer on a line that works well enough for a chat. The answer takes nine
#: round trips and more: 6.1 s where one takes 0.56 s.
HUNG_AFTER_SECS = 7.0
#: The same on the last try, after which nobody starts again. A slower line does start: the
#: engine's ten seconds end one call, not the start. This is the room such a start needs.
LAST_HUNG_AFTER_SECS = 40.0
#: Whether the start made in this context is the last try. A function answers as the start
#: goes on: what is the last try while nobody waits is not when a message comes.
LAST_TRY: ContextVar[bool | Callable[[], bool]] = ContextVar("kas_start_last_try", default=False)
#: How often a start under way asks that again, and whether an answer came.
_LOOK_SECS = 1.0
#: Turns of the loop between the read of an answer and the code that waits for it, and more.
_ANSWER_TURNS = 20
#: How long an engine that was given up has to exit on its SIGTERM, before its SIGKILL. A live
#: engine gets five seconds to end its commands and servers. This one ran none, and one that
#: hangs does not exit in five either.
GIVEN_UP_EXIT_SECS = 1.0
#: The ends under way, each with the session id its start was to resume ("" for a new one)
#: and the provider that made it.
_ENDING: dict[asyncio.Task[None], tuple[str, object]] = {}
_T = TypeVar("_T")


def hung_after_secs() -> float:
    """How long the start made in this context waits for the first answer."""
    last = LAST_TRY.get()
    return LAST_HUNG_AFTER_SECS if (last() if callable(last) else last) else HUNG_AFTER_SECS


@contextmanager
def last_try(last: bool | Callable[[], bool]) -> Iterator[None]:
    """Give the start made inside the longer limit, when it is the *last*."""
    token = LAST_TRY.set(last)
    try:
        yield
    finally:
        LAST_TRY.reset(token)


def _now() -> float:
    return asyncio.get_running_loop().time()


class AccountRead:
    """The clock of a start. It runs from the engine's first calls to Kiro."""

    def __init__(self) -> None:
        self._since = _now()
        self._asked = False
        #: The engine knows who is signed in, or said in time that it cannot tell. That stops
        #: the clock, however late the first of the two comes.
        self.known = False
        #: The engine is past those calls: it answered the request for the session that starts,
        #: or reports the tools it connects first. What the start waits for next has limits of
        #: its own.
        self.session_came = False
        self._refused_late = False

    def asked(self) -> None:
        """Crew asks for the view now. What it read first, on this machine, was no wait for
        Kiro, and until here only the longer limit counts."""
        self._since, self._asked = _now(), True

    def refused(self) -> None:
        """An error came for the view. In time that is an answer too. Later it is not: once its
        own call has ended with nothing learned the engine says so, and what it starts then can
        hang as well."""
        if _now() < self._since + HUNG_AFTER_SECS:
            self.known = True
        else:
            self._refused_late = True

    def admitted(self) -> None:
        """The start left the start queue. An engine that has told its late error by then is no
        silent one, and has its whole time for the session."""
        if self._refused_late:
            self._since = _now()

    def limit(self) -> float:
        """How long it may take, by what the start is now."""
        return hung_after_secs() if self._asked else LAST_HUNG_AFTER_SECS

    def _left(self) -> float:
        return self._since + self.limit() - _now()

    async def ran_out(self) -> bool:
        """Wait until the time is up, by the limit the start has then. False: an answer came."""
        while not (self.known or self.session_came):
            if (left := self._left()) > 0:
                await asyncio.sleep(min(left, _LOOK_SECS))
                continue
            for _ in range(_ANSWER_TURNS):  # one that is read already counts
                await asyncio.sleep(0)
            if not (self.known or self.session_came) and self._left() <= 0:
                return True
        return False


def session_answered(runtime: AcpRuntime) -> None:
    """The engine answered the request for a session on *runtime*, or reports its tools: it
    names none before it knows the account, and holds its answer for those it must wait for."""
    read = getattr(runtime, "_account_read_hung", None)
    if isinstance(read, AccountRead):
        read.session_came = True


class KasStartHung(AcpRuntimeError):
    """The start was given up because the engine's first calls to Kiro got no answer."""

    transient = True
    #: A slow or dead line is no broken agent, so a start ahead of a message counts none.
    kiro_gave_no_answer = True
    #: Counted as a start that failed, so a second Resume in a row is not run again.
    session_start_failed = True
    #: A chat whose provider cannot start again itself is started once more by its claim.
    new_start_reads_again = True

    def __init__(self, said: str = "", *, after: float = HUNG_AFTER_SECS) -> None:
        super().__init__(
            said
            or f"This chat could not start: Kiro gave no answer in {after:.0f} s. "
            "Check that this machine is online and your Kiro sign-in or API key works, "
            "then send again."
        )
        #: The time that text names, for a card that words it itself; 0 when it says another thing.
        self.no_answer_secs = 0 if said else round(after)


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
    if not when or not isinstance(read, AccountRead):
        return await start
    clock: AccountRead = read
    # A session that came before, and was not taken, does not answer for this one.
    clock.session_came = False
    ended = 0.0

    async def end_when_hung() -> None:
        nonlocal ended
        if admitted is not None:
            await admitted.wait()
            clock.admitted()
        if await clock.ran_out():
            ended = clock.limit()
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
    raise KasStartHung(after=ended)


def end_given_up(
    runtime: AcpRuntime,
    end: Callable[[], Awaitable[None]],
    *,
    resumes: str = "",
    of: object = None,
) -> asyncio.Task[None]:
    """Run *end*, the kill of *runtime* and what follows it, beside the next start.

    The kill keeps its whole ladder, with a shorter wait before the SIGKILL. Its process
    stays on the PID record until it is gone, so the orphan sweep ends what outlives a kill
    that failed or a gateway that died.
    """
    runtime._KILL_TERM_TIMEOUT = GIVEN_UP_EXIT_SECS

    async def run() -> None:
        try:
            try:
                await end()
            except asyncio.CancelledError:
                # A loop that closes (a chat in a terminal) cancels once and then waits for
                # its tasks. The kill may not have reached its SIGKILL: finish it.
                await end()
                raise
        except Exception:
            logger.warning("Ending the engine of a given-up start failed", exc_info=True)

    task = asyncio.ensure_future(run())
    _ENDING[task] = (resumes, of)
    task.add_done_callback(lambda done: _ENDING.pop(done, None))
    return task


async def given_up_ended(resumes: str | None = None, *, of: object = None) -> None:
    """Wait for the engines given up: those that were to resume *resumes*, those of the
    provider *of*, or all of them.

    Two engines must not hold one saved conversation, so a resume waits here before it loads.
    By then its own engine has started, which takes longer than the end of the last one.
    """
    while ending := [
        task
        for task, (sid, provider) in _ENDING.items()
        if resumes in (None, sid) and (of is None or of is provider)
    ]:
        await asyncio.wait(ending)
        await asyncio.sleep(0)  # each takes itself off the list in its done callback
