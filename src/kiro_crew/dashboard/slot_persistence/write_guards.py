"""The refusals and witnesses that keep a save from writing the wrong thing.

A save runs on a worker thread while the event loop keeps mutating the slot, and a
close, a rebind or a permanent delete can land between its snapshot and its write.
This module owns the checks that decide whether the write may go ahead: the paired
window/queue snapshot and its bounded retry, the stale-queue witness, the rule that
a refusal keeps the state owed, the delete witness (and the lock-free probes fork
and transfer ask before republishing a slot's content), and the registry that makes
a guarded truncating write visible to a close.

New refusal paths for a save belong here.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Literal

from kiro_crew import history_line_writes
from kiro_crew.dashboard.chat_utils import (
    effective_session_key,
    replacement_shares_transcript,
    slot_history_key,
)
from kiro_crew.dashboard.state import _TRANSIENT_ROLES, row_mid
from kiro_crew.execution_context import STRICTEST_MEMORY_MODE
from kiro_crew.history import (
    METADATA_LINE_CORRUPT,
    ROWS_ONLY_DEFERRED_META_KEYS,
    _restore_mtime,
    _safe_mtime,
    transcript_lock_stems,
)
from kiro_crew.messaging.link import is_channel_session_key

if TYPE_CHECKING:
    import asyncio
    from pathlib import Path

    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.dashboard.transcript_binding import TranscriptBinding
    from kiro_crew.history import ConversationLog

logger = logging.getLogger("kiro_crew.dashboard.chat_persistence")


# Bounded retries for taking a consistent (window, _disk_older_count) snapshot
# when _save_slot_to_history runs in the flush executor thread concurrently with
# event-loop mutations. A handful suffices — the only racing mutation is the
# rare >10000-message trim; retries just re-read until the two reads agree.
_FLUSH_SNAPSHOT_RETRIES = 4

# How long a save that holds the transcript lock waits, over all its tries, for the event loop
# to end the step it is in (``_loop_step_over``). Only a stalled loop reaches it, and it is
# well below the time another writer waits for the lock (``history_locks``).
_LOOP_STEP_WAIT_SECONDS = 5.0


class HeaderUnconfirmed(OSError):
    """An append-safe write refused: the header's privacy contract is unverified.

    Raised by the append fallbacks when :func:`tighten_line_for_appends` answers
    ``None`` -- the header could not be read, or still reads looser than the
    slot's retained mode -- so the rows are NOT appended. An ``OSError`` because
    every caller's refusal arm is the one that already handles an unreadable
    header on the same path: the drain reports the rows and the close fails,
    the gate keeps the window owed and the drain retries.
    """

    def __init__(self, history_key: str) -> None:
        super().__init__(
            f"the privacy contract of {history_key} could not be confirmed; "
            "no row is appended under it"
        )


def append_window_rows(
    conv_log: ConversationLog,
    slot: _ChatSlot,
    history_key: str,
    window: list[dict],
    *,
    live_session: str,
) -> int:
    """Land *window*'s rows onto *history_key* append-safely; return how many were new.

    The ONE replay the two append-safe fallbacks share -- the hand-over drain of
    a popped slot whose truncation lost its key, and the commit gate's refusal of
    that same write -- so the rows reach disk through the full save's own
    preparation and never through a second pipeline. In order, under the lock
    the caller already holds: the header is settled first
    (``tighten_line_for_appends`` -- the slot's retained privacy mode created or
    ratcheted onto the line, confirmed by re-read; an unconfirmed header raises
    :class:`HeaderUnconfirmed` and nothing is appended), then each row is built
    by ``_build_message_entry`` exactly as the full save builds it (transient
    roles dropped, redaction, inline images persisted under this transcript's
    ``(dir, stem)``), and appended through ``append_if_absent`` with the built
    entry travelling whole, judged against the live file AND the rotation
    archives so a window reaching past the rotation cut re-lands none of its
    archived rows.

    *window* is the caller's already-filtered snapshot: the note-authorization
    filter (``drop_notes_authorized_elsewhere``) runs where the full save runs
    it, before this call, so a note stamped for another session never reaches
    it. Caller holds ``_locked(history_key)`` (or ``atomic_appends``).
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    if (
        cp._metadata_line.tighten_line_for_appends(
            conv_log, slot, history_key, live_session=live_session
        )
        is None
    ):
        raise HeaderUnconfirmed(history_key)
    path = conv_log._path(history_key)
    attachments = (path.parent, path.stem)
    appended = 0
    for m in window:
        e = cp._build_message_entry(m, attachments=attachments)
        if e is None:
            continue
        if conv_log.append_if_absent(
            history_key,
            str(e.get("role", "")),
            str(e.get("content", "")),
            cls=str(e.get("cls", "") or ""),
            mid=cp.row_mid(e),
            entry=e,
            include_rotated=True,
        ):
            appended += 1
    return appended


def add_unsaved_rows(
    conv_log: ConversationLog, slot: _ChatSlot, history_key: str, line: dict, *, live_session: str
) -> bool:
    """Add the rows that no save of *slot* has written yet, and change nothing else.

    For the last save of a turn whose chat was closed, when the file can hold more than the
    slot knows: another slot went on in it (:func:`went_on_without`), or the chat could not be
    copied again (:func:`snapshot_under_lock`). A full write would take back what was saved,
    renamed or cut there since. ``False`` when *slot* is bound to another transcript by now,
    so that its rows belong there. *line* is the first line of the file. The caller holds the
    transcript lock.
    """
    held = slot.loaded_messages()  # before the mark: a trim in between offers a saved row again
    if slot._disk_row_ids is None:  # no save yet: the window is the one read from the file
        rows = held[slot._disk_window_len :]
    else:
        saved = set(slot._disk_row_ids)
        rows = [row for row in held if _row_id(row) not in saved]
    rows = drop_notes_authorized_elsewhere(slot, rows, live_session)
    if slot_history_key(slot) != history_key:
        return False
    if rows:
        path = conv_log._path(history_key)
        # A channel or job that shares the file brings a closed tab back when the file is newer
        # than the close, and the row of a turn that ended late is no sign of life there.
        shared = slot.linked_session_key or is_channel_session_key(history_key)
        kept_time = _safe_mtime(path) if line.get("closed") and shared else None
        slot._disk_commits += 1
        append_window_rows(conv_log, slot, history_key, rows, live_session=live_session)
        _restore_mtime(path, kept_time)
        slot._disk_window_len = saved_rows_still_held(slot, held)
        slot._disk_row_ids = written_row_ids(held)
    return True


def _row_id(row: dict) -> tuple[str | None, str | None]:
    """What tells *row* from every other one, also after its text changed.

    The time as well: a row from an old file has no id, and a caller can give two rows one.
    """
    return row_mid(row), row.get("ts")


def written_row_ids(window: list[dict]) -> list[tuple[str | None, str | None]]:
    """:func:`_row_id` of each row of *window* that a save writes."""
    return [_row_id(row) for row in window if row.get("role") not in _TRANSIENT_ROLES]


