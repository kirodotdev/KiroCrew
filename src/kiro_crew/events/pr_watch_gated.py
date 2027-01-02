"""A gated pull-request watch on the Event service: ``monitor_start(deliver: "events")``.

A gated watch row is a watch row (:data:`~kiro_crew.events.api.SOURCE_WATCH`) whose state
says ``policy: "gated"``. It wakes its chat with the owner's own message, as a gated
``monitor_start`` loop does, decided by the rules that loop runs
(:mod:`kiro_crew.monitoring.gated_tick`, :mod:`kiro_crew.monitoring.gated_rules`): the
owed turns, the short-reading hold, the judge, the new-blocker override, the judge-less
wake, the quiet counters and the floor, and the final turn of a merged or closed pull
request. The row is the host those rules save and read through (:class:`_RowHost`).

A page of ``kirocrew-watch`` that names a change, or a quiet poll once ``interval_secs``
passed since the last tick, runs one tick. A tick that may judge reads the pull request
once with the owner's ``gh`` (``probes.gh_pr.fetch``), because the event carries no
comment text. A read that fails or comes back short is never a quiet tick and never
clears a delivered blocker. A wake is charged when its turn starts (:func:`turn_started`),
so a wake whose turn never starts charges nothing and keeps every debt owed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from kiro_crew import irq, platform_compat
from kiro_crew.events.pr_watch import (
    ARMED,
    FLIGHT,
    PROCESS,
    STATE,
    Step,
    armed_anchor,
    armed_stamp,
    watch_of,
)
from kiro_crew.monitoring import gated_rules as rules
from kiro_crew.monitoring import gated_tick
from kiro_crew.monitoring.models import (
    MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS,
    MonitorActionDisposition,
    MonitorOutcome,
    MonitorState,
    monitor_state_to_dict,
)

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")

#: Builds a wake's body from the message and the chat's key (``compose_nudge_body``).
Compose = Callable[[str, str], Awaitable[str]]
#: The row state's value of ``policy`` for a gated watch.
GATED = "gated"
#: The row state's key for the loop record the gated rules read.
LOOP = "loop"
#: The row state's key for the ``gh-pr`` probe message: the inferred target's own
#: (``probes.targets``), so a host the URL named stays pinned.
PROBE = "probe"
#: The row state's key for the time of the last tick.
LAST_TICK = "last_tick"
#: The row state's key for the time the last wake's turn ended, in this process or not.
TURN_END = "turn_end"
#: The row state's key for its approval hold, ``{"at": wall time}``: a tool approval in
#: its chat went unanswered (:func:`hold`) and nobody has come back yet (:func:`unhold`).
HELD = "held"
#: The row state's key for the wake whose turn may still label its judge delivery: set
#: only when that wake's own start stamped a verdict delivered (``confirm_delivery``),
#: so a label can only reach that verdict (:func:`turn_labelled`).
LABEL_DUE = "label_due"
#: The row state's key for a person's Pause, ``{"at": wall time}``
#: (``events.watch_controls``): a paused row ticks nothing until Resume, and its budget
#: does not end it while paused; the paused time still counts. Not the row's
#: ``paused`` health, which says the policy paused it until a time.
PAUSED = "paused"
#: The tool whose ceiling a gated row is judged by (``mcp_owned_watch``).
TOOL = "kirocrew-core/monitor_start"
#: How soon after a turn a row at its cycle cap settles, as the loop's
#: ``timers._CAP_STOP_GRACE_SECS`` (the recorded decision "a loop at its cycle cap wakes
#: within two minutes of a turn"): not at once, so an app that ends its own watch just
#: after its last cycle gets there first.
CAP_STOP_GRACE_SECS = 120.0
#: The most one wake may hold: the reader shows at most so much
#: (``channel_host.deliver._TEXT_MAX``) and cuts the rest from the end.
WAKE_CHARS_MAX = 8_000
#: What the header and the final turn's line may take of :data:`WAKE_CHARS_MAX`, so a
#: message that fits the rest is delivered whole.
WAKE_HEADER_ROOM = 512
#: The most check identities a short reading's wake keeps as delivered: what one whole
#: reading can name (``probes.gh_pr`` reads at most 12 pages of 100 check rows).
DELIVERED_FAILED_MAX = 1_200
#: The longest message a gated row takes, after redaction.
MESSAGE_CHARS_MAX = WAKE_CHARS_MAX - WAKE_HEADER_ROOM
#: The longest a wake's body may take to compose (its session-ledger snapshot), since
#: it is composed under the row's lock; past it the wake carries the plain message.
COMPOSE_SECS_MAX = 5.0
#: Each chat's snapshot read still running, by slot key: one at a time per chat.
_COMPOSING: dict[str, "asyncio.Future[str]"] = {}


def message_fits(message: str) -> bool:
    """Whether *message*, redacted as a gated row keeps it, fits the row
    (:data:`MESSAGE_CHARS_MAX`)."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    plain, _ = redact_exfiltration_urls(message.strip())
    plain, _ = redact_credentials(plain)
    return len(plain) <= MESSAGE_CHARS_MAX


def message_too_long(limit: int) -> str:
    """Why a message over *limit* characters is refused."""
    return (
        f"the message is too long for a watch on MCP events (max {limit:,} characters after "
        "redaction): each wake carries its header and the message in one "
        f"{WAKE_CHARS_MAX:,}-character event. Shorten it, or call it without deliver."
    )


