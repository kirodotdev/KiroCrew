"""Background compaction for KAS dashboard chats (``rfc-background-compaction.md``).

With ``session.background_compaction`` on (``background_compaction_scope``),
a KAS dashboard chat that is not a cron chat is compacted in two steps, neither of
which stops a turn:

1. At a turn end whose reading is at or over the start line, the summary is written
   on the background session (``run_bg_oneliner``) on the chat's own model, while the
   chat keeps working. It covers the transcript up to that moment (the snapshot).
2. At a later turn start, before the turn claims its session, whose reading is at or
   over the switch line, the chat's KAS conversation ends through the context cap's
   discard-and-seed path, and the session the turn starts is seeded with the summary
   plus every transcript row written after the snapshot. This runs on a warm cache
   too, and only ever between two turns.

The switch line is the chat's autocompact setting held at or under KAS's own 80%; the
start line is ten points below it. A summary and its seed record a digest of the rows
they cover (``background_compaction_rows.session_digest``) and are used only while it still matches, so
no rewrite of those rows (a ``/clear``, a rewind or edit, a variant switch, a
Regenerate, a deleted and recreated chat) can bring the old text back. A summary whose
session was replaced, or whose session KAS compacted on its own meanwhile, is dropped:
KAS's own summary then bounds the chat as before. Crew's own threshold compaction does not run on these chats
(``session_compaction._gate_rung``). Everything is in memory: a restart drops a
summary in flight, and the chat carries on as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        _ChatSlot,
        logger,
        subagents_attached_async,
    )
    from kiro_crew.dashboard.chat_turn.context_cap import (
        _context_cap_discard,
        _context_cap_seed_head,
    )
    from kiro_crew.dashboard.chat_turn.regenerate_swap import owned_regenerate_target

#: The cold start's delta bound, in chars. The switch already held the delta to the
#: seed budget, and the cold start's rows are those less its own message, so this
#: only stops a runaway read; the delta is never cut to fit.
_BG_COMPACT_DELTA_BUILD_CHARS = 4_000_000
#: After a failed or refused summary, that session gets today's compaction back for
#: this long (``background_compaction_scope.fall_back``), so its threshold still acts.
BG_COMPACT_COOLDOWN_SECS = 600.0

#: Opens a switched session's replay: what the model needs to know about the switch.
BG_COMPACT_NOTE = (
    "[Context compacted: this chat moved to a new session between two turns, to keep "
    "its context small. Below is a summary Kiro Crew wrote of the conversation up to "
    "a point, then the messages since that point as text. Tool calls, their output "
    "and the older messages themselves are not in this context. To use an old tool "
    "result, re-read a file you need (it may have changed since), and for any other "
    "output call get_chat_session with this chat's session_key and that call's "
    "tool_call_id from the list below. Older messages: search_chat_history and "
    "get_chat_session.]"
)
BG_COMPACT_SUMMARY_OPEN = "[Summary of the earlier conversation, written by Kiro Crew]"
BG_COMPACT_SUMMARY_CLOSE = "[End of summary]"
BG_COMPACT_DELTA_OPEN = "[Messages since the summary]"


@dataclass
class _BgCompactSummary:
    """One chat's background summary, for the session it was started on."""

    sid: str
    #: Epoch seconds when the summary's input was read: rows stamped later are the delta.
    snapshot_at: float
    summary: str = ""
    ready: bool = False
    task: asyncio.Task | None = field(default=None, repr=False)
    #: For the attempt's log line: when it started (monotonic), the reading then in
    #: percent and tokens, and how long the summary took once it finished.
    started_mono: float = 0.0
    pct_start: float = 0.0
    tokens_start: int | None = None
    summary_secs: float | None = None
    #: The provider's own session id, which the fallback is keyed on.
    acp_sid: str = ""
    #: ``background_compaction_rows.session_digest`` of the rows the summary covers, from its input's read.
    digest: str = ""
    #: What the pre-send check saw (transcript keys, their write generations, the
    #: live window's mark), checked again at the prompt's write.
    send_marks: tuple | None = field(default=None, repr=False)


@dataclass
class _BgCompactSeed:
    """A switch's seed, waiting for the cold start that carries it."""

    summary: str
    snapshot_at: float
    #: The covered rows' digest; the cold start uses the seed only while it matches.
    digest: str = ""
    #: The seed budget the switch measured against, in chars: a cold start whose
    #: summary and delta outgrow it (rows written since, such as a stopped first
    #: reply) replays the ordinary tail instead. ``0`` sets no bound.
    budget: int = 0
    #: A replay was built from it. Spent once a provider is known to hold it, so a cold
    #: start that fails first is rebuilt from the same seed.
    seeded: bool = False