def _same_transcript(observed_key: str, current_key: str) -> bool:
    """Whether two session keys name the same transcript file.

    Raw string equality is too strict: ``slack_<ts>``, ``slack:<ts>`` and the
    bare ``<ts>`` all fold onto one file, and an unbound channel slot is
    observed under the stem spelling and bound to the canonical one later. The
    lock stems are the symmetric identity the delete path itself locks under,
    so a shared stem means a shared file.
    """
    if observed_key == current_key:
        return True
    return bool(set(transcript_lock_stems(observed_key)) & set(transcript_lock_stems(current_key)))


def _observed_file_evidence(
    path_fn,
    meta_fn,
    meta_state_fn,
    observed_key: str,
    known: str,
    *,
    for_save: bool,
) -> SessionDeleteEvidence:
    """What the OBSERVED file (``observed_key``) says about a delete.

    Reached only when the slot's write target has drifted to a DIFFERENT file
    than the one it observed its identity from (a key mismatch). The target file
    is not the evidence then — the observed file is. Stat A instead:

    * A is GONE (``FileNotFoundError``) — A was permanently deleted; the verdict
      is ``deleted``, the drifting save refused.
    * any other ``stat`` failure — A's existence is unverifiable. A save raises
      so its dirty retry stays armed; a lock-free copy probe answers
      ``unverifiable``, which the protective probe maps to a refused copy.
    * A exists and its ``created_at`` differs from the observed ``known`` — A was
      deleted and recreated; ``deleted``. Compared only when ``known`` was
      recorded, so a legacy observation (no ``created_at``) keeps the fail-open
      behavior.
    * A exists with the same identity — the drift to B is legitimate;
      ``present``, the save proceeds.
    * A has a corrupt metadata line — no retry can recover its identity, so the
      established corrupt-line behavior proceeds (``present``). A transiently
      unreadable line raises for a save and is ``unverifiable`` for a copy probe.
    * A returns an empty identity — stat it again. A delete can land between the
      lock-free copy probe's first stat and metadata read; a drifted save holds
      A's and B's lock stems across both reads and the target commit.

    With ``for_save`` every unverifiable arm raises, so a save only ever sees
    ``deleted`` or ``present`` (or ``unobserved`` on a store with no path
    resolver). ``path_fn`` resolves a key to its path; ``meta_fn`` is
    ``get_metadata_status`` and ``meta_state_fn`` is ``metadata_line_state``
    (``None`` on an alternate store without the respective resolver).
    """
    if path_fn is None:
        return "unobserved"
    try:
        # Resolving the path probes the filesystem too (the legacy-alias
        # fallback calls ``exists()``), so its I/O errors take the same
        # fail-closed arms as the stat.
        observed_path = path_fn(observed_key)
        observed_path.stat()
    except FileNotFoundError:
        return "deleted"
    except OSError:
        if for_save:
            raise
        return "unverifiable"
    if meta_fn is None:
        return "present"
    try:
        current_meta, readable = meta_fn(observed_key)
    except Exception as exc:
        if for_save:
            raise OSError(
                f"history metadata for observed session {observed_key} is "
                "transiently unreadable; save deferred for retry"
            ) from exc
        return "unverifiable"
    if not readable:
        try:
            state = meta_state_fn(observed_key) if meta_state_fn is not None else None
        except Exception as exc:
            if for_save:
                raise OSError(
                    f"history metadata state for observed session {observed_key} "
                    "is unavailable; save deferred for retry"
                ) from exc
            return "unverifiable"
        if state == METADATA_LINE_CORRUPT:
            return "present"
        if for_save:
            raise OSError(
                f"history metadata for observed session {observed_key} is "
                "transiently unreadable; save deferred for retry"
            )
        return "unverifiable"
    current = str((current_meta or {}).get("created_at") or "")
    if not current:
        try:
            observed_path.stat()
        except FileNotFoundError:
            return "deleted"
        except OSError:
            if for_save:
                raise
            return "unverifiable"
        return "present"
    if known and current != known:
        return "deleted"
    return "present"


def _stable_durable_queue(slot: _ChatSlot) -> tuple[list[dict], int]:
    """One self-consistent read of *slot*'s durable queue value and its count.

    ``durable_queue_entries`` builds its list entry by entry, so a drain landing
    mid-build could hand back a value the queue never held. Read it twice and
    keep going while the two disagree; the last read is returned when the budget
    is spent, because a self-consistent value is a best effort here, not a
    precondition — the caller-supplied-window path cannot prove its pairing with
    the queue in the first place (see ``expected_disk_older_count``).

    The candidate count rides along because the save SUBTRACTS the two to report
    an over-cap queue, and that difference is only true of one observation.
    """
    entries, candidates = slot.durable_queue_view()
    for _ in range(_FLUSH_SNAPSHOT_RETRIES):
        again, again_candidates = slot.durable_queue_view()
        if again == entries:
            return entries, candidates
        entries, candidates = again, again_candidates
    return entries, candidates


def _keep_owed_after_refusal(slot: _ChatSlot) -> None:
    """Keep a refused save's state owed to the next flush pass.

    A refusal is not a commit, but the periodic flush cannot see the difference:
    ``flush_slot_now`` clears ``_dirty`` on any return that did not raise, and it
    protects itself against clobbering a concurrent mark by comparing
    ``_dirty_gen`` rather than the flag. So a refused pass would clear the dirty
    bit over window rows it never wrote — and the queue signal cannot cover them,
    because the writer that overtook this one has already set
    ``_queue_persisted_sig``, leaving ``queue_persist_pending`` false and the next
    pass short-circuiting with nothing owed. The rows would then wait for the next
    append, and a restart before it loses committed transcript rows.

    Marking the slot dirty here is exactly the concurrent mark that comparison
    exists for: the flag stays true and the generation advances past the one the
    flush captured, so the next pass re-decides against the state that exists.
    Called by the retryable refusals: a stale queued-prompt snapshot, a slot
    replaced before the write committed, and a queue that moved during every
    window snapshot. The permanent declines (delete-won, routing moved) do not
    call it and keep their own semantics, so nothing has to tell a retryable
    refusal from a permanent one.
    """
    slot._dirty = True


def _line_is_this_slots(slot: _ChatSlot, existing_meta: dict) -> bool:
    """Was the metadata line on disk published by *slot* itself?

    ``tab_id`` is the only per-writer mark the line carries: it is minted per
    slot OBJECT (``get_or_create_slot`` assigns a fresh uuid; a rehydrate adopts
    the file's), and every save stamps the writer's own onto the line.
    """
    own_tab_id = getattr(slot, "_tab_id", "") or ""
    return bool(own_tab_id) and existing_meta.get("tab_id") == own_tab_id


