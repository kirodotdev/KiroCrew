"""Context management for sub-agent results and session workspaces.

Enforces size limits on disk files, memory buffers, and session history
to prevent unbounded growth during multi-agent runs.

All limits are centralized here so they can be tuned in one place.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path

from kiro_crew.config.loader import config_dir

logger = logging.getLogger(__name__)

# ── Limits ──────────────────────────────────────────────────────────

# Per sub-agent result file: truncate after this many bytes.
RESULT_FILE_MAX_BYTES = 512_000  # 500 KB

# In-memory streaming_text buffer per sub-agent (for Activity Viewer).
STREAMING_TEXT_MAX_CHARS = 50_000  # ~50 KB

# Words to include in the completion notification summary.
# The LLM uses this to decide whether to read the full file.
# 50 words is enough for simple status; 200 words gives enough for planning.
RESULT_SUMMARY_WORDS = 200

# Default character cap for the completion event injected into the parent
# session. The full transcript stays in result.txt (capped by
# RESULT_FILE_MAX_BYTES above) for a retention window after delivery.
# Override per-installation via ``agent.completion_keep_chars`` in
# ``~/.kiro/crew/config.json``. Pair with ``agent.completion_keep`` to choose
# whether the head, tail, or both ends of the transcript are kept (see
# ``apply_completion_keep`` below).
COMPLETION_KEEP_DEFAULT_CHARS = 3000

# Session workspace: max total bytes across all result files.
SESSION_MAX_BYTES = 5_000_000  # 5 MB

# History JSONL: max entries kept.
HISTORY_MAX_ENTRIES = 500

# Session workspace: max age before cleanup (seconds).
SESSION_MAX_AGE_SECS = 86400 * 7  # 7 days

# Max completed sub-agents retained in SubagentManager._agents dict.
MAX_RETAINED_AGENTS = 50

# Max failed sub-agents with no successor retained on top of
# MAX_RETAINED_AGENTS. "Retry failed" reads the in-memory record only, since
# the unredacted task is never written to disk, so these are kept until a
# retry or continuation takes them, oldest dropped first past this bound.
MAX_RETAINED_FAILED = 50

# Max finished sub-agents retained while the turn that spawned them is still
# going. That turn may be waiting in ``spawn_sub_agents``: it reads each child
# done here and then marks it collected here, and a child dropped in between
# has its result told a second time, or is never read done at all. One call
# names at most 128 children, so this holds several parents' calls at once.
MAX_RETAINED_AWAITED = 512


def _result_budgets() -> tuple[int, int]:
    """How the byte budget splits: the first 20% (task context) and the last
    80% (final output), less room for the marker between them."""
    head = RESULT_FILE_MAX_BYTES // 5
    return head, RESULT_FILE_MAX_BYTES - head - 100


def _join_capped(head: bytes, tail: bytes, total: int) -> bytes:
    """*head* and *tail* of a *total*-byte result, each trimmed to a whole
    character, with a marker counting the bytes dropped between them."""
    head = head.decode("utf-8", "ignore").encode("utf-8")
    tail = tail.decode("utf-8", "ignore").encode("utf-8")
    marker = f"\n\n[...truncated {total - len(head) - len(tail):,} bytes...]\n\n"
    return head + marker.encode("utf-8") + tail


def cap_result_bytes(data: bytes) -> bytes:
    """Cap a result's UTF-8 bytes at RESULT_FILE_MAX_BYTES.

    Keeps the first 20% and last 80% of the budget to preserve the beginning
    (task context) and end (final output). The budget is bytes, so the cut is in
    bytes, each side moved back to a whole character, so nothing is kept twice
    and the seams decode cleanly. Data within the budget is returned as is.
    """
    if len(data) <= RESULT_FILE_MAX_BYTES:
        return data
    head, tail = _result_budgets()
    return _join_capped(data[:head], data[-tail:], len(data))


def cap_result_file(path: Path) -> bool:
    """Cap the result file at *path* in place, as :func:`cap_result_bytes` would.

    For a result that streamed to disk and was not rewritten from memory (a
    partial, or a whole answer whose rewrite failed). Reads only the two ends it
    keeps, so an oversized file costs no more memory than the cap. Rewritten IN
    PLACE, never by temp file and rename: the result only shrinks, so a full
    disk cannot refuse it, and on Windows a reader holding the file open (the
    panel, the parent's read tool, AV) shares writes but not the delete a
    rename needs. Nothing vouches for a partial, so it needs no atomicity.
    Returns True when it truncated; a missing file is left missing.
    """
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return False
    if size <= RESULT_FILE_MAX_BYTES:
        return False
    head_budget, tail_budget = _result_budgets()
    with path.open("r+b") as handle:
        head = handle.read(head_budget)
        handle.seek(size - tail_budget)
        tail = handle.read(tail_budget)
        handle.seek(0)
        handle.write(_join_capped(head, tail, size))
        handle.truncate()
    logger.info("Truncated %s from %d to %d bytes", path.name, size, RESULT_FILE_MAX_BYTES)
    return True


def cap_streaming_text(text: str) -> str:
    """Truncate in-memory streaming_text if it exceeds the limit.

    Keeps the last STREAMING_TEXT_MAX_CHARS characters (most recent output).
    """
    if len(text) <= STREAMING_TEXT_MAX_CHARS:
        return text
    return "…(truncated)\n" + text[-STREAMING_TEXT_MAX_CHARS + 20 :]


# Marker inserted between head and tail when completion_keep="both".
_COMPLETION_BOTH_MARKER = "\n\n[...middle elided...]\n\n"


def apply_completion_keep(text: str, mode: str, max_chars: int) -> str:
    """Truncate completion-event text per ``mode`` and ``max_chars``.

    Three modes: ``head`` (first ``max_chars`` characters), ``tail`` (last
    ``max_chars``), ``both`` (head + middle marker + tail). ``max_chars``
    of ``0`` or less disables truncation.

    ``mode`` is validated at config load by ``_validated_completion_keep``
    in ``config/loader_builders.py``; callers may rely on receiving one of
    ``head``/``tail``/``both``.

    The transcript stays in ``~/.kiro/crew/subagents/<id>/result.txt``, trimmed towards
    ``RESULT_FILE_MAX_BYTES``, for at least ``agent.subagent_result_ttl_secs`` (default
    3600) after the completion event reaches the parent: delivery writes a
    ``cause="delivered"`` tombstone instead of deleting the folder, and the reaper prunes
    a tombstoned folder once that window closes. Read it there with ``spawn_status``.
    """
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    if mode == "tail":
        return text[-max_chars:]
    if mode == "both":
        marker_len = len(_COMPLETION_BOTH_MARKER)
        if max_chars <= marker_len + 2:
            return text[:max_chars]
        head_budget = (max_chars - marker_len) // 2
        tail_budget = max_chars - marker_len - head_budget
        return text[:head_budget] + _COMPLETION_BOTH_MARKER + text[-tail_budget:]
    return text[:max_chars]


#: Follows the kept text of a run that keeps no transcript when the keep cut it.
KEPT_ANSWER_CUT_NOTE = (
    "[This answer was cut to the completion keep. This run keeps no transcript, "
    "so the rest cannot be read.]"
)


def kept_answer(result: str, *, truncated: bool) -> str:
    """*result* as a run with no ``result.txt`` delivers it: named cut when the keep cut it."""
    return f"{result}\n\n{KEPT_ANSWER_CUT_NOTE}" if truncated and result else result


def summarize_result(result: str, result_path: str, words: int = RESULT_SUMMARY_WORDS) -> str:
    """Build a completion-event body that points at the full transcript on disk.

    Emits a first+last ``words`` preview of *result* plus the ``result_path`` to
    the full (up to ``RESULT_FILE_MAX_BYTES``) transcript, and instructs the
    parent to read it on demand (``read`` with offset/limit, ``grep``, or the
    ``spawn_status`` MCP tool) instead of re-running the subagent.

    Used when the completion-event copy was truncated (``head``/``tail``/``both``
    dropped content) or for orchestrator-mode delivery, so the deliverable at the
    end of a long transcript is never silently lost. The preview reflects whatever
    end ``apply_completion_keep`` retained; the file is the source of truth.
    """
    tokens = (result or "").split()
    half = max(1, words // 2)
    if len(tokens) <= words:
        preview = " ".join(tokens)
    else:
        preview = (
            " ".join(tokens[:half])
            + "\n[...middle truncated — read the full transcript below...]\n"
            + " ".join(tokens[-half:])
        )
    size = ""
    try:
        size = f" ({os.path.getsize(result_path):,} bytes)"
    except OSError:
        pass
    return (
        f"Full transcript: {result_path}{size}\n"
        f"Preview (first+last {half} words):\n{preview}\n\n"
        f"The full result is on disk — read it on demand with the read tool "
        f"(offset/limit), grep the path above, or call "
        f"spawn_status(agent_id, offset=, limit=, grep=). Do NOT re-run the subagent."
    )


def cap_history(entries: list[dict]) -> list[dict]:
    """Keep only the last HISTORY_MAX_ENTRIES from a history list."""
    if len(entries) <= HISTORY_MAX_ENTRIES:
        return entries
    return entries[-HISTORY_MAX_ENTRIES:]


def check_session_budget(session_dir: Path) -> bool:
    """Check if a session workspace exceeds its total size budget.

    Returns True if over budget. Caller should stop writing new results.
    """
    total = sum(f.stat().st_size for f in session_dir.glob("agent-*.md") if f.is_file())
    return total > SESSION_MAX_BYTES


def _retryable_failure(info: object) -> bool:
    """A failed run with no established successor.

    A retry or continuation still starting has not established one: its start
    can be refused, which hands the run back as retryable, so it stays here.
    """
    from kiro_crew.subagent import SUCCESSOR_PENDING

    if getattr(info, "outcome", "") != "failed":
        return False
    retried_as = getattr(info, "_retried_as", "")
    return not (
        (retried_as and retried_as != SUCCESSOR_PENDING) or getattr(info, "_continued_as", "")
    )


def _claim_in_flight(info: object) -> bool:
    """A retry or continuation of *info* is starting and has not settled."""
    from kiro_crew.subagent import SUCCESSOR_PENDING

    return getattr(info, "_retried_as", "") == SUCCESSOR_PENDING or bool(
        getattr(info, "_continuation_starting", False)
    )


def evict_completed_agents(
    agents: dict,
    max_retained: int = MAX_RETAINED_AGENTS,
    max_retained_failed: int = MAX_RETAINED_FAILED,
    *,
    sessions: object = None,
    max_retained_awaited: int = MAX_RETAINED_AWAITED,
) -> int:
    """Remove oldest completed sub-agents from the agents dict.

    Failed runs with no successor are counted against *max_retained_failed*
    instead of *max_retained*, so newer finished runs do not push them out
    before "Retry failed" can reach them. Each class drops its oldest first. A
    failed run whose retry or continuation is still starting counts toward the
    bound but is never dropped: its settle writes to this record, so the bound
    is exceeded while every run over it is in flight.

    A run whose spawning turn is still going on *sessions* (``parent_turns``)
    counts the same way but stays until its class is over *max_retained_awaited*.

    Returns number of evicted entries.
    """
    from kiro_crew.parent_turns import ledger_of

    ledger = ledger_of(sessions)

    def _over(runs: list, bound: int) -> list:
        """The oldest *runs* past *bound*, less those a turn still waits for."""
        past = runs[: max(0, len(runs) - bound)]
        if ledger is None:
            return past
        forced = len(runs) - max_retained_awaited
        return [kv for i, kv in enumerate(past) if i < forced or not ledger.awaits(kv[1])]

    completed = sorted(((k, v) for k, v in agents.items() if v.done), key=lambda x: x[1].started)
    failed = [kv for kv in completed if _retryable_failure(kv[1])]
    others = [kv for kv in completed if not _retryable_failure(kv[1])]
    in_flight = {k for k, v in failed if _claim_in_flight(v)}
    doomed = _over(others, max_retained)
    doomed += _over(
        [kv for kv in failed if kv[0] not in in_flight], max_retained_failed - len(in_flight)
    )
    for k, _ in doomed:
        del agents[k]
    if doomed:
        logger.info(
            "Evicted %d completed sub-agents (bounds %d + %d failed)",
            len(doomed),
            max_retained,
            max_retained_failed,
        )
    return len(doomed)


def cleanup_stale_sessions() -> int:
    """Remove session workspace directories older than SESSION_MAX_AGE_SECS.

    Returns number of cleaned up sessions.
    """
    sessions_dir = config_dir() / "sessions"
    if not sessions_dir.exists():
        return 0
    now = time.time()
    cleaned = 0
    for d in sessions_dir.iterdir():
        if not d.is_dir():
            continue
        try:
            files = list(d.iterdir())
            mtime = max((f.stat().st_mtime for f in files), default=d.stat().st_mtime)
            if now - mtime > SESSION_MAX_AGE_SECS:
                shutil.rmtree(d, ignore_errors=True)
                cleaned += 1
        except OSError:
            continue
    if cleaned:
        logger.info("Cleaned up %d stale session workspaces", cleaned)
    return cleaned