# Stop reasons, as the auto-nudge loop names them (``autonudge_service.model``).
CYCLE_CAP_REASON = "cycle_cap"
RUNTIME_BUDGET_REASON = "runtime_budget"
MONITOR_TERMINAL_REASON = "monitor_terminal"
APPROVAL_STALL_REASON = "approval_stalled"
CONSECUTIVE_FAILURE_REASON = "consecutive_failures"
SESSION_START_FAILURE_REASON = "session_start_failures"
MODEL_REFUSED_REASON = "model_refused"
#: A wake turn's cause, as the chat turn tells it (``slot._last_turn_cause``): it never
#: got a model session, the plan's usage limit was spent, or the model refused it.
CAUSE_START_FAILURE = "start_failure"
CAUSE_USAGE_LIMIT = "usage_limit"
CAUSE_MODEL_REFUSED = "model_refused"
#: The stop reasons a gated row shares with the gated loop, told in the loop's words.
LOOP_STOP_REASONS = frozenset(
    {
        CYCLE_CAP_REASON,
        RUNTIME_BUDGET_REASON,
        MONITOR_TERMINAL_REASON,
        APPROVAL_STALL_REASON,
        CONSECUTIVE_FAILURE_REASON,
        MODEL_REFUSED_REASON,
    }
)
#: The stop reasons after which a row still takes its last turn's label: they stop it
#: only after that turn ended, as the loop is still active when that turn completes. Any
#: other end (a person's stop, the server's) drops it, as a deleted loop's is dropped.
LABELLED_AFTER_STOP = frozenset({MONITOR_TERMINAL_REASON, CYCLE_CAP_REASON, RUNTIME_BUDGET_REASON})
#: Failed turns in a row that stop the watch, as the loop's stand-down.
FAILED_TURNS_STANDDOWN = 5


@dataclass
class GatedLoop:
    """The loop fields the gated rules and the judge read, kept on the row."""

    id: str
    slot_key: str
    message: str
    judge: dict[str, Any] = field(default_factory=dict)
    gate: bool = True
    max_cycles: int = 0
    max_runtime_secs: float = 0.0
    created_ts: float = 0.0
    cycle_count: int = 0
    last_fire_ts: float = 0.0
    judge_cursors: dict[str, Any] = field(default_factory=dict)
    judge_last_verdict: dict[str, Any] = field(default_factory=dict)
    judge_recent_verdicts: list[Any] = field(default_factory=list)
    judge_quiet_streak: int = 0
    judge_wake_pending: bool = False
    judge_pr_seen: dict[str, Any] = field(default_factory=dict)
    consecutive_start_failures: int = 0
    consecutive_failed_cycles: int = 0
    monitor: Any = field(default=None, repr=False, compare=False)

    def dumped(self) -> dict[str, Any]:
        raw = asdict(self)
        raw.pop("monitor", None)
        loaded: dict[str, Any] = json.loads(json.dumps(raw, default=str))
        return loaded


_LOOP_FIELDS = {name for name in GatedLoop.__dataclass_fields__ if name != "monitor"}


def new_state(
    monitor: MonitorState,
    *,
    row_hint: str,
    slot_key: str,
    message: str,
    judge: Mapping[str, Any] | None,
    max_cycles: int,
    max_runtime_secs: float,
    probe: str,
    now: float,
) -> dict[str, Any]:
    """The state a new gated watch row starts with."""
    loop = GatedLoop(
        id=row_hint,
        slot_key=slot_key,
        message=message,
        judge=dict(judge or {}),
        max_cycles=int(max_cycles),
        max_runtime_secs=float(max_runtime_secs),
        created_ts=now,
    )
    return {
        STATE: _dumped(monitor),
        "policy": GATED,
        "tool": TOOL,
        LOOP: loop.dumped(),
        PROBE: probe,
        ARMED: armed_stamp(_anchored(loop)),
    }


def _anchored(loop: GatedLoop) -> Any:
    """The budget anchor a first read of *loop* takes, taken now and kept only on it."""
    from kiro_crew.autonudge_service.model import runtime_elapsed

    view: Any = loop  # The helper reads plain fields, as of a NudgeLoop.
    runtime_elapsed(view, loop.created_ts)
    return loop.__dict__.get(_ANCHOR_KEY)


def is_gated(state: Mapping[str, Any]) -> bool:
    return isinstance(state, Mapping) and state.get("policy") == GATED


#: Each live gated row's runtime anchor, by row id: the loop keeps it on its in-memory
#: object (``model.runtime_elapsed``); a row's loop is read anew each time, so the anchor
#: is kept here. Per process, as the loop's is.
_ANCHORS: dict[str, Any] = {}
_ANCHOR_KEY = "_runtime_anchor"
#: Indeterminate re-reads of each live gated row's delivered terminal, by row id: the
#: loop keeps the same count in memory (``_terminal_reprobe_unknowns``). Per process.
_REREADS: dict[str, int] = {}
#: This gateway process, as a turn's flight records it: a turn started under another
#: value ran in a process that is gone, so nothing will ever report its end.
_PROCESS = PROCESS
#: Each held row's hold start, by loop id: the wall stamp stored in :data:`HELD` and the
#: awake clock then, so a release hands back the awake span. Per process, as the loop's
#: ``note_hold_start`` is; a hold from before a restart is measured on the wall clock.
_HOLD_STARTS: dict[str, tuple[float, float]] = {}


def _loop_of(state: Mapping[str, Any]) -> GatedLoop | None:
    raw = state.get(LOOP)
    monitor = watch_of(state)
    if not isinstance(raw, dict) or monitor is None:
        return None
    try:
        loop = GatedLoop(**{k: v for k, v in raw.items() if k in _LOOP_FIELDS})
    except TypeError:
        return None
    loop.monitor = monitor
    anchor = _ANCHORS.get(loop.id)
    if anchor is None or anchor[0] != loop.created_ts:
        # Another arming's clock under the same id reads as none: this row's own stamp.
        anchor = armed_anchor(state, loop.created_ts) or anchor
    if anchor is not None:
        loop.__dict__[_ANCHOR_KEY] = anchor
    return loop


def _elapsed(loop: GatedLoop) -> float:
    """The loop's runtime in awake seconds, on the loop's own clock, anchor kept."""
    from kiro_crew.autonudge_service.model import runtime_elapsed

    view: Any = loop  # The helpers read plain fields, as of a NudgeLoop.
    spent = float(runtime_elapsed(view, loop.created_ts))
    if _ANCHOR_KEY in loop.__dict__:
        _ANCHORS[loop.id] = loop.__dict__[_ANCHOR_KEY]
    return spent