def went_on_without(state: DashboardState, slot: _ChatSlot, path: Path) -> bool:
    """Has the transcript of *slot*, whose chat was closed, gone on without it?

    Its turn can end after the chat was opened again, and even closed again. While the chat
    is open, the slot that has the name tells. Later the file at *path* does. The ``tab_id``
    on its line is no proof: a chat that is opened from its file takes the id it finds there.
    """
    if state._slots.get(slot.key) is slot:
        return False
    return replacement_shares_transcript(state, slot.key, slot) or _changed_since_saved(slot, path)


def _changed_since_saved(slot: _ChatSlot, path: Path) -> bool:
    """Has anybody changed the rows, or a field that a chat owns, since *slot* saved to *path*?

    A memory pass notes on the first line how far it has read. That alone is no such change:
    the rows are the ones that the slot left there, and a save keeps the note.
    """
    if slot._disk_left is None or slot._disk_left[0] != str(path):
        return False
    _path, left, line = slot._disk_left
    # Asked first: two edits of the line can leave a file that looks like the one before them.
    now_there = history_line_writes.since(path, left)
    if now_there is None:
        return history_line_writes.file_identity(path) != left
    was, is_now = json.loads(line), json.loads(now_there[1])
    return any(was.get(key) != is_now.get(key) for key in ROWS_ONLY_DEFERRED_META_KEYS)


def _queue_snapshot_is_stale(slot: _ChatSlot, queue_write_basis: int) -> bool:
    """Did another queue writer commit while this save held its snapshot?

    The transcript's file lock orders the queue writers' COMMITS, not their
    reads. The immediate write, the periodic flush pass and ``chat_summary``'s
    own flush each take their own paired (window, queue) snapshot off-loop, so
    the one holding the older queue can acquire the lock second and put that
    older value back on disk. The drift check leaves the newer value owed, so the
    next pass repairs disk — but a restart inside that interval loses an
    acknowledged prompt, which is the whole window the durable queue exists to
    close.

    The signal is the number of times the slot's committed queue value has changed
    (``_queue_commits``), not a comparison against disk or against the live queue,
    because only the commits distinguish the two ways a save's snapshot stops
    describing the present:

    * the QUEUE MOVED — a prompt arrived, or the drain popped one and appended
      its row. Ordinary, and this save's pair was taken while it held; writing it
      is committing a consistent past state the next pass supersedes;
    * another WRITER COMMITTED — the number has moved past *queue_write_basis*, so
      the value this save holds is older than what is already durable and
      writing it would take an acknowledged prompt back off disk.

    Only the second is a loss, so only the second counts. A full save that took
    its copy itself takes it again under the lock and goes on
    (:func:`snapshot_under_lock`). One whose copy may not be taken again is
    refused: nothing written, the queue stays owed by the drift check, and the
    next pass re-decides against the state that exists. The number and not the
    value tells, because two commits can bring the value back: a message that
    waited and has run leaves the queue as it was, and the file with its row.
    ``_queue_persisted_sig`` is written under the routing guard by every path
    that commits the key — the full save and the empty-window metadata merge —
    which is what makes its count the whole writer set rather than the one this
    flag can see.
    """
    return slot._queue_commits != queue_write_basis


def session_transcript_remains(state: DashboardState, slot: _ChatSlot) -> bool:
    """Whether a transcript file is still on disk for this slot's key.

    A narrower question than :func:`session_was_deleted`, and a different one.
    That probe answers "may I republish this slot's content", and collapses three
    outcomes into ``True``: the file is GONE, the file belongs to a NEW
    incarnation, and existence is UNVERIFIABLE. Collapsing them is right there,
    because all three refuse the copy. :func:`session_delete_witness` keeps the
    third apart for a caller that has already written and must know whether its
    write went with the session.

    A caller that has already written a transcript and is now refusing needs the
    distinction, because it decides what it may TRUTHFULLY say. Only "gone" lets
    it report that nothing was kept; the other two leave a file on disk that it
    must neither claim to have removed nor delete — a new incarnation belongs to
    somebody else, and an unverifiable read names nothing it can safely unlink.

    Fails CLOSED toward "something remains": any stat failure other than
    ``FileNotFoundError`` answers ``True``, because the dangerous direction here
    is claiming a clean slate that may not exist. A store with no path resolver
    answers ``False`` — there is no file it can name, so there is nothing to
    disclose.

    Lock-free and a point-in-time reading, exactly like the witness beside it.
    """
    if not state.conversation_log:
        return False
    path_fn = getattr(state.conversation_log, "_path", None)
    if path_fn is None:
        return False
    try:
        path_fn(slot_history_key(slot)).stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


#: What the delete probes could learn about a slot's session file.
#:
#: ``unobserved``   -- the slot never observed its file (fresh slot, no log, no
#:                     path resolver): there is nothing a delete could contradict.
#: ``deleted``      -- definitive: the file is missing, or its readable metadata
#:                     line carries a ``created_at`` that contradicts the identity
#:                     this slot recorded (a fresh incarnation after the delete).
#: ``present``      -- the file is there and its readable line is consistent with
#:                     the identity (legacy metadata that records none included).
#: ``unverifiable`` -- a ``stat`` failure other than missing, or a metadata read
#:                     that failed or was unreadable: existence or identity could
#:                     not be checked either way.
SessionDeleteEvidence = Literal["unobserved", "deleted", "present", "unverifiable"]