#: Session key -> the summary being written or ready for that chat's live session.
_BG_COMPACT_SUMMARIES: dict[str, _BgCompactSummary] = {}
#: Session key -> the seed the next cold start carries.
_BG_COMPACT_SEEDS: dict[str, _BgCompactSeed] = {}
#: Session key -> (sid, first reading) of the session a switch started; a new summary
#: needs the reading to grow ``GAP_PCT`` past it, so a high landing cannot
#: start one on every turn.
_BG_COMPACT_LANDINGS: dict[str, tuple[str, float]] = {}
#: Session key -> the log fields of an attempt that switched, logged once the new
#: session's first reading gives its tokens after.
_BG_COMPACT_SWITCHED: dict[str, dict[str, Any]] = {}
#: Session keys whose session started from a reset that replayed nothing. The
#: transcript still holds the rows the reset dropped and no row marks where it
#: happened, so a summary would bring them back: the chat keeps today's compaction
#: until a cold start replays its transcript again. Mirrored in the session map
#: (``BG_COMPACTION_AFTER_RESET_FLAG``) so a restart keeps it; this table answers
#: where no session map is (a test double).
_BG_COMPACT_NO_REPLAY: dict[str, None] = {}
#: Session key -> count of Kiro Workflows launches between their session settle and
#: the run's registration, when the router's own hold (``kas_run_held``) takes over:
#: the switch must not discard the session a launch is about to start a run under.
_BG_COMPACT_LAUNCHES: dict[str, int] = {}


@contextlib.contextmanager
def _bg_compact_launch_hold(session_key: str):
    """Hold *session_key*'s session against a background switch while a launch runs."""
    _BG_COMPACT_LAUNCHES[session_key] = _BG_COMPACT_LAUNCHES.get(session_key, 0) + 1
    try:
        yield
    finally:
        left = _BG_COMPACT_LAUNCHES.get(session_key, 1) - 1
        if left > 0:
            _BG_COMPACT_LAUNCHES[session_key] = left
        else:
            _BG_COMPACT_LAUNCHES.pop(session_key, None)


#: The attempt outcomes the log line names.
BG_COMPACT_SWITCHED = "switched"
BG_COMPACT_DROPPED_KAS_FIRST = "dropped_kas_compacted_first"
BG_COMPACT_FAILED = "failed"
BG_COMPACT_TIMEOUT = "timeout"


def _bg_compact_put(table: dict, key: str, value: Any) -> None:
    from kiro_crew.background_compaction_scope import MAX_KEYS

    table.pop(key, None)
    while len(table) >= MAX_KEYS:
        table.pop(next(iter(table)))
    table[key] = value


def _bg_compact_reading(provider: Any) -> float | None:
    """The provider's confirmed context reading in percent, or ``None`` when unknown."""
    from kiro_crew.session_parts.provider_probes import _context_pct_is_unknown

    if _context_pct_is_unknown(provider):
        return None
    pct = provider.context_usage_pct()
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct):
        return None
    return float(pct) if pct > 0 else None


def _bg_compact_setting(state: DashboardState, session_key: str) -> float:
    """The chat's effective autocompact setting: session, then agent, then global."""
    return float(state.sessions.effective_autocompact_pct(session_key))


def _bg_compact_lines(state: DashboardState, session_key: str) -> tuple[float, float]:
    from kiro_crew import background_compaction_scope

    return background_compaction_scope.lines(_bg_compact_setting(state, session_key))


def _bg_compact_tokens(pct: float | None, window: int | None) -> int | None:
    if pct is None or not window:
        return None
    return int(pct * window / 100)


def _log_background_attempt(session_key: str, outcome: str, **fields: Any) -> None:
    """One structured line per attempt: its outcome, the summary's duration, the
    readings at start and at switch, and the tokens before and after."""
    record: dict[str, Any] = {"session_key": session_key, "outcome": outcome}
    for name in (
        "summary_secs",
        "pct_start",
        "pct_switch",
        "tokens_before",
        "tokens_after",
    ):
        value = fields.get(name)
        record[name] = round(value, 1) if isinstance(value, float) else value
    logger.info("Background compaction attempt: %s", json.dumps(record, sort_keys=True))


