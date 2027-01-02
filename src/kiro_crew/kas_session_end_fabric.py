"""How a KAS session whose record is to go ends with the runtime fabric on.

``_kiro/session/delete`` makes the engine list the sessions of the folder, to look for
sub-agents' sessions below the one it deletes, and it keeps that list
(``<bucket>/.index/index.json``). From then on every engine of the Kiro home reads and
writes the whole of it whenever a session of that folder is created or changed. So
:func:`end` closes the session (``session/close``) and Kiro Crew's own code removes the
record (``kas_record_files.delete_unheld``).

The engine is still asked to delete a record that code must leave alone: one it does not
find, and one that may have sub-agents' sessions below it. And one in a folder that has the
list already: the session's row in it holds the first words of the chat, and only the
engine takes a row out. It is asked too when it refuses the close.

An ending goes on without its callers until the engine has let the session go, however
late, or is gone. A record is named in ``released_sessions`` before the close is sent and until it is
gone, so that sweep has what an exit cuts off and what another program keeps open.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from kiro_crew import cpu_lane, kas_record_files, released_sessions
from kiro_crew.edition_locks import preview_on
from kiro_crew.kas_record_retirement import _schedule
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.platform_compat_files import open_file_for_shared_read

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: What an ending's own requests may take: as long as the engine lives, whose end fails
#: them. A session given up at a bound and ended by the engine later would stay marked
#: unconfirmed for that engine's life. A number, as the bound of every request is one.
_ITS_LIFE_SECS = 1e9

#: When the sweep may take a record over. An ending is over long before, unless its engine
#: has not answered yet, and the sweep leaves a record alone that an engine holds.
_SWEEP_AFTER_SECS = 60.0

#: The waits between two tries at a record, 5 s in all, the last one again and again while
#: the session's own engine has not let it go. That is a few milliseconds after it answered
#: the close, and many seconds when its other chats keep it busy. On Windows another program
#: (a virus scanner) can hold a file for a moment.
_PAUSES = tuple(0.005 * 2**n for n in range(10))

#: A live engine touches its lease every 30 s, and takes over another's after 135 s.
_LEFT_BEHIND_SECS = 3600.0

#: The Feature Preview that gives a chat the engine's own sub-agents, and the agent it
#: registers with the chat for them, as the chat's record spells it
#: (``acp.kas_engine_subagents``).
_SUBAGENTS_PREVIEW = "kas_subagents"
_HELPER = b'"kirocrew-helper"'

#: The endings under way, by engine (its ``id``: the task holds the engine) and session id,
#: each with what tells its callers that another program has the record.
_ENDING: dict[tuple[int, str], tuple[asyncio.Task[bool], asyncio.Future[bool]]] = {}

#: Held for each step at a record's files. In threads of their own the steps of 64 endings
#: at once keep the loop from the interpreter lock for 90 ms at a time, and take longer.
_ONE_STEP = LoopBoundLock()


async def end(runtime: Any, session_id: str, timeout: float) -> bool | None:
    """End *session_id* on *runtime* and have its record gone, *timeout* seconds at most.

    True once the record is gone. False when it is not, or not yet: the ending goes on
    without its caller, which waits for this engine alone and not for another program that
    has the record open. None when the engine's delete is to be sent as it is: to an engine
    without ``session/close``, and for the ending itself, whose own request comes through
    here.
    """
    if not runtime.can_release():
        return None
    key = (id(runtime), session_id)
    if key not in _ENDING:
        held: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        ending = cpu_lane.outliving_task(_end(runtime, session_id, held))
        ending.add_done_callback(lambda _ending: _ENDING.pop(key, None))
        _ENDING[key] = ending, held
    ending, held = _ENDING[key]
    if ending is asyncio.current_task():
        return None
    answered, _ = await asyncio.wait(
        {ending, held}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
    )
    if not answered:
        logger.warning(
            "session %s has not ended after %gs; its ending goes on", session_id, timeout
        )
        ending.add_done_callback(lambda _: logger.info("the ending of %s is over", session_id))
    return ending.done() and not ending.cancelled() and ending.result()


def close_bound(runtime: Any, session_id: str, bound: float) -> float:
    """How long a ``session/close`` is waited for: *bound*, or its engine's life by an ending."""
    ending = _ENDING.get((id(runtime), session_id))
    return _ITS_LIFE_SECS if ending and ending[0] is asyncio.current_task() else bound


