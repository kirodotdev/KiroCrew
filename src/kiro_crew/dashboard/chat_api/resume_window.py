"""The rows of a resumed chat's window, and catching a live one up with its transcript.

A transcript's rows are redacted here before a slot holds them.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _STRUCTURED_CONTENT_MAX_CHARS,
        _STRUCTURED_CONTENT_PLACEHOLDER,
        _TRANSIENT_ROLES,
        DashboardState,
        _attach_variants,
        _ChatSlot,
        _redact_meta_for_role,
        carry_provenance,
        default_row_cls,
        durable_row_count,
        logger,
        redact_credentials,
        redact_exfiltration_urls,
        remember_unknown_row_fields,
        slot_history_key,
    )


async def _reconcile_slot_window(state: DashboardState, slot: "_ChatSlot") -> None:
    """Detect and reconcile stale in-memory window from disk.

    A live slot's window can fall behind disk when messages are written to the
    session file by a path that does not (or cannot) also push into the
    in-memory window — e.g. a concurrent subagent flush, a channel-origin
    append, or a persistence race during heavy traffic.

    This function compares the slot's believed disk coverage
    (``_disk_older_count`` plus the window's durable rows) against the actual on-disk message
    count. If disk has grown beyond what the slot accounts for, the missing
    tail is read and appended to the in-memory window, making the next detail
    or resume response self-healing on refresh.

    Safety: skips reconciliation while a turn runs, and when the slot has unflushed
    in-memory rows beyond what the last save persisted (durable rows past
    ``_disk_window_len``),
    because a concurrent flush could persist those rows between the
    ``represented`` snapshot and the disk read, leading to a duplicate
    append. Re-validates after the await to guard against appends that landed
    during the disk read.
    """
    if not state.conversation_log:
        return
    # Safety gate: do not reconcile a slot that has in-memory rows the last
    # flush has not yet persisted, or that is mid-rewind, or that has unsaved
    # in-place edits (dirty) — clearing dirty at the end would erase the edit.
    # A turn saves its rows before it appends the turn-end ``done`` row, and no
    # save writes a transient row, so only durable rows past the saved window
    # count as unsaved.
    if durable_row_count(slot.messages[getattr(slot, "_disk_window_len", 0) :]):
        return
    # A turn still streaming writes its rows when its segment closes; its live
    # rows and the frames readers have not taken yet stay as they are.
    if getattr(slot, "turn_running", False):
        return
    if getattr(slot, "_pending_rewrite", False):
        return
    if getattr(slot, "_dirty_flag", False):
        return
    from kiro_crew.dashboard.restored_rows import chained_older, read_noted

    history_key = slot_history_key(slot)
    # Deliberately ``_disk_older_count``, NOT ``_disk_older_durable_count``:
    # this reconciliation reasons about the on-disk FILE LAYOUT (how many disk
    # lines the slot represents), so the all-rows counter is the one whose
    # units match. The durable counter exists for absolute message positions
    # (session_control.read_messages), a different measurement.
    # Counted over the tab's whole chain, as the read below is.
    represented = chained_older(slot) + durable_row_count(slot.messages)
    try:
        disk_msgs = await asyncio.to_thread(read_noted, slot, state.conversation_log, history_key)
    except Exception:
        logger.warning("reconcile: read_messages_chained failed for %s", history_key, exc_info=True)
        return
    disk_total = len(disk_msgs)
    if disk_total <= represented:
        return
    # Post-await safety: the slot may have received appends (and a flush) while
    # we were reading disk. Re-check and recompute represented to avoid
    # duplicating rows that arrived during the await.
    if durable_row_count(slot.messages[getattr(slot, "_disk_window_len", 0) :]):
        return
    if getattr(slot, "turn_running", False):
        return
    if getattr(slot, "_pending_rewrite", False):
        return
    if getattr(slot, "_dirty_flag", False):
        return
    disk_older = chained_older(slot)
    durable = [m for m in slot.messages if m.get("role") not in _TRANSIENT_ROLES]
    represented = disk_older + len(durable)
    if disk_total <= represented:
        return
    # Validate alignment: if transcript rotation shifted offsets, the disk
    # prefix does not match memory — abort to avoid appending wrong rows.
    # The slot's window starts at disk offset _disk_older_count, so we compare
    # the last durable memory row against its expected position on disk.
    if durable:
        last_mem = durable[-1]
        expected_pos = represented - 1
        disk_at = disk_msgs[expected_pos]
        if last_mem.get("ts", "") != disk_at.get("ts", "") or last_mem.get("role") != disk_at.get(
            "role"
        ):
            logger.info(
                "reconcile: slot %s alignment mismatch at offset %d — skipping "
                "(possible transcript rotation)",
                slot.key,
                expected_pos,
            )
            return
    # Disk has rows the slot does not know about — append the tail.
    fresh = disk_msgs[represented:]
    logger.info(
        "reconcile: slot %s has %d durable messages in memory + %d older on disk = %d "
        "represented, but disk has %d; appending %d missing rows",
        slot.key,
        len(durable),
        disk_older,
        represented,
        disk_total,
        len(fresh),
    )
    for msg in fresh:
        role = msg.get("role", "assistant")
        cls = msg.get("cls") or default_row_cls(role)
        content = msg.get("content", "")
        if role != "user":
            content, _ = redact_exfiltration_urls(content)
            content, _ = redact_credentials(content)
        slot.append(
            role,
            content,
            cls,
            ts=msg.get("ts", ""),
            broadcast=False,
            meta=(
                _redact_meta_for_role(role, msg["meta"])
                if isinstance(msg.get("meta"), dict)
                else None
            ),
            mint_mid=False,
        )
        carry_provenance(slot.messages[-1], msg)
        remember_unknown_row_fields(slot, msg)
        _attach_variants(slot, msg)
    # The appended rows came from the file, so drain the replay frames and
    # mark the window as persisted (not dirty) — the next save must not
    # re-serialize them, and a fork/SSE drain must not treat them as new.
    slot.drain()
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    # The last save may have kept these rows as another writer's lines and
    # cached them; drop that cache so the next save matches them against the
    # window instead of writing them a second time.
    slot._frozen_prefix_cache = None


def _normalise_structured_content(value: object) -> str:
    """Return a redacted STRING for a non-string ``content`` value.

    Serialises the value to JSON (so nested dict keys AND values are captured as
    text), then runs the same exfil-URL + credential redaction applied to a
    plain string ``content``. Never raises and never returns a non-string: a
    value that cannot be serialised (or is unexpectedly huge) collapses to a
    fixed placeholder, which is fail-closed (no unredacted bytes escape) and
    keeps the row serialisable by every downstream path.
    """
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        # Must never raise: ``default=str`` invokes ``str()``/``__repr__`` on
        # unknown objects, which a hostile/corrupt row can make raise anything
        # (not just TypeError/ValueError). Any failure collapses to the
        # placeholder -- fail-closed, no unredacted bytes escape.
        return _STRUCTURED_CONTENT_PLACEHOLDER
    # A pathologically large serialisation is dropped rather than run through the
    # GIL-held redactors: the row is malformed either way, and a placeholder is
    # the safe, cheap result.
    if len(text) > _STRUCTURED_CONTENT_MAX_CHARS:
        return _STRUCTURED_CONTENT_PLACEHOLDER
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _redact_history_rows(rows: list[dict], *, window_limit: int | None = None) -> list[dict]:
    """Content-redact non-user rows BEFORE construction, returning new rows.

    Redaction is regex-heavy and holds the GIL, so it must run where a yield
    corrupts nothing -- BEFORE any slot exists -- and it must be bounded by the
    rows that actually enter the live window, not the whole transcript.

    ``window_limit`` mirrors the materialiser's own windowing: only the newest
    ``window_limit`` rows become the live window that is re-serialized on the next
    save, so only those need redacting here. The older prefix is the FROZEN
    prefix -- already redacted at the write boundary, left verbatim on disk, and
    used only for ``_disk_older_count`` accounting (its content is never
    re-serialized) -- so redacting it would be transcript-sized GIL work on the
    loop for bytes that are never rewritten. Resume passes 500, so its cost is
    bounded by the window regardless of transcript length; import passes ``None``
    (every row enters the window and is persisted by its own save), and runs this
    off the loop (``asyncio.to_thread``) so its larger pass yields freely.

    Read-side redaction is DEFENSE-IN-DEPTH, not the primary protection: non-user
    content is redacted at the write boundary (``chat_runner``), so this covers
    rows written before a redaction rule existed, a hand-edited or legacy JSONL,
    or any write path that bypassed the boundary. It must not be dropped.

    User rows are left untouched (matching the write boundary, which redacts
    non-user text). A non-string ``content`` (legacy/corrupt JSONL, or nested
    multi-part content) is NORMALISED to a single redacted string by
    ``_normalise_structured_content`` rather than being passed through
    unredacted or kept as structure: resume is reachable for such rows precisely
    because this pass is defense-in-depth for transcripts a write-time rule never
    covered, so leaving a non-string row unscrubbed would let a credential in
    nested content (a value OR a dict key) reach a broadcaster, and keeping the
    structure would crash the downstream save/display paths that redact
    ``content`` as a string. Row dicts in the redacted window are shallow-copied so the
    caller's input is not mutated; a normalised structured row replaces only the
    top-level ``content`` on the copy, so no shared nested object is touched
    either. Prefix rows are returned as-is.
    """
    if window_limit is None or len(rows) <= window_limit:
        prefix: list[dict] = []
        window = rows
    else:
        prefix = rows[:-window_limit]
        window = rows[-window_limit:]
    out: list[dict] = list(prefix)
    for m in window:
        if m.get("role", "assistant") != "user":
            content = m.get("content", "")
            if isinstance(content, str):
                content, _ = redact_exfiltration_urls(content)
                content, _ = redact_credentials(content)
                m = {**m, "content": content}
            else:
                # Legacy/corrupt or nested multi-part content: normalise it to a
                # single redacted STRING (scrubbing dict keys and values alike)
                # rather than passing the structure through. Keeping the structure
                # would (a) leave dict keys unredacted and (b) crash the downstream
                # save/display paths, which call the string-only redactors on
                # ``content``. See ``_normalise_structured_content``.
                m = {**m, "content": _normalise_structured_content(content)}
        out.append(m)
    return out
