"""The context cap (``docs/request-for-change/rfc-conductor-context-cap.md``).

A goal conductor's or a Bot's own KAS chat (and, behind ``session.worker_context_cap``,
a dispatched worker's or a Bot's worker's) over its line is trimmed at a dashboard turn's start, and only once the
prompt cache has expired: a warm cache is never trimmed, at any size. The trim runs
before the turn claims its session: the KAS conversation ends through
``discard_conversation(replay=True)``, and the session the turn then starts is seeded
with a trim note, the session-ledger snapshot and a longer text tail of the transcript.
No model call is spent, and the transcript gains no row: the person cannot act on a
trim, so it is not shown, and the damping guard reads ``_CONTEXT_CAP_TRIMS``, not the
transcript. A chat with no live session (it expired, or a restart lost it) is checked
from the reading its last turn stored and the time it was taken, since the turn would
otherwise reload the whole mapped session. Each check logs one line with its decision.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.dashboard.chat_utils import _broadcast_expired_oauth_banners

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        logger,
        subagents_attached_async,
    )

#: Where a trim lands, in tokens. A cold request there takes about as long as a warm
#: one at 400K.
CONTEXT_CAP_LOW_TOKENS = 150_000
#: A conductor session over this whose previous turn ended a cache life ago is
#: trimmed. There is no warm-cache line: a warm session is never trimmed, however
#: large; the window and KAS's own compaction carry it until the cache expires.
CONTEXT_CAP_IDLE_TOKENS = CONTEXT_CAP_LOW_TOKENS + 50_000
#: The same line for a dispatched worker, behind ``session.worker_context_cap``.
CONTEXT_CAP_WORKER_TOKENS = 300_000
#: The prompt-cache life the gap is measured against, in seconds.
CONTEXT_CAP_CACHE_SECS = 300.0
#: A session a trim started is not trimmed again until its reading has grown this far
#: past its first one, so a trim that lands high cannot repeat on every cold turn.
CONTEXT_CAP_DAMPING_TOKENS = 50_000
#: What a trimmed session holds besides its tail, in tokens: a fresh conductor
#: session's ~55K-token start and ~5K for the note, the snapshot and the message.
CONTEXT_CAP_SEED_BASE_TOKENS = 60_000
#: The trim's replay budget in tokens: the room LOW leaves after the seed base. It is
#: turned into chars with the chat's own chars per token (``_context_cap_tail_chars``).
#: Every other cold start keeps ``_REPLAY_BUDGET_CHARS``.
CONTEXT_CAP_TAIL_TOKENS = CONTEXT_CAP_LOW_TOKENS - CONTEXT_CAP_SEED_BASE_TOKENS
#: Chars per token for a chat with no measured trim yet. Mixed Chinese and English
#: conductor text with tables reads at ~1.65, so this lands at or under LOW.
CONTEXT_CAP_FALLBACK_CHARS_PER_TOKEN = 1.6
#: A measured ratio is held to this range. The top is the old fixed 3, so a tail is
#: never longer than the 270,000 chars it was before it was measured.
CONTEXT_CAP_MIN_CHARS_PER_TOKEN = 1.0
CONTEXT_CAP_MAX_CHARS_PER_TOKEN = 3.0
#: Trims remembered at once, one per conductor chat key; past it the oldest goes.
_CONTEXT_CAP_MAX_TRIMS = 256

#: Opens a trimmed session's replay: what the model needs to know about the trim.
CONTEXT_CAP_TRIM_NOTE = (
    "[Context trimmed: this chat moved to a new session at the start of this turn, to "
    "keep its context small. Its newest messages follow as text. Tool calls, their "
    "output and older messages are not in this context. To use an old tool result, "
    "re-read a file you need (it may have changed since), and for any other output "
    "call get_chat_session with this chat's session_key and that call's tool_call_id "
    "from the list below. Older messages: search_chat_history and get_chat_session.]"
)


@dataclass
class _CapTrim:
    """What the cap remembers about the session one of its trims started."""

    #: The next cold start's replay is the trim's seed. Spent only once a provider is
    #: known to hold it, so a cold start that fails before the provider keeps its
    #: prompt, or whose session dies first, is rebuilt from the same seed.
    seed_pending: bool = True
    #: A replay was built from the seed.
    seeded: bool = False
    #: The session the trim started and its reading, both taken at the first turn
    #: start that reads it. The damping guard counts from that reading.
    sid: str = ""
    first_tokens: int = 0
    #: The chars of the tail the seed carried, set when the seed is built.
    tail_chars: int = 0


#: Session key -> the trim that started the session now on that key.
_CONTEXT_CAP_TRIMS: dict[str, _CapTrim] = {}
#: Session key -> chars per token measured off that chat's last trim. Kept apart from
#: ``_CONTEXT_CAP_TRIMS`` so it outlives the session the trim started.
_CONTEXT_CAP_CHARS_PER_TOKEN: dict[str, float] = {}


@dataclass
class _CapCheck:
    """What one cap check read, for the one line its decision logs."""

    agent: str = ""
    #: ``"live"``: the live session's meter and clock. ``"stored"``: with no session
    #: live, the chat's stored reading and when it was taken. Empty when the check
    #: stopped before it read either.
    source: str = ""
    tokens: int | None = None
    idle_secs: float | None = None
    rule: str | None = None

    def detail(self) -> str:
        """`` (agent A, <source> reading 412K, idle 3600 s, rule B)``, or ``""`` when nothing was read."""
        parts = [f"agent {self.agent}"] if self.agent else []
        if self.source:
            reading = "unknown" if self.tokens is None else f"{self.tokens // 1000}K"
            idle = "unknown" if self.idle_secs is None else f"{self.idle_secs:.0f} s"
            parts += [f"{self.source} reading {reading}", f"idle {idle}"]
        if self.rule:
            parts.append(f"rule {self.rule}")
        return f" ({', '.join(parts)})" if parts else ""


async def _cap_conductor_context(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    cfg: KiroCrewConfig | None,
    *,
    is_slash: bool,
    kiro_agent: str | None = None,
) -> str:
    """Trim *slot*'s conductor KAS chat when it is over a mark, before the turn claims it.

    Runs at a dashboard turn's start, beside the pending-reset consume. Returns
    ``"trimmed"`` or the hold that stopped the trim (RFC section 3.4); every hold
    leaves the session as it is, and the next turn start checks again. *kiro_agent* is
    the agent the turn resolved for the slot, the one its claim starts: with no live
    session it is what names a Bot's chat. Every decision logs one line. Never raises:
    a failure costs the trim, never the turn.
    """
    check = _CapCheck()
    try:
        result = await _context_cap_trim(
            state, slot, session_key, cfg, is_slash=is_slash, kiro_agent=kiro_agent, check=check
        )
    except Exception:
        logger.warning(
            "Context cap: slot %s: error (the check failed; the turn keeps its session)",
            slot.key,
            exc_info=True,
        )
        return "error"
    logger.info("Context cap: slot %s: %s%s", slot.key, result, check.detail())
    return result


def _context_cap_scope(slot: _ChatSlot, cfg: KiroCrewConfig, runs: str) -> tuple[str, bool, int]:
    """The agent *slot*'s chat is capped as, whether that cap is on, and its line in tokens.

    *runs* is the agent the chat's session runs on, or with none live the one its next
    turn starts. The line is 0 for a chat no cap covers.
    """
    from kiro_crew.autonudge_selfarm import WAKE_RESET_AGENTS
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

    # A Bot's own chat: its slot names the Bot, and only the agent it runs on says that
    # it is one. The trim is the gateway's, not the model's reset_conversation, which a
    # Bot's wake cannot call (the decision entries on a Bot's heartbeat reset and on a
    # Bot's chat getting the conductor context cap, in docs/decisions/).
    agent = MATE_CONDUCTOR_AGENT if runs == MATE_CONDUCTOR_AGENT else str(slot.agent or "")
    if agent in WAKE_RESET_AGENTS or agent == MATE_CONDUCTOR_AGENT:
        return agent, bool(cfg.session.context_cap), CONTEXT_CAP_IDLE_TOKENS
    if agent in ("kirocrew-worker", MATE_WORKER_AGENT):
        return agent, bool(cfg.session.worker_context_cap), CONTEXT_CAP_WORKER_TOKENS
    return agent, False, 0


async def _context_cap_owns_start(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    kiro_agent: str | None,
    *,
    kept_secs: float,
) -> bool:
    """Whether *slot*'s saved conversation is left to its next turn, which may trim it.

    Asked by a start that re-opens a chat before any message (the resume prefetch), with
    the agent its turn would start (*kiro_agent*). The turn judges a chat that has no
    live session by the reading its last turn stored. A session loaded ahead of it has no
    reading yet and an idle clock that begins at the load, so the turn would find nothing
    to trim and send the whole conversation on a cold cache.

    *kept_secs* is how long such a session waits for its message: a cache that ends in
    that time counts as cold now. What only holds a trim back (a queued reset, attached
    subagents, the damping guard) is not asked, since it can be gone by the turn; such a
    chat starts with its message, as every chat does without the prefetch.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    from kiro_crew.config import live

    cfg = live.snapshot()
    if cfg is None:
        return False
    _agent, on, line = _context_cap_scope(slot, cfg, str(kiro_agent or ""))
    mapped = state.sessions.conversation_provider(session_key)
    if not on or mapped not in ACP_BACKENDS_HARNESS_MANAGED_COMPACTION:
        return False
    tokens, idle_secs = await _context_cap_stored_reading(state, slot)
    if tokens is None or idle_secs is None:
        return False
    if _context_cap_rule(tokens, idle_secs + kept_secs, line) is None:
        return False
    logger.info(
        "Context cap: slot %s: start left to its next turn (stored reading %dK, idle %.0f s)",
        slot.key,
        tokens // 1000,
        idle_secs,
    )
    return True


