"""Whole transcript rows for background compaction (``rfc-background-compaction.md``).

Unlike the cold-start replay (``context.build_session_replay``), nothing here is
clipped, skipped by a quota or cut to a budget: a background compaction's switch drops
the history its summary covers, so a row lost here would be lost for good. The
summary's input and the digest its later use is checked against come from one read
(:func:`build_covered_rows`); :func:`build_session_delta` is the rows after it.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from kiro_crew.clear_command import is_replay_boundary_row
from kiro_crew.context import (
    _merge_replay_rows,
    _replay,
    _without_warm_task_brief_messages,
    background_compaction_text,
)

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


def stamped_after(row: dict, after: float) -> bool:
    """Whether *row*'s ``ts`` is a real instant later than *after* (epoch seconds)."""
    from kiro_crew.history import transcript_sort_key

    ts = row.get("ts")
    if not isinstance(ts, str) or not ts:
        return False
    bucket, epoch = transcript_sort_key(ts)
    return bucket == 0 and epoch > after


#: Row quotas no transcript reaches: :func:`build_session_delta` keeps every row.
_DELTA_NO_QUOTA = 1 << 40


#: The most transcript bytes (live files plus rotated archive, across the chain) a
#: background compaction reads. Over it the read is declined before any row is
#: parsed, and the chat keeps today's compaction.
_DELTA_MAX_CORPUS_BYTES = 64 * 1024 * 1024


class CorpusUnavailable(Exception):
    """The transcript could not be read just now (busy or unreadable): a retry may work.

    Kept apart from ``None`` (over the byte bound, or private), which no retry changes.
    """


def _corpus_bytes(conversation_log: "ConversationLog", session_key: str) -> int:
    """The bytes of every file :func:`_delta_rows` would read for *session_key*."""
    from kiro_crew.history_archive_text import rotated_segment_paths

    total = 0
    for key in corpus_keys(conversation_log, session_key):
        live = conversation_log._path(key)
        for path in [live, *rotated_segment_paths(conversation_log._dir, live.stem)]:
            try:
                total += path.stat().st_size
            except FileNotFoundError:
                continue
    return total


def corpus_keys(conversation_log: "ConversationLog", session_key: str) -> list[str]:
    """The transcript keys :func:`_delta_rows` reads for *session_key*. May do I/O."""
    return list(conversation_log._read_projection.chained_keys(session_key) or [session_key])


def write_marks(conversation_log: "ConversationLog", keys: list[str]) -> tuple[int, ...]:
    """The write generation of each of *keys*: any append, rewrite, rotation or delete
    through a ``ConversationLog`` in this process moves it. Memory only, so it is
    safe on the event loop.

    shortcut: a write by another process is not counted; Crew writes transcripts
    only from the gateway.
    """
    return tuple(conversation_log._cache_gen(key) for key in keys)


def _delta_rows(
    conversation_log: "ConversationLog | None",
    session_key: str,
    *,
    after: float | None,
    pending_messages: list[dict],
    current_message: dict | None,
    exclude_messages: list[dict] | None,
    upto: float | None = None,
) -> list[dict] | None:
    """:func:`_replay_rows`'s selection with no quota, over the WHOLE chained corpus.

    The corpus is the guarded full read (``derive_messages_chained_full_with_keys``),
    which includes each key's size-rotated archive: a row rotation moved out of the
    live file is still part of the conversation a background compaction summarizes
    and then drops. ``None`` when the corpus can never be used: over
    ``_DELTA_MAX_CORPUS_BYTES`` (checked before any row is parsed) or private
    (Incognito or Temporary, ``TranscriptWithheld``). Raises
    :class:`CorpusUnavailable` when it is busy or unreadable just now.
    """
    from kiro_crew.history import TranscriptBusy, TranscriptWithheld

    disk: list[dict] = []
    if conversation_log is not None:
        try:
            if _corpus_bytes(conversation_log, session_key) > _DELTA_MAX_CORPUS_BYTES:
                return None
            rows, _keys = conversation_log.derive_messages_chained_full_with_keys(session_key)
        except (TranscriptBusy, OSError, ValueError) as exc:
            # Before TranscriptWithheld, which TranscriptBusy subclasses.
            raise CorpusUnavailable(type(exc).__name__) from exc
        except TranscriptWithheld:
            return None
        seen: set[tuple] = set()
        for row in rows:
            identity = _replay._replay_identity(row)
            if identity is not None:
                if identity in seen:
                    continue
                seen.add(identity)
            disk.append(row)
    messages = _merge_replay_rows(disk, pending_messages, current_message, exclude_messages)
    messages = _without_warm_task_brief_messages(messages)
    messages = [row for row in messages if not _replay.is_context_cap_notice(row)]
    for i in range(len(messages) - 1, -1, -1):
        if is_replay_boundary_row(messages[i], session_key):
            messages = messages[i + 1 :]
            break
    if after is not None:
        messages = [row for row in messages if stamped_after(row, after)]
    if upto is not None:
        messages = [row for row in messages if not stamped_after(row, upto)]
    return _replay._quota_tail(messages, conv_max=_DELTA_NO_QUOTA, inject_max=_DELTA_NO_QUOTA)