def _attempt_fields(record: _BgCompactSummary) -> dict[str, Any]:
    return {
        "summary_secs": record.summary_secs,
        "pct_start": record.pct_start,
        "tokens_before": record.tokens_start,
    }


def _drop_background_summary(session_key: str, why: str) -> None:
    """Forget *session_key*'s summary; a summary still being written finishes unused.

    *why* is the outcome slug the attempt's log line names after ``dropped_``.
    """
    record = _BG_COMPACT_SUMMARIES.pop(session_key, None)
    if record is not None:
        _log_background_attempt(session_key, f"dropped_{why}", **_attempt_fields(record))


def _land_background_switch(session_key: str, pct: float | None, window: int | None) -> None:
    """The first reading of a switched session: log its attempt with the tokens after."""
    fields = _BG_COMPACT_SWITCHED.pop(session_key, None)
    if fields is not None:
        _log_background_attempt(
            session_key,
            BG_COMPACT_SWITCHED,
            **fields,
            tokens_after=_bg_compact_tokens(pct, window),
        )


def _start_background_summary(
    state: DashboardState, slot: _ChatSlot, session_key: str, client: Any
) -> str:
    """At a turn end, start the chat's background summary when its reading is past the start line.

    Returns what it decided; logs a line only when it starts one. Never raises.
    """
    try:
        return _bg_compact_start(state, slot, session_key, client)
    except Exception:
        logger.warning("Background compaction: %s: start failed", session_key, exc_info=True)
        return "error"


def _bg_compact_reset_flag(state: DashboardState, session_key: str, on: bool) -> None:
    """Mark or clear *session_key* as started from a reset that replayed nothing."""
    from kiro_crew.messaging.privacy_mode import conv_state_map
    from kiro_crew.session_map import BG_COMPACTION_AFTER_RESET_FLAG

    if on:
        _bg_compact_put(_BG_COMPACT_NO_REPLAY, session_key, None)
    else:
        _BG_COMPACT_NO_REPLAY.pop(session_key, None)
    session_map = conv_state_map(getattr(state, "sessions", None))
    if session_map is not None:
        session_map.set_flag(session_key, BG_COMPACTION_AFTER_RESET_FLAG, on)


def _bg_compact_after_reset(state: DashboardState, session_key: str) -> bool:
    """Whether *session_key*'s session started from a reset that replayed nothing."""
    from kiro_crew.messaging.privacy_mode import conv_state_map
    from kiro_crew.session_map import BG_COMPACTION_AFTER_RESET_FLAG

    if session_key in _BG_COMPACT_NO_REPLAY:
        return True
    session_map = conv_state_map(getattr(state, "sessions", None))
    return session_map is not None and session_map.get_flag(
        session_key, BG_COMPACTION_AFTER_RESET_FLAG
    )


def _replay_background_boundary(state: DashboardState, session_key: str) -> None:
    """A cold start that replayed the transcript: its session holds the old rows again."""
    if _bg_compact_after_reset(state, session_key):
        _bg_compact_reset_flag(state, session_key, False)


