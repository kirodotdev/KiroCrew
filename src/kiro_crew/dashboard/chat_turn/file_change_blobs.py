"""Whole copies of the file-change sides a turn record cuts.

``file_changes`` keeps at most ``_MAX_SNAPSHOT`` characters of a side on the
message. A side past that is also stored whole in the snapshot store
(``dashboard/file_diff/blob_store.py``), and the record's entry names both
stored sides as ``before_blob`` and ``after_blob``, so the Files tab can diff
the whole change. The entry keeps its cut inline texts and every flag it had,
so a reader that knows nothing of the ids reads it as before.

Two moments capture, both on worker threads, never the event loop:

* the before, when the write's snapshot is taken (``_snapshot_tool_writes``
  runs off the loop): the pre-write text exists only then;
* the after, at the turn-end flush (``_read_and_prepare_file_changes``, the
  worker half of ``_flush_file_changes_off_loop``). The flush composition that
  runs on the loop (``_flush_file_changes``) reads nothing whole and records no
  ids.

The text stored is the text the record holds before its cut: the same newline
folding, and the same capture-time redaction (``redact``, the step
``_cap_redacted`` is applied to), which the store's worker thread runs so the
turn's bounded flush never waits for it. A blob is therefore never less redacted
than the record, except where the record's side is UTF-16 or UTF-32 text read as
the text it holds (``file_change_wide``): the blob keeps that side as it was
read. The Files tab's paged diff refuses such a side only where it runs the
credential pass (``engine._vet_wide_text_side``); under the owner-view pass or
no pass it serves the side as read. A side read from a file that holds a byte
that is not UTF-8 is stored from the read's ``exact`` text instead
(``_exact_or``), so the stored copy keeps that byte where the record shows a
replacement character: an edit that swaps one such byte for another stores two
different sides.

Ids are recorded as a pair or not at all: one stored side alone cannot be
diffed. A pair is recorded only when the entry's before is known to be the
whole file (a fragment before is replaced by its stored whole, a
``pending_str_replace`` before is never stored), no write to the path failed
unverified, and the after was read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.file_diff.blob_store import MAX_CAPTURED_SIDE_BYTES, queue_captured_text
from kiro_crew.security import redact

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.file_changes import (
        _MAX_SNAPSHOT,
        _classify_str_replace_within,
        _lf_newlines,
        _read_stamp,
        _safe_read_file_text,
        _Snapshot,
        _truncate_snapshot,
    )

#: The entry keys naming a side's stored copy.
_SNAPSHOT_BLOB_KEYS = ("before_blob", "after_blob")


def _snapshot_before_blob(
    snapshot: dict[str, Any], raw_params: Any, diff_old_text: str | None
) -> dict[str, Any]:
    """*snapshot* with ``before_blob`` added when its before is cut and known whole.

    Worker thread only: it can read the whole file. "Cut" is a before past
    ``_MAX_SNAPSHOT`` or a strReplace fragment whose file was past the
    classifier's in-memory bound. A before that is whole on the record needs no
    copy, and an undecidable strReplace (``pending_str_replace``) has no single
    before to store.
    """
    if snapshot.get("pending_str_replace"):
        return snapshot
    if not (snapshot.get("truncated") or snapshot.get("fragment_before")):
        return snapshot
    if "read_stamp" in snapshot and snapshot["read_stamp"] is None:
        # Read from disk while the file was being written (or unreadable): no
        # revision to name, so no stored side of it.
        return snapshot
    try:
        whole = snapshot.get("full_content")
        if isinstance(whole, str):
            whole = _exact_or(whole, snapshot.get("full_content_exact"))
        else:
            whole = _whole_before_text(snapshot, raw_params, diff_old_text)
        if whole is not None and len(whole) > _MAX_SNAPSHOT:
            blob_id = queue_captured_text(whole, redact)
            if blob_id is not None:
                snapshot["before_blob"] = blob_id
    except Exception:
        # A copy that cannot be made leaves the record as it was: capture never fails a turn.
        logger.debug("Could not store the whole before of a file change", exc_info=True)
    return snapshot


def _whole_before_text(
    snapshot: dict[str, Any], raw_params: Any, diff_old_text: str | None
) -> str | None:
    """The whole before of a cut snapshot past ``_MAX_RECONSTRUCT_BYTES``, or None.

    The sources follow ``_snapshot_write_target``'s own order, with the bound
    raised to the store's (the disk-read branch) or to the gated reader's
    ``MAX_FILE_BYTES`` (the classifier behind a strReplace fragment): a
    strReplace fragment is replaced by the file the classifier proves; a whole content block (create, kiro-cli v3's commandless
    writes) is the before as sent; otherwise the before was read from disk, and
    is read again whole only while it still starts with the cut the snapshot
    holds, so a file that changed between the two reads stores nothing.
    """
    path = snapshot.get("path")
    if not isinstance(path, str):
        return None
    if snapshot.get("fragment_before"):
        if not isinstance(raw_params, dict) or raw_params.get("command") != "strReplace":
            return None
        # The whole file the classifier reads must be the revision the fragment
        # was taken beside, and must not change while it is read: a save in
        # between (a formatter, an editor) would be reversed into the before and
        # hide that change.
        # Named as the stamp was taken (the canonical path), not as the call
        # spelled it: ``~`` and a relative name stat one file by two spellings.
        target = snapshot.get("canonical_path")
        want = snapshot.get("read_stamp")
        if want is None or not isinstance(target, str) or _read_stamp(target) != want:
            return None
        # Read by that same name too: a link repointed since the fragment was
        # taken would otherwise be stamped as one file and read as another.
        before, _undecidable = _classify_str_replace_within(
            target, raw_params, MAX_CAPTURED_SIDE_BYTES
        )
        return before if _read_stamp(target) == want else None
    if isinstance(diff_old_text, str):
        return _lf_newlines(diff_old_text)
    whole = _safe_read_file_text(path, whole=True, limit=MAX_CAPTURED_SIDE_BYTES)
    if whole is None or _truncate_snapshot(whole.content).content != snapshot.get("content"):
        return None
    # The cut is only the file's start: a save that changed its tail leaves the
    # start as it was, so the two reads must also name one revision.
    if whole.stamp is None or whole.stamp != snapshot.get("read_stamp"):
        return None
    return _exact_or(whole.content, whole.exact)


def _exact_or(text: str, exact: object) -> str:
    """*exact* when it is the lossless read of *text*, else *text*.

    The two must name one read: *exact* with each kept byte replaced as the
    UTF-8 decode replaces it is *text*.
    """
    if not isinstance(exact, str):
        return text
    replaced = exact.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")
    return exact if replaced == text else text


def _entry_blobs(fc: dict[str, Any]) -> dict[str, str]:
    """The stored-side ids *fc* carries, as a pair or not at all."""
    ids = {key: fc.get(key) for key in _SNAPSHOT_BLOB_KEYS}
    if all(isinstance(value, str) and value for value in ids.values()):
        return ids  # type: ignore[return-value]
    return {}


def _with_turn_blobs(
    changes: list[dict[str, Any]],
    after_reads: dict[str, tuple[_Snapshot | None, tuple[str, str] | None]],
) -> list[dict[str, Any]]:
    """*changes* with a stored before/after pair on each path's first entry whose pair is cut.

    Worker thread only (``_read_and_prepare_file_changes``): it reads a cut
    after whole. The entries are copied, never changed in place, because the
    loop's accumulator holds the originals. Keyed like the flush's dedup
    (canonical path, else raw path, first entry per key).
    """
    firsts: dict[str, int] = {}
    unverified: set[str] = set()
    for index, fc in enumerate(changes):
        if not isinstance(fc, dict) or not isinstance(fc.get("path"), str):
            continue
        key = fc.get("canonical_path") or fc["path"]
        firsts.setdefault(key, index)
        if fc.get("unverified_write"):
            unverified.add(key)
    out = list(changes)
    for key, index in firsts.items():
        fc = changes[index]
        pair = None
        try:
            if key not in unverified:
                pair = _turn_blob_pair(fc, after_reads.get(key))
        except Exception:
            logger.debug("Could not store the whole sides of a file change", exc_info=True)
        stripped = {k: v for k, v in fc.items() if k not in _SNAPSHOT_BLOB_KEYS}
        out[index] = {**stripped, **pair} if pair else stripped
    return out


def _turn_blob_pair(
    fc: dict[str, Any], read: tuple[_Snapshot | None, tuple[str, str] | None] | None
) -> dict[str, str] | None:
    """``{before_blob, after_blob}`` for one path's first entry, or None when not cut or unknown."""
    if fc.get("pending_str_replace") or read is None or read[0] is None:
        return None
    if "read_stamp" in fc and fc["read_stamp"] is None:
        # The before was read from disk while the file was being written.
        return None
    after = read[0]
    if after.stamp is None:
        # Read while the file was being written: no revision to store, and no
        # before is queued for a pair that will not be recorded.
        return None
    before_id = fc.get("before_blob")
    if not (isinstance(before_id, str) and before_id):
        # No stored before: only a whole inline before can pair with a cut after.
        if fc.get("truncated") or fc.get("fragment_before") or not after.truncated:
            return None
        content = fc.get("content")
        if isinstance(content, str):
            content = _exact_or(content, fc.get("full_content_exact"))
        before_id = queue_captured_text(content, redact) if isinstance(content, str) else None
        if before_id is None:
            return None
    after_text: str | None = _exact_or(after.content, after.exact)
    # A whole after with a replacement character and no exact text from its read
    # may stand for a byte that is not UTF-8: it is read again for its exact text,
    # as a cut after is for its whole.
    if after.truncated or ("\ufffd" in after.content and after.exact is None):
        whole = _safe_read_file_text(fc["path"], whole=True, limit=MAX_CAPTURED_SIDE_BYTES)
        # The record's after is the start of the file read first; a stored whole
        # of a later save would put that save in this turn's change. Same
        # revision or no pair.
        if whole is None or whole.stamp != after.stamp:
            return None
        after_text = _exact_or(whole.content, whole.exact)
    after_id = queue_captured_text(after_text, redact) if after_text is not None else None
    if after_id is None:
        return None
    return {"before_blob": before_id, "after_blob": after_id}