def release(state: Mapping[str, Any]) -> None:
    """A gated row ended: its runtime anchor goes with it."""
    raw = state.get(LOOP)
    if isinstance(raw, dict):
        _ANCHORS.pop(str(raw.get("id") or ""), None)
        _REREADS.pop(str(raw.get("id") or ""), None)
        _HOLD_STARTS.pop(str(raw.get("id") or ""), None)


def _dumped(monitor: MonitorState) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(json.dumps(monitor_state_to_dict(monitor), default=str))
    return loaded


def _kept(state: Mapping[str, Any], loop: GatedLoop) -> dict[str, Any]:
    kept = dict(state)
    kept[LOOP] = loop.dumped()
    kept[STATE] = _dumped(loop.monitor)
    return kept


def _stopped(
    state: Mapping[str, Any], loop: GatedLoop, reason: str, outcome: MonitorOutcome
) -> Step:
    monitor = loop.monitor
    monitor.outcome = outcome
    monitor.stopped_reason = reason
    kept = _kept(state, loop)
    kept.pop(FLIGHT, None)
    return Step(kept, stopped=monitor)


def ended(state: Mapping[str, Any], reason: str) -> Step:
    """The server ended the subscription: the watch stops, as a loop whose subject is gone."""
    loop = _loop_of(state)
    if loop is None:
        return Step(dict(state))
    return _stopped(state, loop, reason, MonitorOutcome.BLOCKED)


class _RowHost:
    """A gated row as :class:`~kiro_crew.monitoring.gated_tick.GatedHost`.

    Saves are the row's own write, made once the tick answers, so each ``persist`` here
    answers True; notices are kept and written after that write. Session targets are not
    read here: a message or brief naming one is refused when the watch is armed
    (``gated_rules.names_a_session``).
    """

    def __init__(self, observation: Any, bodies: Mapping[str, str]) -> None:
        self._observation = observation
        self._bodies = dict(bodies)
        self.notices: list[str] = []
        self._floor: set[str] = set()

    @property
    def _collect_judge_evidence(self) -> Callable[..., Awaitable[Any]] | None:
        return self._collect

    @property
    def _emit_judge_notice(self) -> Callable[[Any, str], Awaitable[Any]] | None:
        return self._notice

    @property
    def _pending_floor_tick(self) -> set[str]:
        return self._floor

    async def _notice(self, _loop: Any, line: str) -> None:
        self.notices.append(line)

    async def _collect(self, loop: GatedLoop, targets: list[str]) -> tuple[list, int, dict]:
        from kiro_crew import autonudge_judge as judge

        async def read_pr(target: str) -> dict | None:
            monitor = loop.monitor
            observed = monitor.last_observation if monitor is not None else None
            if not isinstance(observed, dict) or judge.pr_target_is_unread(observed):
                return None
            if not judge.pr_observation_is_about(
                target,
                monitor_kind=str(monitor.kind or ""),
                monitor_target=str(monitor.target or ""),
                observation=observed,
            ):
                return None
            payload = judge.payload_for_judge(observed, self._bodies, False)
            if payload is None:
                return None
            if monitor.last_observed_at > 0:
                payload["observed_at"] = float(monitor.last_observed_at)
            return payload

        wanted = set(targets)
        cursors = {t: c for t, c in loop.judge_cursors.items() if t in wanted}
        evidence, dropped = await judge.collect_evidence(targets, read_pr=read_pr, cursors=cursors)
        return evidence, dropped, cursors

    def _persist_soon(self) -> None:
        return None

    async def _persist_judge_state(self, _loop: Any) -> bool:
        return True

    def _worker_closed(self, _target: str) -> bool:
        return False

    def _judge_quiet_streak_floor(self) -> int:
        return gated_tick.judge_quiet_streak_floor()

    def _record_judge_verdict(self, loop: Any, *args: Any, **kwargs: Any) -> None:
        gated_tick.record_judge_verdict(loop, *args, **kwargs)

    def _withdraw_judge_suppression(self, loop: Any) -> None:
        gated_tick.withdraw_judge_suppression(loop)

    async def _judge_tick_is_quiet(self, loop: Any) -> bool | None:
        return await gated_tick.judge_tick_is_quiet(self, loop)

    async def _commit_judge_pr_seen(
        self, loop: Any, staged_pr_seen: dict, **_kw: Any
    ) -> bool | None:
        loop.judge_pr_seen = staged_pr_seen
        return True

    def _holds_short_reading(self, loop: Any, monitor: MonitorState, digest: str) -> bool:
        return rules._holds_short_reading(loop, monitor, digest)

    async def _commit_short_reading_hold(
        self, loop: Any, monitor: MonitorState, **_kw: Any
    ) -> bool:
        monitor.short_reading_held += 1
        return True

    def _unchanged_reading_skips_judge(
        self, loop: Any, monitor: MonitorState, reading_unchanged: bool
    ) -> bool:
        return rules._unchanged_reading_skips_judge(
            loop, monitor, reading_unchanged, judge_floor=self._judge_quiet_streak_floor
        )

    def _newly_blocked(self, monitor: MonitorState) -> list[str]:
        return rules._newly_blocked(monitor)

    def _patrol_backstop(self, _loop: Any, _monitor: MonitorState) -> str:
        return "n/a"  # A pull request has no patrol backstop.

    async def _floor_check_is_quiet(self, _loop: Any, _monitor: MonitorState, _idle: bool) -> bool:
        return False  # The floor's code check is a work ledger's only.


class _Quiet:
    """The kernel's quiet: a reading was made and nothing was decided from it."""

    outcome = irq.Outcome.QUIET
    body = "reading published"


def _changed(events: list[dict[str, Any]], target: str) -> bool:
    for event in events:
        data = event.get("data") if isinstance(event, dict) else None
        if isinstance(data, dict) and data.get("subject") == target:
            return True
    return False


