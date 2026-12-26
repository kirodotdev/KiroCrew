"""The derived-summary sidecar caches beside a transcript.

The one-line summary and the intent summary, each valid only for the content signature
and generation it was made from.

Each function here whose first parameter is ``self`` is a ``ConversationLog`` method:
the class binds it by name, so it reads and writes the log's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: none.

Instance fields read: ``_dir``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.atomic_write import atomic_write
from kiro_crew.history_files import _safe_key, _safe_mtime
from kiro_crew.history_locks import HistoryLockTimeout

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: Moved code logs under the facade's own logger name.
logger = logging.getLogger("kiro_crew.history")


def _summary_cache_path(self: ConversationLog, key: str) -> Path:
    """Sidecar path for a session's cached one-line summary."""
    return self._dir / ".summaries" / f"{_safe_key(key)}.json"


def get_cached_summary(self: ConversationLog, key: str) -> str | None:
    """Return the cached one-line summary for *key* if still valid.

    Summaries are cached in a sidecar file — never in the session JSONL —
    so summarizing a session never rewrites (and therefore never risks
    clobbering, via a read-modify-write race with :meth:`append`) its
    conversation log. The cache is valid only while the session file's
    mtime matches the signature recorded when the summary was generated;
    any real append advances the mtime and invalidates it.
    """
    try:
        data = json.loads(self._summary_cache_path(key).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # Bytes that are not UTF-8 are as unusable as bad JSON: no cache.
        return None
    if not isinstance(data, dict):
        # JSON that is not an object is as unusable as bad JSON: no cache.
        return None
    summary = data.get("summary")
    sig = self.session_mtime(key)
    if (
        sig is not None
        and data.get("sig") == sig
        and data.get("gen", 0) == self.rotation_generation(key)
        and isinstance(summary, str)
    ):
        return summary
    return None


def set_cached_summary(
    self: ConversationLog, key: str, summary: str, sig: float, generation: int | None = None
) -> None:
    """Persist a derived one-line *summary* to the sidecar cache.

    Keyed by the session file's mtime *sig* so a later append invalidates
    it. Atomic and side-effect-free with respect to the session JSONL —
    no read-modify-write, hence no data-loss race with a concurrent
    :meth:`append`.

    *generation* is :meth:`rotation_generation` captured at the same moment
    as *sig*, and must come from the caller for the same reason *sig* does:
    summary generation holds no lock while the model call is in flight, and
    a rewrite landing in that window preserves the mtime while advancing the
    generation. Reading the generation HERE would stamp the new content's
    identity onto the old summary and bless it as fresh — the exact
    staleness the generation was added to catch. ``None`` reads it at write
    time, which is only safe when no snapshot preceded the call.
    """
    atomic_write(
        self._summary_cache_path(key),
        json.dumps(
            {
                "sig": sig,
                "gen": (self.rotation_generation(key) if generation is None else generation),
                "summary": summary,
            }
        ),
    )


def _intent_summary_cache_path(self: ConversationLog, key: str) -> Path:
    """Sidecar path for a session's cached intent-structured summary.

    Deliberately a different file from :meth:`_summary_cache_path`: the
    one-line summary and the intent summary have independent writers and
    independent triggers, and sharing one file would reintroduce the
    read-modify-write race the sidecar design exists to avoid.
    """
    return self._dir / ".intents" / f"{_safe_key(key)}.json"


#: The sidecar field naming the transcript (its metadata ``created_at``) a payload was
#: cut from: Session Storage's reclaim leaves the sidecar while the key is reused.
_INTENT_TRANSCRIPT_FIELD = "transcript_created_at"


def _cut_from_another_transcript(log: ConversationLog, key: str, data: dict) -> bool:
    """Whether *data* was cut from a transcript other than *key*'s current one.

    A sidecar that records the field (``null`` included) with no transcript on
    disk counts: a chat recreated after a reclaim and not saved yet. Otherwise
    the recorded and current identities decide, with no identity read as
    ``""`` (the write guard's rule), so a ``null`` summary stays hidden once a
    recreated chat's first save gives it a ``created_at``. A sidecar written
    before the field existed keeps the signature contract alone.
    """
    if _INTENT_TRANSCRIPT_FIELD not in data:
        return False
    if not log.has_log(key):
        return True
    recorded = data[_INTENT_TRANSCRIPT_FIELD]
    return (recorded or "") != (log.thread_transcript_identity(key) or "")


#: The sidecar field naming the archive segments a payload's transcript read began
#: with: a rotated chat's summary is cut from their rows as well, and the live file's
#: mtime does not move when one of them goes.
_INTENT_ARCHIVE_FIELD = "archive"


def intent_archive_term(log: ConversationLog, key: str) -> list[str]:
    """The ``rotate`` archive segment names of *key*'s chain, oldest member first.

    The summary signature's archive term: the segments a rotated chat's summary
    reads rows from. A segment of another reason holds rows the product discarded
    (a rewind, a regenerate), which no summary reads. Raises ``OSError`` when the
    archive directory cannot be listed.
    """
    from kiro_crew.history_archive_text import _discarded_segment, rotated_segment_paths

    keys = log.chained_keys(key) or [key]
    return [
        p.name
        for k in keys
        for p in rotated_segment_paths(log._dir, log._path(k).stem)
        if not _discarded_segment(p)
    ]


def _archive_moved(log: ConversationLog, key: str, data: dict) -> bool:
    """Whether the archive segments *data* was cut over are not the ones on disk now.

    A payload that read no archive, or one written before the field existed,
    keeps the signature contract alone: a rotation of the key moves its generation,
    and a sweep can only remove segments. An archive that cannot be listed vouches
    for nothing.
    """
    recorded = data.get(_INTENT_ARCHIVE_FIELD)
    if not recorded:
        return False
    try:
        return recorded != intent_archive_term(log, key)
    except OSError:
        return True


def get_cached_intent_summary(self: ConversationLog, key: str) -> dict | None:
    """Return the cached intent summary payload for *key* if still valid.

    Same mtime-signature contract as :meth:`get_cached_summary`: any real
    append advances the session file's mtime and invalidates the cache,
    while metadata-only rewrites preserve it. Returns the whole payload so
    the caller can read ``generated_at`` for display.
    """
    try:
        raw = self._intent_summary_cache_path(key).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("intents"), list):
        return None
    sig = self.session_mtime(key)
    if sig is None or data.get("sig") != sig:
        return None
    if data.get("gen", 0) != self.rotation_generation(key):
        return None
    if _cut_from_another_transcript(self, key, data):
        return None
    if _archive_moved(self, key, data):
        return None
    return data