def _session_delete_evidence(state: DashboardState, slot: _ChatSlot) -> SessionDeleteEvidence:
    """The one delete witness both probes read; each maps the verdict to its own bool.

    Evidence rule: the slot must have OBSERVED its file on disk
    (``_disk_meta_created_at`` non-empty, or the ``_disk_meta_observed`` bit for
    legacy metadata that records no ``created_at`` -- both recorded at the
    hydrate sites and at committed saves, nowhere else), so a fresh slot is
    never "deleted". Identity alone is the gate -- the window counters take no
    part (fork/transfer set ``_resumed_count`` optimistically after a
    best-effort save that may have failed, and a restored zero-message session
    has all-zero counters). Witnesses, in order: a missing file; an on-disk
    ``created_at`` that differs from the recorded one. Status form for the
    metadata read, so a transient failure does not blank the comparison.

    An EMPTY ``created_at`` is re-stated before it is trusted: this probe is
    lock-free, so a delete can land between its stat and its metadata read, and
    ``get_metadata_status`` reports a file that has just vanished as a GENUINE
    ``({}, True)`` -- by its own contract not an unreadable answer -- which
    would blank the comparison and read a session that is gone as present. The
    re-stat tells the two empties apart: gone is the missing-file witness, still
    there is legacy metadata. The save's own guard needs no equivalent: it reads
    the metadata and stats the path inside ``_locked``, the lock
    ``delete_session`` unlinks under, so no delete can interleave there.

    Lock-free: a permanent delete never un-happens, so ``deleted`` is stable; a
    ``present`` can race a delete landing right after, which is the same
    residual as a delete landing right after the caller's own action completed.
    Identities are compared only when one was RECORDED: a legacy observation
    cannot tell "the same legacy file, stamped since by a sibling's save" from
    a fresh incarnation.
    """
    if not state.conversation_log:
        return "unobserved"
    known = str(getattr(slot, "_disk_meta_created_at", "") or "")
    if not known and not bool(getattr(slot, "_disk_meta_observed", False)):
        return "unobserved"
    path_fn = getattr(state.conversation_log, "_path", None)
    meta_fn = getattr(state.conversation_log, "get_metadata_status", None)
    # The identity was observed under ONE transcript key. If the slot's write
    # target has since drifted to a DIFFERENT key (a cron-born slot whose
    # ``linked_session_key`` lapsed, so ``slot_history_key`` falls back to the
    # ``dashboard:`` spelling and resolves a different file), the observation
    # describes a file other than the one this probe is looking at. Comparing its
    # ``created_at`` against the other file's would read "different file" as
    # "deleted and recreated". But answering "present" outright would lose a
    # race in the other direction: if the user permanently deleted the OBSERVED
    # file and only then did the key drift, the slot still holds that file's rows
    # and the caller would republish them under the current key. So on a mismatch
    # witness the OBSERVED file instead of the current target: gone or recreated
    # means the observed session was deleted; still there with the same identity
    # means the drift is legitimate and the copy proceeds. Gated on a recorded
    # key, so slots hydrated before this field existed keep the prior behavior.
    observed_key = str(getattr(slot, "_disk_meta_key", "") or "")
    if observed_key and not _same_transcript(observed_key, slot_history_key(slot)):
        return _observed_file_evidence(
            path_fn,
            meta_fn,
            getattr(state.conversation_log, "metadata_line_state", None),
            observed_key,
            known,
            for_save=False,
        )
    if path_fn is None:
        # A log without a path resolver (stub/alternate store) cannot witness a
        # delete.
        return "unobserved"
    try:
        path_fn(slot_history_key(slot)).stat()
    except FileNotFoundError:
        return "deleted"
    except OSError:
        return "unverifiable"
    if meta_fn is None:
        return "present"
    try:
        current_meta, readable = meta_fn(slot_history_key(slot))
    except Exception:
        return "unverifiable"
    if not readable:
        return "unverifiable"
    current = str((current_meta or {}).get("created_at") or "")
    if not current:
        try:
            path_fn(slot_history_key(slot)).stat()
        except FileNotFoundError:
            return "deleted"
        except OSError:
            return "unverifiable"
        return "present"
    if known and current != known:
        return "deleted"
    return "present"


class DeleteWitness(Enum):
    """What :func:`session_delete_witness` can tell about a slot's transcript."""

    PRESENT = "present"
    DELETED = "deleted"
    UNVERIFIABLE = "unverifiable"


def session_delete_witness(state: DashboardState, slot: _ChatSlot) -> DeleteWitness:
    """Whether this slot's session was permanently deleted out from under it.

    :func:`_session_delete_evidence` as three answers, which
    :func:`session_was_deleted` collapses for republishers. A caller that has
    already WRITTEN into the transcript and is now deciding what to say needs
    ``deleted`` and ``unverifiable`` apart, because only ``DELETED`` means its
    write went with the session. Merge-back is that caller: its card is in the
    parent's durable hold before it asks, and the hold writer never merges into a
    metadata line whose identity is not the one its slot observed, so after a
    committed write only a delete proven since says the card is lost. An
    unverifiable read is no evidence of one, and answering "deleted" for it would
    deny a merge that landed. ``present`` and ``unobserved`` are ``PRESENT``: a
    slot that never observed its file cannot witness a delete.
    """
    evidence = _session_delete_evidence(state, slot)
    if evidence == "deleted":
        return DeleteWitness.DELETED
    if evidence == "unverifiable":
        return DeleteWitness.UNVERIFIABLE
    return DeleteWitness.PRESENT


def session_was_deleted(state: DashboardState, slot: _ChatSlot) -> bool:
    """True when this slot's session was permanently deleted out from under it.

    The same delete witness as the delete-won guard in
    :func:`_save_slot_to_history`, exposed for callers that REPUBLISH a slot's
    content (fork, transfer export) and cannot rely on observing the guard's
    ``False`` return: the periodic 5s flush can hit the guard first and clear
    ``_dirty``, after which those callers skip their own flush arm entirely and
    would copy from the in-memory window. This probe answers directly, however
    the flush ordering fell out.

    The protective mapping of :func:`_session_delete_evidence`, read through
    :func:`session_delete_witness`: ``deleted`` is True, and so is
    ``unverifiable`` -- identity or existence that cannot be
    checked refuses the copy (fork 409 / transfer ``SnapshotUnstable``, both
    retryable) rather than republishing what may be a deleted conversation
    from the surviving in-memory window. ``present`` and ``unobserved`` are
    False.
    """
    return session_delete_witness(state, slot) is not DeleteWitness.PRESENT


def session_deletion_confirmed(state: DashboardState, slot: _ChatSlot) -> bool:
    """True only on DEFINITIVE delete evidence; anything unverifiable is False.

    The destructive mapping of :func:`_session_delete_evidence`, the mirror of
    :func:`session_was_deleted`'s. Fork and the transfer export refuse a COPY
    on True, so an unverifiable probe (a transient stat or metadata failure)
    safely answers True there -- the copy is retryable. The close/cleanup
    archive arms DISCARD a popped slot's unsaved tail on True, so the same
    unverifiable probe must answer False and route them to their restore/retry
    handling instead: only ``deleted`` -- a missing file, or readable metadata
    whose ``created_at`` contradicts the identity this slot recorded -- is
    evidence a delete actually happened. ``present``, ``unobserved`` and
    ``unverifiable`` are all False.
    """
    return _session_delete_evidence(state, slot) == "deleted"


def register_guarded_history_write(slot: _ChatSlot, save: "asyncio.Future[bool]") -> None:
    """Make a truncating write visible to a retraction of this slot's name.

    A close fences the slot, then waits for every future in this registry to
    finish before it pops the name. A write that is not registered here is
    invisible to that wait, so the close can pop while the write is still on its
    way to the rename and a same-name replacement then adopts the truncated
    transcript.

    The registry holds FUTURES, not a count: a count released in an awaiter's
    ``finally`` reads zero as soon as that awaiter is cancelled, while the worker
    thread it dispatched runs on. A future completes when the thread returns,
    whatever happened to the awaiter.

    Anything that is not a real set is treated as an absent registry: a
    compatibility caller may pass a slot double that synthesizes attributes, and
    a synthesized object must not reach the done callback.
    """
    writes = getattr(slot, "_guarded_history_writes", None)
    if not isinstance(writes, set):
        writes = set()
        slot._guarded_history_writes = writes
    writes.add(save)
    save.add_done_callback(writes.discard)


def _loaded_window(slot: _ChatSlot) -> list[dict]:
    """The window in memory, without loading a pending one.

    A restored row whose window was never loaded holds no row that is not
    already on disk, so its save takes the metadata-only merge and leaves the
    transcript as it is. Loading the window here instead would read a whole
    transcript in the flush thread for a save that writes none of it.
    """
    loaded = getattr(slot, "loaded_messages", None)
    return loaded() if callable(loaded) else slot.messages