async def on_page(
    state: Mapping[str, Any],
    events: list[dict[str, Any]],
    *,
    target: str,
    now: float,
    fetch: Callable[[str], Awaitable[Any]],
    compose: Compose | None = None,
    turn_running: Callable[[str], bool] | None = None,
) -> Step:
    """One page from ``kirocrew-watch`` for a gated row: tick when the page names a change,
    or when ``interval_secs`` passed since the last tick. *compose* builds a wake's body
    from the message and the chat's key, as the loop's composer does; without it the body
    is the message. *turn_running* answers whether the turn that took a wake still runs in
    this process (``mcp_watch_turns.holds``); without it such a turn is trusted to run.

    The step carries the loop's tick outcomes it decided (``Step.ticks``): ``quiet`` for a
    quiet tick, as the probe gate's, and ``refused`` for a wake no turn took by the
    completion deadline, as a refused fire's, whatever the page then decides."""
    ticks: list[str] = []
    step = await _tick(
        state,
        events,
        ticks,
        target=target,
        now=now,
        fetch=fetch,
        compose=compose,
        turn_running=turn_running,
    )
    step.ticks[:0] = ticks
    return step


async def _tick(
    state: Mapping[str, Any],
    events: list[dict[str, Any]],
    ticks: list[str],
    *,
    target: str,
    now: float,
    fetch: Callable[[str], Awaitable[Any]],
    compose: Compose | None = None,
    turn_running: Callable[[str], bool] | None = None,
) -> Step:
    from kiro_crew.metrics import monitor_loops

    loop = _loop_of(state)
    if loop is None or loop.monitor.outcome is not None or is_paused(state):
        # Paused, it reads nothing and sends nothing, as a paused loop has no timer. Its
        # runtime clock still runs, as a paused loop's does; Resume ticks at the next page
        # (``watch_controls.gated_resumed``).
        return Step(dict(state))
    monitor = loop.monitor
    flight = state.get(FLIGHT) if isinstance(state.get(FLIGHT), dict) else None
    if flight is not None and flight.get("chat"):
        occurrence = str(flight.get("occurrence") or "")
        if flight.get("process") == _PROCESS and (turn_running is None or turn_running(occurrence)):
            # A turn this process runs, however long: one wake at a time, as the loop
            # fires one turn, and only that turn's end lets the next one start.
            return Step(dict(state))
        # The turn ran in a gateway process that is gone, or this process knows it no
        # more (its end was lost), so nothing will report its end. It was charged as it
        # started; as a loop read back after a restart holds no turn in flight, the
        # watch carries on, counting the lost end neither way.
        state = {k: v for k, v in state.items() if k != FLIGHT}
    elif flight is not None:
        if not is_held(state) and loop.max_runtime_secs and _elapsed(loop) >= loop.max_runtime_secs:
            # No turn took the wake yet, so none runs: a spent budget stops the watch
            # now, as the loop's next tick stops it before a retried fire.
            return _stopped(state, loop, RUNTIME_BUDGET_REASON, MonitorOutcome.BUDGET)
        if now - float(flight.get("at") or 0) < MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS:
            return Step(dict(state))  # One wake at a time, as the loop fires one turn.
        # A wake no turn ever took: nothing was charged, so every debt stays owed, and
        # one gate-free tick retries the delivery, as a refused fire's does.
        ticks.append(monitor_loops.OUTCOME_REFUSED)
        monitor.followup_ticks = rules._WAKE_FOLLOWUP_TICKS
        state = {k: v for k, v in _kept(state, loop).items() if k != FLIGHT}
    last = float(state.get(LAST_TICK) or 0)
    if last > now:
        # A tick stored ahead of this clock (the wall clock stepped back): due now, so no
        # page waits for wall time to catch up before it reads or checks a bound.
        last = 0.0
    if is_held(state):
        return await _held_tick(state, loop, events, target=target, now=now, last=last, fetch=fetch)
    bound = ""
    if loop.max_cycles and loop.cycle_count >= loop.max_cycles:
        bound = CYCLE_CAP_REASON
    elif loop.max_runtime_secs and _elapsed(loop) >= loop.max_runtime_secs:
        bound = RUNTIME_BUDGET_REASON
    turn_end = float(state.get(TURN_END) or 0)
    # A spent budget settles at the first page, as the loop wakes at its deadline; a
    # spent cap within the grace after a turn, not behind the read cadence.
    settles = (
        bound == RUNTIME_BUDGET_REASON
        or _rereads_owed(loop)
        or (bound == CYCLE_CAP_REASON and 0 < turn_end <= now - CAP_STOP_GRACE_SECS)
    )
    if not (_changed(events, target) or settles) and now - last < monitor.cadence_secs:
        return Step(dict(state))
    changed = _changed(events, target)
    owed_wake = loop.judge_wake_pending or bool(monitor.terminal_pending)
    if not (changed or owed_wake) and not await read_admission():
        # Host memory is critical: the tick is held and stays due, as the loop's scheduled
        # tick is (``memory_hold``). News on this page is not held, as the loop's pushed
        # news is not, since the page is stored as seen; nor is a wake already owed.
        return Step(dict(state))
    kept = dict(state)
    kept[LAST_TICK] = now
    if monitor.terminal_delivered and (
        bound or _REREADS.get(loop.id, 0) < rules._DELIVERED_REPROBE_UNKNOWN_LIMIT
    ):
        # The final turn landed: only its settlement is owed, and it is read again
        # first, as the loop's settlement-only re-read (``gate.py``). Ahead of a spent
        # bound, as the loop settles right after the final turn is delivered.
        answer = rules._delivered_terminal_reread(
            monitor.terminal_delivered, await fetch(str(kept.get(PROBE) or ""))
        )
        if answer == "holds":
            return _settled(kept, loop)
        if answer == "gone":
            # Reopened, or ended the other way: the watch observes it normally again.
            monitor.terminal_delivered = ""
            _REREADS.pop(loop.id, None)
        else:
            _REREADS[loop.id] = _REREADS.get(loop.id, 0) + 1
        if not bound:
            # A settlement-only tick that did not settle answers quiet, as the gate's does.
            return Step(_kept(kept, loop), ticks=[monitor_loops.OUTCOME_QUIET])
    if bound:
        return _stopped(kept, loop, bound, MonitorOutcome.BUDGET)
    owed = rules._owed_turn(monitor, pushed=False)
    if owed:
        return await _wake(kept, loop, now, compose, claimed_floor=owed == "floor")
    observation = await fetch(str(kept.get(PROBE) or ""))
    if observation is None:
        # A message that can never be read: the tick fires, as a probe the gate cannot
        # build does.
        return await _wake(kept, loop, now, compose)
    if not observation.reached:
        # The read failed: the kernel's fallback, which spends the turn without asking the
        # judge and counts itself (``gate.py``'s WAKE/FALLBACK branch). Nothing is
        # published, so a blocker the last turn carried is still known.
        # A turn spent breaks the quiet streak, as the gate resets it.
        monitor.gate_fallbacks += 1
        monitor.quiet_streak = 0
        monitor.last_observed_at = now
        return await _wake(kept, loop, now, compose)
    if observation.is_terminal:
        classification = rules._terminal_classification(observation)
        if monitor.terminal_delivered == classification:
            # The re-reads stayed indeterminate; this reading is their confirmation, and
            # the turn it would owe has already landed.
            return _settled(kept, loop)
        if monitor.terminal_pending != classification:
            # A debt owed for a different ending is replaced, so the turn reports this one.
            monitor.terminal_pending = classification
            monitor.terminal_note = rules._terminal_note(observation, observation.merged)
        return await _wake(kept, loop, now, compose)
    if rules._reads_still_open(observation, fallback=False):
        # The pull request is open: a debt or a delivered marker left by an ending that
        # was reopened must not settle a watch whose subject is live.
        if monitor.terminal_delivered:
            monitor.terminal_delivered = ""
            _REREADS.pop(loop.id, None)
        monitor.terminal_pending = ""
    from kiro_crew import autonudge_judge as judge

    # Published before the judge is asked, as the gate publishes it.
    facts = observation.as_facts()
    reading_unchanged, staged_pr_seen = rules._stage_pr_reading(loop.judge_pr_seen, facts)
    monitor.last_observation = facts
    monitor.last_observed_at = float(getattr(observation, "observed_at", 0.0) or now)
    if not rules._short_reading_digest(monitor):
        monitor.short_reading_digest = ""
        monitor.short_reading_held = 0
    short_digest = rules._short_reading_digest(monitor, loop.judge_pr_seen)
    host = _RowHost(observation, observation.bodies())
    quiet = await gated_tick.quiet_tick(
        host,
        loop,
        monitor,
        verdict=_Quiet(),
        observation=observation,
        reading_unchanged=reading_unchanged,
        staged_pr_seen=staged_pr_seen,
        short_digest=short_digest,
        staged_for_spec=judge.spec_of(loop),
        staged_for_message=loop.message,
    )
    if quiet:
        step = Step(_kept(kept, loop), ticks=[monitor_loops.OUTCOME_QUIET])
    else:
        step = await _wake(kept, loop, now, compose, claimed_floor=loop.id in host._floor)
    step.notices = host.notices
    return step


