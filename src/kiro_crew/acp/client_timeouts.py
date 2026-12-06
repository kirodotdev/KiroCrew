"""The ``AcpClient`` protocol timeouts and turn budgets, and how a prompt's timeout is resolved.

Every bound the direct client puts on the child's handshake, its reads and waits, a
turn's stall, stale-turn and compaction-failure budgets, the cancel grace window and the
respawn backoff lives here, beside the resolution of a prompt's own timeout from its
ceiling or deadline.
"""

from __future__ import annotations

import asyncio
import logging
import math

from kiro_crew import constants
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY, backend_to_stored
from kiro_crew.recovery.ladder import L3_ACP_RUNTIME as _L3_ACP_RUNTIME
from kiro_crew.recovery.ladder import LADDER as _LADDER
from kiro_crew.turn_limit import current_turn_limit_secs

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")


# A self-updating ACP adapter can briefly disappear or remain locked while its
# executable is replaced. Delay the one permitted startup retry past that window.
# The delay is the L3 (ACP runtime) rung's base on the shared recovery ladder --
# one schedule for every layer that rebuilds a runtime (RFC overload-resilience
# §7) -- read at import so the sleep site stays a plain constant.
_ACP_RESPAWN_BACKOFF_S = _LADDER.layer(_L3_ACP_RUNTIME).base_secs


# Minimum seconds between throttled debug summaries of the suppressed-line count,
# so the suppression itself stays observable without re-introducing a flood.
_SUPPRESSED_STDERR_SUMMARY_INTERVAL_SECS = 60.0


#: How often a steer waiting for its answer looks at whether the turn's read loop
#: is parked on an approval, whose time is not charged to the steer's wait.
_STEERING_WAIT_SLICE_SECS = 0.25


# Max consecutive empty reads before checking if process is alive
_MAX_CONSECUTIVE_EMPTY = 5


# Timeouts for session initialization steps
_INIT_TIMEOUT = 240.0  # 4 min — MCP servers can be slow to initialize
# Scope admission's share of the ``initialize`` window, by the runtime's rule
# (``runtime_spawn_launch._SCOPE_ADMISSION_RESERVE``): a scoped spawn has no agent
# until the user systemd manager has moved its pid into the scope, and that wait
# comes out of the same window. Admission may take the window less the reserve,
# and ``initialize`` keeps at least the reserve after a slow admission.
_SCOPE_ADMISSION_RESERVE = 30.0
_SCOPE_ADMISSION_TIMEOUT = _INIT_TIMEOUT - _SCOPE_ADMISSION_RESERVE
# How long an ``AcpProcessDied`` during ``initialize`` whose child is not reaped yet
# (a write that met the closed pipe) waits for the reap before reading it as a death
# during the start (the runtime's failed-start reap wait,
# ``AcpRuntime._FAILED_START_REAP_WAIT``).
_INIT_EXIT_REAP_SECS = 1.0
# set_mode/set_model: fire-and-forget.  kiro-cli accepts these commands
# but usually never sends a JSON-RPC response — MCP servers load
# asynchronously.  Any late responses land in _buffer and are harmlessly
# skipped by _process_message() during the next prompt read loop.
_DRAIN_DURATION = 1.0  # hard cap on draining MCP server init notifications
# Idle early-exit: once no init notification has arrived for this long, MCP
# servers have gone quiet and we stop draining instead of always waiting the full
# _DRAIN_DURATION. The cap still bounds genuinely slow servers; the idle window
# short-circuits the common fast case (servers quiet well under the cap), cutting
# time-to-first-token on new sessions without risking a missed banner from an
# active server. Must stay strictly below _DRAIN_DURATION, otherwise the hard cap
# fires first and the idle path becomes dead code.
_DRAIN_IDLE_EXIT = 0.5
_DEFAULT_PROMPT_TIMEOUT = constants.CHAT_TURN_TIMEOUT
# Slack the transport leaves ABOVE the configured turn ceiling. The dashboard's
# own deadline (turn_dispatch._bounded_turn) must always fire first so the user
# sees the "turn hit the N-hour limit" card; a transport cut at the same instant
# would race it and report a raw timeout instead.
_PROMPT_TIMEOUT_MARGIN_SECS = 60.0


def prompt_timeout_for_ceiling(configured: float) -> float:
    """Pure transport-timeout math for an already-known turn ceiling.

    Extracted from :func:`resolve_prompt_timeout` so callers that ALREADY hold
    a loaded config (e.g. ``session_handle._load_watchdog_settings``) can bound
    against the ceiling without a second synchronous ``KiroCrewConfig.load()``.
    """
    if configured <= 0:
        return _DEFAULT_PROMPT_TIMEOUT
    if configured <= _DEFAULT_PROMPT_TIMEOUT:
        # At or below the default the transport keeps its historical wait —
        # byte-identical behaviour for every existing install. The margin is
        # only added ABOVE the default, where the transport must outlive the
        # raised dashboard ceiling.
        return _DEFAULT_PROMPT_TIMEOUT
    return configured + _PROMPT_TIMEOUT_MARGIN_SECS