async def _context_cap_trim(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    cfg: KiroCrewConfig | None,
    *,
    is_slash: bool,
    kiro_agent: str | None,
    check: _CapCheck,
) -> str:
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    from kiro_crew.dashboard.handlers.usage import read_effective_agent
    from kiro_crew.dashboard.session_directive_apply import _slot_has_pending_interaction

    _settle_context_cap_seed(state, session_key)
    # An unreadable config reads as off: a trim is never the fallback.
    if cfg is None:
        return "cap_off"
    provider = state.sessions.get_provider(session_key)
    runs = read_effective_agent(provider) if provider is not None else str(kiro_agent or "")
    check.agent, on, line = _context_cap_scope(slot, cfg, runs)
    if not line:
        return "out_of_scope"
    if not on:
        return "cap_off"
    if is_slash:
        return "slash_command"
    if provider is None:
        # It expired or a restart lost it. The claim reloads the KAS session the map
        # resumes, whole history and all, unless this trims it; with none it starts
        # fresh. An entry with no label is kiro-cli's.
        mapped = state.sessions.conversation_provider(session_key)
        if mapped not in ACP_BACKENDS_HARNESS_MANAGED_COMPACTION:
            return "out_of_scope" if state.sessions.mapped_sid(session_key) else "no_session"
        # The claim's own resume answer, in memory for KAS.
        if not state.sessions.resumable_sid(session_key):
            return "no_session"
        check.source = "stored"
        tokens, idle_secs = await _context_cap_stored_reading(state, slot)
    else:
        backend = getattr(provider, "harness_managed_compaction_backend", None)
        if not (isinstance(backend, str) and backend):
            return "out_of_scope"
        check.source = "live"
        tokens = _context_cap_reading(provider)
        idle_secs = _context_cap_idle_secs(state, session_key)
    check.tokens, check.idle_secs = tokens, idle_secs
    if tokens is None:
        return "unknown_reading"
    floor = _context_cap_damping_floor(state, session_key, tokens)
    rule = check.rule = _context_cap_rule(tokens, idle_secs, line)
    if rule is None:
        return "below_marks"
    if floor is not None and tokens < floor:
        return "damped"
    if slot._pending_discard_conversation_key:
        # The queued reset lands at this turn's end and drops more than a trim.
        return "reset_queued"
    if _slot_has_pending_interaction(state, slot):
        # The answer would reach a session without the question in its context.
        return "interaction_pending"
    if await subagents_attached_async(state, slot, session_key, "context_cap"):
        # The teardown releases the runtime the children run on.
        return "subagents_attached"
    if _jobs_held(slot, provider):
        # A running job ends with its session, and a queued job wake is read by nobody.
        return "jobs_held"
    if not await _context_cap_discard(state, slot, session_key):
        # Another turn holds the session, or a start is loading it; nothing changed.
        return "busy"
    _remember_context_cap_trim(session_key)
    return "trimmed"


