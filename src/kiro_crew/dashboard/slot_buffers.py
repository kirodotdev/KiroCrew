"""Live delivery and deferred-context buffers for dashboard chat slots."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import validation
from kiro_crew.history_derivation import TRANSCRIPT_HEADER_MAX_BYTES
from kiro_crew.history_projection import METADATA_LINE_CORRUPT, metadata_record_for_update
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.security import redact
from kiro_crew.sel import sel
from kiro_crew.session_directive import SECTION_MARKER_ROLE
from kiro_crew.session_lifecycle import STOP_DECLINED_KEY_MAX_CHARS

logger = logging.getLogger(__name__)

# Bounds the visible lines a caller can park on one in-flight turn. Matches the
# per-source context cap so neither half of /note outlives the other by much.
# Lives here (not chat_handlers) so the persistence restore path can enforce the
# same cap on notes read back from disk without importing the handler module.
MAX_DEFERRED_NOTES = 10

# Per-string bound on a DEFERRED note's content, enforced AT THE ENQUEUE
# BOUNDARY (the /note handler rejects an over-bound deferred note before any
# 200 is issued). The durable copy is then always written VERBATIM — never
# truncated — because the 200 promises delivery of the accepted content, and a
# restart that replays altered (elided) content breaks that promise as surely
# as dropping the note. The bound is what keeps the metadata line small (it is
# read and rewritten whole under the cross-process history lock on every /note
# POST): 2x the bound per note, at most 2x MAX_DEFERRED_NOTES entries.
MAX_DEFERRED_NOTE_CHARS = 4000
MAX_DEFERRED_NOTE_ID_CHARS = 12
MAX_DEFERRED_NOTE_CLASS_CHARS = 64
MAX_DEFERRED_NOTE_SESSION_CHARS = STOP_DECLINED_KEY_MAX_CHARS

# A held note carrying this key is kept back by the flush. ``deliver_note``
# sets it on a note it makes durable before acknowledging and clears it once
# that write settles, so no turn end shows the note, or hands it to the
# slot's agent, while the write can still fail or find its source chat
# private. Only that write makes it durable (persistable_deferred_notes), and
# the serializers copy named fields, so the key itself never reaches disk.
AWAITING_DURABLE_WRITE = "awaiting_durable_write"

# Ceiling on the plain notes in the durable hold: live notes (<= the cap) plus
# entries retained for delivered-but-unsaved rows (<= the cap under normal save
# cadence). Exceeding it means saves have not landed for multiple full turn
# cycles; the enqueue path REFUSES new holds at that point rather than evicting
# a retained entry, because every retained entry is the only durable copy of a
# 200-acknowledged note.
_MAX_PLAIN_DURABLE_HOLD_ENTRIES = 2 * MAX_DEFERRED_NOTES

# Hard ceiling on the durable hold's whole entry count: the plain notes above,
# plus one live cap of merge cards, which keep their entries until a full save
# proves their row and so can outlive the save cadence that retires plain
# notes: a consumed card whose row left every window before any save stamped it
# delivered can remain on disk until a restart restores and re-flushes its row
# for a later full save to prove and retire. Only merge cards may fill the third share.
_MAX_DURABLE_HOLD_ENTRIES = _MAX_PLAIN_DURABLE_HOLD_ENTRIES + MAX_DEFERRED_NOTES

# The ``meta`` key on a note row that a merged fork wrote into its parent. The
# merge planner reads it to learn which fork messages the parent already has,
# and the dashboard reads it to label the card.
MERGED_FROM_META_KEY = "mergedFrom"

# Marks a note row a follow-up note chip wrote; the dashboard reads that row as the
# person's answer to the chips above it, so it stops offering them.
OPTION_ACTION_META_KEY = "optionAction"
OPTION_ACTION_NOTE = "note"

#: Longest slot key kept verbatim. A transcript is ``<stem>.jsonl``: the stem
#: is ``dashboard_<key>`` for a dashboard slot and the key itself for a channel
#: slot, and filesystems refuse a name over 255 bytes (ENAMETOOLONG). So a key
#: longer than this could never have had a transcript of either kind; only such
#: a key is shortened by ``state._normalize_slot_key``, the fold every slot key
#: passes through, and a key whose transcript may already exist keeps its
#: spelling so a restart still finds it. Lives here rather than beside that fold
#: because ``state`` imports this module, and a merged-fork block's slot key is
#: bounded by it too: the block names a slot key, so it takes the slot-key bound.
MAX_SLOT_KEY_CHARS = 255 - len(".jsonl")

#: The longest message key a merged-fork block may name, and a merge request carry.
MERGED_FROM_MAX_KEY_CHARS = 256
MERGED_FROM_MAX_TITLE_CHARS = 200
MERGED_FROM_MAX_CREATED_AT_CHARS = 128
_MERGE_DIGEST_CHARS = 64
_LOWERCASE_HEX_DIGITS = frozenset("0123456789abcdef")

#: The longest parent session key a fork keeps: the session-key bound the note hold uses.
MAX_FORK_PARENT_KEY_CHARS = STOP_DECLINED_KEY_MAX_CHARS

#: The most of the metadata line a turn's opening-row copy may take, measured as
#: the line encodes it (JSON with ASCII escaping): ``pinned_memory.HEADER_MAX_BYTES``
#: (the 64 KiB ``TRANSCRIPT_HEADER_MAX_BYTES`` less 8 KiB for the line's other
#: fields), less 8 KiB more so a chat holding this copy still has room for a pin.
TURN_PROMPT_LINE_MAX_BYTES = TRANSCRIPT_HEADER_MAX_BYTES - 16 * 1024


def turn_prompt_for_line(prompt: dict[str, Any] | None) -> dict[str, Any] | None:
    """*prompt* when the metadata line can carry it as ``turn_in_flight_prompt``, else ``None``.

    A longer copy would make export, pins and ``/note`` read the chat's header as
    unreadable for the whole turn. Only the writers of the line apply it: the slot
    keeps its in-memory copy, and a restore still checks a stored copy under
    ``local_turn_prompt_within_bounds`` alone. ``None`` is the dropped-copy path,
    where the generation alone flags the turn.
    """
    if prompt is None:
        return None
    size = turn_prompt_line_bytes(prompt)
    return prompt if size is not None and size <= TURN_PROMPT_LINE_MAX_BYTES else None


def turn_prompt_line_bytes(prompt: dict[str, Any]) -> int | None:
    """*prompt*'s size as the metadata line encodes it, or ``None`` when it does not encode."""
    try:
        return len(json.dumps(prompt))
    except (TypeError, ValueError):
        return None


def bounded_transcript_created_at(value: object) -> str:
    """A transcript's `created_at` when it fits `MERGED_FROM_MAX_CREATED_AT_CHARS`.

    Anything else becomes the empty value a fork made before this field carries.
    """
    if isinstance(value, str) and len(value) <= MERGED_FROM_MAX_CREATED_AT_CHARS:
        return value
    return ""


def is_merge_digest(value: object) -> bool:
    """True for a merge fingerprint: a SHA-256 in lowercase hex."""
    return (
        isinstance(value, str)
        and len(value) == _MERGE_DIGEST_CHARS
        and all(character in _LOWERCASE_HEX_DIGITS for character in value)
    )


def sanitize_merged_from(raw: object) -> dict[str, Any] | None:
    """A merged-fork block with every field re-checked, or None when it is malformed.

    ``session`` is the fork's session key, ``slot`` its slot key, ``title`` its
    title when merged, ``createdAt`` the fork transcript's persisted creation
    identity (empty when the fork's metadata line records none, and when the
    card was written before cards recorded it), ``after`` the
    key of the fork message the covered range starts after (empty when it starts
    at the fork's first row), ``through`` the key of the last fork message the
    merge covered (a key is the message's id, or one derived from a row written
    before rows carried ids), ``digest`` the fingerprint of the covered messages,
    and ``messages`` how many fork messages it covered. Every one of those keys
    except ``createdAt`` must be present; keys this build does not read are left
    out of the result and do not make the block malformed.

    A held merge note carries this block in the metadata line, which is a trust
    boundary like every other field of the hold, so the restore re-checks it
    rather than stamping the delivered row with whatever the file says. The merge
    route runs the same check on the block it builds, so it never accepts a
    block a restart would then drop.
    """
    if not isinstance(raw, dict):
        return None
    session, slot, through = raw.get("session"), raw.get("slot"), raw.get("through")
    for value, bound in (
        (session, MAX_DEFERRED_NOTE_SESSION_CHARS),
        (slot, MAX_SLOT_KEY_CHARS),
    ):
        if not isinstance(value, str) or not value or len(value) > bound:
            return None
    if not isinstance(through, str) or not through or len(through) > MERGED_FROM_MAX_KEY_CHARS:
        return None
    title = raw.get("title")
    if not isinstance(title, str) or len(title) > MERGED_FROM_MAX_TITLE_CHARS:
        return None
    # A card written before cards recorded the identity still counts: refusing it
    # would hide that merge from the planner, so the next merge would repeat it.
    created_at = raw.get("createdAt", "")
    if not isinstance(created_at, str) or len(created_at) > MERGED_FROM_MAX_CREATED_AT_CHARS:
        return None
    after = raw.get("after")
    if not isinstance(after, str) or len(after) > MERGED_FROM_MAX_KEY_CHARS:
        return None
    digest = raw.get("digest")
    if not is_merge_digest(digest):
        return None
    messages = raw.get("messages")
    if isinstance(messages, bool) or not isinstance(messages, int) or messages < 1:
        return None
    return {
        "session": session,
        "slot": slot,
        "title": title,
        "createdAt": created_at,
        "after": after,
        "through": through,
        "digest": digest,
        "messages": messages,
    }