async def _end(runtime: Any, session_id: str, held: asyncio.Future[bool]) -> bool:
    answer: str | None = kas_record_files.ENGINE
    # Whether the lease can be this engine's: a cleanup also asks one without the session.
    its = session_id in runtime._session_queues or session_id in runtime._unconfirmed_teardowns
    lease = await _off_loop(_claim, session_id)
    if lease is not None and await runtime.evict_session(session_id):
        pauses = iter(_PAUSES)
        while True:
            # One that has died lets nothing go, and its lease names a dead process.
            lets_go = its and runtime.is_alive()
            answer = await _off_loop(_remove, session_id, lease if lets_go else b"")
            if answer == kas_record_files.LATER and not held.done():
                held.set_result(True)
            # Its own engine is waited for as long as it lives, another program for 5 s.
            pause = next(pauses, _PAUSES[-1] if answer is None else None)
            if pause is None or answer not in (None, kas_record_files.LATER):
                break
            await asyncio.sleep(pause)
    if answer == kas_record_files.ENGINE and not await runtime.delete_session_record(
        session_id, timeout=_ITS_LIFE_SECS
    ):
        return False
    # The engine has let the session go. A caller that joined this ending marked it again.
    runtime._unconfirmed_teardowns.discard(session_id)
    logger.debug("the record of %s as its session ended: %s", session_id, answer)
    return answer not in (None, kas_record_files.LATER)


async def _off_loop(step: Callable[..., _T], *args: Any) -> _T:
    async with _ONE_STEP:
        return await asyncio.to_thread(step, *args)


def _claim(session_id: str) -> bytes | None:
    """The record's lease if Kiro Crew's own code is to remove the record, else None.

    The record is then named for the sweep.
    """
    if not kas_record_files._SESSION_ID_RE.fullmatch(session_id):
        return None
    try:
        located = kas_record_files._locate(kas_record_files._sessions_root(), [session_id])
        bucket = located[0].get(session_id) if located else None
        if (
            bucket is None
            or (bucket / ".index" / "index.json").exists()
            or kas_record_files._owns_dependents(
                bucket, session_id, kas_record_files._IndexOwners([session_id])
            )
        ):
            return None
        # An entry it has already keeps its due time: whoever wrote it reads that back.
        if not (released_sessions.released_sessions_dir() / f"{session_id}.json").exists():
            _schedule(session_id, delay_secs=_SWEEP_AFTER_SECS)
    except OSError:
        return None
    return _lease(session_id)


def _lease_file(session_id: str) -> Path:
    return kas_record_files._leases_dir() / f"{session_id}.lease"


def _lease(session_id: str) -> bytes:
    """What the record's lease says, nothing if there is none.

    Its engine deletes it at about this moment and tries that once, and on Windows a reader
    that does not share the file would be in its way.
    """
    try:
        with open(open_file_for_shared_read(_lease_file(session_id)), "rb") as lease:
            return lease.read()
    except OSError:
        return b""


def _remove(session_id: str, lease: bytes) -> str | None:
    """One try at the record, None while the engine with *lease* has not let go of it yet."""
    if lease and _lease(session_id) == lease and not left_behind(_lease_file(session_id)):
        return None
    answer = kas_record_files.delete_unheld([session_id])[session_id]
    if answer in (kas_record_files.DELETED, kas_record_files.ABSENT):
        released_sessions.forget(session_id)
    return answer


async def wait_behind(
    entries: list[released_sessions.ReleasedSession], answers: dict[str, str]
) -> None:
    """Put the due records that must wait behind those the sweep has not tried yet.

    It takes the longest due first, 50 a tick, and a record can stay held, or a file of it
    locked, for good.
    """
    for entry in entries:
        if answers.get(entry.session_id) == kas_record_files.LATER:
            await asyncio.to_thread(
                released_sessions.postpone,
                entry.session_id,
                delete_at=entry.delete_at,
                retry_at=time.time(),
            )


def left_behind(lease: Path) -> bool:
    """Whether the engine that took *lease* is long gone, whatever its content says.

    Its process id may be another program's by now, and the host may have a new name.
    """
    try:
        return time.time() - lease.stat().st_mtime > _LEFT_BEHIND_SECS
    except OSError:
        return False


def may_have_children(record: Path) -> bool:
    """Whether the session may have sessions of the engine's own sub-agents below it.

    Any may while the preview is on. With it off, one that began while it was on may: the
    engine keeps the agents registered with a session in its record. So may one whose
    record cannot be read.
    """
    if preview_on(_SUBAGENTS_PREVIEW):
        return True
    try:
        with open(open_file_for_shared_read(record / "session.json"), "rb") as stored:
            return _HELPER in stored.read()
    except FileNotFoundError:
        return False
    except OSError:
        return True