def _jobs_held(slot: Any, provider: Any) -> bool:
    """Whether a Bot *slot*'s live session runs a background job or holds or awaits its
    wake (``background_tasks.jobs_held``). Only a Bot's: every other chat keeps main's cap.
    """
    from kiro_crew.dashboard.background_tasks import is_bot_slot, jobs_held

    return is_bot_slot(slot) and jobs_held(provider)


def _context_cap_rule(
    tokens: int, idle_secs: float | None, line: int = CONTEXT_CAP_IDLE_TOKENS
) -> str | None:
    """``"B"`` when a session at *tokens* whose previous turn ended *idle_secs* ago trims.

    Only Rule B: over *line* once the cache life has passed, when the next request
    writes a new cache either way. A warm or unknown cache never trims, at any size.
    """
    if idle_secs is not None and idle_secs >= CONTEXT_CAP_CACHE_SECS and tokens > line:
        return "B"
    return None


def _context_cap_reading(provider: Any) -> int | None:
    """The session's last confirmed context reading in tokens, or ``None`` when unknown.

    The reading is the previous turn's last request: the percentage times the window.
    A reading the provider calls unknown, a zero one and one with no window never trim.
    """
    from kiro_crew.context import window_for_provider_client  # circular: context -> chat
    from kiro_crew.session_parts.provider_probes import _context_pct_is_unknown

    if _context_pct_is_unknown(provider):
        return None
    pct = provider.context_usage_pct()
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct):
        return None
    window = window_for_provider_client(provider)
    if pct <= 0 or not window:
        return None
    return int(pct * window / 100)