def _bg_compact_start(state: DashboardState, slot: _ChatSlot, session_key: str, client: Any) -> str:
    from kiro_crew import background_compaction_scope

    if _bg_compact_after_reset(state, session_key):
        # Never covered, so Crew's threshold compaction runs as before.
        return "reset_without_replay"
    if not background_compaction_scope.eligible(
        session_key, client, _bg_compact_setting(state, session_key)
    ):
        return "out_of_scope"
    pct = _bg_compact_reading(client)
    if pct is None:
        return "unknown_reading"
    from kiro_crew.context import window_for_provider_client  # circular: context -> chat
    from kiro_crew.history_derivation import is_incognito_transcript

    if is_incognito_transcript(getattr(slot, "memory_mode", None)):
        # An Incognito or Temporary chat learns nothing, so no summary is derived
        # from it: its session keeps today's compaction (the gate opens for it).
        background_compaction_scope.fall_back(
            session_key, str(getattr(client, "session_id", "") or "")
        )
        return "private"
    window = window_for_provider_client(client)
    sid = state.sessions.mapped_sid(session_key)
    if not isinstance(sid, str) or not sid:
        return "no_session"
    landing = _BG_COMPACT_LANDINGS.get(session_key)
    if landing is not None and not landing[0]:
        # The first reading of the session a switch started.
        _land_background_switch(session_key, pct, window)
        landing = (sid, pct)
        _BG_COMPACT_LANDINGS[session_key] = landing
    elif landing is not None and landing[0] != sid:
        _BG_COMPACT_LANDINGS.pop(session_key, None)
        landing = None
    start, switch = _bg_compact_lines(state, session_key)
    if pct < start:
        return "below_start"
    if landing is not None and pct < landing[1] + background_compaction_scope.GAP_PCT:
        return "damped"
    record = _BG_COMPACT_SUMMARIES.get(session_key)
    if record is not None:
        if record.sid == sid:
            return "summary_pending" if not record.ready else "summary_ready"
        _drop_background_summary(session_key, "session_changed")
    model = str(getattr(client, "served_model", "") or "").strip()
    if not model:
        # The summary runs on the chat's own model, so with that unknown it is not written.
        return "unknown_model"
    # Taken on: from here Crew's own threshold compaction stands aside for this
    # session. Only here, with a summary about to be written: an exit above leaves
    # the session on today's compaction.
    background_compaction_scope.cover(session_key, client)
    record = _BgCompactSummary(
        sid=sid,
        snapshot_at=time.time(),
        started_mono=time.monotonic(),
        pct_start=pct,
        tokens_start=_bg_compact_tokens(pct, window),
        acp_sid=str(getattr(client, "session_id", "") or ""),
    )
    _bg_compact_put(_BG_COMPACT_SUMMARIES, session_key, record)
    record.task = asyncio.create_task(
        _bg_compact_write(
            state,
            slot,
            session_key,
            record,
            registered=state._slots.get(slot.key) is slot,
            pending=list(slot.messages),
            exclude=_bg_compact_held_rows(slot),
            model=model,
            window=window,
            max_chars=background_compaction_scope.seed_budget_chars(switch, window) // 2,
        )
    )
    logger.info(
        "Background compaction: %s: summary started at %.0f%% (start %.0f%%, model %s)",
        session_key,
        pct,
        start,
        model,
    )
    return "started"


async def _bg_compact_still_wanted(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    record: _BgCompactSummary,
    digest: str,
    *,
    registered: bool,
) -> bool:
    """Whether *record*'s summary may still be sent, asked just before its prompt goes out.

    Once its background session is acquired, the prompt (built from the transcript
    a while before) is sent only while the attempt owns the table, the setting is
    on, the chat and its session are the ones it started on (a permanent delete or
    a bulk history clear removes the slot and ends the session), and the rows it
    covers are unchanged (*digest*: a rewind, an edit, a variant switch, a
    ``/clear``). Otherwise the attempt is dropped and nothing is sent.
    """
    from kiro_crew import background_compaction_scope
    from kiro_crew.dashboard.background_compaction_rows import write_marks

    log = getattr(state, "conversation_log", None)
    live = list(slot.messages)
    mark = _bg_compact_live_mark(live)
    keys, writes, matches = await asyncio.to_thread(
        _bg_compact_pre_send_read,
        state,
        session_key,
        record.snapshot_at,
        digest,
        live,
        _bg_compact_held_rows(slot),
    )
    # Every check after the read, with no await between them and the send, so a
    # delete or a rewrite that lands while the transcript is read is still seen: in
    # the live window by its rows, on disk by the transcript's write generations
    # (memory only, so nothing here blocks the loop).
    if _BG_COMPACT_SUMMARIES.get(session_key) is not record:
        return False
    if not background_compaction_scope.enabled():
        _drop_background_summary(session_key, "setting_off")
        return False
    if (registered and state._slots.get(slot.key) is not slot) or state.sessions.mapped_sid(
        session_key
    ) != record.sid:
        _drop_background_summary(session_key, "session_changed")
        return False
    if matches is None:
        # Busy or unreadable just now: not a rewrite, and nothing is sent unchecked.
        _drop_background_summary(session_key, "transcript_unavailable")
        return False
    if (
        not matches
        or writes is None
        or _bg_compact_live_mark(list(slot.messages)) != mark
        or (log is not None and write_marks(log, keys) != writes)
    ):
        _drop_background_summary(session_key, "transcript_changed")
        return False
    record.send_marks = (keys, writes, mark)
    return True