def resolve_prompt_timeout() -> float:
    """Per-prompt transport timeout, honouring every deadline layered above it.

    ``agent.chat_turn_timeout_secs`` may be raised above
    :data:`_DEFAULT_PROMPT_TIMEOUT` (up to the loader's ``CHAT_TURN_TIMEOUT_MAX``)
    for long unattended turns. The transport wait must then outlive the
    dashboard's ceiling — otherwise the transport cuts the turn first and the
    larger configured value is a limit the system does not honour (the exact
    dishonesty ``turn_dispatch.chat_turn_timeout_secs`` clamps against).

    This ONE wait is shared by every prompt dispatch, so it bounds against the
    LARGEST such deadline rather than the turn ceiling alone.
    ``agent.subagent_timeout_secs`` is one of them: a subagent's outer
    ``asyncio.wait_for`` runs on that value while its prompt runs on this wait,
    so a transport cut below it kills a healthy subagent early and reports a
    transport failure rather than the deadline the operator configured. ``0``
    there is the "use the default" sentinel, resolved the same way the manager
    resolves it.

    The other is the limit of the chat turn this prompt runs in
    (:func:`kiro_crew.turn_limit.current_turn_limit_secs`). A session can carry
    its own turn time limit above the global one, and only the dispatch knows
    it, so the dispatch publishes it for the turn and the wait follows it here.

    Never returns less than :data:`_DEFAULT_PROMPT_TIMEOUT`: a LOWERED turn
    ceiling is enforced by the dashboard's own deadline, and shrinking the
    transport wait with it would also shrink the budget of non-dashboard
    callers (subagents, review runs) that share this default.

    Config is imported lazily: ``config.loader`` reaches this module through
    ``acp.session_handle``, so a module-level import would be a cycle.
    """
    turn_limit = current_turn_limit_secs() or 0.0
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.constants import SUBAGENT_TIMEOUT_SECS

        def _read(cfg: KiroCrewConfig) -> tuple[float, float]:
            agent = cfg.agent
            return float(agent.chat_turn_timeout_secs), float(agent.subagent_timeout_secs)

        # Read at every prompt dispatch, on the event loop too: the config rebuild
        # is skipped while the config files are unchanged (``config.load_memo``).
        # The turn's own limit above is live, never part of the memo.
        turn_ceiling, subagent_setting = load_memo.memoized(
            "acp.prompt_timeout_inputs", KiroCrewConfig.load, _read
        )
        subagent = subagent_setting or float(SUBAGENT_TIMEOUT_SECS)
        configured = max(turn_ceiling, subagent, turn_limit)
    except Exception:
        logger.debug("turn-ceiling config unavailable; transport keeps default", exc_info=True)
        return prompt_timeout_for_ceiling(turn_limit)
    return prompt_timeout_for_ceiling(configured)


def resolve_prompt_timeout_for_deadline(deadline: float) -> float:
    """Resolve one transport budget around an immutable outer deadline.

    The ordinary resolver preserves the historical four-hour floor exactly.
    A caller that has already captured its own deadline needs a stricter
    guarantee: ACP must expire after that owner, including when the deadline is
    exactly the floor. The larger live chat-turn budget still wins. Callers
    retain the returned value for the whole operation so a config reload cannot
    shorten later prompts in the same operation.
    """
    configured = resolve_prompt_timeout()
    if deadline <= 0:
        return configured
    return max(configured, float(deadline) + _PROMPT_TIMEOUT_MARGIN_SECS)


def _effective_prompt_timeout(timeout: float | None) -> float:
    """An explicit caller timeout wins; ``None`` resolves from config."""
    return float(timeout) if timeout is not None else resolve_prompt_timeout()


async def _effective_prompt_timeout_async(timeout: float | None) -> float:
    """Async twin of :func:`_effective_prompt_timeout` for prompt dispatch.

    The ``None`` path reads config from disk (:func:`resolve_prompt_timeout`
    → ``KiroCrewConfig.load()``: stat, read, validate), so resolving it inline
    in an ``async def`` would block the event loop for every session sharing
    it. Offload to a thread, matching this module's convention for filesystem
    work (see ``_resolve_kiro_bin_for_spawn``).
    """
    if timeout is not None:
        return float(timeout)
    return await asyncio.to_thread(resolve_prompt_timeout)


