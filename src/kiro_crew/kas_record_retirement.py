"""Delete a KAS session's engine record once nothing in Kiro Crew can load it.

KAS keeps a record of every session in its own store, and indexes them all in one
file it reads whole. A session whose memory mode is ``persistent`` ends with a
runtime kill that keeps that record (``AcpSessionProvider._shutdown_session``), so
the session can be loaded again. A record nothing deletes stays in that index for
good, and an index that only grows ends with an engine that cannot read it.

The rule this module holds: a KAS record lives as long as Kiro Crew's own transcript
of that chat or run, and ends once nothing in Kiro Crew can load it.
Five paths call in here:

- **A writing-style rewrite.** :func:`register_record_retirement` writes the
  pending delete, synced to disk, before the rewrite prompt, with a delay past the
  turn budget. The normal settlement still makes the same record due sooner after
  the turn ends.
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
- **A deleted chat.** A chat delete (one row, or "Delete all") reads
  :func:`proven_chat_records` before its teardown and calls
  :func:`retire_deleted_chat` after it (``sessions_parts.slot_teardown``).

Every delete goes through ``released_sessions``, whose sweep sends
``_kiro/session/delete`` on the background runtime. An entry has the engine delete
the record it names, so an id is taken only from the live provider's own
``session_id`` or proved by the crew log, a gateway-only leaf: a deleted chat's id
must have an opening entry that names one of the chat's own keys and records
``minted`` (the engine created that id for the chat's own ``session/new``,
:func:`minted_session`). A file an agent can write (the session map, a transcript)
supplies candidates only, never the proof.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable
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


def _schedule(
    session_id: str, *, delay_secs: float, owner: str = "", durable: bool = False
) -> bool:
    """Write one pending delete. False, logged, when it cannot be written."""
    if sandbox_launch_mark.launched_in_sandbox():
        # ``released-sessions/`` is masked in a sandboxed process: an entry written
        # there is lost with the sandbox.
        return False
    try:
        released_sessions.schedule(
            session_id,
            backend=ACP_BACKEND_KAS,
            delay_secs=delay_secs,
            owner=owner,
            durable=durable,
        )
    except (OSError, ValueError):
        logger.warning("could not schedule the delete of KAS record %s", session_id, exc_info=True)
        return False
    return True


def register_record_retirement(session_id: str, *, delay_secs: float) -> bool:
    """Register one KAS session record for delayed deletion, synced to disk.

    A writing-style rewrite writes it before its prompt, so a power loss after KAS
    stores that prompt still leaves the entry. Blocking file I/O: call it off the event
    loop. Returns whether the pending delete was written and synced.
    """
    return _schedule(session_id, delay_secs=delay_secs, durable=True)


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


def minted_session(provider: Any, session_id: str) -> bool:
    """Whether *provider*'s live handle got *session_id* from its own ``session/new``.

    Read through ``provider._client._handle``, owned and shared runtime alike. Only on
    KAS; a ``session/load`` handle records no mint, so a chat that loaded an id never
    proves it.
    """
    if not session_id:
        return False
    if getattr(provider, "is_kas_backend", False) is not True:  # harness-ok: KAS record store
        return False
    handle = getattr(getattr(provider, "_client", None), "_handle", None)
    return getattr(handle, "minted_session_id", "") == session_id


#: How long the proof read waits for queued crew-log entries (a just-written opening).
_CREW_LOG_FLUSH_SECS = 2.0


def _own_stems(history_key: str) -> set[str]:
    from kiro_crew.history import transcript_stem, transcript_stems

    return set(transcript_stems(history_key)) | {transcript_stem(history_key)}


def _is_own(key: str, stems: set[str]) -> bool:
    from kiro_crew.history import transcript_stem

    return transcript_stem(key) in stems


def proven_chat_records(session_map: Any, history_key: str, extra: Iterable[str]) -> frozenset[str]:
    """The ids a chat delete may retire, read BEFORE its teardown destroys the evidence.

    Candidates are the ids the live *session_map* maps under the chat's own keys (its
    transcript stem is the deleted transcript's) and *extra*. A candidate is kept only
    when its crew-log opening names one of those keys and records ``minted``. Blocking
    file I/O. Never raises: anything unreadable proves nothing.
    """
    try:
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log import store as crew_log_store
        from kiro_crew.crew_log.schema import KIND_SESSION

        crew_log_emit.flush(timeout=_CREW_LOG_FLUSH_SECS)
        stems = _own_stems(history_key)
        candidates = {
            sid for key, sid in session_map.mapped_sids_by_key().items() if _is_own(key, stems)
        }
        candidates.update(sid for sid in extra if isinstance(sid, str) and sid)
        proven = set()
        for sid in candidates:
            opened_key = crew_log_store.unit_opened_session_key(KIND_SESSION, sid)
            if not opened_key or not _is_own(opened_key, stems):
                continue
            if crew_log_store.unit_opened_minted(KIND_SESSION, sid) is True:
                proven.add(sid)
        return frozenset(proven)
    except Exception:
        logger.warning(
            "could not read the KAS records of deleted chat %s", history_key, exc_info=True
        )
        return frozenset()


def _held_elsewhere(
    session_map: Any, stems: set[str], sid: str
) -> "tuple[list[str], list[str]] | None":
    """The chat's own keys mapping *sid*, and every own key the map holds.

    None when anyone else may need *sid*: a key outside the chat that maps it (an
    imported copy, a channel thread, another spelling), a map that cannot be read, or
    a crew-log unit the trash holds. Both lists come from one read of the map.
    Blocking file I/O.
    """
    from kiro_crew.crew_log import store as crew_log_store
    from kiro_crew.crew_log.schema import KIND_SESSION

    try:
        mapping = session_map.mapped_sids_by_key()
    except Exception:
        return None
    own_keys: list[str] = []
    own_mapped: list[str] = []
    for key, mapped in mapping.items():
        own = _is_own(key, stems)
        if mapped == sid and not own:
            return None
        if own:
            own_mapped.append(key)
            if mapped == sid:
                own_keys.append(key)
    directory = crew_log_store.unit_dir_for(KIND_SESSION, sid)
    if directory is not None and crew_log_store.is_trash_held(directory):
        return None
    return own_keys, own_mapped


def _served_or_starting(sessions: Any, sid: str, own_mapped: Iterable[str]) -> bool:
    """Whether a live session serves *sid* or one of the chat's own keys has a start in flight.

    Synchronous, with no ``await`` between the two reads, so a start cannot register
    in a gap between them. Raises when the live key list cannot be read.
    """
    if sid in _live_session_ids(sessions):
        return True
    return any(sessions.restoring_start_in_flight(key) for key in own_mapped)


def _carries_mark(session_map: Any, key: str, sid: str) -> bool:
    """Whether *key* maps *sid* and carries the unlanded marker for it."""
    return bool(session_map.sid_unlanded_pending(key)) and session_map.mapped_sid(key) == sid


async def _retire_deleted_chat_record(
    sessions: Any, stems: set[str], sid: str, served: dict[str, Any]
) -> bool:
    session_map = sessions._session_map
    held = await asyncio.to_thread(_held_elsewhere, session_map, stems, sid)
    if held is None:
        return False
    own_keys, own_mapped = held
    provider = served.get(sid)
    if provider is not None and getattr(provider, "_kas_shutdown_unconfirmed", True) is not False:
        return False
    if _served_or_starting(sessions, sid, own_mapped):
        return False
    unmarked = [key for key in own_keys if not _carries_mark(session_map, key, sid)]
    try:
        for key in own_keys:
            session_map.mark_sid_unlanded(key, sid)
        await session_map.aflush()
        landed = all(session_map.sid_unlanded_pending(key) for key in own_keys)
        # A start that read the map before the mark can register while the flush runs.
        if landed and not _served_or_starting(sessions, sid, own_mapped):
            if await asyncio.to_thread(_schedule, sid, delay_secs=0.0):
                return True
    except Exception:
        logger.warning("could not retire KAS record %s; keeping it", sid, exc_info=True)
    # The record is kept, so the map must still resume it: drop the markers this call
    # wrote, and only those.
    try:
        for key in unmarked:
            if _carries_mark(session_map, key, sid):
                session_map.clear_sid_unlanded(key)
        await session_map.aflush()
    except Exception:
        logger.warning(
            "could not clear the not-resume marker of kept KAS record %s", sid, exc_info=True
        )
    return False


async def retire_deleted_chat(
    sessions: Any, history_key: str, proven: Collection[str], served: dict[str, Any]
) -> None:
    """After a chat delete's teardown: schedule each *proven* id's record delete.

    *proven* comes from :func:`proven_chat_records`, read before the teardown. An id
    is kept, with nothing written, when a key outside the chat maps it, the map cannot
    be read or its unit is trash-held; for an id the torn-down slot served (*served*:
    id to the provider captured before the teardown, None when no session was live),
    when that shutdown was not confirmed; and when a live session serves it or an own
    key has a start in flight.
    Otherwise the chat's own keys that still map it are durably marked not to resume
    it, and it is still kept when a mark does not read back, when the live and
    in-flight check, run again after the mark, finds one, or when its delete cannot be
    scheduled. A keep after the mark removes the markers this call wrote, so the map
    still resumes a kept record. Never raises.
    """
    stems = _own_stems(history_key)
    for sid in sorted(proven):
        try:
            if await _retire_deleted_chat_record(sessions, stems, sid, served):
                logger.info(
                    "deleted chat %s: its KAS record %s is due for delete", history_key, sid
                )
        except Exception:
            logger.warning("could not retire KAS record %s; keeping it", sid, exc_info=True)