def _bg_compact_send_gate(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    record: _BgCompactSummary,
    *,
    registered: bool,
) -> None:
    """At the summary prompt's write: raise, dropping the attempt, unless it may still go.

    The same memory-only checks as the end of :func:`_bg_compact_still_wanted`,
    against what that check saw, so a delete, a rewrite or the setting switched off
    while the prompt was built or waited for the write lock sends nothing.
    """
    from kiro_crew import background_compaction_scope
    from kiro_crew.dashboard.background_compaction_rows import write_marks

    why = ""
    log = getattr(state, "conversation_log", None)
    if _BG_COMPACT_SUMMARIES.get(session_key) is not record or record.send_marks is None:
        raise RuntimeError("the summary was dropped before it was sent")
    keys, writes, mark = record.send_marks
    if not background_compaction_scope.enabled():
        why = "setting_off"
    elif (registered and state._slots.get(slot.key) is not slot) or state.sessions.mapped_sid(
        session_key
    ) != record.sid:
        why = "session_changed"
    elif _bg_compact_live_mark(list(slot.messages)) != mark or (
        log is not None and write_marks(log, keys) != writes
    ):
        why = "transcript_changed"
    if why:
        _drop_background_summary(session_key, why)
        raise RuntimeError(f"the summary was dropped at its write ({why})")


def _bg_compact_pre_send_read(
    state: DashboardState,
    session_key: str,
    upto: float,
    digest: str,
    pending: list[dict],
    held: list[dict],
) -> tuple[list[str], tuple[int, ...] | None, bool | None]:
    """Off the loop: the transcript's keys and write generations first, then the digest.

    The generations are ``None`` when the keys cannot be listed, which refuses the send;
    the match is ``None`` when the transcript is busy or unreadable just now.
    """
    from kiro_crew.dashboard.background_compaction_rows import (
        CorpusUnavailable,
        corpus_keys,
        write_marks,
    )

    log = getattr(state, "conversation_log", None)
    keys: list[str] = []
    writes: tuple[int, ...] | None = ()
    if log is not None:
        try:
            keys = corpus_keys(log, session_key)
        except (OSError, ValueError):
            return [], None, False
        writes = write_marks(log, keys)
    try:
        matches = _bg_compact_digest_matches(state, session_key, upto, digest, pending, held)
    except CorpusUnavailable:
        return keys, writes, None
    return keys, writes, matches


def _bg_compact_live_mark(rows: list[dict]) -> list[tuple[int, Any, Any]]:
    """The live window's rows by identity, role and content: a rewrite changes it."""
    return [(id(row), row.get("role"), row.get("content")) for row in rows]


async def _bg_compact_write(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    record: _BgCompactSummary,
    *,
    registered: bool,
    pending: list[dict],
    exclude: list[dict],
    model: str,
    window: int | None,
    max_chars: int,
) -> None:
    """Write *record*'s summary on the background session; a failure drops it and cools down.

    *exclude* are the rows the chat's queue holds back (:func:`_bg_compact_held_rows`).

    *max_chars* is half the seed budget, so the summary leaves the other half to the
    rows written after its snapshot.
    """
    from kiro_crew import background_compaction_scope
    from kiro_crew.dashboard.background_compaction_summary import (
        SummaryInputTooLarge,
        write_summary,
    )

    started = time.monotonic()
    try:
        summary, digest = await write_summary(
            state.sessions,
            getattr(state, "conversation_log", None),
            session_key,
            upto=record.snapshot_at,
            pending=pending,
            exclude=exclude,
            current=lambda digest: _bg_compact_still_wanted(
                state, slot, session_key, record, digest, registered=registered
            ),
            gate=lambda: _bg_compact_send_gate(
                state, slot, session_key, record, registered=registered
            ),
            model=model,
            window=window,
            max_chars=max_chars,
        )
    except asyncio.CancelledError:
        if _BG_COMPACT_SUMMARIES.get(session_key) is record:
            _BG_COMPACT_SUMMARIES.pop(session_key, None)
        raise
    except Exception as exc:
        if _BG_COMPACT_SUMMARIES.get(session_key) is not record:
            # Already dropped, and its one attempt line written then: nothing to add.
            logger.info(
                "Background compaction: %s: summary ended after it was dropped (%s)",
                session_key,
                type(exc).__name__,
            )
            return
        _BG_COMPACT_SUMMARIES.pop(session_key, None)
        record.summary_secs = time.monotonic() - started
        if isinstance(exc, SummaryInputTooLarge):
            # No summary can cover every row, so this session keeps today's compaction.
            background_compaction_scope.fall_back(session_key, record.acp_sid)
            _log_background_attempt(
                session_key, "dropped_input_too_large", **_attempt_fields(record)
            )
            return
        _log_background_attempt(
            session_key,
            BG_COMPACT_TIMEOUT if isinstance(exc, asyncio.TimeoutError) else BG_COMPACT_FAILED,
            **_attempt_fields(record),
        )
        background_compaction_scope.fall_back(
            session_key, record.acp_sid, secs=BG_COMPACT_COOLDOWN_SECS
        )
        logger.warning(
            "Background compaction: %s: summary failed after %.0f s (%s); "
            "compaction stays as before",
            session_key,
            record.summary_secs,
            type(exc).__name__,
        )
        return
    if _BG_COMPACT_SUMMARIES.get(session_key) is not record:
        logger.info(
            "Background compaction: %s: summary finished after it was dropped; unused",
            session_key,
        )
        return
    record.summary, record.digest, record.ready = summary, digest, True
    record.summary_secs = time.monotonic() - started
    logger.info(
        "Background compaction: %s: summary ready after %.0f s (%d chars)",
        session_key,
        time.monotonic() - started,
        len(summary),
    )