def paired_window_snapshot(
    slot: _ChatSlot,
    messages: list[dict] | None,
    expected_disk_older_count: int | None,
) -> tuple[list[dict], list[dict], int, int] | None:
    """One save's ``(window, queue, queue candidates, disk_older)``, or ``None``.

    ``None`` refuses the save: nothing may be written, the reason is logged here,
    and the refusal the periodic flush could read as a commit keeps the state owed.
    *expected_disk_older_count* is :func:`_save_slot_to_history`'s pairing
    contract for a caller-supplied *messages* snapshot.
    """
    # Snapshot the window and its disk-older count CONSISTENTLY. The save
    # may run in the flush executor thread while _flush_segment (reassigns
    # slot.messages) or append (trims the front AND bumps _disk_older_count)
    # run on the event loop. A trim is the only mutation that changes the
    # window/_disk_older_count relationship, so we read _disk_older_count,
    # snapshot the window, then confirm _disk_older_count is unchanged; a small
    # bounded retry closes the race without locks (slot._lock is an asyncio.Lock
    # and so cannot be acquired from this thread). An explicit snapshot is
    # internally consistent by construction, but its PAIRING with the frozen
    # prefix boundary is not -- see the save's ``expected_disk_older_count``.
    #
    # The QUEUE is snapshotted in the same stretch, and for the same reason at a
    # different boundary: the drain pops an entry and appends its user row in
    # one event-loop step, so the two halves only ever agree in a pair taken
    # while no drain ran between them. Reading the queue separately from the
    # window is what lets a file commit BOTH halves missing -- window frozen
    # before the drain, queue read after it -- which is the prompt disappearing
    # with no row, the exact loss this key exists to prevent. The pair is
    # therefore proven, not assumed: read the queue, snapshot the window, read
    # the queue again, and retry while the two queue reads disagree.
    if messages is not None:
        window = list(messages)
        # A caller-supplied window was frozen before this call, so the save
        # cannot prove ITS pairing with the queue -- the same limitation the
        # frozen-prefix boundary has here, which is why callers that freeze
        # across an await pass ``expected_disk_older_count``. Take the queue as
        # a self-consistent value and let the caller own the pairing.
        queue_snapshot, queue_candidates = _stable_durable_queue(slot)
        disk_older = slot._disk_older_count
        if expected_disk_older_count is not None and disk_older != expected_disk_older_count:
            # The window hit the cap and trimmed while this save was in flight,
            # so the trimmed rows are now credited to the frozen prefix AND
            # still present at the head of the frozen snapshot. Writing would
            # duplicate them. Refuse like the save's other guards: nothing written, and
            # the caller (which holds the retryable-503 contract) re-decides
            # against the state that actually exists.
            logger.warning(
                "Slot %s save refused: frozen prefix moved from %d to %d during the write",
                slot.key,
                expected_disk_older_count,
                disk_older,
            )
            return None
    else:
        for _ in range(_FLUSH_SNAPSHOT_RETRIES):
            disk_older = slot._disk_older_count
            queue_snapshot, queue_candidates = slot.durable_queue_view()
            window = list(_loaded_window(slot))
            if (
                slot._disk_older_count == disk_older
                and slot.durable_queue_view()[0] == queue_snapshot
            ):
                break
        else:
            disk_older = slot._disk_older_count
            queue_snapshot, queue_candidates = slot.durable_queue_view()
            window = list(_loaded_window(slot))
            if slot.durable_queue_view()[0] != queue_snapshot:
                # The pair could not be proven inside the retry budget. Refuse
                # rather than commit a file that may show neither the entry nor
                # its row: nothing is written, the queue stays owed by the drift
                # check, and the next flush pass re-decides against the state
                # that actually exists.
                logger.warning(
                    "Slot %s save refused: the queue moved during every window snapshot",
                    slot.key,
                )
                _keep_owed_after_refusal(slot)
                return None
    return window, queue_snapshot, queue_candidates, disk_older


def saved_rows_still_held(slot: _ChatSlot, window: list[dict]) -> int:
    """How many rows of the saved *window* the slot's window still holds.

    ``len(window)`` unless the window's front was folded into the frozen prefix
    while the save wrote (``slot_transcript._fold_head``: the cap trim, or the
    idle release). Those rows left the window, so counting them as its on-disk
    part would let a later fold credit rows that were never saved. Rows are
    matched by identity: the snapshot holds the very row objects the window does.
    """
    held = slot._messages
    if not window or not held or held[0] is window[0]:
        return len(window)
    first = held[0]
    for i, row in enumerate(window):
        if row is first:
            return len(window) - i
    return len(window)


def rotation_generation(meta: object) -> int:
    """The ``rotation_generation`` of metadata line *meta*; 0 when it has none or no number."""
    try:
        return int(meta.get("rotation_generation", 0) or 0) if isinstance(meta, dict) else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def may_have_rotated_unseen(conv_log, history_key: str) -> bool:
    """Whether a transcript pinned at generation 0 rotated after the edit read it.

    Every rotation advances the generation, a file with no metadata line included,
    so the pin catches it; the edit's own probe refused archived rows, so any now
    also mean a rotation landed.
    """
    from kiro_crew.dashboard.chat_rewind import _rotated

    return _rotated(conv_log, history_key)


def prefix_rows_after_rotation(
    slot: _ChatSlot, path: Path, existing_meta: dict, generation: int, window: list[dict]
) -> int | None:
    """How many rows a save keeps as its frozen prefix after a rotation, or ``None`` for none.

    ``_disk_older_count`` counts the rows older than the window in the transcript
    at ``rotation_generation`` *generation* (``slot._disk_older_generation``). A
    size rotation by another writer (``ConversationLog.append``: a workflow or cron
    result, a channel turn) keeps only the newest rows and advances that
    generation, so the count can then name rows the window holds, and a save that
    copies that many writes them twice. On another generation the prefix is the
    rows above the last copy of the window's first row (an earlier one is an
    older twin or an earlier save's duplicate), else above the first copy of any
    other window row (the first row reads differently on disk, or the rotation
    took it). With no copy it is 0 when the window had rows on disk, since the
    rotation took the older rows with it, and every row when it had none.
    ``None``, keep the count, on the same generation. The caller never raises
    the count. Called under the lock; *existing_meta* is the line read there.
    """
    if not existing_meta or rotation_generation(existing_meta) == generation:
        return None
    from kiro_crew import history_state_line
    from kiro_crew.history_projection import _split_transcript_head

    try:
        data = path.read_bytes()
    except OSError:
        return None
    try:
        lines, _undecodable = _split_transcript_head(data)
    except UnicodeDecodeError:
        # Rows that are not UTF-8 read as U+FFFD, as the full read gives them
        # (the save repairs such a file before it writes): counting them here
        # must not fail every save of the chat.
        text = data.decode("utf-8", errors="replace")
        lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines(keepends=True)
    del data
    # A state line is no row, so it takes no place in the count.
    lines[1:] = [line for line in lines[1:] if not history_state_line.is_line(line)]

    def key(row: dict) -> object:
        if mid := row_mid(row):
            return mid
        content = row.get("content")
        return (row.get("ts"), row.get("role"), content) if isinstance(content, str) else None

    keys = [key(row) for row in window if row.get("role") not in _TRANSIENT_ROLES]
    first_key, held = (keys[0] if keys else None), set(keys) - {None}
    found = other = None
    for i, line in enumerate(lines[1:] if held else ()):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or (row_key := key(row)) not in held:
            continue
        if row_key == first_key:
            found = i
        elif other is None:
            other = i
    if found is not None or other is not None:
        return found if found is not None else other
    if any(row.get("role") not in _TRANSIENT_ROLES for row in window[: slot._disk_window_len]):
        return 0
    return max(0, len(lines) - 1)