# The source label's single bound, defined here and imported by the writer in
# chat_handlers the way ``MAX_DEFERRED_NOTE_CHARS`` already is, so the admit
# bound and the restore bound cannot drift. The label is the AUTHENTICATED
# caller identity (an app slug, or "" for a dashboard user), not caller-
# controlled free text, so it needs no credential redaction. On the restore
# trust boundary the sanitizer validates it structurally: a non-string, a value
# past this length, or one carrying a control character collapses to "" — so a
# tampered persisted entry never retains, broadcasts, or re-persists a malformed
# or oversized label.
MAX_SOURCE_LABEL_LEN = 64
SOURCE_LABEL_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


class NoteEvidence(NamedTuple):
    """Positive evidence about the acknowledged note, resolved UNDER the lock.

    The /note failure branches answer 200 only on positive evidence: the note
    observably exists somewhere an owner will deliver or
    replay it. ``durable`` — a durable hold entry carries the note's id (on
    disk already, or in the merge this write committed). ``committed`` — a
    delivered row stamped with the id is in the COMMITTED transcript. Both
    are observations made inside :func:`persist_deferred_notes_sync`'s locked
    guard, where they are authoritative; the handler adds the third clause (a
    delivered row in the slot's LIVE message list) itself, because that one
    is in-memory and needs no lock. Absence of all three means the note has
    no owner — the branch's refusal is then the honest answer, never a 200
    inferred from a negative signal, which would misread a rebind-dropped note
    as delivered.
    """

    durable: bool
    committed: bool


_NO_EVIDENCE = NoteEvidence(durable=False, committed=False)


class DeferredHoldOutcome(NamedTuple):
    """Result of :func:`persist_deferred_notes_sync`.

    ``written`` — the merge landed in an existing metadata line. ``evidence``
    is the locked resolver's verdict on the acknowledged note; on a written
    outcome it reflects the merge that was committed, so ``written and not
    evidence.durable`` is meaningful: the write landed but carries no
    representation of THIS note (a flush dropped it at the rebind seam while
    the slot's history key still matched — the channel-origin twin).
    """

    written: bool
    evidence: NoteEvidence


class DeferredHoldFull(RuntimeError):
    """The durable hold cannot admit another entry without losing portability.

    Raised by :func:`persist_deferred_notes_sync` instead of dropping a
    retained entry or writing a metadata header no bounded reader can parse.
    Carries the locked resolver's :class:`NoteEvidence` so the handler reads
    the note's state instead of re-probing outside the lock, plus the specific
    retryable response for the capacity that was reached.
    """

    def __init__(
        self,
        message: str,
        evidence: NoteEvidence = _NO_EVIDENCE,
        *,
        code: str = "deferred_notes_full",
        status: int = 429,
    ) -> None:
        super().__init__(message)
        self.evidence = evidence
        self.code = code
        self.status = status


class DeferredHoldRebound(RuntimeError):
    """The slot was rebound to another session while the hold was persisting.

    Raised by :func:`persist_deferred_notes_sync` when the slot's history key
    no longer matches the one the caller authorized at enqueue — a cron or
    workflow injection can claim an unbound slot's ``linked_session_key`` with
    no running gate, and committing the merge then would write app-authorized
    note content into a FOREIGN transcript's metadata. The /note handler
    discards the note and refuses the request instead. Carries the locked
    resolver's :class:`NoteEvidence` (resolved against the AUTHORIZED
    transcript) so the handler reads the note's state instead of re-probing.
    """

    def __init__(self, message: str, evidence: NoteEvidence = _NO_EVIDENCE) -> None:
        super().__init__(message)
        self.evidence = evidence


def serialize_deferred_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """JSON-safe VERBATIM copies of held /note entries for the metadata line.

    Copies each note (and its embedded context dict) so a later in-memory
    mutation cannot alias into a dict a metadata writer is holding. Content is
    never truncated: the enqueue boundary already bounds a deferred note at
    :data:`MAX_DEFERRED_NOTE_CHARS`, and the durable copy must replay exactly
    what the 200 accepted. The note's ``id`` rides along: it is what lets the
    merge writers tell "this disk entry is still held" from "this disk entry
    was already delivered or dropped in memory".

    ``role`` and ``meta`` ride along too, because the hold carries section-marker
    rows as well as ``/note`` entries and they are what MAKE it a marker. Dropping
    them restored a marker as a role-less entry, which the flush defaults to
    ``inject`` — the label text survived but the chapter rule came back as an
    ordinary note row. :func:`sanitize_restored_deferred_notes` re-validates both
    on the way back in, since the metadata line is a trust boundary.
    """
    out: list[dict[str, Any]] = []
    for note in notes:
        content = note.get("content", "")
        entry: dict[str, Any] = {
            "content": content if isinstance(content, str) else "",
            "cls": note.get("cls", "reconcile-note"),
        }
        note_id = note.get("id")
        if isinstance(note_id, str) and note_id:
            entry["id"] = note_id
        context = note.get("context")
        entry["context"] = dict(context) if isinstance(context, dict) else None
        session = note.get("session")
        if isinstance(session, str):
            entry["session"] = session
        source = note.get("source")
        if isinstance(source, str):
            entry["source"] = source
        merged_from = note.get("merged_from")
        if isinstance(merged_from, dict):
            entry["merged_from"] = dict(merged_from)
            delivered = note.get("delivered")
            if isinstance(delivered, bool):
                entry["delivered"] = delivered
            consumed = note.get("consumed")
            if isinstance(consumed, bool):
                entry["consumed"] = consumed
        role = note.get("role")
        if isinstance(role, str) and role:
            entry["role"] = role
        meta = note.get("meta")
        if isinstance(meta, dict):
            entry["meta"] = dict(meta)
        out.append(entry)
    return out


def persistable_deferred_notes(
    notes: list[dict[str, Any]], ensure: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The held notes a writer may make durable: all but those awaiting their own write.

    A note carrying :data:`AWAITING_DURABLE_WRITE` is written by its own writer
    alone (passed as *ensure*), which holds its source's publication hold, so
    no save or sibling write puts it on disk before that check.
    """
    return [note for note in notes if not note.get(AWAITING_DURABLE_WRITE) or note is ensure]


def union_deferred_notes(
    disk_value: object,
    live: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Union the on-disk hold with the live one — merge writers never shrink.

    The durable hold obeys ONE shrink rule: an entry may only be REMOVED by
    the full save, whose locked rebuild commits the message window and the
    metadata line in one atomic file replace. Every OTHER writer goes through
    this union: live entries are written, and disk entries whose ``id`` is not
    held in memory are RETAINED, because "gone from memory" can mean
    "delivered into the still-unsaved window" — and a retained entry is then
    the only durable copy of a 200-acknowledged note. A retained entry that
    was genuinely dropped (rebind seam) is harmless: the restore replays it,
    the first flush re-drops it, and the next full save retires it.

    A merge card's ``consumed`` and ``delivered`` stamps only ever turn true, so
    an id held in both copies is written with the disk entry's true stamps: a
    stale live copy cannot erase either one.
    """
    live_ids = {entry["id"] for entry in live if entry.get("id")}
    retained: list[dict[str, Any]] = []
    disk_stamps: dict[str, dict[str, bool]] = {}
    if isinstance(disk_value, list):
        for entry in disk_value:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id")
            if isinstance(entry_id, str) and entry_id and entry_id not in live_ids:
                retained.append(entry)
            elif isinstance(entry_id, str) and entry_id:
                stamps = {
                    flag: True for flag in ("consumed", "delivered") if entry.get(flag) is True
                }
                if stamps:
                    disk_stamps.setdefault(entry_id, {}).update(stamps)
    return retained + [
        {**entry, **disk_stamps[entry["id"]]} if entry.get("id") in disk_stamps else entry
        for entry in live
    ]


def note_hold_durable(conversation_log: Any, key: str, note_id: str) -> bool:
    """True when *note_id* already has a durable entry in *key*'s hold.

    The failure branches of the enqueue persist use this before answering: the
    merge writers commit the WHOLE live list, so a concurrent sibling POST can
    have durably persisted this note even though this writer's own attempt
    failed — an error answer then would orphan that durable copy into a
    duplicate (the caller re-posts a note the restore will also replay).
    Best-effort read: an unreadable record reads as not-durable, which fails
    toward the retryable error rather than toward a silent unkept promise.
    """
    try:
        meta = conversation_log._read_metadata(key)
    except Exception:  # noqa: BLE001 - unreadable record = not provably durable
        return False
    hold = meta.get("deferred_notes") if isinstance(meta, dict) else None
    if not isinstance(hold, list):
        return False
    return any(isinstance(entry, dict) and entry.get("id") == note_id for entry in hold)


def _note_row_committed(conversation_log: Any, key: str, note_id: str) -> bool:
    """True when a delivered row stamped with *note_id* is in the COMMITTED
    transcript. Caller must hold the history lock for *key*, so the file is
    stable. The cheap substring pre-filter keeps the scan linear and skips
    JSON parsing for every non-matching line. Records are read through the
    bounded reader (an oversized record is skipped, never walked), and an
    unreadable file reads as NOT committed — both fail toward writing the
    durable entry, i.e. toward a possible duplicate-on-replay rather than a
    possible loss.
    """
    try:
        path = Path(conversation_log._path(key))
        with open(path, "rb") as handle:
            for line in bounded_records(handle, path, label="note-committed-probe"):
                if note_id not in line:
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):  # past the nesting limit
                    continue
                if not isinstance(row, dict):
                    continue
                row_meta = row.get("meta")
                if isinstance(row_meta, dict) and note_id in (
                    row_meta.get("noteId"),
                    row_meta.get("noteRowFor"),
                ):
                    return True
    except OSError:
        return False
    return False