_READ_TIMEOUT = 20.0
_OPENCODE_PERMISSION_REFINEMENT_TIMEOUT = 2.0
# How long a command-less MiMo Code shell request waits for the running update that
# carries its command. Every 0.1.15 capture has the two frames adjacent
# (``test/fixtures/acp_frames/mimocode``), so this only bounds a stalled harness; a
# request still unpaired at the bound reaches the dispatcher without a command.
_MIMOCODE_PERMISSION_REFINEMENT_TIMEOUT = 2.0
# Steers sent as a second ``session/prompt`` (``ACP_BACKENDS_STEER_CONCURRENT_PROMPT``).
# A steer the running loop read is answered at the same idle as the turn, so the
# turn's clean end waits only this long for its answer.
_CONCURRENT_STEER_GRACE_SECS = 2.0
# How long a steer that ran a loop of its own is waited for after its cancel, so
# none of that loop's frames reach the next turn.
_CONCURRENT_STEER_CANCEL_SECS = 5.0
# At most this many such steers per turn, each at most this long. A steer past
# either bound takes the caller's queue path instead.
_MAX_CONCURRENT_STEERS = 16
_MAX_CONCURRENT_STEER_CHARS = 64_000
# After a compaction `completed` status, kiro-cli emits a fresh
# `_kiro.dev/metadata` with the real post-compaction contextUsagePercentage
# about ~1s later (live-probe confirmed). Wait up to this long for it so the
# meter can report accurate numbers instead of the reset/unknown fallback.
_POST_COMPACTION_METADATA_GRACE_SECS = 5.0
# After streaming content, if no new data arrives for this many seconds,
# treat the turn as done.  Handles kiro-cli silently finishing without
# sending the JSON-RPC `result` response.
_STALE_TURN_TIMEOUT = 90.0
# Per-backend defaults for harnesses whose normal model wait legitimately
# outlives the 90s default without emitting ACP frames. Antigravity streams no
# ACP frames until a model step finishes, and on macOS the liveness oracle is
# CPU-only (`platform_limited`), so waiting on a remote model response never
# reads WORKING and the 90s cutoff prematurely ends live turns.
_STALE_TURN_TIMEOUT_BY_BACKEND: dict[str, float] = {
    ACP_BACKEND_ANTIGRAVITY: 600.0,
}
# Cap any user override below the resolved prompt timeout so a misconfigured
# large value cannot disable stale-turn reaping for a truly hung backend.
_STALE_TURN_TIMEOUT_MAX_FRACTION = 0.9


def _configured_stale_turn_timeouts() -> dict[str, float]:
    """Read per-backend stale-turn overrides from ``watchdog.client_stale_turn_timeouts``.

    Memoized via ``config.load_memo`` so repeated turns skip full config
    rebuilds while config files are unchanged, and degrades to ``{}`` when
    config cannot be loaded.
    """
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        def _read(cfg: KiroCrewConfig) -> tuple[tuple[str, float], ...]:
            raw = getattr(cfg.watchdog, "client_stale_turn_timeouts", None)
            if not isinstance(raw, dict):
                return ()
            items: list[tuple[str, float]] = []
            for key, value in raw.items():
                if not isinstance(key, str) or (key and not key.strip()) or isinstance(value, bool):
                    continue
                try:
                    secs = float(value)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(secs) and secs > 0:
                    items.append((key.strip().lower(), secs))
            return tuple(items)

        return dict(
            load_memo.memoized(
                "acp.client_stale_turn_timeouts",
                KiroCrewConfig.load,
                _read,
            )
        )
    except Exception:
        logger.debug(
            "stale-turn timeout config unavailable; keeping backend defaults",
            exc_info=True,
        )
        return {}


def resolve_stale_turn_timeout(backend: str) -> float:
    """Resolve the ``AcpClient`` stale-turn silence window for ``backend``.

    Lookup order:
    1. User override in ``watchdog.client_stale_turn_timeouts`` (matched by
       stored backend name, e.g. ``"antigravity"`` or ``"kiro"``, with raw
       ``backend`` fallback so ``""`` also matches kiro), clamped to
       ``_STALE_TURN_TIMEOUT_MAX_FRACTION`` of :func:`resolve_prompt_timeout`
       so a hung turn still reaps before the outer prompt ceiling.
    2. Backend default in :data:`_STALE_TURN_TIMEOUT_BY_BACKEND` (600s for
       Antigravity).
    3. Global default :data:`_STALE_TURN_TIMEOUT` (90s for all other backends).
    """
    overrides = _configured_stale_turn_timeouts()
    if overrides:
        stored = backend_to_stored(backend)
        override = overrides.get(stored)
        if override is None and backend != stored:
            override = overrides.get(backend)
        if override is not None:
            ceiling = resolve_prompt_timeout()
            max_window = ceiling * _STALE_TURN_TIMEOUT_MAX_FRACTION
            if override > max_window:
                logger.warning(
                    "watchdog.client_stale_turn_timeouts[%r]=%.0fs exceeds %.0f%% of prompt "
                    "timeout (%.0fs); clamping to %.0fs so hung turns still reap.",
                    stored,
                    override,
                    _STALE_TURN_TIMEOUT_MAX_FRACTION * 100.0,
                    ceiling,
                    max_window,
                )
                return max_window
            return override
    return _STALE_TURN_TIMEOUT_BY_BACKEND.get(backend, _STALE_TURN_TIMEOUT)