def settles_after(state: Mapping[str, Any]) -> float | None:
    """How soon after its turn ended a live gated row settles: at once when that was the
    final turn (its ending is read again, as the loop reads it when the turn lands), after
    :data:`CAP_STOP_GRACE_SECS` when its cycle cap is spent, else ``None``. A held row
    spends no bound and settles only at its own reads, so ``None``."""
    loop = _loop_of(state) if is_gated(state) else None
    if loop is None or loop.monitor.outcome is not None or is_held(state):
        return None
    if _rereads_owed(loop):
        return 0.0
    if loop.max_cycles and loop.cycle_count >= loop.max_cycles:
        return CAP_STOP_GRACE_SECS
    return None


def _rereads_owed(loop: GatedLoop) -> bool:
    """Whether a delivered final turn still owes a settlement re-read: the next one runs at
    once, not at the cadence. Once they stayed indeterminate, the cadence holds again, as
    the loop's ordinary ticks after its re-read limit do."""
    return bool(loop.monitor.terminal_delivered) and (
        _REREADS.get(loop.id, 0) < rules._DELIVERED_REPROBE_UNKNOWN_LIMIT
    )


def runtime_spent(state: Mapping[str, Any]) -> Step | None:
    """The stop of a gated row whose runtime budget is spent, else ``None``. For a row no
    page reached yet, whose holder keeps failing: its budget still ends it."""
    loop = _loop_of(state) if is_gated(state) else None
    if loop is None or loop.monitor.outcome is not None or not loop.max_runtime_secs:
        return None
    if is_held(state) or is_paused(state) or _elapsed(loop) < loop.max_runtime_secs:
        return None
    return _stopped(state, loop, RUNTIME_BUDGET_REASON, MonitorOutcome.BUDGET)


def _settled(state: Mapping[str, Any], loop: GatedLoop) -> Step:
    """The delivered final turn's ending still holds: the watch ends, as the loop's
    settlement ends it."""
    _REREADS.pop(loop.id, None)
    outcome = (
        MonitorOutcome.SUCCESS
        if loop.monitor.terminal_delivered == "success"
        else MonitorOutcome.BLOCKED
    )
    return _stopped(state, loop, MONITOR_TERMINAL_REASON, outcome)


def _short(monitor: MonitorState) -> bool:
    from kiro_crew import autonudge_judge as judge

    facts = monitor.last_observation
    return isinstance(facts, dict) and bool(facts) and judge.pr_target_is_unread(facts)