def _bg_compact_delta(
    conversation_log: Any,
    session_key: str,
    *,
    after: float,
    pending: list[dict],
    current: dict | None = None,
    exclude: list[dict] | None = None,
    max_chars: int = _BG_COMPACT_DELTA_BUILD_CHARS,
) -> str | None:
    """Every transcript row stamped after *after*, whole; ``None`` over *max_chars*."""
    from kiro_crew.dashboard.background_compaction_rows import build_session_delta

    return build_session_delta(
        conversation_log,
        session_key,
        after=after,
        pending_messages=pending,
        current_message=current,
        exclude_messages=exclude,
        max_chars=max_chars,
    )


async def _switch_background_compaction(
    state: DashboardState, slot: _ChatSlot, session_key: str, *, is_slash: bool
) -> str:
    """At a turn start, switch the chat to a session seeded with its ready summary.

    Runs before the turn claims its session, after the context cap. Returns what it
    decided, logging one line when the chat has a summary. Never raises: a failure
    costs the switch, never the turn.
    """
    _settle_background_seed(state, session_key)
    if session_key not in _BG_COMPACT_SUMMARIES:
        return "no_summary"
    try:
        result = await _bg_compact_switch(state, slot, session_key, is_slash=is_slash)
    except Exception:
        logger.warning(
            "Background compaction: %s: switch check failed; the turn keeps its session",
            session_key,
            exc_info=True,
        )
        return "error"
    logger.info("Background compaction: %s: %s", session_key, result)
    return result


