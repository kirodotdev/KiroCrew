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

An ending goes on without its callers until the engine has answered, however late, or is
gone. A record is named in ``released_sessions`` before the close is sent and until it is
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

#: The waits between two tries at a record, 5 s in all. The engine lets a session go a few
#: milliseconds after it answered the close, and on Windows another program (a virus
#: scanner) can hold a file of it for a moment.
_PAUSES = tuple(0.005 * 2**n for n in range(10))

#: A live engine touches its lease every 30 s, and takes over another's after 135 s.
_LEFT_BEHIND_SECS = 3600.0

#: The Feature Preview that gives a chat the engine's own sub-agents, and the agent it
#: registers with the chat for them, as the chat's record spells it
#: (``acp.kas_engine_subagents``).
_SUBAGENTS_PREVIEW = "kas_subagents"
_HELPER = b'"kirocrew-helper"'

#: The endings under way, by engine (its ``id``: the task holds the engine) and session id.
_ENDING: dict[tuple[int, str], asyncio.Task[bool]] = {}

#: Held for each step at a record's files. In threads of their own the steps of 64 endings
#: at once keep the loop from the interpreter lock for 90 ms at a time, and take longer.
_ONE_STEP = LoopBoundLock()


async def end(runtime: Any, session_id: str, timeout: float) -> bool | None:
    """End *session_id* on *runtime* and have its record gone, *timeout* seconds at most.

    True once the record is gone. False when it is not, or not yet: the ending goes on
    without its caller. None when the engine's delete is to be sent as it is: to an engine
    without ``session/close``, and for the ending itself, whose own request comes through
    here.
    """
    if not runtime.can_release():
        return None
    key = (id(runtime), session_id)
    ending = _ENDING.get(key)
    if ending is None:
        ending = _ENDING[key] = cpu_lane.outliving_task(_end(runtime, session_id))
        ending.add_done_callback(lambda _ending: _ENDING.pop(key, None))
    elif ending is asyncio.current_task():
        return None
    answered, _ = await asyncio.wait({ending}, timeout=timeout)
    if not answered:
        logger.warning(
            "session %s has not ended after %gs; its ending goes on", session_id, timeout
        )
        ending.add_done_callback(lambda _: logger.info("the ending of %s is over", session_id))
    return ending.done() and not ending.cancelled() and ending.result()


def close_bound(runtime: Any, session_id: str, bound: float) -> float:
    """How long a ``session/close`` is waited for: *bound*, or its engine's life by an ending."""
    ending = _ENDING.get((id(runtime), session_id))
    return _ITS_LIFE_SECS if ending is asyncio.current_task() else bound


async def _end(runtime: Any, session_id: str) -> bool:
    answer = kas_record_files.ENGINE
    if await _off_loop(_claim, session_id) and await runtime.evict_session(session_id):
        answer = await _off_loop(_remove, session_id)
        for pause in _PAUSES:
            if answer != kas_record_files.LATER:
                break
            await asyncio.sleep(pause)
            answer = await _off_loop(_remove, session_id)
    if answer == kas_record_files.ENGINE and not await runtime.delete_session_record(
        session_id, timeout=_ITS_LIFE_SECS
    ):
        return False
    # The engine has let the session go. A caller that joined this ending marked it again.
    runtime._unconfirmed_teardowns.discard(session_id)
    logger.debug("the record of %s as its session ended: %s", session_id, answer)
    return answer != kas_record_files.LATER


async def _off_loop(step: Callable[..., _T], *args: Any) -> _T:
    async with _ONE_STEP:
        return await asyncio.to_thread(step, *args)


def _claim(session_id: str) -> bool:
    """Whether Kiro Crew's own code is to remove this record; named for the sweep if so."""
    if not kas_record_files._SESSION_ID_RE.fullmatch(session_id):
        return False
    try:
        located = kas_record_files._locate(kas_record_files._sessions_root(), [session_id])
        bucket = located[0].get(session_id) if located else None
        if (
            bucket is None
            or (bucket / ".index" / "index.json").exists()
            or kas_record_files._owns_dependents(bucket, session_id)
        ):
            return False
        # An entry it has already keeps its due time: whoever wrote it reads that back.
        if not (released_sessions.released_sessions_dir() / f"{session_id}.json").exists():
            _schedule(session_id, delay_secs=_SWEEP_AFTER_SECS)
    except OSError:
        return False
    return True


def _remove(session_id: str) -> str:
    """One try at the record. The store is searched only once the engine has let go of it."""
    if kas_record_files._held(session_id):
        return kas_record_files.LATER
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