def _finite_number(value: int | float) -> bool:
    """True for a finite numeric value. An arbitrary-precision int can
    OverflowError inside ``math.isfinite``'s float conversion — that is not
    finite for TTL purposes either."""
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def committed_filtered_note_ids(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> set[str]:
    """Ids of committed plain notes filtered from *before*.

    Plain notes have no context obligation after their row commits, so the
    restore records their ids for row-less retirement. A merge card keeps its
    durable entry until a full save proves its row, so no id is recorded here.
    """
    kept = {entry.get("id") for entry in after}
    filtered: set[str] = set()
    for entry in before:
        entry_id = entry.get("id")
        if (
            isinstance(entry_id, str)
            and entry_id
            and entry_id not in kept
            and not isinstance(entry.get("merged_from"), dict)
        ):
            filtered.add(entry_id)
    return filtered


def drop_committed_restored_notes(
    messages: list[dict[str, Any]] | None, notes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Leave committed note rows out of the restored visible-note hold.

    Replaying an entry whose ``meta.noteId`` row is loaded would duplicate the
    visible line. Plain entries are retired by the next full save. Merge cards
    separately re-queue their context and keep the durable entry until a full
    save proves its row.

    An entry whose row carries ``meta.noteRowFor`` (a closing flush wrote the
    row and kept the note for its context) stays held, marked
    ``rowCommitted``, so the next flush delivers only its context.

    PURE and loop-safe: it scans the message rows the restore already loaded
    and never re-opens the transcript. A row missing from the loaded window is
    still recognized by the delivered mark committed atomically with that row.
    """
    if not notes:
        return notes
    committed: set[str] = set()
    row_only: set[str] = set()
    for row in messages or []:
        if not isinstance(row, dict):
            continue
        row_meta = row.get("meta")
        if isinstance(row_meta, dict):
            note_id = row_meta.get("noteId")
            if isinstance(note_id, str) and note_id:
                committed.add(note_id)
            row_for = row_meta.get("noteRowFor")
            if isinstance(row_for, str) and row_for:
                row_only.add(row_for)
    kept: list[dict[str, Any]] = []
    for entry in notes:
        entry_id = entry.get("id")
        if entry_id in committed or entry.get("delivered") is True:
            continue
        if entry_id in row_only:
            entry = {**entry, "rowCommitted": True}
        kept.append(entry)
    return kept


def committed_merge_card_contexts(
    messages: list[dict[str, Any]] | None,
    notes: list[dict[str, Any]],
    transcript_key: str,
) -> list[dict[str, Any]]:
    """Context halves of committed merge cards, stamped for one later drain."""
    if not notes:
        return []
    committed = {
        note_id
        for row in messages or []
        if isinstance(row, dict)
        and isinstance((row_meta := row.get("meta")), dict)
        and isinstance((note_id := row_meta.get("noteId")), str)
        and note_id
    }
    contexts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for note in notes:
        note_id = note.get("id")
        context = note.get("context")
        session = note.get("session")
        if (
            isinstance(note_id, str)
            and (note_id in committed or note.get("delivered") is True)
            and note_id not in seen
            and note.get("consumed") is not True
            and isinstance(note.get("merged_from"), dict)
            and isinstance(context, dict)
            and isinstance(session, str)
            and session
        ):
            restored = dict(context)
            restored["noteSession"] = session
            restored["noteId"] = note_id
            restored["noteTranscript"] = transcript_key
            contexts.append(restored)
            seen.add(note_id)
    return contexts


def _sanitize_restored_context(raw: object) -> dict[str, Any] | None:
    """Validate a persisted context half against the pending-context schema.

    A context entry that fails validation is dropped (``None``) while the
    visible note is kept: a malformed ``maxAge``/``injectedAt`` would raise
    ``TypeError`` inside ``context_entry_expired`` at promotion, and a missing
    ``content`` would ``KeyError`` at drain -- turning the restored hold into a
    poison pill that re-raises at every flush seam. Rebuilt with exactly the
    known keys, so a stale ``noteSession`` stamp is discarded (the flush stamps
    the live session at delivery).

    A ``session_set_note`` ``admission`` keeps only its admitted ``workspace``.
    The gate admits such a note with every boolean constraint false, which is
    the floor the drain assumes for a key the admission lacks, so a forged
    ``True`` or mirror identity is never carried back to widen delivery. The key
    itself is always kept, empty if nothing in it is valid: it is what marks the
    entry as a session note the drain judges (``drop_session_notes_out_of_reach``),
    so losing it would let the note through as plain context.
    """
    if not isinstance(raw, dict):
        return None
    content = raw.get("content")
    source = raw.get("source")
    injected_at = raw.get("injectedAt")
    max_age = raw.get("maxAge")
    ephemeral = raw.get("ephemeral", True)
    if not isinstance(content, str) or not content or len(content) > MAX_DEFERRED_NOTE_CHARS:
        return None
    if not isinstance(source, str) or not source or len(source) > MAX_SOURCE_LABEL_LEN:
        return None
    if isinstance(injected_at, bool) or not isinstance(injected_at, (int, float)):
        return None
    if not _finite_number(injected_at) or injected_at < 0:
        # NaN/Infinity pass the isinstance and sign checks (NaN comparisons are
        # all False) and would make ``injected_at + max_age`` non-comparable at
        # promotion — context that never expires. Same boundary rule as the
        # endpoint's _validate_max_age: reject, fail closed.
        return None
    if max_age is not None:
        if isinstance(max_age, bool) or not isinstance(max_age, (int, float)):
            return None
        if not _finite_number(max_age) or max_age <= 0:
            return None
    if not isinstance(ephemeral, bool):
        return None
    entry: dict[str, Any] = {
        "content": content,
        "source": source,
        "ephemeral": ephemeral,
        "injectedAt": injected_at,
    }
    if max_age is not None:
        entry["maxAge"] = max_age
    if "admission" in raw:
        # circular: session_control reaches this module through state.
        from kiro_crew.dashboard.session_control_parts.delivery_containment import (
            QUEUED_CONTAINMENT_META_KEY,
        )

        admission = raw["admission"]
        recorded = (
            admission.get(QUEUED_CONTAINMENT_META_KEY) if isinstance(admission, dict) else None
        )
        workspace = recorded.get("workspace") if isinstance(recorded, dict) else None
        admitted: dict[str, str] = {}
        if isinstance(workspace, str) and 0 < len(workspace) <= MAX_DEFERRED_NOTE_SESSION_CHARS:
            admitted["workspace"] = workspace
        entry["admission"] = {QUEUED_CONTAINMENT_META_KEY: admitted}
    return entry


def _restored_marker_label(meta: object) -> str:
    """A restored marker label, made safe for the live broadcast.

    The metadata line is a trust boundary and the flushed marker row is broadcast
    with its ``meta`` merged verbatim, so this re-derives the label instead of
    trusting it: shape first via ``SECTION_MARKER_SCHEMA``, then the same
    redaction pass every other label surface applies.

    Over-cap input is REJECTED, never truncated. Cutting a credential mid-pattern
    leaves a fragment the redactors miss, so a length check that trims
    would defeat the scrub it precedes. The cap is re-applied only AFTER redaction,
    where the value is already scrubbed and a tag may have lengthened it.
    """
    if not isinstance(meta, dict):
        return ""
    label = meta.get("label")
    cap = validation.max_section_label()
    if not isinstance(label, str) or len(label) > cap:
        return ""
    try:
        cleaned = validation.validate_tool_args({"label": label}, validation.SECTION_MARKER_SCHEMA)
    except validation.ValidationError:
        return ""
    return redact(cleaned.get("label") or "")[:cap]


def sanitize_restored_deferred_notes(raw: object) -> list[dict[str, Any]]:
    """Validate a persisted ``deferred_notes`` value back into hold entries.

    On-disk metadata is a trust boundary (the file can be edited or corrupted
    outside the gateway), so every field is re-checked rather than trusted:

    - a note without a non-empty string ``session`` is DROPPED, not delivered
      unconditionally — ``flush_deferred_notes`` treats a missing session as
      "deliver regardless of rebind", which is exactly the cross-session leak
      the authorization stamp exists to prevent;
    - content over :data:`MAX_DEFERRED_NOTE_CHARS` is DROPPED, never truncated:
      the enqueue boundary rejects oversized deferred notes before any 200, so
      an over-bound entry can only be tampering or corruption — and altering
      accepted content on replay is as much a broken promise as losing it;
    - the context half is validated against the pending-context schema by
      :func:`_sanitize_restored_context` and dropped alone when malformed, so
      a corrupted entry cannot crash the flush or the next turn's drain;
    - a merge note's merged-fork block is re-checked by
      :func:`sanitize_merged_from` and dropped alone when malformed;
    - the result is capped at :data:`_MAX_DURABLE_HOLD_ENTRIES` — the SAME
      ceiling the persist path admits, NOT the live enqueue cap: the durable
      hold legitimately carries up to 3x the cap (2x of live and
      delivered-but-unsaved plain notes, plus one cap of unretired merge
      cards), every one of them a
      200-acknowledged note whose caller was told not to re-post, so a
      restore that kept only the live cap's worth would silently discard
      acknowledged content. The live cap still binds NEW enqueues, and the
      first flush drains the restored surplus immediately.
    """
    if not isinstance(raw, list):
        return []
    notes: list[dict[str, Any]] = []
    for item in raw:
        if len(notes) >= _MAX_DURABLE_HOLD_ENTRIES:
            break
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        session = item.get("session")
        if not isinstance(content, str) or not content or len(content) > MAX_DEFERRED_NOTE_CHARS:
            continue
        # Attribution scope: the restored CONTENT is NOT rewritten here. It was
        # already redacted on the admit path before it was persisted, and the
        # restore path adds no content rewriting — that would re-normalize every
        # legitimate note body on every boot. Only the type/length bound is
        # enforced on the restored copy.
        if (
            not isinstance(session, str)
            or not session
            or len(session) > MAX_DEFERRED_NOTE_SESSION_CHARS
        ):
            continue
        cls = item.get("cls")
        note_id = item.get("id")
        # On-disk metadata is a trust boundary, so the source label is
        # re-sanitized the SAME way the admit path produces it: the shared
        # The stored source is the AUTHENTICATED caller identity stamped at
        # admit time (an app's registered slug, or "" for a dashboard user) —
        # not caller-controlled free text — so it carries no credential/exfil
        # redaction on the way back in. On-disk metadata is still a trust
        # boundary, so a tampered entry is validated STRUCTURALLY: a non-string,
        # a value past the length bound, or one carrying a control character
        # collapses to "", which renders no "from ..." pill.
        raw_source = item.get("source")
        source = (
            raw_source
            if isinstance(raw_source, str)
            and len(raw_source) <= MAX_SOURCE_LABEL_LEN
            and not SOURCE_LABEL_CTRL_RE.search(raw_source)
            else ""
        )
        is_marker = item.get("role") == SECTION_MARKER_ROLE
        restored: dict[str, Any] = {
            # A missing or invalid id gets a fresh one so the entry stays
            # addressable by the enqueue persist's merge after the restore.
            "id": (
                note_id
                if isinstance(note_id, str)
                and note_id
                and len(note_id) <= MAX_DEFERRED_NOTE_ID_CHARS
                else uuid.uuid4().hex[:MAX_DEFERRED_NOTE_ID_CHARS]
            ),
            # Marker only: a marker's drawn field is rebuilt here, while a note's
            # content is already scrubbed by the enqueue that wrote it to disk.
            "content": redact(content) if is_marker else content,
            "cls": (
                cls
                if isinstance(cls, str) and cls and len(cls) <= MAX_DEFERRED_NOTE_CLASS_CHARS
                else "reconcile-note"
            ),
            "context": _sanitize_restored_context(item.get("context")),
            "session": session,
            "source": source,
        }
        # Dropped alone when malformed, like the context half: the content is
        # still an acknowledged note and is delivered without the card label.
        merged_from = sanitize_merged_from(item.get("merged_from"))
        if merged_from is not None:
            restored["merged_from"] = merged_from
            delivered = item.get("delivered")
            if isinstance(delivered, bool):
                restored["delivered"] = delivered
            consumed = item.get("consumed")
            if isinstance(consumed, bool):
                restored["consumed"] = consumed
        # Only the marker role is admitted back. Echoing the on-disk string would
        # let a tampered file mint any transcript role the renderer honours.
        if is_marker:
            restored["role"] = SECTION_MARKER_ROLE
            restored["meta"] = {"label": _restored_marker_label(item.get("meta"))}
        notes.append(restored)
    return notes


def restore_deferred_note_hold(
    slot: Any,
    raw_notes: object,
    messages: list[dict[str, Any]] | None,
    transcript_key: str,
    state: Any | None = None,
) -> None:
    """Restore held notes and committed merge-card context into *slot*.

    The three session hydration paths feed this helper the messages they already
    loaded. A committed visible row stays in the window, while its merge card's
    context is queued for one later turn. Uncommitted notes remain in the hold,
    and committed plain-note ids are recorded for row-less retirement.
    """
    sanitized = sanitize_restored_deferred_notes(raw_notes)
    restored = drop_committed_restored_notes(messages, sanitized)
    slot._deferred_notes = restored
    for context in committed_merge_card_contexts(messages, sanitized, transcript_key):
        note_id = context.get("noteId")
        registered = (
            getattr(state, "_consumed_merge_cards", {}).get(note_id) if state is not None else None
        )
        guard_transcript = getattr(registered, "transcript", None)
        if isinstance(guard_transcript, str):
            from kiro_crew.dashboard.chat_utils import transcripts_share_file

            if transcripts_share_file(guard_transcript, transcript_key):
                continue
        if not slot.append_pending_context(context):
            logger.warning(
                "Slot %s could not restore merge-card context: "
                "the pending-context queue had no seat",
                slot.key,
            )
    slot._dropped_note_ids.update(committed_filtered_note_ids(sanitized, restored))


def _durably_consumed_card_ids(
    conversation_log: Any, transcript: str, note_ids: set[str]
) -> set[str]:
    """Which of *note_ids* the transcript's metadata line NOW holds as consumed cards.

    Read back off disk rather than computed from the entries handed to the
    write: ``_update_metadata_locked`` returns silently on a first line that is
    not a metadata object, so the write it was asked for may not have happened.
    The caller's return value is read as proof a card can never replay, so a
    write's own input is not acceptable evidence for it. Cheap: one read of the
    first line, inside the lock the write held.

    How independent that read is depends on whether a write ran. After one it is
    a fresh read of the file, because ``_update_metadata_locked`` ends by
    invalidating this transcript's caches. On the branch where nothing needed
    writing -- the hold already carried the stamp, or carries no such entry --
    the metadata cache is still warm, so an unchanged hold may be vouched for
    from the same read that decided not to write it. That is sound here: with no
    write asked for there is no silent no-op to catch, and a stale positive
    would need a cross-process rewrite whose size and restored mtime both
    matched. The cache is deliberately not invalidated to force a re-read:
    ``_invalidate_cache`` drops this transcript's message and page caches too
    and bumps its generation for every key spelling, which is a far wider cost
    than this one first line.
    """
    metadata, readable = conversation_log._read_metadata_status(transcript)
    if not readable:
        return set()
    hold = metadata.get("deferred_notes")
    return {
        entry["id"]
        for entry in (hold if isinstance(hold, list) else [])
        if isinstance(entry, dict)
        and entry.get("id") in note_ids
        and isinstance(entry.get("merged_from"), dict)
        and entry.get("consumed") is True
    }


def stamp_consumed_merge_cards_sync(
    conversation_log: Any, consumed_cards: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Stamp consumed holds and return identities now protected by durable state."""
    by_transcript: dict[str, set[str]] = {}
    durable: list[tuple[str, str]] = []
    for note_id, transcript in consumed_cards:
        by_transcript.setdefault(transcript, set()).add(note_id)
    for transcript, note_ids in by_transcript.items():
        with conversation_log._locked(transcript):
            path = Path(conversation_log._path(transcript))
            if not path.exists():
                continue
            metadata, readable = conversation_log._read_metadata_status(transcript)
            if not readable:
                continue
            hold = metadata.get("deferred_notes")
            if not isinstance(hold, list):
                hold = []
            changed = False
            stamped: list[Any] = []
            for entry in hold:
                if (
                    isinstance(entry, dict)
                    and entry.get("id") in note_ids
                    and isinstance(entry.get("merged_from"), dict)
                    and entry.get("consumed") is not True
                ):
                    entry = {**entry, "consumed": True}
                    changed = True
                stamped.append(entry)
            if changed:
                conversation_log._update_metadata_locked(transcript, {"deferred_notes": stamped})
            durable_ids = _durably_consumed_card_ids(conversation_log, transcript, note_ids)
            missing = note_ids - durable_ids
            if missing:
                for row in conversation_log._read_messages_with_rotated_head(transcript):
                    meta = row.get("meta") if isinstance(row, dict) else None
                    row_note_id = meta.get("noteId") if isinstance(meta, dict) else None
                    if isinstance(row_note_id, str) and row_note_id in missing:
                        durable_ids.add(row_note_id)
            durable.extend((note_id, transcript) for note_id in note_ids if note_id in durable_ids)
    return durable


def persist_held_markers_sync(
    conversation_log: Any,
    slot: Any,
    authorized_history_key: str,
) -> DeferredHoldOutcome | None:
    """Give a held marker a durable copy WITHOUT releasing it.

    The empty-response re-queue needs both halves of this and they pull apart: a
    marker with no durable copy is lost outright if the process exits before the
    next save, while a marker RELEASED here lands its row BEFORE the re-queued
    turn's reply is appended, moving the boundary it exists to assert — and that
    one is unrecoverable, because the row is then permanently early in the
    persisted transcript rather than merely missing.

    So the HOLD is persisted instead of drained: the metadata line carries the
    marker across a restart, and the row itself stays held for the seam after the
    recovery turn lands, which is the seam that actually owes it.

    Returns the merge outcome, or ``None`` when no marker is held. The merge lands
    only in an EXISTING metadata line, so on a fresh slot it reports
    ``written=False`` and the caller must save the slot to create one.
    """
    held = getattr(slot, "_deferred_notes", None) or ()
    if not any(
        isinstance(note, dict) and (note.get("role") or "inject") == SECTION_MARKER_ROLE
        for note in held
    ):
        return None
    # No ``ensure`` pin: nothing is being acknowledged to a caller here, so there is
    # no single note whose absence from the live list would need forcing into the write.
    return persist_deferred_notes_sync(conversation_log, slot, {}, authorized_history_key)


def persist_deferred_notes_sync(
    conversation_log: Any,
    slot: Any,
    ensure: dict[str, Any],
    authorized_history_key: str,
) -> DeferredHoldOutcome:
    """Write the slot's held notes into its metadata line, merged under lock.

    A MERGE writer: goes through :func:`union_deferred_notes`, so it never
    shrinks the durable hold. The full save retires plain notes with their rows
    and retires a merge card only once its context drain has consumed it and
    a full save proves its row. ``ensure`` pins the
    note being acknowledged into the write even when a concurrent flush drained
    it from the live list first — without it,
    a POST racing the turn-end flush could return 200 with no durable copy
    anywhere. The pin covers exactly ONE state: not held, not durable, not
    dropped, and not committed. Under the lock, the note is skipped when its
    id is already in the merge (held live or retained on disk), when the
    flush recorded it dropped at the rebind seam, or when its delivered row
    is already in the COMMITTED transcript — a late worker re-adding a hold
    whose row a flush+save pair already committed and retired would make the
    restore replay a second copy of a line the transcript permanently
    carries.

    ``authorized_history_key`` pins the write to the transcript the caller
    authorized at enqueue: the target key is that key, never re-derived, and
    the guard re-checks the slot's CURRENT resolution under the store lock —
    a rebind in the window (a cron or workflow injection claiming an unbound
    ``linked_session_key``) raises :class:`DeferredHoldRebound` instead of
    committing app-authorized content into a foreign transcript's metadata.
    Both parameters are REQUIRED: the one production caller always has both,
    and a re-derived fallback key would silently reopen the rebind hazard the
    pin exists to close.

    The guard resolves :class:`NoteEvidence` for the ``ensure`` note FIRST,
    while the lock makes the observation authoritative — a durable entry
    already on disk, a delivered row in the committed transcript — and every
    exit carries it: the return value's ``evidence`` field, and the
    ``evidence`` attribute on both :class:`DeferredHoldRebound` and
    :class:`DeferredHoldFull`. The handler answers 200 only on that positive
    evidence (or a delivered row in the slot's live list); it never re-probes
    and never infers state from a negative signal.

    Everything is read INSIDE the guard that ``update_metadata_if`` evaluates
    under the cross-process history lock — never from an outside-lock
    snapshot, which could commit out of order against a concurrent force-save
    and clobber its newer state.

    Raises :class:`DeferredHoldFull` when the union would exceed
    ``_MAX_DURABLE_HOLD_ENTRIES``: evicting a retained entry would delete the
    only durable copy of an acknowledged note, so the new hold is refused
    instead. Reaching the ceiling means row-committing saves have not landed
    for multiple turn cycles.

    Merges only into an EXISTING metadata line (``written=False`` when there
    is none): a slot with no line does not survive a restart at all, so there
    is no durable identity for the hold to outlive — and upserting here could
    resurrect a session a concurrent deletion just removed. Nor into a line
    whose ``created_at`` is not the one the slot observed: that transcript was
    created on the key after the slot's was deleted, and the save's delete
    guard refuses the same write.

    An UNREADABLE record is a different outcome from an absent one:
    ``update_metadata_if`` returns ``False`` for both, but for an unreadable
    record the guard never runs — the slot's file exists and its tab will come
    back after a restart, so treating it as "no durable identity" would hand
    the caller a 200 with no durable copy behind it. That case RAISES instead,
    so the enqueue path discards the note and answers a retryable 503.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key

    target_key = authorized_history_key
    ensure_id_raw = ensure.get("id")
    ensure_id = ensure_id_raw if isinstance(ensure_id_raw, str) and ensure_id_raw else None
    fields: dict[str, Any] = {}
    guard_ran = {"value": False}
    evidence_box = {"value": _NO_EVIDENCE}

    def _current_under_lock(meta: dict) -> bool:
        guard_ran["value"] = True
        # Evidence resolver — FIRST, while the lock makes it authoritative.
        # This is the single copy of the note's state table; the ensure pin
        # below and the handler's answer both read from it. Two properties:
        #
        # A RECORDED DROP DOMINATES DURABLE EVIDENCE. The save retires a
        # dropped id from the durable hold ROW-LESSLY, so a durable entry
        # whose id the flush recorded dropped is already scheduled to vanish
        # without a delivered row — counting it as evidence would back a 200
        # with an entry the next save destroys (loss, the exact class this
        # resolver exists to close). Only a committed/live row, or a durable
        # entry NOT eligible for row-less retirement, justifies the 200.
        #
        # THE COMMITTED-ROW PROBE IS LAZY. It scans the transcript under the
        # cross-process history lock, so it must not run on the hot path (a
        # fresh note enqueued normally). It is consulted only in the states
        # that already need adjudication: the pin's not-held/not-durable/
        # not-dropped race, a rebind or hold-full refusal, and a written
        # merge that carries no representation of the note.
        dropped = ensure_id is not None and ensure_id in getattr(slot, "_dropped_note_ids", set())
        durable_now = False
        if ensure_id is not None and not dropped:
            disk_hold = meta.get("deferred_notes") if isinstance(meta, dict) else None
            durable_now = isinstance(disk_hold, list) and any(
                isinstance(entry, dict) and entry.get("id") == ensure_id for entry in disk_hold
            )
        committed_box: dict[str, bool | None] = {"value": None}

        def _committed() -> bool:
            if ensure_id is None:
                return False
            if committed_box["value"] is None:
                committed_box["value"] = _note_row_committed(
                    conversation_log, target_key, ensure_id
                )
            return bool(committed_box["value"])

        def _evidence_now() -> NoteEvidence:
            # Short-circuit: durable evidence already answers, so the
            # committed probe (a locked transcript scan) is skipped.
            return NoteEvidence(
                durable=durable_now, committed=False if durable_now else _committed()
            )

        if slot_history_key(slot) != authorized_history_key:
            raise DeferredHoldRebound(
                f"slot {getattr(slot, 'key', '?')} no longer routes to the transcript "
                "the note was authorized against; refusing the durable write",
                evidence=_evidence_now(),
            )
        if not meta:
            evidence_box["value"] = NoteEvidence(durable=False, committed=_committed())
            return False
        observed = getattr(slot, "_disk_meta_created_at", "")
        if observed and meta.get("created_at") and meta.get("created_at") != observed:
            # Another transcript, created on the key after this slot's was deleted:
            # the hold would restore the deleted conversation's notes into it.
            evidence_box["value"] = NoteEvidence(durable=False, committed=_committed())
            return False
        merged = union_deferred_notes(
            meta.get("deferred_notes"),
            serialize_deferred_notes(persistable_deferred_notes(slot._deferred_notes[:], ensure)),
        )
        if ensure_id is not None:
            present = {entry.get("id") for entry in merged if entry.get("id")}
            if ensure_id not in present and not dropped and not _committed():
                # Not held, not durable, not dropped, not committed: the
                # one state where the racing flush left the acknowledged
                # note with no representation anywhere. Every other state
                # already has an owner — the merge carries held/retained
                # entries, the save retires dropped ids, and a COMMITTED
                # row is final: re-adding its hold would make the restore
                # replay a second copy of a line the transcript
                # permanently carries.
                merged.append(serialize_deferred_notes([ensure])[0])
        plain = sum(1 for entry in merged if not isinstance(entry.get("merged_from"), dict))
        if len(merged) > _MAX_DURABLE_HOLD_ENTRIES or plain > _MAX_PLAIN_DURABLE_HOLD_ENTRIES:
            raise DeferredHoldFull(
                f"slot {getattr(slot, 'key', '?')} durable hold has {len(merged)} entries, "
                f"{plain} of them plain notes (ceilings {_MAX_DURABLE_HOLD_ENTRIES} and "
                f"{_MAX_PLAIN_DURABLE_HOLD_ENTRIES}); refusing to evict a retained entry",
                evidence=_evidence_now(),
            )
        guarded_hold = [
            (
                {**entry, "consumed": True, "delivered": True}
                if isinstance(entry.get("merged_from"), dict)
                else entry
            )
            for entry in merged
        ]
        serialized_header = metadata_record_for_update(
            meta,
            {"deferred_notes": guarded_hold},
            healing_corrupt_line=(
                conversation_log.metadata_line_state(target_key) == METADATA_LINE_CORRUPT
            ),
        )
        header_bytes = len(json.dumps(serialized_header).encode("utf-8"))
        if header_bytes > TRANSCRIPT_HEADER_MAX_BYTES:
            raise DeferredHoldFull(
                f"slot {getattr(slot, 'key', '?')} metadata header would be "
                f"{header_bytes} bytes (ceiling {TRANSCRIPT_HEADER_MAX_BYTES}); "
                "refusing the incoming deferred note",
                evidence=_evidence_now(),
                code="deferred_note_header_full",
                status=413,
            )
        fields["deferred_notes"] = merged
        if ensure_id is not None:
            # Post-merge: durable means "in the list this write commits" AND
            # not scheduled for row-less retirement. A note the flush dropped
            # is deliberately not pinned in (and its disk copy, if a sibling
            # wrote one, is retired by the next save without a row), so a
            # written outcome with durable=False is the drop made observable —
            # the handler refuses instead of acknowledging a note nothing
            # will ever deliver or replay.
            durable_final = (not dropped) and any(entry.get("id") == ensure_id for entry in merged)
            evidence_box["value"] = NoteEvidence(
                durable=durable_final,
                committed=False if durable_final else _committed(),
            )
        return True

    written = conversation_log.update_metadata_if(target_key, fields, _current_under_lock)
    if written:
        # The merge landed in an EXISTING metadata line: record the durable
        # identity monotonically so a later failure branch can tell a
        # delete-won race from a never-persisted slot.
        with contextlib.suppress(AttributeError):
            slot._disk_meta_observed = True
        return DeferredHoldOutcome(written=True, evidence=evidence_box["value"])
    if not guard_ran["value"]:
        raise RuntimeError(
            f"metadata record for slot {getattr(slot, 'key', '?')} is unreadable; "
            "the deferred-note hold was not persisted"
        )
    return DeferredHoldOutcome(written=False, evidence=evidence_box["value"])


def _apply_message_patch(slot: Any, message: dict, content: str | None, meta: dict | None) -> dict:
    """Write a resolved row's new content/meta and mark the slot for persistence."""
    if content is not None:
        message["content"] = content
        slot.invalidate_source_links()
    if meta is not None:
        message["meta"] = meta
    slot._dirty = True
    return message


class SlotBufferCoordinator:
    """Operate on the current facade-owned slot containers without aliasing them."""

    @staticmethod
    def push_wire_frame(slot: Any, cls: str, content: str) -> None:
        slot._pending.append({"role": cls, "content": content, "cls": cls, "ts": ""})
        slot.event.set()

    @staticmethod
    def drain(slot: Any) -> list[dict[str, str]]:
        pending = slot._pending[:]
        slot._pending.clear()
        slot.event.clear()
        return pending

    @staticmethod
    def pending_has_consumer(slot: Any) -> bool:
        return slot._pending_consumers > 0 or slot._has_reader

    @staticmethod
    def retry_deferred_release(slot: Any) -> int:
        if not slot._pending_release_deferred:
            return 0
        return slot.release_pending_chunks()

    @staticmethod
    @contextlib.contextmanager
    def pending_consumer(slot: Any) -> Iterator[None]:
        slot._pending_consumers += 1
        try:
            yield
        finally:
            slot._pending_consumers = max(0, slot._pending_consumers - 1)
            slot._retry_deferred_release()

    @staticmethod
    def release_pending_chunks(slot: Any) -> int:
        # A live SSE/OpenAI reader owns these rows until it detaches.  Remember a
        # refused release so the final detaching consumer can reclaim them.
        if slot.pending_has_consumer:
            slot._pending_release_deferred = True
            return 0
        slot._pending_release_deferred = False
        # With no reader the queue can never be read: the next reader's stream
        # opens by draining it as stale. So every row goes, not only chunks; a
        # slot whose turns nobody streams (a worker, a cron) otherwise keeps
        # every row it ever appended, including the ones its window released.
        released = len(slot._pending)
        if released:
            slot._pending = []
        return released

    @staticmethod
    def purge_chunks(slot: Any) -> int:
        slot.messages = [message for message in slot.messages if message.get("role") != "chunk"]
        return slot.release_pending_chunks()

    @staticmethod
    def drop_foreign_authorized_notes(
        slot: Any,
        *,
        authorized_elsewhere: Callable[[object, str], bool],
        logger: logging.Logger,
    ) -> int:
        # Local import avoids a module cycle: chat_utils imports the state facade.
        from kiro_crew.dashboard.chat_utils import effective_session_key

        live_session = effective_session_key(slot)
        kept_context = [
            entry
            for entry in slot._pending_context
            if not authorized_elsewhere(entry, live_session)
        ]
        dropped = len(slot._pending_context) - len(kept_context)
        if dropped:
            slot._pending_context[:] = kept_context

        kept_messages = [
            message
            for message in slot.messages
            if not authorized_elsewhere(message.get("meta"), live_session)
        ]
        if len(kept_messages) != len(slot.messages):
            dropped += len(slot.messages) - len(kept_messages)
            slot.messages[:] = kept_messages
        if dropped:
            sel().log_api_access(
                caller="dashboard",
                operation="note_rebind_drop",
                outcome="denied",
                source="app_isolation",
                resources=f"slot={slot.key} dropped={dropped}",
                error="slot was rebound to another session after the note was written",
            )
            logger.warning(
                "Slot %s dropped %d note item(s): authorized elsewhere, slot now routes to %s",
                slot.key,
                dropped,
                live_session,
            )
        return dropped

    @staticmethod
    def deferred_context_count(slot: Any) -> int:
        return sum(1 for note in slot._deferred_notes if note.get("context") is not None)

    @staticmethod
    def flush_deferred_notes(
        slot: Any,
        *,
        logger: logging.Logger,
        markers_only: bool,
        hold_markers: bool = False,
        broadcast: bool = True,
        retain: bool | None = None,
    ) -> int:
        """Flush held notes in order, restoring the unwritten suffix on failure.

        ``broadcast=False`` appends and persists the rows without the live
        delivery, which routes by ``slot.key``: a popped slot's archival flush
        must not reach a replacement that now holds that name.

        ``retain`` defaults to whether the slot is closing. While it is, a note
        owing context gets a ``meta.noteRowFor`` row and stays held (marked
        ``rowCommitted``), so a close that aborts still hands its context to
        the next turn. The save that COMMITS a close passes ``retain=False``:
        no turn follows it, so a retained entry would only outlive the session
        and reach whichever turn runs next once the transcript loads again. A
        merge card never takes that path: its entry already outlives its row
        until its context is consumed.

        Purely an in-memory drain: the flush NEVER writes the durable hold.
        A plain note's entry retires when the full save commits its visible row.
        It writes that row before it queues its context, so a raise never leaves
        the context queued without its row: a row that lands before a callback
        raises counts as written, and a context that cannot be queued after its
        row is dropped with a warning rather than retried. A merge card's context
        instead takes its queue seat before the row, stamped with its note id and
        transcript; its durable entry retires only at a full save that proves its
        row, never at the drain that takes that context; a card whose context
        finds no seat stays held with its suffix, and one whose row fails gives
        its seat back. A note
        dropped at the rebind seam records its id for the next full save. A crash
        before retirement restores the remaining delivery obligation. The first
        note still awaiting its durable write
        (:data:`AWAITING_DURABLE_WRITE`) and its suffix stay held because letting
        later notes pass would reorder the transcript and agent context.
        A restored sidebar row whose window is still pending is loaded first,
        because that load settles the hold against the committed rows, and a
        copy taken before it would deliver those notes again.

        Each delivered inject row carries its note id in
        ``meta.noteId``, and the full save retires a durable entry exactly
        when the window it writes contains that id — so the delivered row and
        the retirement land in one atomic file write, whatever the
        flush/save/enqueue interleaving is. A note dropped at the rebind
        seam records its id in ``slot._dropped_note_ids`` instead, and the
        next save retires it from there. A crash before the save re-delivers
        the note on restore: at-least-once, the correct failure direction
        for a delivery promise.

        The hold carries two element classes, and ``markers_only`` picks which one
        leaves:

        - ``False`` releases EVERY held row, markers and notes alike. Pass it at a
          seam that ends the turn the notes were held for.
        - ``True`` releases the section-marker rows ONLY and leaves the notes held.
          Pass it at a seam that owes a ``/note`` to the next USER turn but must
          still let a boundary out.

        ``hold_markers=True`` (with ``markers_only=False``) releases the notes ONLY and
        leaves the markers held, for a seam whose turn a queued recovery continues.

        They differ because the two classes mean different things when late: a note
        is a message, so delaying it is delivery, while a marker is a boundary, so
        delaying it relocates the boundary.
        """
        if markers_only and hold_markers:
            raise ValueError("markers_only and hold_markers would release nothing")
        if not slot._deferred_notes:
            return 0
        load_window = getattr(slot, "load_window", None)
        if callable(load_window):
            # A no-op once loaded. Without it the first ``append`` below would
            # load the window against the hold this flush has already emptied.
            load_window()
            if not slot._deferred_notes:
                return 0
        # circular import: chat_utils imports the state facade, which imports this module.
        from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key

        def _role(note: dict) -> str:
            return note.get("role") or "inject"

        if not markers_only and not hold_markers:
            held = slot._deferred_notes[:]
            slot._deferred_notes.clear()
        else:

            def _releases(note: dict) -> bool:
                return (_role(note) == SECTION_MARKER_ROLE) is markers_only

            held = [n for n in slot._deferred_notes if _releases(n)]
            if not held:
                return 0
            slot._deferred_notes[:] = [n for n in slot._deferred_notes if not _releases(n)]
        live_session = effective_session_key(slot)
        if retain is None:
            retain = bool(getattr(slot, "_closing", False))
        kept: list[dict[str, Any]] = []
        written = 0
        for index, note in enumerate(held):
            if note.get(AWAITING_DURABLE_WRITE):
                slot._deferred_notes[:0] = held[index:]
                break
            authorized_session = note.get("session")
            if authorized_session is not None and authorized_session != live_session:
                sel().log_api_access(
                    caller="dashboard",
                    operation="note_flush",
                    outcome="denied",
                    source="app_isolation",
                    resources=f"slot={slot.key}",
                    error="slot was rebound to another session while the note was held",
                )
                logger.warning(
                    "Slot %s dropped a held note: authorized for %s, slot now routes to %s",
                    slot.key,
                    authorized_session,
                    live_session,
                )
                dropped_id = note.get("id")
                if isinstance(dropped_id, str) and dropped_id:
                    # A dropped note has no remaining delivery obligation, but
                    # its durable entry can only be retired by a save — record
                    # the id so the next full save retires it instead of the
                    # entry replaying (and re-dropping) after every restart
                    # until the hold's ceiling fills with garbage.
                    #
                    # Arm the save here: this is a durable-state mutation
                    # (``_dropped_note_ids`` is persisted in the metadata line).
                    # The terminal ``done`` row that queue-cycle end appends is
                    # wire-only and does not mark the slot dirty, so without this
                    # the retirement would wait for an unrelated durable row and
                    # a restart could replay the dropped note first.
                    slot._dropped_note_ids.add(dropped_id)
                    slot._dirty = True
                continue

            note_id = note.get("id")
            has_id = isinstance(note_id, str) and bool(note_id)
            if note.get("rowCommitted"):
                if retain:
                    kept.append(note)
                    continue
                context = note.pop("context", None)
                if context is not None:
                    context["noteSession"] = live_session
                    if not slot.append_pending_context(context):
                        logger.warning(
                            "Slot %s dropped a held note's context: "
                            "the pending-context queue had no seat",
                            slot.key,
                        )
                if has_id:
                    slot._dropped_note_ids.add(note_id)
                    window = () if getattr(slot, "window_pending", False) is True else slot.messages
                    for message in reversed(window):
                        row_meta_committed = message.get("meta")
                        if (
                            isinstance(row_meta_committed, dict)
                            and row_meta_committed.get("noteRowFor") == note_id
                        ):
                            row_meta_committed["noteId"] = row_meta_committed.pop("noteRowFor")
                            slot._dirty = True
                            break
                continue
            # A merge card keeps the ordinary path while the slot closes: its
            # entry stays durable until its context is consumed, and its row
            # must carry ``noteId`` and ``mergedFrom``, which a ``noteRowFor``
            # row would not.
            if (
                retain
                and has_id
                and note.get("context") is not None
                and not isinstance(note.get("merged_from"), dict)
            ):
                row_meta_kept: dict[str, Any] = {"noteSession": live_session, "noteRowFor": note_id}
                kept_source = note.get("source")
                if isinstance(kept_source, str) and kept_source:
                    row_meta_kept["appLabel"] = kept_source
                try:
                    slot.append(
                        role="inject",
                        content=note["content"],
                        cls=note["cls"],
                        broadcast=broadcast,
                        meta=row_meta_kept,
                    )
                except Exception:
                    slot._deferred_notes[:0] = kept + held[index:]
                    raise
                note["rowCommitted"] = True
                kept.append(note)
                written += 1
                continue

            # Pop context as a retry-idempotency marker. The failure paths below
            # restore it, so context never stays in ``_pending_context`` without
            # its visible row.
            context = note.pop("context", None)
            note_id = note.get("id")
            row_meta: dict[str, Any] = {"noteSession": live_session}
            note_source = note.get("source")
            if isinstance(note_source, str) and note_source:
                # Mirror the immediate path's `appLabel` stamp so a held note,
                # once flushed, is attributed through the same "Sent by app {X}"
                # pill an app inject row uses -- just like one written outside a
                # running turn.
                row_meta["appLabel"] = note_source
            if isinstance(note_id, str) and note_id:
                row_meta["noteId"] = note_id
            merged_from = note.get("merged_from")
            if isinstance(merged_from, dict):
                row_meta[MERGED_FROM_META_KEY] = dict(merged_from)
            queues_context = context is not None and not (
                isinstance(merged_from, dict) and note.get("consumed") is True
            )
            if queues_context:
                context["noteSession"] = live_session
                if isinstance(merged_from, dict) and isinstance(note_id, str) and note_id:
                    context["noteId"] = note_id
                    context["noteTranscript"] = slot_history_key(slot)
            seat_rollback: list[dict[str, Any]] | None = None
            if queues_context and isinstance(merged_from, dict):
                # A merge card is nothing to its agent without its context, so it
                # takes its queue seat before its row. Admission refuses a context
                # half the queue has no seat for, so a refusal here is reachable
                # only by a race or a restart edge; the card and its suffix then
                # stay held, row unwritten, until a later flush finds a seat.
                seat_rollback = slot._pending_context[:]
                try:
                    seated = slot.append_pending_context(context)
                except Exception:
                    slot._pending_context[:] = seat_rollback
                    note["context"] = context
                    slot._deferred_notes[:0] = kept + held[index:]
                    raise
                if not seated:
                    note["context"] = context
                    slot._deferred_notes[:0] = held[index:]
                    logger.warning(
                        "Slot %s kept a merge card held: the pending-context queue had no seat",
                        slot.key,
                    )
                    break
            # Track the window length so we can tell whether slot.append adds
            # a row before its callbacks raise (state.py: messages.append runs
            # before _on_card_event / _on_message). A row that landed despite a
            # callback exception is treated as written: context is promoted and
            # the note is not retried.
            # ``noteSession`` is stamped ONLY on a note row: the note wire contract
            # (``website/src/lib/noteContract.ts``) calls ANY row carrying it a note.
            role = _role(note)
            if role == "inject":
                delivered_meta = row_meta
            else:
                delivered_meta = dict(note.get("meta") or {})
                if isinstance(note_id, str) and note_id:
                    delivered_meta["noteId"] = note_id
            _pre_inject_len = len(slot.messages)
            try:
                # Visible row before any other note's context: that context is
                # never promoted before the row that gives it meaning lands, so a
                # raise here cannot leave an orphaned context entry in the pending
                # queue (a card's seat, taken above, is given back below).
                slot.append(
                    role=role,
                    content=note["content"],
                    cls=note["cls"],
                    broadcast=broadcast,
                    meta=delivered_meta,
                )
            except Exception:
                if len(slot.messages) > _pre_inject_len:
                    # Row landed before its callback raised. Treat as written:
                    # do not restore the note. Execution falls through to
                    # context promotion.
                    logger.warning(
                        "Slot %s: inject row callbacks raised after row landed; "
                        "treating row as written",
                        slot.key,
                        exc_info=True,
                    )
                else:
                    # Row failed. Restore both halves: a card gives its seat back,
                    # and the note regains its context so the retry can promote it
                    # after the row eventually lands (a save before the retry would
                    # otherwise replace a card's durable entry with this
                    # context-less live copy).
                    if seat_rollback is not None:
                        slot._pending_context[:] = seat_rollback
                    if context is not None:
                        note["context"] = context
                    # New arrivals stay after this older, unwritten suffix.
                    slot._deferred_notes[:0] = kept + held[index:]
                    raise

            # Row landed; now promote the context half (a card's took its seat
            # above). A failure here is non-fatal: the visible row is already
            # written and is not replayed, so the context is dropped with a
            # warning rather than retried (which would duplicate the row).
            if queues_context and seat_rollback is None:
                try:
                    if not slot.append_pending_context(context):
                        # The pop above already retired the retry marker. The
                        # warning is the loss signal; the normal full-queue case
                        # is refused earlier, at /note admission, so this fires
                        # only on a race (an unexpiring /context takes the seat
                        # between admission and flush) or a restart edge.
                        logger.warning(
                            "Slot %s delivered a held note without its context: "
                            "the pending-context queue had no seat",
                            slot.key,
                        )
                except Exception:
                    logger.warning(
                        "Slot %s: context add raised after note row landed; context dropped",
                        slot.key,
                        exc_info=True,
                    )
            written += 1
        if kept:
            slot._deferred_notes[:0] = kept
        return written

    @staticmethod
    def mark_permission_resolved(slot: Any, approval_id: str, decision: str) -> None:
        for message in slot.messages:
            if message.get("role") != "permission":
                continue
            try:
                cls_data = json.loads(message.get("cls", ""))
                if isinstance(cls_data, dict) and cls_data.get("request_id") == approval_id:
                    cls_data["resolved"] = decision
                    message["cls"] = json.dumps(cls_data)
                    return
            except (json.JSONDecodeError, TypeError):
                pass

    @staticmethod
    def update_message(
        slot: Any,
        ts: str,
        *,
        content: str | None,
        meta: dict | None,
        mid: str | None = None,
    ) -> dict | None:
        # `mid` is the row's server-minted identity, stamped once per row by
        # _ChatSlot.append. Prefer it: `ts` is NOT an identity -- an explicitly
        # supplied one is preserved verbatim for a row replayed from a channel
        # transcript, and a coarse OS clock stamps two same-tick rows identically
        # -- so a ts lookup resolves the FIRST match and can patch the wrong row.
        # `ts` remains the fallback for a legacy row written before the id existed,
        # where it is the only handle available.
        if mid:
            for message in slot.messages:
                if (message.get("meta") or {}).get("mid") == mid:
                    return _apply_message_patch(slot, message, content, meta)
            return None
        if not ts:
            return None
        for message in slot.messages:
            if message.get("ts") != ts:
                continue
            return _apply_message_patch(slot, message, content, meta)
        return None


def flush_restored_hold(slot: Any, *, logger: logging.Logger) -> None:
    """Deliver a hold an idle slot still carries, before a turn writes its row.

    A note is held only while a turn runs, and the queue drain or the cycle end
    delivers it. A restart that cut that turn restores the hold into an idle
    slot, where neither seam runs before the next directly started turn. The
    paths that start one call this above their user row, so the note's line
    lands first and its context half is pending when the prompt is built.
    """
    if not slot._deferred_notes or slot.turn_running:
        return
    try:
        slot.flush_deferred_notes(markers_only=False)
    except Exception:
        # The flush puts the unwritten suffix back before raising, so the next
        # seam still delivers it; the turn itself goes on.
        logger.warning(
            "flush_deferred_notes failed before a direct turn for slot %s",
            slot.key,
            exc_info=True,
        )


#: What a replaced stream reads when its own turn's frames went missing: an end.
_STREAM_END = {"role": "done", "content": "", "cls": "done", "ts": ""}


def drain_stale_pending(slot: Any) -> int:
    """Clear what earlier turns left pending before a new turn starts; the new epoch.

    The previous turn can have ended (which is why this send starts directly)
    while its stream, still attached (:func:`stream_reader`), has not read its
    ``done``. Its frames up to that ``done`` are kept for it under the epoch it
    reads with. Every call then moves the epoch on: a stream reads ``_pending``
    only while its own epoch is current, so the new stream never takes the old
    turn's end and the old one never takes the new turn's frames.

    Frames are kept only for an epoch that has an entry in ``_stream_handoffs``,
    and only an attached reader has one, so a turn nobody streams leaves
    nothing behind.
    """
    stale = slot.drain()
    ends = [i for i, msg in enumerate(stale) if msg.get("cls") == "done"]
    if not slot._pending_consumers:
        slot._stream_handoffs.clear()
    elif ends and slot._stream_epoch in slot._stream_handoffs:
        slot._stream_handoffs[slot._stream_epoch] = stale[: ends[-1] + 1]
        slot.event.set()
    # Every direct send opens a new epoch, so no two streams ever share one and
    # one stream's cleanup can never drop another's kept frames.
    slot._stream_epoch += 1
    return slot._stream_epoch


def stream_frames(slot: Any, epoch: int) -> list[dict[str, str]]:
    """The frames a stream opened at *epoch* reads next.

    A stream whose epoch has passed gets what its own turn left when the next
    turn started, ending on its ``done``, and nothing of a newer turn.
    """
    if slot._stream_epoch != epoch:
        return slot._stream_handoffs.pop(epoch, None) or [dict(_STREAM_END)]
    return slot.drain()


async def stream_wait(slot: Any, epoch: int) -> None:
    """Wait for a stream's next frames; at once when a newer send has replaced it.

    The newer stream's drain clears ``slot.event``, so a replaced stream that
    was not already waiting when the epoch moved would otherwise sleep until
    the slot's next frame or its keepalive.
    """
    if slot._stream_epoch != epoch:
        return
    await slot.event.wait()


def release_stream(slot: Any, epoch: int) -> None:
    """A detaching stream's final clear: its own entry, then ``_pending``.

    ``_pending`` is left alone when a newer stream owns it, by epoch or by
    being attached too: this runs inside the stream's own ``pending_consumer``
    block, so a count of one is this stream alone, and nothing kept can still
    have a reader once it leaves.
    """
    slot._stream_handoffs.pop(epoch, None)
    if slot._pending_consumers <= 1:
        slot._stream_handoffs.clear()
        if slot._stream_epoch == epoch:
            slot.drain()


@contextlib.contextmanager
def stream_reader(slot: Any, epoch: int) -> Iterator[None]:
    """Attach a reader of *epoch* to the slot's queue for the block.

    The one way a stream reads ``_pending``: it counts as a consumer
    (``pending_consumer``), its epoch has an entry for kept frames only while
    it is attached, and :func:`release_stream` runs however the block ends,
    while the reader is still counted.
    """
    with slot.pending_consumer():
        slot._stream_handoffs.setdefault(epoch, [])
        try:
            yield
        finally:
            release_stream(slot, epoch)