def routing_snapshot(slot: _ChatSlot) -> tuple[str, str, TranscriptBinding]:
    """``(live_session, history_key, binding)``, all from ONE observation of the routing.

    *binding* is ``slot._binding`` as of that same observation (see
    ``metadata_line.autocompact_fold``).
    """
    # Authorization and the write target must come from ONE observation of the
    # routing. Both keys derive from ``slot.linked_session_key``, which the event
    # loop rebinds with no running gate, so reading it per row -- or again when
    # the write target is resolved -- authorizes rows against one session and
    # then writes the file of another. Snapshot-then-confirm with the same
    # bounded retry the window pair uses. The two keys
    # stay DISTINCT: collapsing them would send a channel-born slot the
    # dashboard could not bind to the phantom file ``slot_history_key`` exists
    # to avoid.
    for _ in range(_FLUSH_SNAPSHOT_RETRIES):
        routing = getattr(slot, "linked_session_key", "")
        live_session = effective_session_key(slot)
        history_key = slot_history_key(slot)
        binding = slot._binding
        if getattr(slot, "linked_session_key", "") == routing:
            break
    return live_session, history_key, binding


def drop_notes_authorized_elsewhere(
    slot: _ChatSlot, window: list[dict], live_session: str
) -> list[dict]:
    """*window* without the note rows authorized for a session other than *live_session*."""
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    # Filter the SNAPSHOT, never slot.messages: this may run in the flush
    # executor thread, where mutating the live window is exactly the race the
    # window snapshot exists to avoid. A note row whose slot was rebound after
    # the write must not be persisted into the session it now routes to; the
    # drain drops it from the live window on the event loop.
    kept = [m for m in window if not cp._note_authorized_elsewhere(m.get("meta"), live_session)]
    dropped_notes = len(window) - len(kept)
    window = kept
    if dropped_notes:
        # Count-gated exactly like the drain's own denial (`_ChatSlot.drain`, state_parts/slot_turns.py). This is
        # the PERIODIC save path, so an ungated emit would record a denial on every
        # save of every slot, and the same row would re-emit on each one until the
        # loop-side drain removes it from slot.messages. ``critical`` stays default
        # False: a denial must never be able to fail a save that is otherwise
        # correct. Nothing raises or returns early here either, so the authorized
        # remainder still persists. Called directly rather than through loop
        # plumbing because sel is pure threading -- unlike the slot's asyncio lock,
        # it is safe from this executor thread. Only the slot key and a count
        # are recorded; note content never enters the audit line.
        cp.sel().log_api_access(
            caller="dashboard",
            operation="note_save_drop",
            outcome="denied",
            source="app_isolation",
            resources=f"slot={slot.key} dropped={dropped_notes}",
            error="slot was rebound to another session after the note was written",
        )
        logger.warning(
            "Slot %s dropped %d note row(s) from a save: authorized elsewhere, "
            "slot now routes to %s",
            slot.key,
            dropped_notes,
            live_session,
        )
    return window


@dataclass(frozen=True, eq=False)
class AppliedSwap:
    """A committed Regenerate swap that memory does not show yet.

    The replace write commits in a worker thread; the event loop removes the
    retired rows and gives the reply its variants only when the await returns.
    Until then ``slot.messages`` still holds the pre-swap window, so a save
    taking its snapshot in that stretch needs this record to write the window
    the swap committed.

    *added* are rows the write put after the window that memory does not hold yet
    (a decision card's answer, written before it is appended): a re-taken copy gets
    each one, told by ``meta.mid`` (memory's own copy when it holds one). They
    go right after *after*, the window's last row when the write copied it (first when
    the window was empty), so a row that arrived since stays after them; at the end
    when *after* has left the window.
    """

    retired: tuple[dict, ...]
    reply: dict
    swapped: dict
    added: tuple[dict, ...] = ()
    after: dict | None = None


def swap_basis(slot: _ChatSlot) -> tuple[int, AppliedSwap | None]:
    """What a save must read BEFORE it copies the window, so the check under the
    transcript lock can tell whether a swap committed after the copy."""
    return slot._window_swap_epoch, slot._window_swap_applying


def publish_swap(slot: _ChatSlot, swap: AppliedSwap) -> None:
    """Record a committed swap. Call it under the transcript lock, as the
    replace write's ``after_commit_under_lock`` hook, so every save that takes
    the lock after the commit sees it. The record is assigned before the epoch
    moves: a save that reads the new epoch also reads the record."""
    slot._window_swap_applying = swap
    slot._window_swap_epoch += 1


def finish_swap(slot: _ChatSlot) -> None:
    """Memory now shows the swap (on the event loop, after the await): a window
    copied from here on is the post-swap window and needs no correction."""
    slot._window_swap_applying = None


def snapshot_predates_swap(slot: _ChatSlot, basis: tuple[int, AppliedSwap | None]) -> bool:
    """Whether a window copied at *basis* may hold rows a committed swap retired.

    True when a swap committed after the copy (the epoch moved), or when the
    copy or the present falls in a swap's commit-to-memory stretch.
    """
    epoch, applying = basis
    return (
        epoch != slot._window_swap_epoch
        or applying is not None
        or slot._window_swap_applying is not None
    )


def apply_committed_swap(window: list[dict], swap: AppliedSwap | None) -> list[dict]:
    """*window*, copied from memory, as *swap* committed it: retired rows out,
    the reply carrying its variants. Unchanged when *swap* is ``None``.
    Matched by identity: a window copy is a shallow copy of the live rows.

    *swap* is the record read BEFORE the window was copied: the event loop can
    apply the swap to memory and clear the slot's record while the copy is
    taken, so re-reading the record afterwards could find it gone and leave a
    pre-swap copy uncorrected. Applying the captured record to a copy that
    already shows the swap changes nothing.
    """
    if swap is None:
        return window
    retired = {id(row) for row in swap.retired}
    out = [swap.swapped if row is swap.reply else row for row in window if id(row) not in retired]
    if not swap.added:
        return out
    # Memory's own copy, when the copy already holds one, goes where the write put the
    # row too: it may have been taken mid-append, at the window's tail.
    mids = {row_mid(row) for row in swap.added}
    held = {row_mid(row): row for row in out if row_mid(row) in mids}
    out = [row for row in out if row_mid(row) not in mids]
    placed = [held.get(row_mid(row), row) for row in swap.added]
    at = (
        0
        if swap.after is None
        else next((i + 1 for i, row in enumerate(out) if row is swap.after), len(out))
    )
    return out[:at] + placed + out[at:]