async def _bg_compact_switch(
    state: DashboardState, slot: _ChatSlot, session_key: str, *, is_slash: bool
) -> str:
    from kiro_crew import background_compaction_scope
    from kiro_crew.context import window_for_provider_client  # circular: context -> chat
    from kiro_crew.dashboard.session_directive_apply import _slot_has_pending_interaction
    from kiro_crew.dashboard.slot_retention import kas_run_held

    record = _BG_COMPACT_SUMMARIES[session_key]
    provider = state.sessions.get_provider(session_key)
    if provider is None:
        # The session is gone; its successor is not the one the summary covers.
        _drop_background_summary(session_key, "no_session")
        return "no_session"
    if not background_compaction_scope.eligible(
        session_key, provider, _bg_compact_setting(state, session_key)
    ):
        _drop_background_summary(session_key, "out_of_scope")
        return "out_of_scope"
    if state.sessions.mapped_sid(session_key) != record.sid:
        _drop_background_summary(session_key, "session_changed")
        return "session_changed"
    if not record.ready:
        return "summary_pending"
    if is_slash:
        return "slash_command"
    if owned_regenerate_target(slot) is not None:
        # The replaced reply may be in the summary, and this turn must not see it.
        return "regenerate"
    pct = _bg_compact_reading(provider)
    if pct is None:
        return "unknown_reading"
    _start, switch = _bg_compact_lines(state, session_key)
    if pct < switch:
        return "below_switch"
    if slot._pending_discard_conversation_key:
        return "reset_queued"
    if _slot_has_pending_interaction(state, slot):
        return "interaction_pending"
    if await subagents_attached_async(state, slot, session_key, "background_compaction"):
        return "subagents_attached"
    from kiro_crew.dashboard.background_compaction_rows import CorpusUnavailable

    held = _bg_compact_held_rows(slot)
    try:
        matches = await asyncio.to_thread(
            _bg_compact_digest_matches,
            state,
            session_key,
            record.snapshot_at,
            record.digest,
            list(slot.messages),
            held,
        )
    except CorpusUnavailable:
        # Busy or unreadable just now: the ready summary waits for the next turn start.
        return "transcript_unavailable"
    if not matches:
        _drop_background_summary(session_key, "transcript_changed")
        return "transcript_changed"
    # Measured with the turn's own message still in the window, so the seed the cold
    # start builds (which leaves it out) is never larger than what was measured.
    window = window_for_provider_client(provider)
    budget = background_compaction_scope.seed_budget_chars(switch, window)
    try:
        delta = await asyncio.to_thread(
            _bg_compact_delta,
            getattr(state, "conversation_log", None),
            session_key,
            after=record.snapshot_at,
            pending=list(slot.messages),
            exclude=held,
            max_chars=budget,
        )
    except CorpusUnavailable:
        # Busy or unreadable just now: the summary waits for the next turn start.
        return "transcript_unavailable"
    if delta is None:
        # The rows after the snapshot alone outgrow the seed: no summary can fit, so
        # this session leaves the background path and today's compaction runs on it.
        background_compaction_scope.fall_back(
            session_key, str(getattr(provider, "session_id", "") or "")
        )
        _drop_background_summary(session_key, "delta_too_large")
        return "fell_back"
    if len(delta) + len(record.summary) > budget:
        # A new summary starts at this turn's end, from the current row.
        _drop_background_summary(session_key, "seed_too_large")
        return "seed_too_large"
    # The seed is published BEFORE the discard: the discard removes the session and
    # then awaits its teardown, and a Stop there cancels this switch. A cancel after
    # that point keeps the seed for the cold start; one before it, or a refusal,
    # takes it back.
    landing = _BG_COMPACT_LANDINGS.get(session_key)
    _BG_COMPACT_SUMMARIES.pop(session_key, None)
    _bg_compact_put(
        _BG_COMPACT_SEEDS,
        session_key,
        _BgCompactSeed(
            summary=record.summary,
            snapshot_at=record.snapshot_at,
            digest=record.digest,
            budget=budget,
        ),
    )
    _bg_compact_put(_BG_COMPACT_LANDINGS, session_key, ("", 0.0))
    _bg_compact_put(
        _BG_COMPACT_SWITCHED,
        session_key,
        {
            **_attempt_fields(record),
            "pct_switch": pct,
            "tokens_before": _bg_compact_tokens(pct, window),
        },
    )

    def _withdraw() -> None:
        _BG_COMPACT_SEEDS.pop(session_key, None)
        _BG_COMPACT_SWITCHED.pop(session_key, None)
        if landing is None:
            _BG_COMPACT_LANDINGS.pop(session_key, None)
        else:
            _BG_COMPACT_LANDINGS[session_key] = landing
        _bg_compact_put(_BG_COMPACT_SUMMARIES, session_key, record)

    from kiro_crew.dashboard.trace_binding import registry_key
    from kiro_crew.tracing import sessions as trace_sessions

    traced_key = registry_key(state.sessions, session_key)
    torn_down = trace_sessions.current(traced_key)
    try:
        # A Kiro Workflows run lives in this KAS session, and the discard ends it. A
        # background job and the turn its end starts hold every discard of the cap's
        # (``jobs_keep_session``).
        discarded = await _context_cap_discard(
            state,
            slot,
            session_key,
            # The setting is read again under the discard's lock: one turned off since
            # the checks above keeps the live session.
            hold=lambda: session_key in _BG_COMPACT_LAUNCHES
            or kas_run_held(state, slot)
            or not background_compaction_scope.enabled(),
        )
    except BaseException:
        # A Stop (a cancel) or a teardown that raised: before the discard took the
        # session nothing switched; after it, the seed is the cold start's.
        if state.sessions.get_provider(session_key) is provider:
            _withdraw()
        else:
            trace_sessions.compacted(traced_key, generation=torn_down)
        raise
    if not discarded:
        _withdraw()
        return "busy"
    trace_sessions.compacted(traced_key, generation=torn_down)
    return "switched"