async def _wake(
    state: Mapping[str, Any],
    loop: GatedLoop,
    now: float,
    compose: Compose | None,
    *,
    claimed_floor: bool = False,
) -> Step:
    """Send the owner's message as the next cycle, with what it is delivered on."""
    from kiro_crew.autonudge_service.model import nudge_cycle_header, terminal_wake_line

    _elapsed(loop)  # The header reads the anchored awake-time clock, as the stop does.
    view: Any = loop  # The helpers read plain fields, as of a NudgeLoop.
    header = nudge_cycle_header(view)
    terminal = terminal_wake_line(view)
    if terminal:
        header = f"{terminal}\n\n{header}"
    room = WAKE_CHARS_MAX - len(header) - 1
    text = f"{header}\n{await _composed(loop, compose, room=room)}"
    basis = rules._delivery_basis(loop)
    if basis is not None and _short(loop.monitor):
        # A reading not read whole says nothing about the checks it did not read: the
        # blockers the owner was last shown stay known, and the ones it did see are
        # added; only a whole reading drops one.
        monitor = loop.monitor
        failed = list(basis[4])
        failed += [name for name in monitor.delivered_failed_checks if name not in failed]
        # Bounded at what one reading can hold: an identity cut off reads as new again,
        # so the bound can cost a wake, never hide a failure.
        failed = sorted(failed[:DELIVERED_FAILED_MAX])
        basis = (*basis[:4], failed, monitor.delivered_conflicting or basis[5])
    occurrence = f"g{int(loop.created_ts * 1000)}_{loop.cycle_count + 1}_{int(now * 1000)}"
    kept = _kept(state, loop)
    kept[FLIGHT] = {
        "occurrence": occurrence,
        "at": now,
        "claimed_floor": claimed_floor,
        "basis": list(basis[1:]) if basis is not None else None,
    }
    return Step(kept, wake={"occurrence": occurrence, "text": text})