def _context_cap_idle_secs(state: DashboardState, session_key: str) -> float | None:
    """Seconds since the session's previous turn ended, or ``None`` when unknown.

    Read off ``_Session.last_used``: ``SessionAllocationService.release`` stamps it at a
    turn's end, and this check runs before the next turn acquires, so it holds that end.
    Every other writer stamps a later moment, which can only read the cache warmer.
    """
    record = getattr(state.sessions, "_sessions", {}).get(session_key)
    last_used = getattr(record, "last_used", None)
    if isinstance(last_used, bool) or not isinstance(last_used, (int, float)):
        return None
    return time.monotonic() - last_used


async def _context_cap_stored_reading(
    state: DashboardState, slot: _ChatSlot
) -> tuple[int | None, float | None]:
    """With no live session: the chat's stored reading in tokens and the seconds since it.

    ``broadcast_context_usage`` keeps each chat's last reading and the wall-clock time
    it was taken (``at``) in ``context_snapshots.json``, which outlives the session and
    the gateway. The reading is the percentage times the window, as the live one is.
    ``at`` comes after the start of the request it measured, so like ``last_used`` it
    can only read the cache warmer. Either half is ``None`` when the store lacks it.
    """

    def _number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if math.isfinite(value) else None

    # The file is read once per process, off the loop; every later read is in memory.
    await asyncio.to_thread(state.ensure_context_snapshots_loaded)
    snapshot = state.context_snapshot_for(slot.key) or {}
    pct = _number(snapshot.get("pct"))
    window = _number(snapshot.get("window_tokens"))
    at = _number(snapshot.get("at"))
    tokens = int(pct * window / 100) if pct and pct > 0 and window and window > 0 else None
    return tokens, (None if at is None else time.time() - at)