def _bg_compact_digest_matches(
    state: DashboardState,
    session_key: str,
    upto: float,
    digest: str,
    pending: list[dict],
    held: list[dict],
) -> bool:
    """Whether the rows a summary covers are still the ones it read. Off the loop.

    Read the way the summary's input was (the queue's *held* rows left out, no row
    of the turn), so the switch and the cold start compare the same corpus; a row
    a turn leaves out is checked apart (:func:`_bg_compact_covers`). A row held then
    and sent since, or put back since, changes the digest, so the summary is dropped.
    """
    from kiro_crew.dashboard.background_compaction_rows import session_digest

    return bool(digest) and digest == session_digest(
        getattr(state, "conversation_log", None),
        session_key,
        upto=upto,
        pending_messages=pending,
        exclude_messages=held,
    )


def _bg_compact_held_rows(slot: _ChatSlot) -> list[dict]:
    """The transcript rows the chat's queue holds back: put-back requests not yet run.

    The ordinary replay leaves them out, so a summary never reads them as history.
    """
    from kiro_crew.dashboard.responsive_chat import _held_row

    return [row for item in slot._queue if (row := _held_row(slot, item)) is not None]


def _bg_compact_covers(upto: float, rows: list[dict]) -> bool:
    """Whether any of *rows* is one a summary taken at *upto* covers.

    A Regenerate leaves out the reply it replaces: a seed whose summary holds it is
    not used.
    """
    from kiro_crew.dashboard.background_compaction_rows import stamped_after

    return any(not stamped_after(row, upto) for row in rows)


def _take_background_seed(session_key: str) -> _BgCompactSeed | None:
    """The seed this cold start's replay is built from, or ``None``.

    The caller checks its digest against the rows this cold start replays.
    """
    seed = _BG_COMPACT_SEEDS.get(session_key)
    if seed is not None:
        seed.seeded = True
    return seed


def _spend_background_seed(session_key: str) -> None:
    """The turn that built a switch's seed delivered it: spend the seed."""
    seed = _BG_COMPACT_SEEDS.get(session_key)
    if seed is not None and seed.seeded:
        _BG_COMPACT_SEEDS.pop(session_key, None)


def _settle_background_seed(state: DashboardState, session_key: str) -> None:
    """Spend a seed once a live session is seen holding it: built, and not owed."""
    seed = _BG_COMPACT_SEEDS.get(session_key)
    if (
        seed is not None
        and seed.seeded
        and state.sessions.get_provider(session_key) is not None
        and state.sessions.first_turn_history_owed_pending(session_key) is not True
    ):
        _BG_COMPACT_SEEDS.pop(session_key, None)


def _reject_background_seed(session_key: str, why: str) -> None:
    """A cold start that cannot use the seed drops it and replays the ordinary tail.

    The switch already happened, so its attempt line and landing stay as they are.
    """
    if _BG_COMPACT_SEEDS.pop(session_key, None) is not None:
        logger.info("Background compaction: %s: seed not used (%s)", session_key, why)


def _drop_background_seed(state: DashboardState, session_key: str) -> None:
    """A reset that replays nothing drops the seed, the summary and the landing.

    A reset keeps the transcript, so the digest cannot see it; it is dropped here,
    and the chat keeps today's compaction until a cold start replays it again
    (:func:`_bg_compact_reset_flag`).
    """
    _bg_compact_reset_flag(state, session_key, True)
    _BG_COMPACT_SEEDS.pop(session_key, None)
    _BG_COMPACT_LANDINGS.pop(session_key, None)
    # A reset dropped the session the switch seeded before it read: no tokens after.
    _land_background_switch(session_key, None, None)
    _drop_background_summary(session_key, "conversation_reset")


async def _background_seed_replay(
    session_key: str, conversation_log: Any, seed: _BgCompactSeed, delta: str
) -> str:
    """The switched session's replay: the note, the snapshot and pointers, the summary, the delta."""
    from kiro_crew.context import seed_prompt_text  # circular: context -> chat

    head = await _context_cap_seed_head(session_key, conversation_log, note=BG_COMPACT_NOTE)
    summary = seed_prompt_text(seed.summary)
    text = head + BG_COMPACT_SUMMARY_OPEN + "\n" + summary + "\n" + BG_COMPACT_SUMMARY_CLOSE
    if delta:
        text += "\n\n" + BG_COMPACT_DELTA_OPEN + "\n" + delta
    return text