async def _resolve_stale_turn_timeout_async(backend: str) -> float:
    """Async twin of :func:`resolve_stale_turn_timeout` for ``_prompt_loop``.

    Offloads config reads to a thread so resolving overrides at turn start
    cannot block the event loop.
    """
    return await asyncio.to_thread(resolve_stale_turn_timeout, backend)


# After a tool is DISPATCHED, if no data of ANY kind (tool result, progress
# update, permission request, completion) arrives for this many seconds, treat
# the turn as a dead stall and exit.  Unlike _STALE_TURN_TIMEOUT this does NOT
# require _stale_eligible (which is cleared the moment a tool_call is yielded),
# so it catches the "tool dispatched but never resolves" hang that otherwise
# runs to the caller's full prompt timeout — e.g. a cron job dispatching a tool
# that silently never returns, burning the whole job timeout.  Long real tools
# keep resetting the timer via tool_call_update progress frames and tool
# results, so this only trips on a genuine stall.
#
# CONTRACT FOR BACKEND AUTHORS: a backend that emits NO frame at all while a
# tool runs gets exactly this window for the whole tool, so a >10min build must
# either stream tool_call_update progress frames or ping the session-keepalive
# endpoint (both reset the clock).  This window — not the ~90s stale-turn
# cutoff — is what governs an open tool call's silence.
#
# It must sit strictly ABOVE the longest wait a harness's own built-in tool may
# legally spend silent, or a call the model was allowed to make is reaped as a
# stall: Copilot CLI's `bash` (`initial_wait`) and `read_bash` (`delay`) accept up
# to 600s and emit no frame meanwhile, as does Claude Code's Bash `timeout`. A
# window equal to that maximum killed the agent on a legal 600s `read_bash`.
_LONGEST_NATIVE_TOOL_WAIT = 600.0
# Room past that wait for the tool to return and its result frame to arrive.
_TOOL_STALL_MARGIN = 120.0
_TOOL_STALL_TIMEOUT = _LONGEST_NATIVE_TOOL_WAIT + _TOOL_STALL_MARGIN


# After a compaction `failed` status, kiro-cli can leave the turn it was
# compacting for unanswered: no session/prompt response and no end_turn ever
# arrive, so the read loop drains in silence to the caller's full prompt
# ceiling (hours) and the slot is never released — the user waits it out or
# presses Stop. Once a failure has been seen, treat this much
# BACKEND SILENCE as a dead turn and end it with
# STOP_REASON_COMPACTION_FAILED. Any stdout frame resets the clock, so a
# backend that recovers and keeps streaming is unaffected and stays governed
# by _STALE_TURN_TIMEOUT / _TOOL_STALL_TIMEOUT. Deliberately does NOT fold in
# _last_activity (stderr/keepalive): a wedged post-compaction turn that keeps
# writing stderr must still be reaped.
_COMPACTION_FAILED_TURN_BUDGET = 60.0
_CANCEL_GRACE_SECS = 10.0  # grace window for cooperative cancel ack
# How long a stop waits, after it closes the child's stdin, for the child to
# exit on its own before the forced kill. EOF on stdin is how an ACP client
# ends a session, and an agent tidies up on it: kiro-cli removes its session
# lock (``~/.kiro/sessions/cli/<id>.lock``) or lease, which a SIGKILL leaves
# behind for good. Measured on kiro-cli 3.2.1: the lock is gone 0.21-0.37 s
# after EOF and the lease 0.57 s after, while the process itself needs 0.3 s,
# or 3.2-3.4 s when no turn has finished yet. So this covers the tidy-up
# several times over and is not sized to outlast the slow exit: a child still
# running at the deadline is killed.
_EOF_EXIT_GRACE_SECS = 2.0
# Absolute safety cap for _wait_for_response's activity-based deadline. The
# per-call deadline resets on every received frame (so a long session/load
# replay that streams the whole transcript as notifications is not killed),
# but never extends past this hard ceiling.
_WAIT_RESPONSE_MAX_TIMEOUT = 600.0  # 10 min absolute ceiling
# Upper bound on the offloaded ACP-layer SEL audit emit. Auditing is best-effort
# and must never gate tool dispatch, so a wedged SEL backend is abandoned (the
# worker thread may leak, which is survivable) after this timeout.
_SEL_AUDIT_TIMEOUT_SECONDS = 5.0
