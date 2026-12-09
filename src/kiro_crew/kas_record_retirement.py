"""Delete a KAS session's engine record once nothing in Kiro Crew can load it.

KAS keeps a record of every session in its own store, and indexes them all in one
file it reads whole. A session whose memory mode is ``persistent`` ends with a
runtime kill that keeps that record (``AcpSessionProvider._shutdown_session``), so
the session can be loaded again. A record nothing deletes stays in that index for
good, and an index that only grows ends with an engine that cannot read it.

The rule this module holds: a KAS record lives as long as Kiro Crew's own transcript
of that chat or run, and ends once nothing in Kiro Crew can load it.
Three paths call in here:

- **A stateless cron run.** :func:`note_stateless_run_session` registers the run's
  session when the run claims it, as a ``released_sessions`` entry owned by the run
  key and due one transcript lifetime later. When ``cron_service.run_residue``
  deletes that transcript (it may do so sooner, once the job has newer runs), it
  calls :func:`expedite_run_records` and the delete is due at once. A ``cron:`` key
  is never resumed (``session_parts.policy._STATELESS_PREFIXES``), so nothing reads
  the record after the run ends; it is kept that long only so a recent run's
  engine-side record can still be looked at.
- **A persistent cron job's ended session.** The job's key ``cron:<id>`` is reset
  after every run, and a ``cron:`` key is never resumed, so the next fire starts a
  new session and nothing can load the one the reset ended.
  :func:`reset_cron_session` schedules its delete as soon as the reset answers that
  it ended the session.
- **A session that never ran.** A chat slot starts its session before the first
  message (eager spawn), so many sessions end without one. Every session-manager
  teardown verb ends its provider through :func:`shutdown_retiring_unused`, and
  ``close_all`` marks before its flush and retires after its shutdowns: when the
  handle never sent a prompt or a KAS command, was not loaded with turns and had
  no workflow run launched under it (``AcpSessionHandle.holds_engine_state``,
  :func:`mark_holds_engine_state`), the session map is told not to resume
  the id (durably, first), and after a confirmed shutdown the record is deleted.

Every delete goes through ``released_sessions``, whose sweep sends
``_kiro/session/delete`` on the background runtime. An id is taken only from the
live provider's own ``session_id``, never from a file an agent can write (the
session map, a transcript), because an entry has the engine delete the record it
names.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from typing import Any

from kiro_crew import released_sessions, sandbox_launch_mark
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.cron_service.identity import is_stateless_cron_run_key

logger = logging.getLogger(__name__)

#: How long a stateless run's record waits when nothing deletes its transcript
#: sooner: the transcript's own lifetime (``run_residue.RUN_TRANSCRIPT_TTL_SECS``)
#: plus a day, because it is counted from the claim, and the transcript's from its
#: last write, which is at most one run's timeout later (``timeout_secs`` caps at a
#: day).
_RUN_RECORD_GRACE_SECS = 86400.0


def _schedule(session_id: str, *, delay_secs: float, owner: str = "") -> bool:
    """Write one pending delete. False, logged, when it cannot be written."""
    if sandbox_launch_mark.launched_in_sandbox():
        # ``released-sessions/`` is masked in a sandboxed process: an entry written
        # there is lost with the sandbox.
        return False
    try:
        released_sessions.schedule(
            session_id, backend=ACP_BACKEND_KAS, delay_secs=delay_secs, owner=owner
        )
    except (OSError, ValueError):
        logger.warning("could not schedule the delete of KAS record %s", session_id, exc_info=True)
        return False
    return True


def note_stateless_run_session(session_key: str, provider: Any) -> bool:
    """Register the KAS session a stateless cron run claimed on *session_key*.

    Blocking file I/O: call it off the event loop. A key that is not a stateless
    run's, or a provider that is not on KAS, is left alone. Returns whether an
    entry was written.
    """
    if not is_stateless_cron_run_key(session_key):
        return False
    if getattr(provider, "is_kas_backend", False) is not True:  # harness-ok: KAS record store
        return False
    sid = getattr(provider, "session_id", "")
    if not isinstance(sid, str) or not sid:
        return False
    from kiro_crew.cron_service.run_residue import RUN_TRANSCRIPT_TTL_SECS

    return _schedule(
        sid, delay_secs=RUN_TRANSCRIPT_TTL_SECS + _RUN_RECORD_GRACE_SECS, owner=session_key
    )


def expedite_run_records(session_keys: Collection[str], *, now: float | None = None) -> int:
    """Make the records of the runs whose transcripts were just deleted due at *now*.

    *now* is the prune's own clock, so both decisions read one time. Blocking file
    I/O. Never raises: the transcripts are already gone, and a record left here is
    still deleted when its own due time comes.
    """
    if not session_keys:
        return 0
    try:
        return released_sessions.expedite(session_keys, now=now)
    except OSError:
        logger.warning("could not expedite the KAS records of pruned cron runs", exc_info=True)
        return 0


def ended_cron_session(sessions: Any, session_key: str) -> str:
    """The KAS session a persistent cron key's live session serves, read before its reset.

    ``""`` for a key that is not a persistent job's (``cron:<id>``, or a persistent
    sequence step's ``cron:<id>:<agent>``), for a provider not on KAS, and when no
    live session holds the key. A stateless run's key is left to the prune.
    """
    if not session_key.startswith("cron:") or is_stateless_cron_run_key(session_key):
        return ""
    try:
        provider = sessions.get_provider(session_key)
    except Exception:
        logger.debug("cron: provider of %s unreadable", session_key, exc_info=True)
        return ""
    if getattr(provider, "is_kas_backend", False) is not True:  # harness-ok: KAS record store
        return ""
    sid = getattr(provider, "session_id", "")
    return sid if isinstance(sid, str) else ""


def _live_session_ids(sessions: Any) -> frozenset[str]:
    """The session id of every live session the manager holds.

    Raises when the key list cannot be read, so a caller keeps the record then.
    """
    found: set[str] = set()
    for key in tuple(sessions.session_keys()):
        try:
            sid = getattr(sessions.get_provider(key), "session_id", "")
        except Exception:
            continue
        if isinstance(sid, str) and sid:
            found.add(sid)
    return frozenset(found)


def retire_ended_cron_session(sessions: Any, session_id: str) -> bool:
    """Schedule the delete, due now, of a persistent cron job's session a reset just ended.

    Call it only after the reset answered that it ended the session. A ``cron:`` key
    is never resumed (``session_allocation_parts.get_or_create``: a stateless key
    gets no ``resume_sid``), so no later claim of the key, the job's own dashboard
    tab included, can load this record; the next claim starts a new session. Kept
    when a live session still serves the id. Blocking file I/O. Returns whether an
    entry was written.
    """
    if not session_id:
        return False
    try:
        if session_id in _live_session_ids(sessions):
            return False
    except Exception:
        return False
    return _schedule(session_id, delay_secs=0.0)


async def reset_cron_session(sessions: Any, session_key: str, **reset_kwargs: Any) -> bool:
    """``sessions.reset(session_key, **reset_kwargs)``, deleting the KAS record it ended.

    The id is read before the reset, which removes the live session that names it, and
    the delete is scheduled only when the reset answers that it ended the session (a
    busy, injecting or otherwise declined reset keeps it). Returns the reset's answer.
    """
    ended = ended_cron_session(sessions, session_key)
    reset = bool(await sessions.reset(session_key, **reset_kwargs))
    if reset and ended:
        await asyncio.to_thread(retire_ended_cron_session, sessions, ended)
    return reset


def never_prompted_session(provider: Any) -> str:
    """The KAS session id *provider* owns when its engine holds nothing, else ``""``.

    Read BEFORE the provider shuts down. True only for a provider on KAS that owns
    its runtime and whose live handle never sent a prompt or a KAS command and was
    not loaded with replayed turns (``AcpSessionHandle.holds_engine_state``). A
    shared-runtime session already ends with the engine delete. Anything that
    cannot be read counts as holding state, so its record is kept.
    """
    if getattr(provider, "is_kas_backend", False) is not True:  # harness-ok: KAS record store
        return ""
    inner = getattr(provider, "_client", None)
    if getattr(inner, "_owns_runtime", False) is not True:
        return ""
    handle = getattr(inner, "_handle", None)
    if handle is None or getattr(handle, "holds_engine_state", True) is not False:
        return ""
    sid = getattr(handle, "session_id", "")
    return sid if isinstance(sid, str) else ""


def mark_holds_engine_state(provider: Any) -> None:
    """Mark *provider*'s live session as holding engine state that no prompt sent.

    For a workflow run a launch starts under the session, which is the run's parent:
    its record must outlive a teardown of a chat where nobody typed. Call it before
    the run's first request goes out, as a prompt sets the flag before its write.
    The handle is reached as :func:`never_prompted_session` reads it; a provider
    without one has no record this module deletes.
    """
    handle = getattr(getattr(provider, "_client", None), "_handle", None)
    if handle is not None:
        handle.holds_engine_state = True


async def mark_never_prompted(session_map: Any, key: str, sid: str) -> None:
    """Make the live session map refuse to resume *sid* on *key*, durably.

    The map names a session from its start, so a later resume would ``session/load``
    the deleted id, and KAS answers that with a new empty record. The existing
    unlanded marker (``SessionMap.mark_sid_unlanded``, written only over the sid the
    entry holds) makes the next start a fresh one with Kiro Crew's replay, which is
    where a resume of an empty session ends today. Flushed before it returns, so
    the marker is on disk before any delete is scheduled.
    """
    session_map.mark_sid_unlanded(key, sid)
    await session_map.aflush()


def retire_never_prompted(provider: Any, sid: str) -> bool:
    """After *provider*'s shutdown: schedule *sid*'s record delete if it still holds nothing.

    Only on a confirmed shutdown (``_kas_shutdown_unconfirmed`` unset): a process a
    failed kill left alive could still take a prompt. The handle's flag is read
    again, after the kill. Blocking file I/O. Returns whether an entry was written.
    """
    if not sid or getattr(provider, "_kas_shutdown_unconfirmed", True) is not False:
        return False
    handle = getattr(getattr(provider, "_client", None), "_handle", None)
    if getattr(handle, "holds_engine_state", True) is not False:
        return False
    if getattr(handle, "session_id", "") != sid:
        return False
    return _schedule(sid, delay_secs=0.0)


async def shutdown_retiring_unused(session_map: Any, key: str, provider: Any) -> None:
    """``provider.shutdown()``, deleting the engine record of a session that never ran.

    The teardown path every session-manager verb takes. The marker is written and
    flushed before the shutdown; the delete is scheduled only after a confirmed one.
    A failure in either step keeps the record and never fails the teardown.
    """
    sid = never_prompted_session(provider)
    if sid:
        try:
            await mark_never_prompted(session_map, key, sid)
        except Exception:
            logger.warning("could not mark %s as never run; keeping its record", key, exc_info=True)
            sid = ""
    await provider.shutdown()
    if sid:
        try:
            await asyncio.to_thread(retire_never_prompted, provider, sid)
        except Exception:
            logger.warning("could not schedule the delete of KAS record %s", sid, exc_info=True)