def _rows_digest(rows: list[dict]) -> str:
    """The digest of *rows* in order, by role and replayed text."""
    digest = hashlib.sha256()
    for row in rows:
        for part in (row.get("role") or "", row.get("content") or ""):
            data = str(part).encode("utf-8", "surrogatepass")
            digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def session_digest(
    conversation_log: "ConversationLog | None",
    session_key: str,
    *,
    upto: float,
    pending_messages: list[dict],
    current_message: dict | None = None,
    exclude_messages: list[dict] | None = None,
) -> str:
    """A digest of every replayed row since the last ``/clear`` not stamped after *upto*.

    The rows a background compaction summary covered (:func:`build_covered_rows`), in
    order, by role and replayed text (image references are stripped from both, so a
    change to a reference alone is not seen). Any other rewrite of them -- a
    ``/clear``, a rewind or edit, a variant switch, a Regenerate's excluded reply, a
    deleted and recreated chat -- changes it, so a summary is used only while its
    digest still matches.
    """
    rows = _delta_rows(
        conversation_log,
        session_key,
        after=None,
        upto=upto,
        pending_messages=pending_messages,
        current_message=current_message,
        exclude_messages=exclude_messages,
    )
    # A corpus that can never be used has no digest, so nothing matches it; one busy
    # or unreadable just now raises CorpusUnavailable, which is not a rewrite.
    return "" if rows is None else _rows_digest(rows)


def build_covered_rows(
    conversation_log: "ConversationLog | None",
    session_key: str,
    *,
    upto: float,
    pending_messages: list[dict],
    max_chars: int,
    exclude_messages: list[dict] | None = None,
) -> tuple[str | None, str]:
    """``(text, digest)`` of the rows a summary taken at *upto* covers, from ONE read.

    The text is what the summary reads and the digest what its later use is checked
    against, so the two always describe the same rows. *text* is ``None`` when it is
    over *max_chars* or the corpus can never be used (:func:`_delta_rows`, which also
    raises :class:`CorpusUnavailable` for a read that may work later).
    *exclude_messages* are the rows the chat's queue holds back, left out of both.
    """
    rows = _delta_rows(
        conversation_log,
        session_key,
        after=None,
        upto=upto,
        pending_messages=pending_messages,
        current_message=None,
        exclude_messages=exclude_messages,
    )
    if rows is None:
        return None, ""
    text = background_compaction_text(rows)
    return (None if len(text) > max_chars else text), _rows_digest(rows)


def build_session_delta(
    conversation_log: "ConversationLog | None",
    session_key: str,
    *,
    after: float | None,
    pending_messages: list[dict],
    current_message: dict | None = None,
    exclude_messages: list[dict] | None = None,
    max_chars: int,
) -> str | None:
    """Every transcript row stamped after *after* (since the last ``/clear`` when
    ``None``), whole, as replay text, redacted.

    Unlike :func:`build_session_replay` nothing is clipped, skipped by a quota or
    cut to a budget: a background compaction's switch drops the history it covers,
    so a row lost here would be lost for good. ``""`` when there is no such row;
    ``None`` when the text is over *max_chars* or the corpus can never be used
    (:func:`_delta_rows`), so the caller can keep the history instead; raises
    :class:`CorpusUnavailable` for a read that may work later.
    """
    messages = _delta_rows(
        conversation_log,
        session_key,
        after=after,
        pending_messages=pending_messages,
        current_message=current_message,
        exclude_messages=exclude_messages,
    )
    if messages is None:
        return None
    text = background_compaction_text(messages)
    return None if len(text) > max_chars else text