def read_intent_summary(self: ConversationLog, key: str) -> tuple[dict | None, bool]:
    """Return ``(payload, stale)`` for a session's intent summary.

    Unlike :meth:`get_cached_intent_summary`, this does not discard a
    payload whose signature does not match — it reports it as stale
    instead. The panel prefers showing the last known summary marked as
    out of date over showing nothing, because an empty panel reads as
    "this feature is broken" while a stale one reads as "not regenerated
    yet", which is the truth for the transcript the summary was cut from. A
    payload cut from another transcript under the same key reads as no
    summary, and so does one that cannot be read
    (:func:`read_intent_summary_strict` tells the two apart).
    """
    try:
        return read_intent_summary_strict(self, key)
    except (OSError, ValueError):
        return None, False


def read_intent_summary_strict(log: ConversationLog, key: str) -> tuple[dict | None, bool]:
    """:func:`read_intent_summary` that raises ``OSError`` or ``ValueError`` for a summary
    that is there and cannot be read. None saved, and one cut from another transcript, are
    no fault: ``(None, False)``."""
    try:
        data = json.loads(log._intent_summary_cache_path(key).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, False
    if not isinstance(data, dict) or not isinstance(data.get("intents"), list):
        raise ValueError("the saved summary has another shape")
    if _cut_from_another_transcript(log, key, data):
        return None, False
    sig = log.session_mtime(key)
    fresh = (
        sig is not None
        and data.get("sig") == sig
        and data.get("gen", 0) == log.rotation_generation(key)
        and not _archive_moved(log, key, data)
    )
    return data, not fresh


def set_cached_intent_summary(
    self: ConversationLog,
    key: str,
    payload: dict,
    sig: float,
    generation: int | None = None,
    *,
    expected_created_at: str | None = None,
    archive: list[str] | None = None,
) -> bool:
    """Persist a derived intent summary *payload* to its sidecar cache.

    Writes only the sidecar, never the session JSONL, so generating a
    summary cannot clobber the transcript or advance its mtime (which would
    both invalidate every other derived cache and reorder ``list_sessions``).

    The write happens under ``_locked`` and only if the transcript still
    exists with the *same* signature the generation started from. Generation
    holds no lock while the model call is in flight (it can take tens of
    seconds), so a permanent :meth:`delete_session` can complete in that
    window -- removing the transcript AND this sidecar. An unconditional
    write here would then recreate the sidecar, resurrecting deleted
    conversation data after the user was told it was gone. The sig equality
    check also drops a summary that a mid-generation append has already made
    stale, rather than storing it as the latest word.

    *expected_created_at* is the :meth:`thread_transcript_identity` captured with
    *sig*, ``""`` for a transcript that had none: a chat recreated under the key
    mid-call can share the mtime tick and starts at generation 0, so a changed
    identity refuses the write. ``None`` (nothing captured) skips the check.

    *archive* is the :func:`intent_archive_term` captured before the transcript
    read: a retention sweep removes segments while preserving the mtime and the
    generation, so a changed term refuses the write too. ``None`` records the
    term read here.

    Returns True when the payload was written, False when it was refused
    (transcript deleted, changed or replaced, archive changed or unreadable, or
    the lock could not be acquired).
    Callers run this off the event loop (``asyncio.to_thread``) because
    ``_locked`` blocks.
    """
    try:
        with self._locked(key):
            if _safe_mtime(self._path(key)) != sig:
                return False
            current_generation = self.rotation_generation(key)
            if generation is not None and current_generation != generation:
                # A rewrite landed while the model call was in flight. It
                # PRESERVED the mtime, so the check above cannot see it —
                # the generation is the only signal that the summary now
                # describes replaced content. Refuse for the same reason a
                # changed mtime is refused: storing it would record a known
                # stale payload as the latest word.
                return False
            identity = self.thread_transcript_identity(key)
            if expected_created_at is not None and (identity or "") != expected_created_at:
                return False
            try:
                current_archive = intent_archive_term(self, key)
            except OSError:
                return False
            if archive is not None and current_archive != archive:
                return False
            atomic_write(
                self._intent_summary_cache_path(key),
                json.dumps(
                    {
                        **payload,
                        "sig": sig,
                        "gen": (current_generation if generation is None else generation),
                        _INTENT_TRANSCRIPT_FIELD: identity,
                        _INTENT_ARCHIVE_FIELD: current_archive,
                    }
                ),
            )
            return True
    except HistoryLockTimeout:
        logger.warning("set_cached_intent_summary: lock timeout, not writing key=%s", key)
        return False