async def _composed(loop: GatedLoop, compose: Compose | None, *, room: int) -> str:
    """The cycle's body: *compose*'s (the loop's own composer, ``compose_nudge_body``, as
    the gateway passes it in: the session-ledger snapshot when the chat has one, then the
    message), redacted as the message is, when it fits *room*; else the message alone.
    A gated row has no stop file, so ``{{STOP_FILE}}`` renders empty."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    # The substitution can join text into a credential, so the message passes the two
    # redactors again, as a composed body does.
    plain, _ = redact_exfiltration_urls(loop.message.replace("{{STOP_FILE}}", ""))
    plain, _ = redact_credentials(plain)
    if compose is None:
        return plain
    running = _COMPOSING.get(loop.slot_key)
    if (
        running is not None
        and not running.done()
        and running.get_loop() is asyncio.get_running_loop()
    ):
        # The last wake's read still runs in its thread: no second one beside it.
        return plain
    task = asyncio.ensure_future(compose(loop.message, loop.slot_key))
    _COMPOSING[loop.slot_key] = task
    task.add_done_callback(lambda done: _composing_done(loop.slot_key, done))
    try:
        # It runs under the row's lock, so a slow read sends the plain message; the
        # shielded read finishes on its own and warms the ledger for the next wake.
        body = await asyncio.wait_for(asyncio.shield(task), COMPOSE_SECS_MAX)
    except asyncio.TimeoutError:
        logger.info("events: the wake snapshot for %s took too long", loop.slot_key)
        return plain
    # The snapshot is stored with the wake in the outbox and the inbox, so it passes the
    # message's two redactors first; the room is measured on what is stored.
    body, _ = redact_exfiltration_urls(body)
    body, _ = redact_credentials(body)
    return body if len(body) <= room else plain


def _composing_done(slot_key: str, task: "asyncio.Future[str]") -> None:
    if _COMPOSING.get(slot_key) is task:
        del _COMPOSING[slot_key]
    if not task.cancelled():
        task.exception()  # Read, so a failure no wake waited for is not logged as lost.


async def probe_admission() -> bool:
    """Whether host memory admits an ordinary tick (``resource_status.admission_check``,
    the check the loop's memory hold reads). Off the event loop; fails open."""
    from kiro_crew import resource_status

    try:
        decision = await asyncio.to_thread(resource_status.admission_check)
    except Exception:  # noqa: BLE001 - the hold must never strand a watch
        logger.debug("events: memory admission check failed", exc_info=True)
        return True
    return bool(decision.admitted)


#: The reader :func:`on_page` asks, looked up at each read.
read_admission = probe_admission


def wake_taken(state: Mapping[str, Any], occurrence: str, *, now: float) -> dict[str, Any] | None:
    """:func:`pr_watch.wake_taken` for a row of either kind: a gated row's wake no turn
    took yet is owed its turn by the completion deadline from *now*, the flight's ``at``."""
    from kiro_crew.events import pr_watch

    if not is_gated(state):
        return pr_watch.wake_taken(state, occurrence, now=now)
    flight = state.get(FLIGHT)
    if not isinstance(flight, dict) or flight.get("occurrence") != occurrence or flight.get("chat"):
        return None
    return {**state, FLIGHT: {**flight, "at": now}}


def wake_refused(state: Mapping[str, Any], occurrence: str, *, now: float) -> Step | None:
    """The inbox refused the wake *occurrence* for good before any turn took it: nothing
    was charged, so every debt stays owed and the next tick retries it, as a refused fire
    retries. It counts as a cycle that never got a session (``consecutive_start_failures``),
    and :data:`FAILED_TURNS_STANDDOWN` of them in a row stop the watch, as they stand a
    loop down. None when that is not the row's wake in flight."""
    loop = _loop_of(state)
    flight = state.get(FLIGHT)
    if (
        loop is None
        or loop.monitor.outcome is not None
        or not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat")
    ):
        return None
    from kiro_crew.metrics.monitor_loops import OUTCOME_REFUSED

    loop.consecutive_start_failures += 1
    loop.monitor.followup_ticks = rules._WAKE_FOLLOWUP_TICKS
    # The last tick stays: a quiet page retries at the cadence, a change at once.
    kept = {k: v for k, v in _kept(state, loop).items() if k != FLIGHT}
    if loop.consecutive_start_failures >= FAILED_TURNS_STANDDOWN:
        # Counted on the stop too: the loop counts the refusal before its stand-down.
        step = _stopped(kept, loop, SESSION_START_FAILURE_REASON, MonitorOutcome.BLOCKED)
        step.ticks.append(OUTCOME_REFUSED)
        return step
    return Step(kept, ticks=[OUTCOME_REFUSED])


def turn_reowned(state: Mapping[str, Any], occurrence: str, chat: str) -> Step:
    """*chat* started the wake *occurrence* again in this process, after a process that is
    gone started it (the inbox delivered it again, its receipt not saved): it was charged
    when it first started, so this start charges nothing and only makes the flight this
    process's, so the turn's end is waited for and counted."""
    flight = state.get(FLIGHT)
    if (
        not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat") != chat
        or flight.get("process") == _PROCESS
    ):
        return Step(dict(state))
    return Step({**state, FLIGHT: {**flight, "process": _PROCESS}})


def turn_started(state: Mapping[str, Any], occurrence: str, chat: str, *, now: float) -> Step:
    """The wake *occurrence* started a turn: charge it, as the loop charges a delivered
    fire (``firing._settle_fire_cycle``), with the shared delivered-turn rules."""
    from kiro_crew import autonudge_judge as judge

    loop = _loop_of(state)
    flight = state.get(FLIGHT)
    if loop is None or not isinstance(flight, dict) or flight.get("occurrence") != occurrence:
        return Step(dict(state))
    if flight.get("chat"):
        return Step(dict(state))
    from kiro_crew.metrics.monitor_loops import OUTCOME_DELIVERED

    rules._charge_delivered_turn(loop, now)
    stamped = False
    try:
        history, stamped = judge.confirm_delivery(loop.judge_recent_verdicts)
        if stamped:
            loop.judge_recent_verdicts = history
    except Exception:  # noqa: BLE001 - calibration history is an observation
        logger.debug("events: could not confirm a gated watch's judge delivery", exc_info=True)
    rules._discharge_judge_wake(loop)
    if rules._mark_terminal_delivered(loop.monitor):
        # This final turn owes its own settlement re-reads, whatever an earlier ending used.
        _REREADS.pop(loop.id, None)
    raw = flight.get("basis")
    basis = (loop.monitor, *raw) if isinstance(raw, list) and len(raw) == 5 else None
    rules._settle_delivered_monitor(
        loop,
        loop.monitor,
        basis,  # type: ignore[arg-type]
        claimed_wake=False,
        claimed_floor=bool(flight.get("claimed_floor")),
    )
    kept = _kept(state, loop)
    kept[FLIGHT] = {**flight, "chat": chat, "process": _PROCESS}
    # Only a start that stamped its own verdict may label one: an older delivery whose
    # label was lost can then never take this turn's.
    kept.pop(LABEL_DUE, None)
    if stamped:
        kept[LABEL_DUE] = occurrence
    return Step(kept, ticks=[OUTCOME_DELIVERED])


def turn_labelled(
    state: Mapping[str, Any], occurrence: str, acted: bool
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """The turn of the wake *occurrence* landed, and *acted* is what it did
    (``judge.owner_action_reading``): label the verdict its start stamped, and the
    suppressions behind it, as the loop labels its delivery at the turn's end
    (``judge.label_latest_delivery``). The state to store and the rows whose label
    changed, or ``None`` when no label is owed to that wake, or the row ended in a way
    other than :data:`LABELLED_AFTER_STOP`."""
    from kiro_crew import autonudge_judge as judge

    loop = _loop_of(state) if state.get(LABEL_DUE) == occurrence else None
    if loop is None:
        return None
    if loop.monitor.outcome is not None and loop.monitor.stopped_reason not in LABELLED_AFTER_STOP:
        return None
    history, changed = judge.label_latest_delivery(loop.judge_recent_verdicts, acted=acted)
    loop.judge_recent_verdicts = history
    return {k: v for k, v in _kept(state, loop).items() if k != LABEL_DUE}, changed


def turn_ended(
    state: Mapping[str, Any],
    chat: str,
    disposition: MonitorActionDisposition,
    *,
    occurrence: str,
    now: float,
    cause: str = "",
) -> Step:
    """The wake's turn ended: a failed one counts toward the stand-down, as it stops a
    loop. One whose approval went unanswered counts neither way: the row is held for it
    (:func:`hold`), as the loop is, not stopped. With the turn's *cause*, as the loop
    reads it: a turn that never got a model session counts toward its own stand-down
    (``notify_cycle_start_failed``), a spent usage limit charges the whole streak
    (``notify_cycle_failed(spent_limit=True)``), and a refused one stops the watch as
    ``model_refused``."""
    loop = _loop_of(state)
    flight = state.get(FLIGHT)
    if (
        loop is None
        or not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat") != chat
    ):
        return Step(dict(state))
    kept = _kept(state, loop)
    kept.pop(FLIGHT, None)
    kept[TURN_END] = now
    # A cause counts only on a failed turn: one the owner stopped, or held for an
    # approval, counts neither way whatever cause the slot was left with.
    cause = cause if disposition is MonitorActionDisposition.FAILURE else ""
    if cause == CAUSE_MODEL_REFUSED:
        return _stopped(kept, loop, MODEL_REFUSED_REASON, MonitorOutcome.BLOCKED)
    if cause == CAUSE_START_FAILURE:
        loop.consecutive_start_failures += 1
        if loop.consecutive_start_failures >= FAILED_TURNS_STANDDOWN:
            return _stopped(kept, loop, SESSION_START_FAILURE_REASON, MonitorOutcome.BLOCKED)
        return Step(_kept(kept, loop))
    if cause == CAUSE_USAGE_LIMIT:
        loop.consecutive_failed_cycles = FAILED_TURNS_STANDDOWN
        return _stopped(kept, loop, CONSECUTIVE_FAILURE_REASON, MonitorOutcome.BLOCKED)
    if disposition is MonitorActionDisposition.SUCCESS:
        loop.consecutive_failed_cycles = 0
        loop.consecutive_start_failures = 0
    elif disposition is MonitorActionDisposition.FAILURE:
        # A turn that errored or timed out, as the loop counts it
        # (``notify_cycle_failed``); a turn the owner stopped counts neither way.
        loop.consecutive_failed_cycles += 1
        if loop.consecutive_failed_cycles >= FAILED_TURNS_STANDDOWN:
            return _stopped(kept, loop, CONSECUTIVE_FAILURE_REASON, MonitorOutcome.BLOCKED)
    return Step(_kept(kept, loop))


def streak_of(state: Mapping[str, Any]) -> bool:
    """Whether a gated row counts failed turns or failed starts in a row."""
    raw = state.get(LOOP) if is_gated(state) else None
    return isinstance(raw, dict) and bool(
        raw.get("consecutive_failed_cycles") or raw.get("consecutive_start_failures")
    )


def streak_cleared(state: Mapping[str, Any]) -> Step | None:
    """A turn landed in the row's chat: both failure streaks start again, as any landed
    turn on a loop's slot clears them. None when there was none."""
    loop = _loop_of(state)
    if loop is None or loop.monitor.outcome is not None or not streak_of(state):
        return None
    loop.consecutive_failed_cycles = loop.consecutive_start_failures = 0
    return Step(_kept(state, loop))


def is_paused(state: Mapping[str, Any]) -> bool:
    """Whether a person paused this gated row."""
    return is_gated(state) and isinstance(state.get(PAUSED), dict)


def is_held(state: Mapping[str, Any]) -> bool:
    """Whether a gated row is held for an approval nobody answered."""
    return is_gated(state) and isinstance(state.get(HELD), dict)


def slot_of(state: Mapping[str, Any]) -> str:
    """The chat a gated row wakes, by its slot key, else ""."""
    raw = state.get(LOOP) if is_gated(state) else None
    return str(raw.get("slot_key") or "") if isinstance(raw, dict) else ""


def hold(state: Mapping[str, Any], *, now: float) -> Step | None:
    """A tool approval in the row's chat went unanswered: hold the row, as
    ``timers.notify_approval_stalled`` holds a loop. Held, it fires nothing and spends
    neither its cycle cap nor its runtime budget; a due read still settles a merged or
    closed pull request. ``None`` when nothing changes (not live, or held already)."""
    loop = _loop_of(state)
    if loop is None or loop.monitor.outcome is not None or is_held(state):
        return None
    _HOLD_STARTS[loop.id] = (now, platform_compat.awake_now())
    return Step({**_kept(state, loop), HELD: {"at": now}})


def unhold(state: Mapping[str, Any], *, now: float) -> Step | None:
    """Someone came back to the row's chat (an approval answered, a new turn): release the
    hold, as ``timers.release_approval_hold`` does. The held time goes back to the runtime
    budget, and the next page ticks. ``None`` when the row is not held."""
    loop = _loop_of(state)
    if loop is None or not is_held(state):
        return None
    _credit_hold(loop, state, now)
    kept = {k: v for k, v in _kept(state, loop).items() if k != HELD}
    kept[LAST_TICK] = 0.0
    return Step(kept)


def _credit_hold(loop: GatedLoop, state: Mapping[str, Any], now: float) -> None:
    """Hand the hold's span back to the budget, as the loop's release does: the wall span
    on ``created_ts``, which a restart reads, and the awake span on the anchor."""
    from kiro_crew.autonudge_service.model import credit_held_runtime

    raw = state.get(HELD)
    since = raw.get("at") if isinstance(raw, dict) else None
    started = _HOLD_STARTS.pop(loop.id, None)
    if isinstance(since, bool) or not isinstance(since, (int, float)) or not 0 < since <= now:
        return
    span = (
        max(0.0, platform_compat.awake_now() - started[1])
        if started is not None and started[0] == since
        else now - since
    )
    previous = loop.created_ts
    if previous > 0:
        loop.created_ts = previous + (now - since)
    view: Any = loop  # The helper reads plain fields, as of a NudgeLoop.
    credit_held_runtime(view, previous, span)
    if _ANCHOR_KEY in loop.__dict__:
        _ANCHORS[loop.id] = loop.__dict__[_ANCHOR_KEY]


async def _held_tick(
    state: Mapping[str, Any],
    loop: GatedLoop,
    events: list[dict[str, Any]],
    *,
    target: str,
    now: float,
    last: float,
    fetch: Callable[[str], Awaitable[Any]],
) -> Step:
    """One page of a held row: no wake and no bound. Every ``SUBJECT_READ_SECS``, as a
    held loop's tick reads (``subject_reads.hold_tick``), or at a page that names a
    change, the pull request is read, and a merged or closed one settles the row."""
    from kiro_crew.autonudge_service.model import SUBJECT_READ_SECS

    if not _changed(events, target) and now - last < SUBJECT_READ_SECS:
        return Step(dict(state))
    kept = {**state, LAST_TICK: now}
    observation = await fetch(str(kept.get(PROBE) or ""))
    if observation is None or not observation.reached or not observation.is_terminal:
        return Step(kept)
    _credit_hold(loop, kept, now)
    kept.pop(HELD, None)
    outcome = MonitorOutcome.SUCCESS if observation.merged else MonitorOutcome.BLOCKED
    return _stopped(kept, loop, MONITOR_TERMINAL_REASON, outcome)


async def fetch_reading(probe: str) -> Any:
    """One reading of the pull request with the owner's ``gh``, off the event loop.
    ``None`` when the message can never be valid."""
    from kiro_crew.probes import gh_pr

    try:
        return await asyncio.to_thread(gh_pr.fetch, probe)
    except ValueError:
        return None