def _context_cap_damping_floor(state: DashboardState, session_key: str, tokens: int) -> int | None:
    """The reading a session a trim started must reach before another trim, or ``None``.

    The first turn start that reads the session after its trim names it (its sid) and
    takes its reading. A session that replaced it since is not damped.
    """
    trim = _CONTEXT_CAP_TRIMS.get(session_key)
    if trim is None:
        return None
    sid = state.sessions.mapped_sid(session_key)
    if not isinstance(sid, str) or not sid:
        return None
    if not trim.sid:
        trim.sid, trim.first_tokens = sid, tokens
        _measure_context_cap_ratio(session_key, trim)
    elif trim.sid != sid:
        _CONTEXT_CAP_TRIMS.pop(session_key, None)
        return None
    return trim.first_tokens + CONTEXT_CAP_DAMPING_TOKENS


async def _context_cap_discard(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    *,
    hold: Callable[[], bool] | None = None,
) -> bool:
    """End the slot's KAS conversation with replay kept on; False when a turn holds it.

    ``skip_if_busy`` refuses under the same session lock that pops the session, so a
    turn that starts between the checks above and the teardown is never cut. With no
    live session, ``refuse_if`` also refuses while a start is loading the saved
    conversation (a resume prefetch): the discard would clear only the pointer, and
    that start would then register the old conversation again. *hold*, when given,
    refuses there too while it answers True.
    """
    try:
        discarded = await state.sessions.discard_conversation(
            session_key,
            replay=True,
            skip_if_busy=True,
            # Read again under the lock: a wake can queue while the discard waits.
            refuse_if=lambda: state.sessions.restoring_start_in_flight(session_key)
            or _jobs_held(slot, state.sessions.get_provider(session_key))
            or (hold is not None and hold()),
        )
    except Exception:
        # A teardown that raised leaves a session this slot cannot vouch for.
        slot.forget_session_model_state()
        raise
    if not discarded:
        return False
    # The discarded conversation advertised the model list and the MCP report.
    slot.forget_session_model_state()
    if slot.clear_mcp_report():
        state.broadcast_ws("mcp_report_update", {"slot": slot.key, "mcp_report": None})
    _broadcast_expired_oauth_banners(state, slot)
    return True


def _measure_context_cap_ratio(session_key: str, trim: _CapTrim) -> None:
    """Record the chat's chars per token off the first reading of a session its trim seeded.

    That reading is the seed base plus the tail plus the first turn's own growth, so
    the ratio reads a little low and the next trim lands at or under LOW, never over.
    A seed not yet delivered, or a reading no larger than the base, proves nothing and
    records nothing.
    """
    tail_tokens = trim.first_tokens - CONTEXT_CAP_SEED_BASE_TOKENS
    if not trim.tail_chars or not trim.seeded or trim.seed_pending or tail_tokens <= 0:
        return
    ratio = trim.tail_chars / tail_tokens
    _CONTEXT_CAP_CHARS_PER_TOKEN.pop(session_key, None)
    while len(_CONTEXT_CAP_CHARS_PER_TOKEN) >= _CONTEXT_CAP_MAX_TRIMS:
        _CONTEXT_CAP_CHARS_PER_TOKEN.pop(next(iter(_CONTEXT_CAP_CHARS_PER_TOKEN)))
    _CONTEXT_CAP_CHARS_PER_TOKEN[session_key] = min(
        CONTEXT_CAP_MAX_CHARS_PER_TOKEN, max(CONTEXT_CAP_MIN_CHARS_PER_TOKEN, ratio)
    )


def _context_cap_tail_chars(session_key: str) -> int:
    """The trim tail's char budget: ``CONTEXT_CAP_TAIL_TOKENS`` at the chat's chars per token."""
    ratio = _CONTEXT_CAP_CHARS_PER_TOKEN.get(session_key, CONTEXT_CAP_FALLBACK_CHARS_PER_TOKEN)
    return int(CONTEXT_CAP_TAIL_TOKENS * ratio)


