"""Best-effort counter emits for hang-resilience telemetry.

One tiny facade so low-level modules (acp runtime/handle, session sweep,
subagent manager) can emit ``kirocrew.*`` counters without importing
``metrics.provider`` at module top — that import chain reads KiroCrewConfig
and would form a cycle (config.loader -> ... -> metrics.provider ->
config.loader; same reason every existing emit site does a lazy import).

Telemetry must never break the instrumented path: every failure is swallowed
after a debug log. Attribute VALUES must be low-cardinality constants per
``metrics/schema.py`` — callers pass closed enums only, never ids or
free-form strings.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def emit_counter(name: str, attrs: dict[str, str | int | bool | float]) -> None:
    """Add 1 to counter *name* with *attrs*; never raises."""
    try:
        from kiro_crew.metrics.provider import get_recorder

        get_recorder().counter(name, attrs=attrs)
    except Exception:  # telemetry must never break the caller
        logger.debug("counter emit failed for %s", name, exc_info=True)


def emit_histogram(
    name: str,
    value: float,
    attrs: dict[str, str | int | bool | float],
    *,
    unit: str = "1",
) -> None:
    """Record one *value* observation on histogram *name*; never raises.

    The sampled series below (queue depth, oldest wait, effective caps, host
    peaks, loop lag, recovery duration) are observations taken by a sampler on
    its own cadence, so a histogram -- whose MAX/last reading the aggregator
    can take per attribute set -- is the right instrument: a gauge would need
    an observable callback registered on the provider's live path, which the
    facade cannot reach without the import cycle documented above.
    """
    try:
        from kiro_crew.metrics.provider import get_recorder

        get_recorder().histogram(name, value, unit=unit, attrs=attrs)
    except Exception:  # telemetry must never break the caller
        logger.debug("histogram emit failed for %s", name, exc_info=True)


# ---------------------------------------------------------------------------
# Hang-resilience series (see docs in the emitting call sites)
# ---------------------------------------------------------------------------

#: Every fast-fail denial of a backend-child permission request — the path
#: that prevents a silent 2-hour hang. ``reason`` is
#: the closed SEL reason enum; ``surface`` names the choke point.
CHILD_PERMISSION_DENIED = "kirocrew.acp.child_permission.denied"

#: Every backend-child permission request successfully ROUTED into the
#: mode-parity pipeline (owner queue → policy gates / interactive card).
#: This is the impact numerator: each increment is a request that would
#: otherwise be silently dropped and wedge its crew until the 2h ceiling.
#: ``routed + denied`` ≈ total child permission requests handled.
CHILD_PERMISSION_ROUTED = "kirocrew.acp.child_permission.routed"

#: Unroutable ACP frames per method class. ``method_class=permission`` is the
#: hang signature and MUST stay ~0 — any nonzero
#: value is a routing regression alarm. ``method_class=replay`` counts the
#: turns replayed for a ``session/load`` (the KAS resume, the MCP re-injection
#: reload) before its session is registered, which
#: it drops by design, so they stay out of ``update``.
DROPPED_FRAMES = "kirocrew.acp.dropped_frames"

#: One per request Kiro limited, on any session of this process. ``cause`` is a
#: ``KIRO_LIMIT_CAUSE_*``. ``outcome`` says who met it: ``retrying`` is a wait the
#: engine announced and absorbs itself (``acp/kas_wait_notices.py``), ``failed`` a
#: prompt that ended on the limit (``acp/user_rate_limit_errors.py``). One prompt can
#: count under both. ``in_flight`` is :func:`in_flight_bucket` of the prompts this
#: process had with Kiro at that moment, so the counts show at what load the limit
#: answers without a number for it anywhere in the code.
KIRO_LIMITED_REQUESTS = "kirocrew.acp.kiro_limited_requests"

#: The user's own rate limit, shared by every model and session.
KIRO_LIMIT_CAUSE_USER_LIMIT = "user_limit"
#: The model is short of capacity.
KIRO_LIMIT_CAUSE_MODEL_LOAD = "model_load"
#: The organization's own gateway in front of Kiro. Only a wait names it.
KIRO_LIMIT_CAUSE_GATEWAY = "gateway"

KIRO_LIMIT_OUTCOME_RETRYING = "retrying"
KIRO_LIMIT_OUTCOME_FAILED = "failed"

#: Every value ``in_flight`` can carry, by its lowest count; ``unknown`` with no gate
#: installed to count prompts.
_IN_FLIGHT_BUCKETS = ((20, "20+"), (10, "10-19"), (5, "5-9"), (2, "2-4"), (0, "0-1"))
IN_FLIGHT_UNKNOWN = "unknown"


def in_flight_bucket(count: int | None) -> str:
    """The closed-set bucket of *count* prompts in flight; ``unknown`` for None."""
    if count is None:
        return IN_FLIGHT_UNKNOWN
    return next((name for low, name in _IN_FLIGHT_BUCKETS if count >= low), IN_FLIGHT_UNKNOWN)


#: One point per ``session/set_mode`` that did not land on the freshly prepared
#: skill-view alias on the first try (``acp/runtime_mode_activation.py::_activate_mode_bracketed``).
#: ``outcome`` is the closed enum ``loaded_after_retry`` (the host loaded it after a
#: forced reload) / ``refused_unloaded`` (it never did; the session start failed) /
#: ``refused_unprepared`` (no view could be prepared; the start failed) /
#: ``refused_superseded`` (a concurrent start adopted a newer view of the agent, or
#: began one that did not complete, while this start's ``set_mode`` was pending; the
#: start failed). More than a trickle of
#: ``refused_unloaded`` or ``refused_unprepared`` means the host is not loading
#: published aliases.
SKILL_VIEW_FALLBACKS = "kirocrew.acp.skill_view.fallback"

#: Cause attribution for turn timeouts (the 2h-ceiling hangs): whether the
#: session was parked on a permission prompt and whether backend children
#: were live when the ceiling fired.
TURN_TIMEOUT_CAUSE = "kirocrew.turn.timeout.cause"

#: Idle-sweep expiries — ``turn_active=True`` means the sweep killed a
#: runtime mid-turn, the teardown signature of the original incidents.
SESSION_IDLE_EXPIRED = "kirocrew.session.idle_expired"

#: One runtime-reconcile pass: its reading's counts, emitted every pass.
SESSION_RUNTIME_RECONCILE = "kirocrew.session.runtime_reconcile"


# ---------------------------------------------------------------------------
# Business-event series — "did this subsystem do its job, and how often"
# ---------------------------------------------------------------------------
# Each of these is emitted at its own subsystem's call site rather than from a
# central observer, because there is no frame every one of them crosses. What
# they share is the attribute rule above: every value is a constant from a
# closed set the emitting site owns, never an id, a name, or a count that grows
# with input.

#: One per subagent whose spawn actually started. ``concurrency`` is the live
#: running count INCLUDING this one (the counter is emitted after the admission
#: increment), so it reads 1 for a lone subagent -- an integer bounded by the
#: spawn cap, which keeps the series small and makes the aggregator's MAX over it
#: the concurrency high-water mark. A separate high-water instrument would need
#: its own reset semantics and could not be read per-attribute like this.
SUBAGENTS_SPAWNED = "kirocrew.subagent.spawned"

#: One per sub-agent run reaching a TERMINAL state -- the denominator
#: :data:`SUBAGENTS_SPAWNED` has no outcome half of. ``outcome`` is the folded
#: :data:`SUBAGENT_OUTCOMES` enum.
#:
#: Emitted from the sub-agent manager's one-shot exclusive terminal report, past
#: the point its finalize claim has been granted, which is what makes "exactly
#: one increment per run" true: the reaper and the run loop's own ``finally``
#: both race to report and only one of them is let through, and a run closing
#: through ``subagent/failed`` is the SAME run that could have closed through
#: ``subagent/completed`` -- a counter on each of those two closers would count a
#: stopped run twice on the paths that take both.
SUBAGENT_COMPLETED = "kirocrew.subagent.completed"

#: The remainder member of :data:`SUBAGENT_OUTCOMES`. ``SubagentInfo.outcome`` is
#: a property over three values, so this is reachable only from a record whose
#: outcome is absent or not a string -- which is precisely when a guess would be
#: wrong, hence a named "we do not know" rather than defaulting to ``failed``.
SUBAGENT_OUTCOME_UNKNOWN = "unknown"

#: Every value ``outcome`` can carry on :data:`SUBAGENT_COMPLETED`. The first
#: three are ``SubagentInfo.outcome``'s own canonical three-way classification,
#: restated here rather than imported: ``metrics`` sits below the sub-agent
#: manager in the dependency order. ``test_business_counters`` pins the two
#: against each other so the restatement cannot drift.
SUBAGENT_OUTCOMES = frozenset({"completed", "failed", "stopped", SUBAGENT_OUTCOME_UNKNOWN})


def subagent_outcome(raw: object) -> str:
    """Fold a runtime terminal outcome onto :data:`SUBAGENT_OUTCOMES`; never raises."""
    if isinstance(raw, str) and raw in SUBAGENT_OUTCOMES:
        return raw
    return SUBAGENT_OUTCOME_UNKNOWN


#: One increment per dependency wait the coordinator accepted for a sub-agent run, in
#: the park's database phase (``subagent_manager/run_yields.py::_dependency_report_db``,
#: on the store's writer thread in production) right after the ``wait`` verdict: a run
#: parked again after its wake counts again. It counts accepted waits, not provider
#: errors: a 5xx or the MCP gateway's capacity parks too, and an error that does not
#: park (no durable queue, a ``no_row``, ``unpersisted`` or ``deadline`` verdict, a
#: terminal signal, the in-turn retry, a model fallback) is not counted. ``kind`` is the
#: folded :data:`SUBAGENT_DEPENDENCY_WAIT_KINDS` and ``scope`` the folded
#: :data:`SUBAGENT_DEPENDENCY_WAIT_SCOPES`; no unbounded scope value, no adapter text and
#: no run id reaches an attribute.
SUBAGENT_DEPENDENCY_WAITS = "kirocrew.subagent.dependency_waits"

#: Every value ``kind`` can carry on :data:`SUBAGENT_DEPENDENCY_WAITS`: the
#: dependency signal kinds a run can wait on (``taskq.dependency.SIGNAL_KINDS``
#: minus its ``TERMINAL_KINDS``; ``quota_exhausted`` only with a known reset, which no
#: built-in adapter produces today),
#: restated here because ``metrics`` sits below ``taskq`` in the dependency order
#: (``test/test_subagent_dependency_wait_visibility.py`` pins the two), plus
#: ``other``.
SUBAGENT_DEPENDENCY_WAIT_KINDS = frozenset(
    {
        "dependency_unavailable",
        "rate_limited",
        "concurrency_exceeded",
        "quota_exhausted",
        "other",
    }
)

#: Every value ``scope`` can carry on :data:`SUBAGENT_DEPENDENCY_WAITS`: the part of
#: the ``dependency_scope`` before its first ``:``, the scope family. It is not always
#: the dependency that refused: the built-in adapters run GitHub, then HTTP, then ACP,
#: so a provider error whose text names GitHub or keeps an HTTP status can be
#: ``github`` or ``http``. The ACP adapter's scopes are ``provider``, the
#: infrastructure rung's ``mcp_gateway``; any other family folds to ``other``.
SUBAGENT_DEPENDENCY_WAIT_SCOPES = frozenset({"provider", "mcp_gateway", "http", "github", "other"})


def subagent_dependency_wait_kind(kind: object) -> str:
    """Fold a signal kind onto :data:`SUBAGENT_DEPENDENCY_WAIT_KINDS`; never raises."""
    return kind if isinstance(kind, str) and kind in SUBAGENT_DEPENDENCY_WAIT_KINDS else "other"


def subagent_dependency_wait_scope(scope: object) -> str:
    """Fold a dependency scope onto :data:`SUBAGENT_DEPENDENCY_WAIT_SCOPES`; never raises."""
    family = scope.split(":", 1)[0] if isinstance(scope, str) else ""
    return family if family in SUBAGENT_DEPENDENCY_WAIT_SCOPES else "other"


#: Every value ``result`` can carry on :data:`SUBAGENT_COMPLETED`: ``text`` for a
#: completed run that returned a non-empty result, ``empty`` for a completed run
#: whose result is empty (the "finished with no answer" failure mode), and
#: ``none`` for a run that did not complete (failed, stopped or unknown). Only the
#: emptiness of the result is published, never the result itself.
SUBAGENT_RESULT_VALUES: tuple[str, ...] = ("text", "empty", "none")


#: The placeholder the sub-agent runner stores as ``result`` when a run returned
#: no reply (``subagent_manager/run_turn.py``). A notice may follow it.
SUBAGENT_NO_REPLY_RESULT = "_No response._"


def subagent_result_kind(
    outcome: str,
    result: object,
    truncated: object = False,
    *,
    returned_reply: object = None,
) -> str:
    """Fold a terminal run's result onto :data:`SUBAGENT_RESULT_VALUES`; never raises.

    *returned_reply* is the record's ``returned_reply``: whether the run's own
    reply was non-empty before any notice (a model fallback, a no-reply notice)
    was added to ``result``. When the runner set it, it decides. Otherwise the
    stored result is read: a completed run is ``empty`` when its result is blank
    or is the runner's
    no-reply placeholder (with or without the notice appended to it), and
    ``text`` otherwise. *truncated* is the record's ``result_truncated``: a result
    too long for the completion event had a reply, so it counts as ``text``. The
    result path is not consulted, because the runner assigns it to every run.
    """
    if outcome != "completed":
        return "none"
    if isinstance(returned_reply, bool):
        return "text" if returned_reply else "empty"
    if truncated is True:
        return "text"
    if isinstance(result, str):
        text = result.strip()
        if text and not text.startswith(SUBAGENT_NO_REPLY_RESULT):
            return "text"
    return "empty"


#: One per inbound webhook REQUEST the endpoint decides, which is WIDER than the
#: runs the history ring stores. TWO emitters, both through
#: ``webhooks.count_request``:
#:
#: * ``webhooks.WebhookRunStore.record`` counts each recorded run;
#: * ``dashboard/handlers/hooks.py::api_hooks_agent`` counts, with an inline
#:   ``count_request`` above each of its 21 refusing ``return``s, the requests it
#:   turns away before a run exists.
#:
#: Both are needed; neither is redundant. A refusal cannot record a run (the
#: store may be unreadable, and the auth throttle exists to skip work on a
#: flood). Uncounted, a rotated credential would log a few ``unauthorized`` runs,
#: trip the throttle, and show a zero rate while still broken. The increments are
#: disjoint (pinned by ``test_webhooks_request_counter.py``, whose
#: ``test_every_refusal_branch_is_counted`` reads the endpoint's syntax tree so a
#: new branch must count).
#:
#: ``outcome`` is folded by ``webhooks.metric_outcome`` over two disjoint halves
#: plus a remainder: the recorded runs (``webhooks.VALID_OUTCOMES``), the refusals
#: (``webhooks.METRIC_REFUSAL_OUTCOMES``) and ``other``. No free text from the
#: run's ``detail`` field, and no id, reaches an attribute.
WEBHOOK_REQUESTS = "kirocrew.webhook.requests"

#: One per cron job execution. ``kind`` separates the three dispatch shapes
#: (``agent`` runs an LLM turn, ``script`` and ``command`` bypass the model
#: entirely), which is the difference between a job that costs tokens and one
#: that costs none. ``trigger`` says whether the schedule or a human fired it.
CRON_FIRES = "kirocrew.cron.fires"

#: One per artifact created. ``kind`` is the artifact's validated type and
#: ``source`` the validated origin — both already closed sets in ``artifacts``.
ARTIFACTS_CREATED = "kirocrew.artifact.created"

#: One per dynamic-workflow run started, foreground or background (the
#: background entry point drives the same method). ``authored`` marks a run that
#: writes its own script from an intent; ``replay`` marks a restart-subtree that
#: reuses cached agent results instead of re-calling the model.
WORKFLOW_RUNS = "kirocrew.workflow.runs"

#: One per context compaction that reached a verdict, so the sum is compaction
#: ATTEMPTS. ``success`` reports whether the compaction itself completed, NOT how
#: much context it reclaimed -- no before/after reading is taken -- and it is
#: False when an in-place compaction failed and the session was recycled instead.
CONTEXT_COMPACTIONS = "kirocrew.context.compactions"

#: One per replayed ``initialize`` the gateway daemon receives from a
#: reconnecting MCP stub, so a retried replay counts again. Each increment is a
#: bridge that died and was being rebuilt under a live session, so a rising rate
#: is daemon instability that sessions are absorbing silently.
MCP_RECONNECTS = "kirocrew.mcp.reconnects"

#: One per session the gateway daemon names because its claim still matched no
#: stub connection past the session start budget, though the gateway handed the
#: session stubs: a chat whose MCP servers never came. No attributes.
MCP_GATEWAY_UNMATCHED_CLAIMS = "kirocrew.mcp_gateway.claims.unmatched"

#: One per tool-approval decision from the per-surface gate
#: (``hooks.HookManager.on_tool_call``), which every surface consults before a
#: tool runs. ``decision`` is the gate's own bounded action: ``auto_approve``
#: skipped the human, ``deny`` refused without asking, and ``allow`` is the
#: branch that falls through TO an interactive prompt — so the ``allow`` slice
#: is approvals shown and the ``deny`` slice is approvals denied.
#: ``security_deny`` separates a hard security refusal from a policy-state one.
#:
#: This generalises the backend-child pair above (:data:`CHILD_PERMISSION_DENIED`
#: / :data:`CHILD_PERMISSION_ROUTED`) to every approval prompt. Those two stay
#: exactly as they are: they measure a specific hang-resilience fix on the
#: child-permission path, and their population is not this one's.
APPROVAL_DECISIONS = "kirocrew.approval.decisions"

#: One per adaptive-concurrency decision that CHANGED a cap or the paused flag
#: (``adaptive.controller``). ``action`` is the policy's closed action enum:
#: ``decrease`` (a corroborated-pressure halving), ``increase`` (a +1 earned by
#: a clean window), ``pause`` (dispatch stopped under severe pressure),
#: ``probe`` (one task admitted to test the recovery) and ``resume`` (the probe
#: completed). Holds and fixed-mode ticks are not counted: the series measures
#: how often the host made the controller act, not how often it looked. The
#: cap values themselves grow with the host and belong in the state snapshot,
#: never in a series key.
ADAPTIVE_DECISIONS = "kirocrew.adaptive.decisions"

#: One per Start now attempt, granted or refused; every attribute is a closed set
#: (``admission_start_now.record_attempt``).
SHARED_CREW_START_NOW = "kirocrew.shared_crew.start_now"


# ---------------------------------------------------------------------------
# Overload-resilience series (RFC overload-resilience §10) — every attribute
# value is a member of a closed set: a task STATE, a LAYER name, a LANE KIND,
# a PRESSURE REASON, a PROCESS role. Never a task id, a session key, a slot
# key, a backend key, a hostname.
# ---------------------------------------------------------------------------

#: Sampled depth of the durable task queue per state (``state`` is a member of
#: ``taskq.model.STATES``). Emitted by the structured health sampler
#: (``dashboard/session_health.py``) on each health computation.
TASKQ_DEPTH = "kirocrew.taskq.depth"

#: Sampled age (seconds) of the oldest row still waiting for dispatch.
TASKQ_OLDEST_WAIT_SECS = "kirocrew.taskq.oldest_wait_secs"

#: One per task reaching a terminal state; ``outcome`` is the terminal state
#: name. The aggregator's rate over this IS the completion rate the RFC names
#: (``taskq_completion_rate``); a pre-computed rate would need its own window.
TASKQ_COMPLETIONS = "kirocrew.taskq.completions"

#: Sampled effective concurrency cap per ``lane_kind`` (``subagents``,
#: ``spawn_gate``): the value the controller is currently enforcing, which is
#: the user's maximum only when nothing is degraded.
TASKQ_EFFECTIVE_CAP = "kirocrew.taskq.effective_cap"

#: One per health sample taken while a pressure reason is active; ``reason``
#: is the controller's closed reason enum (``memory``, ``loop_lag``,
#: ``provider_throttle``, ``start_latency``, ``fd``, ``procs``, ``manual``).
TASKQ_PRESSURE_REASON = "kirocrew.taskq.pressure_reason"

#: Sampled peaks the host budget observed since the previous sample.
HOST_PROCS_PEAK = "kirocrew.host.procs_peak"
HOST_FDS_PEAK = "kirocrew.host.fds_peak"
HOST_RSS_PEAK_MB = "kirocrew.host.rss_peak_mb"

#: Sampled event-loop lag per ``process`` (``gateway``, ``gatewayd``).
LOOP_LAG_MS = "kirocrew.loop.lag_ms"

#: One sample of the emitting process's resident set, per ``process``, taken on
#: the adaptive controller's cadence. Distinct from the
#: ``kirocrew.process.memory.rss_bytes`` GAUGE of the same quantity, and the
#: name says ``sampled`` because that is the difference that matters: a gauge
#: merged across instances keeps only min, max and mean, so a fleet-wide p90 is
#: not recoverable from it at any storage layer. Histograms sharing bucket
#: boundaries merge element-wise, so the distribution survives the merge. Both
#: are kept: the gauge still answers "what is this one box doing now".
PROCESS_RSS_SAMPLED = "kirocrew.process.memory.rss_sampled"

#: The same sample as a share of the whole machine: CPU seconds burned since the
#: previous sample, divided by the seconds elapsed times the logical core count.
#: Computed here rather than downstream because ``kirocrew.process.cpu.seconds``
#: is a lifetime total, so a consumer must difference consecutive samples per
#: process lifetime and detect restarts to recover a rate at all — and once a
#: gauge has been merged across instances there is nothing left to difference.
PROCESS_CPU_UTILIZATION = "kirocrew.process.cpu.utilization"

#: Sampled histograms here whose values are NOT milliseconds, mapped to the unit
#: their ``emit_histogram`` call passes.
#:
#: The dashboard's generic histogram branch reports every statistic it does not
#: recognise under ``*_ms`` keys, so a byte count or a ratio arriving there is
#: rendered as a duration. It resolves the exceptions from this mapping, the same
#: way it resolves lifetime-total gauge names from the gauge modules: the module
#: that declares an instrument is the one that knows what its reading means, so
#: the unit is stated once, here, rather than re-spelled by the reader.
#:
#: Adding a non-millisecond sampled histogram means adding it here too.
#: ``test_provider_bucket_views.py`` fails when an entry in the provider's
#: non-duration bucket map is missing from this mapping.
NON_MS_HISTOGRAM_UNITS: dict[str, str] = {
    PROCESS_RSS_SAMPLED: "By",
    PROCESS_CPU_UTILIZATION: "1",
}

#: One observation per recovered unit: seconds from its first failure at
#: ``layer`` to the success that closed the run (``recovery.ladder``).
RECOVERY_DURATION_SECS = "kirocrew.recovery.duration_secs"

#: One per recovery decision; ``layer`` + ``action`` (``retry`` /
#: ``escalate`` / ``notify`` / ``give_up``).
RECOVERY_ATTEMPTS = "kirocrew.recovery.attempts"

#: One per hand-up the ladder took; ``from_layer`` / ``to_layer``.
RECOVERY_ESCALATIONS = "kirocrew.recovery.escalations"

#: One per rebuild a layer performed (a backend respawn, a runtime rebuild, a
#: daemon respawn); ``layer``.
RESTARTS_TOTAL = "kirocrew.recovery.restarts"


# ---------------------------------------------------------------------------
# Gateway-daemon saturation signal — the loaded-but-alive state that precedes
# every kill/reconnect cycle. Emitted by the supervisor's liveness watchdog
# (``mcp_gateway/manager.py``) at the one moment it can be observed: the fast 2s
# ping missed and the escalated probe was run. Attribute values are closed-set
# constants (a boolean and the ``process`` role name), never ids or counts.
# ---------------------------------------------------------------------------

#: One per ESCALATED liveness probe the supervisor had to run — i.e. every time
#: the fast 2s ping misses and the daemon gets its one longer chance to answer.
#: ``answered`` is the whole point of the signal: ``True`` is a daemon that is
#: LOADED-BUT-ALIVE (it missed the fast bound but replied to the longer probe —
#: the precursor state to every kill cycle), ``False`` is a cycle that missed
#: BOTH probes and is on its way to the zombie verdict. A rising rate of
#: ``answered=True`` is "your gateway is saturated"; the concrete alert threshold
#: is an ops tuning decision, not hardcoded here.
LIVENESS_ESCALATED_PROBES = "kirocrew.mcp_gateway.liveness.escalated_probes"

#: The OBSERVED round-trip latency (milliseconds) of an escalated probe that the
#: daemon ANSWERED — the load evidence the fast bound throws away by giving up at
#: 2s. Recorded only on ``answered=True`` (a miss has no latency to report).
#: ``process=gatewayd`` names whose responsiveness this measures, mirroring
#: :data:`LOOP_LAG_MS`. This is what lets the ``_LIVENESS_ESCALATED_TIMEOUT_SECS``
#: bound be checked against field data and a daemon trending toward it become
#: visible before it crosses.
LIVENESS_ESCALATED_LATENCY_MS = "kirocrew.mcp_gateway.liveness.escalated_latency_ms"