def _loop_step_over(state: DashboardState, give_up_at: float) -> bool:
    """Wait until the step ends that the event loop is in now; ``False`` when it stalls.

    At once on the loop's own thread, and when no loop serves the dashboard.
    """
    loop = state.serving_loop
    if loop is None or loop is state._running_loop() or not loop.is_running():
        return True
    over = threading.Event()
    try:
        loop.call_soon_threadsafe(over.set)
    except RuntimeError:  # closed since: it is in no step
        return True
    return over.wait(max(0.0, give_up_at - time.monotonic()))


def snapshot_under_lock(
    state: DashboardState, slot: _ChatSlot, live_session: str
) -> tuple[list[dict], list[dict], int, int] | None:
    """:func:`paired_window_snapshot` again, for a save that holds the transcript lock.

    For a save whose first copy another save of *slot* overtook while it waited for
    the lock. That save wrote a copy of the live slot, or a swap this copy gets as well
    (:func:`apply_committed_swap`), and none commits while this one holds the lock, so a
    copy taken now is at least as new as the file. Not for a caller's own *messages*,
    which cannot be taken again, nor after an edit's rewrite, which is in the file before
    the slot shows it. The event loop can bind the slot to another transcript while the
    copy is taken, so whether the file is still the slot's is a question for afterwards.
    ``None`` when no whole copy can be made: the slot is kept owed as there.

    The file can hold a waiting message that the loop is handing to its turn. It leaves the
    queue and gets its row in one step of the loop, and a copy made here in the middle of
    that step has neither. So the queue is read, that step ends, and only a copy with the
    same queue counts: a message that is not in it has its row by then, or was removed.
    """
    give_up_at = time.monotonic() + _LOOP_STEP_WAIT_SECONDS
    for _ in range(_FLUSH_SNAPSHOT_RETRIES):
        queue = slot.durable_queue_view()[0]
        if not _loop_step_over(state, give_up_at):
            break
        # Captured before the copy, not re-read after it (see ``apply_committed_swap``).
        applying = slot._window_swap_applying
        taken = paired_window_snapshot(slot, None, None)
        if taken is None:
            return None
        window, queue_snapshot, queue_candidates, disk_older = taken
        if queue_snapshot == queue:
            window = apply_committed_swap(
                drop_notes_authorized_elsewhere(slot, window, live_session), applying
            )
            return window, queue_snapshot, queue_candidates, disk_older
    logger.warning("Slot %s: no whole copy of the chat under its lock", slot.key)
    _keep_owed_after_refusal(slot)
    return None


def read_line_for_save(
    conv_log: ConversationLog, slot: _ChatSlot, history_key: str
) -> tuple[dict, bool, bool]:
    """``(existing_meta, readable, corrupt)`` for the line a full save folds.

    Called under the transcript lock. Raises ``OSError`` for a transiently
    unreadable line, so the save fails and stays owed instead of relabelling a
    line it cannot read; a CORRUPT line comes back as the strictest-mode stand-in
    the save rewrites it under.
    """
    # Status form, not bare ``get_metadata``: the delete-won identity
    # comparison below is exactly the "empty result triggers something
    # destructive" case that ``get_metadata_status`` exists for — a
    # transient read failure returns ``{}`` from the bare getter,
    # indistinguishable from "no metadata", which would blank the
    # identity check and let a pending save overwrite a replacement
    # session with deleted content.
    existing_meta, _meta_readable = conv_log.get_metadata_status(history_key)
    # Set when the first line is bytes that are not JSON: this save
    # REWRITES it (below) instead of deferring, because no retry will
    # ever read it and a save that keeps deferring never persists a row
    # again -- ``closed`` never lands and the tab resurrects on restart.
    _line_corrupt = False
    if not _meta_readable:
        # The line EXISTS but could not be read (``get_metadata_status``
        # reports an absent file as readable-and-empty). Everything
        # the save folds from ``existing_meta`` -- the ``memory_mode`` ratchet
        # above all -- and an empty dict would read as ``persistent``,
        # so a transient read failure on a restricted line would let this
        # save relabel it persistent and stamp a store name on it: the
        # one write the ratchet exists to make impossible. Fail CLOSED
        # the way the identity check below does: raise, so the outer
        # handler leaves ``_dirty`` armed and the flush retries once the
        # read clears, rather than returning False and dropping rows.
        # Only a line the companion state read calls CORRUPT is treated
        # otherwise; a disagreement between the two reads (the file
        # changed in between) stays transient.
        if conv_log.metadata_line_state(history_key) != METADATA_LINE_CORRUPT:
            raise OSError(
                f"history metadata for {history_key} is transiently unreadable; "
                "cannot vouch for the line's privacy contract before writing -- "
                "save deferred for retry"
            )
        logger.warning(
            "Slot %s: history metadata line for %s is corrupt (not JSON); "
            "rewriting it under the %s mode so the transcript's rows can land",
            slot.key,
            history_key,
            STRICTEST_MEMORY_MODE,
        )
        _line_corrupt = True
        # The line as this save will rebuild it, in place of the empty
        # dict: no identity (``created_at`` comes from the slot's own),
        # no store, and the STRICTEST mode. The line's real contract is
        # unknowable and the ratchet forbids relabelling it looser, so
        # the strictest mode is the only value the rewrite may carry;
        # every fold the save makes -- the full rebuild's, the rows-only carry's --
        # reads it from here. The rows after the corrupt line are kept
        # by the frozen-prefix read, which skips the first line by
        # position.
        existing_meta = {"memory_mode": STRICTEST_MEMORY_MODE}
    return existing_meta, _meta_readable, _line_corrupt