def _note_context_cap_tail(session_key: str, chars: int) -> None:
    """The seed's tail was built *chars* long: the next ratio is measured against it."""
    trim = _CONTEXT_CAP_TRIMS.get(session_key)
    if trim is not None:
        trim.tail_chars = chars


def _remember_context_cap_trim(session_key: str) -> None:
    _CONTEXT_CAP_TRIMS.pop(session_key, None)
    while len(_CONTEXT_CAP_TRIMS) >= _CONTEXT_CAP_MAX_TRIMS:
        _CONTEXT_CAP_TRIMS.pop(next(iter(_CONTEXT_CAP_TRIMS)))
    _CONTEXT_CAP_TRIMS[session_key] = _CapTrim()


def _spend_context_cap_seed(session_key: str) -> None:
    """The turn that built a trim's seed delivered its first-turn history: spend the seed.

    Called where ``_turn_settle_debts`` (``chat_turn/prompt_assembly.py``) settles the
    first-turn history debt, the one point that knows the provider kept the prompt,
    before anything between turns can end the session.
    """
    trim = _CONTEXT_CAP_TRIMS.get(session_key)
    if trim is not None and trim.seeded:
        trim.seed_pending = False


def _settle_context_cap_seed(state: DashboardState, session_key: str) -> None:
    """Spend a trim's seed once a live session is seen holding it: built, and not owed.

    A session that is gone proves nothing either way (it may have died before its
    provider kept the prompt), so the seed waits for the next cold start.
    """
    trim = _CONTEXT_CAP_TRIMS.get(session_key)
    if (
        trim is not None
        and trim.seed_pending
        and trim.seeded
        and state.sessions.get_provider(session_key) is not None
        and state.sessions.first_turn_history_owed_pending(session_key) is not True
    ):
        trim.seed_pending = False


def _take_context_cap_seed(session_key: str) -> bool:
    """Whether the replay this cold start builds is a trim's seed."""
    trim = _CONTEXT_CAP_TRIMS.get(session_key)
    if trim is None:
        return False
    if not trim.seed_pending:
        # A cold start after the seed was spent: the session the trim seeded is gone,
        # and the one this starts is not the trim's, so it is neither damped nor measured.
        _CONTEXT_CAP_TRIMS.pop(session_key, None)
        return False
    trim.seeded = True
    return True


def _drop_context_cap_seed(session_key: str) -> None:
    """A cold start a reset told to forget spends the trim's seed without building it.

    The session it starts holds no seed, so the trim is forgotten with it.
    """
    _CONTEXT_CAP_TRIMS.pop(session_key, None)


async def _context_cap_seed_head(
    session_key: str, conversation_log: Any = None, *, note: str = CONTEXT_CAP_TRIM_NOTE
) -> str:
    """The trim note, the session-ledger snapshot and the tool pointers of a trimmed replay.

    *note* opens it; a background compaction's switch passes its own.

    The snapshot is the block a patrol wake already carries (``compose_nudge_body``),
    read off the loop; a failed read costs the snapshot, never the seed. So does a
    failed pointer read.
    """
    from kiro_crew.session_ledger import ledger_key, render_snapshot

    try:
        snapshot = await asyncio.to_thread(render_snapshot, ledger_key(session_key))
    except Exception:
        logger.debug("Context cap: ledger snapshot failed for %s", session_key, exc_info=True)
        snapshot = ""
    from kiro_crew.context import (  # circular: context -> chat
        build_tool_pointers,
        seed_prompt_text,
    )

    pointers = ""
    if conversation_log is not None:
        try:
            pointers = await asyncio.to_thread(build_tool_pointers, conversation_log, session_key)
        except Exception:
            logger.debug("Context cap: tool pointers failed for %s", session_key, exc_info=True)
    head = note + "\n\n"
    if snapshot:
        head += seed_prompt_text(snapshot) + "\n\n"
    if pointers:
        head += pointers + "\n\n"
    return head