def delete_won(
    slot: _ChatSlot,
    path: Path,
    existing_meta: dict,
    *,
    meta_readable: bool,
    line_corrupt: bool,
    history_key: str,
    conv_log: "ConversationLog",
) -> bool:
    """Whether a permanent delete won the race this save lost; logged when it did.

    ``conv_log`` is required: the drift witness stats the OBSERVED file through
    it, so a caller that omitted it would silently skip that witness.

    Called under the transcript lock. Raises ``OSError`` when the file exists but
    its identity cannot be read, so the save stays owed instead of writing over an
    incarnation it cannot verify.
    """
    # ── Delete-won guard ────────────────────────────────────────────
    # ``delete_session`` unlinks the session file under the SAME
    # ``_locked`` region and deliberately leaves no tombstone (its
    # docstring notes a concurrent writer can recreate the session
    # once it releases the lock). ``save_slot_off_loop`` routes
    # on-loop callers to a worker thread that takes the PATIENT
    # acquire, so this save can legitimately sit waiting while a
    # permanent delete runs to completion ahead of it — writing now
    # would silently undo a delete that already reported success,
    # resurrecting the conversation in Older Sessions. A missing
    # file alone is NOT that signal: a brand-new slot's first save
    # also starts with no file. The abort therefore requires
    # evidence that this slot has OBSERVED its session file on disk
    # (``_disk_meta_created_at`` or ``_disk_meta_observed``, see
    # below). A fresh slot has neither and proceeds with a normal
    # first create. (``path`` is resolved after the delete, so for a
    # legacy-aliased Slack key it may name the canonical file rather
    # than the legacy one the delete unlinked — both are gone, so
    # the answer is the same.) Returning cleanly (no mkdir, no
    # write, no raise) lets the flush loop clear ``_dirty`` so the
    # delete's reported success stands; the ``False`` return lets
    # callers that must CONFIRM durability (fork, transfer export)
    # distinguish this skip from a committed write. Only a missing
    # file counts as the delete witness — any other ``stat`` failure
    # (permissions, device not ready) propagates to the outer
    # handler, which re-raises and leaves the retry armed.
    _delete_won = False
    # Evidence is the slot having OBSERVED its file on disk, and
    # ``_disk_meta_created_at`` is that observation: recorded exactly
    # at the hydrate sites and at each committed save, nowhere else.
    # Identity ALONE is the gate. The window counters take no part in
    # it, in either direction: fork/transfer set ``_resumed_count``
    # optimistically after a best-effort first save (a transient
    # failure would read as "was on disk, now gone" and eat the retry
    # best-effort re-armed), and a restored ZERO-message session has
    # all-zero counters while its delete must still win against the
    # save of its first message.
    _known = slot._disk_meta_created_at
    # ``created_at`` is the identity, but legacy metadata carries none
    # — the observation BIT is the evidence there, so a save racing a
    # permanent delete cannot recreate a legacy transcript through the
    # "no identity recorded" gap. The missing-file witness needs only
    # the observation; the identity COMPARISON below still needs the
    # recorded ``created_at``.
    # The identity was observed under one transcript key. If this save's write
    # target (``history_key``) is a DIFFERENT key than the one observed, the
    # observation describes another file: a cron-born slot whose
    # ``linked_session_key`` lapsed now routes to the ``dashboard:`` fallback,
    # a legitimately-existing file with its own ``created_at``. Reading that
    # file's identity as a delete-recreate of the observed one would skip every
    # save of a live session. But returning "not deleted" outright loses the
    # opposite race: if the user permanently deleted the OBSERVED file and only
    # then did the key drift, the slot still holds that file's rows and this save
    # would merge them into the drifted target, resurrecting deleted content. So
    # on a mismatch witness the OBSERVED file: gone or recreated means its
    # session was deleted and the save is refused; still there with the same
    # identity means the drift is legitimate and the save proceeds. Gated on a
    # recorded key, so slots hydrated before this field existed keep the prior
    # behavior; a genuine delete-and-recreate is the SAME key with a new
    # ``created_at``, still caught below.
    _observed_key = getattr(slot, "_disk_meta_key", "") or ""
    if _observed_key and not _same_transcript(_observed_key, history_key):
        _path_fn = getattr(conv_log, "_path", None)
        _meta_fn = getattr(conv_log, "get_metadata_status", None)
        if (
            _observed_file_evidence(
                _path_fn,
                _meta_fn,
                getattr(conv_log, "metadata_line_state", None),
                _observed_key,
                str(_known or ""),
                for_save=True,
            )
            != "deleted"
        ):
            # The save proceeds against the drifted target, but the
            # frozen-prefix cache describes the OBSERVED file: its fast path
            # keys on mtime/size only, so a target whose stat happens to match
            # would skip reading the target and drop its rows. Drop the cache
            # so the merge reads the file it is about to overwrite.
            slot._frozen_prefix_cache = None
            return False
        # The observed file is gone or recreated: the write target drifted away
        # from a session the user permanently deleted. Log at WARNING so the
        # refused merge into the drifted target is visible: this line is the
        # only operator signal that it happened.
        logger.warning(
            "Skipping history save for %s (slot=%s): write target drifted from "
            "deleted session %s; refusing to merge its rows into the new target",
            history_key,
            slot.key,
            _observed_key,
        )
        return True
    if _known or slot._disk_meta_observed:
        try:
            path.stat()
        except FileNotFoundError:
            _delete_won = True
        else:
            # The file EXISTS but may not be the one this slot knows: a
            # permanent delete followed by another writer's append (a
            # channel/cron ``append_off_loop``) creates a FRESH file
            # with a new metadata ``created_at``. Merging this slot's
            # window into that file would restore the deleted
            # conversation into the new transcript. ``created_at`` is
            # the file's identity — the save always carries the on-disk
            # value forward, so for a continuously-existing file it
            # never changes. An UNREADABLE metadata line fails CLOSED:
            # the identity cannot be verified, so the save must not
            # proceed — raising (rather than returning False) leaves
            # ``_dirty`` armed via the outer handler, so the flush
            # retries once the transient read failure clears, instead
            # of the delete-won path discarding the content. A
            # readable-but-absent ``created_at`` (legacy meta) fails
            # open for an EXISTING file only — a missing file is the
            # legacy delete witness via the observation bit above. A
            # CORRUPT line (``line_corrupt``) carries no identity to
            # compare and is rewritten by this save; it fails open here
            # like a legacy line does, since a fresh incarnation minted
            # by another writer after a delete starts with a valid line.
            if not meta_readable and not line_corrupt:
                raise OSError(
                    f"history metadata for {history_key} is transiently "
                    "unreadable; cannot verify the session's identity "
                    "before writing — save deferred for retry"
                )
            _current = str(existing_meta.get("created_at") or "")
            # Compare identities only when one was RECORDED: a legacy
            # observation (``_known`` empty) cannot distinguish "the
            # same legacy file, stamped with a ``created_at`` by a
            # sibling's save since" from "a fresh incarnation born
            # after a delete" — fail open for the existing file,
            # matching the documented legacy behavior above. The
            # missing-file witness is the legacy delete evidence.
            if _known and _current and _current != _known:
                _delete_won = True
    if _delete_won:
        # WARNING, with the slot key: for a slot the delete's cleanup
        # could not pop (e.g. a cron-linked tab whose slot key does not
        # match any spelling the cleanup probes), every later save of
        # new activity aborts here — the slot's in-memory content is
        # not durable, and this line is the only operator-visible
        # evidence of that.
        logger.warning(
            "Skipping history save for %s (slot=%s): the session was "
            "permanently deleted while this save awaited the lock",
            history_key,
            slot.key,
        )
    return _delete_won
