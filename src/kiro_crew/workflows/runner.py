"""WorkflowRunner — execute a validated workflow script with ceilings + event stream.

Top of the layering (``dsl`` → ``context`` → ``runner``; GATE F1). Ties together:
validation (``validate``), the restricted namespace + ceilings (``context``), the
scheduling combinators (``dsl``), and the event stream (``events``).

Gates closed here:

* A7 — emits the full documented event stream (``run_started`` … ``run_finished`` /
  ``run_failed`` / ``run_cancelled``), in order, via ``EventStream``.
* B5 — a wall-clock timeout terminates a runaway script (``asyncio.wait``; see the
  comment at the guard for why NOT ``wait_for``). The ceiling is a backstop, not a
  data-loss event: every terminal path carries the per-agent results collected so
  far, and each call is checkpointed to the run record as it completes.
* (consumes A4/B6 from ``context``: ``Budget`` ceiling, ``AgentCounter`` cap.)

Agent execution is injected as ``agent_fn`` so the runner is testable against a
stub; production supplies ``agent_exec.build_agent_fn`` (a fresh isolated session
per call) or ``agent_pool.build_pooled_agent_fn`` (warm sessions). The runner never
spawns real ``kiro-cli`` — that is the caller's ``agent_fn``.

``now`` is a fixed run-start stamp supplied by the caller (NOT ``time`` inside the
script's scope) so the stream stays deterministic / resume-stable. ``time`` is used
here in the RUNNER (host code), only for the wall-clock guard and duration — never
exposed to the script.

Spec: ``docs/system-specs/modules/workflows.md``.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import inspect
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from kiro_crew.feature_days import record_feature
from kiro_crew.metrics.events import WORKFLOW_RUNS, emit_counter
from kiro_crew.strict_json import json_plain
from kiro_crew.tracing import provider as trace_provider
from kiro_crew.tracing import surfaces as trace_surfaces
from kiro_crew.tracing import workflows as trace_workflows

from . import BudgetExceeded, WorkflowEvent, WorkflowStepInterrupted
from .budget_watch import BudgetWatch
from .context import DEFAULT_MAX_AGENTS_PER_RUN, AgentCounter, Budget, build_safe_globals
from .dsl import _call_stage, _maybe_await
from .dsl import parallel as _parallel
from .dsl import pipeline as _pipeline
from .events import EventStream
from .registry import (
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_FINISHED,
    start_background_run,
)
from .schema import run_with_schema
from .step_transcripts import StepTranscript
from .validate import CORE_CTX_SURFACE, check_ctx_surface, validate

# Optional dependency (gate F1): the SEL security event log lives in the app
# layer, and the workflows engine must stay importable as a standalone unit
# without it. Resolved at module top via try/except so the top-level-imports rule
# is satisfied; ``None`` when SEL is unavailable, in which case _default_audit is
# a no-op. The audit sink is also injectable, so only the DEFAULT sink touches SEL.
try:
    from kiro_crew.sel import sel as _sel
except ImportError:  # pragma: no cover - SEL is app-layer optional for the engine
    _sel = None  # type: ignore[assignment]

# Optional dependency (gate F1, same rationale as ``_sel``): credential / exfil
# redaction lives in the app layer. Applied to captured agent-failure text before
# it is persisted, because a transport-level error can echo back a URL carrying a
# token. Absent (standalone engine) → the text is stored as-is, still truncated.
try:
    from kiro_crew.security import redact_credentials as _redact_credentials
    from kiro_crew.security import redact_exfiltration_urls as _redact_exfil
except ImportError:  # pragma: no cover - security is app-layer optional
    _redact_credentials = None  # type: ignore[assignment]
    _redact_exfil = None  # type: ignore[assignment]

# Wall-clock ceiling per run (the spec's ``runner.DEFAULT_RUN_TIMEOUT_SECS``).
DEFAULT_RUN_TIMEOUT_SECS = 3600

# Bounds on a caller-supplied per-run ceiling. The ceiling is the runaway
# backstop, so a caller may LENGTHEN it for a genuinely long investigation but can
# never disable it — and can't set one so short the run cannot even author itself.
MIN_RUN_TIMEOUT_SECS = 60
MAX_RUN_TIMEOUT_SECS = 6 * 3600

# Cap on a persisted per-agent failure description: enough to identify the fault,
# short enough that a wide fan-out of failures can't bloat the run record.
MAX_AGENT_ERROR_CHARS = 500

# Cap on a run's own failure text (a script's exception, an authoring failure):
# it is stored on the run, listed with it and sent back into the chat.
MAX_RUN_ERROR_CHARS = 2000

# Bounds on the ceiling error text (see ``_ceiling_error_text``). A run can fan
# out over many agent calls with script-supplied (unbounded) labels; name only
# the first few, truncate each label, and backstop the whole text at
# ``MAX_AGENT_ERROR_CHARS`` so the stored/injected error can't bloat the record.
CEILING_MAX_NAMED_AGENTS = 5
CEILING_MAX_LABEL_CHARS = 60

# ``agent_progress`` bounds. A call reports the first tool call it starts at once,
# then its newest one at most this often: the run record is rewritten whole every
# few events, so the stream grows by a bounded amount per running call. Each
# reported tool title is cut to the sub-agent cards' length.
PROGRESS_EVERY_SECS = 30.0
PROGRESS_MAX_TOOL_CHARS = 80


async def _drain_cleanup(task: asyncio.Future[Any]) -> bool:
    """Drain owned cleanup and report caller cancellation without forwarding it."""
    caller = asyncio.current_task()
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # A cleanup task cancelling itself is not a caller's cancel request.
            cancelled = cancelled or (caller is not None and caller.cancelling() > 0)
        except Exception:  # cleanup failures must not replace the run outcome
            break
    try:
        task.result()
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass
    return cancelled


def host_now_iso() -> str:
    """Real wall-clock UTC stamp for ONE event (the HOST clock).

    Distinct from ``ctx.now`` (the fixed, script-visible run-start stamp): the
    event journal records when each event actually happened, while the script's
    only clock stays fixed for determinism / resume-stability. It lives in host
    code and never reaches the sandboxed script, so it grants no new time
    capability inside a workflow.
    """
    return datetime.now(timezone.utc).isoformat()


def clamp_run_timeout(value: Optional[int], *, default: int = DEFAULT_RUN_TIMEOUT_SECS) -> int:
    """Clamp a caller-supplied run ceiling into ``[MIN, MAX]``.

    ``None``, non-numeric, or non-positive input falls back to ``default`` — so a
    bad value can never remove the ceiling, only decline to change it.
    """
    try:
        secs = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if secs <= 0:
        return default
    return max(MIN_RUN_TIMEOUT_SECS, min(secs, MAX_RUN_TIMEOUT_SECS))


def _redact_then_cut(text: str, limit: int) -> str:
    """*text* with recognized secrets scrubbed, then cut to *limit* characters
    with a visible "…".

    Redact BEFORE cutting. Cutting first can slice a token in half, which
    destroys the pattern the redactors match on — and the surviving prefix is
    still real key material (see the note in security.redact_credentials about
    never emitting even a short prefix).
    """
    if _redact_exfil is not None:
        text, _ = _redact_exfil(text)
    if _redact_credentials is not None:
        text, _ = _redact_credentials(text)
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def describe_agent_error(exc: BaseException) -> str:
    """Bounded, redacted one-liner explaining why an agent call failed.

    Recording only ``ok=False`` makes a post-mortem impossible — you cannot tell
    a throttle from a bad prompt from a crashed backend. Type + message is the
    smallest thing that answers that.

    No traceback on purpose: the frames add bulk without saying more than the
    type does, and they are the part most likely to carry local filesystem detail
    into a run record that is later surfaced over HTTP and into chat.

    Recognized credential formats are scrubbed here as defense in depth (the HTTP
    and chat surfaces redact again on the way out); this is not a guarantee about
    arbitrary secret-looking text.
    """
    # Redacting the whole text costs more than cutting first, but it is one
    # exception message, not a stream.
    try:
        text = f"{type(exc).__name__}: {exc}"
    except Exception:  # noqa: BLE001 - a message that cannot be printed
        text = f"{type(exc).__name__}: <unprintable>"
    return _redact_then_cut(text.strip(), MAX_AGENT_ERROR_CHARS)


def describe_run_error(exc: BaseException) -> str:
    """``repr(exc)`` redacted, then cut to ``MAX_RUN_ERROR_CHARS``.

    A script builds its own exception, so its ``repr`` can be any size, can hold
    a secret, and can raise (an int past the interpreter's digit limit, a nested
    value past the recursion limit); the type name stands in for a ``repr`` that
    raises.
    """
    try:
        text = repr(exc)
    except Exception:  # noqa: BLE001 - any repr failure gets the same stand-in
        text = f"{type(exc).__name__}(<unprintable>)"
    return _redact_then_cut(text, MAX_RUN_ERROR_CHARS)


def _fallback_label(prompt: str) -> str:
    """Display label for an unlabeled agent call: the first 40 characters of its
    prompt, taken AFTER redacting the complete prompt. Cutting first can leave a
    fragment of a secret too short for any later redactor to match. Display only;
    the prompt sent to the model is unchanged."""
    if _redact_exfil is not None:
        prompt, _ = _redact_exfil(prompt)
    if _redact_credentials is not None:
        prompt, _ = _redact_credentials(prompt)
    return prompt[:40]


def _ceiling_error_text(base: str, in_flight: list, last_event_s_ago: float) -> str:
    """Build the ceiling ``run_failed`` error text so it names the stalled
    agent(s), not just the wall-clock limit.

    Keeps the ``run exceeded {N}s`` prefix (``base``) and appends which agent
    calls were still running and how long the run had been silent, e.g.
    ``run exceeded 3600s; agent a3 "compose" still running, no event for 3540s``.
    With no call in flight (a script stuck in its own code), it reports
    ``no agent call in flight, no event for Ns`` so the two cases read apart.

    Bounded on purpose: a wide fan-out (``ctx.parallel`` over many
    ``ctx.agent`` calls with no concurrency cap) can leave hundreds of calls in
    flight, each with a script-supplied label of any length. This text is
    stored on the run record and injected into chat, so it names at most
    ``CEILING_MAX_NAMED_AGENTS`` calls ("and K more" for the rest), truncates
    each label to ``CEILING_MAX_LABEL_CHARS`` (after redacting the full label),
    and fits the whole string to ``MAX_AGENT_ERROR_CHARS`` by shrinking only the
    label section, so the silence suffix is never cut.
    """
    suffix = f", no event for {last_event_s_ago}s"
    more = ""
    if in_flight:
        shown = in_flight[:CEILING_MAX_NAMED_AGENTS]
        parts = []
        for c in shown:
            label = _redact_then_cut(str(c["label"]), CEILING_MAX_LABEL_CHARS)
            parts.append(f'agent {c["agent_id"]} "{label}" still running')
        who = "; ".join(parts)
        if len(in_flight) > len(shown):
            more = f"; and {len(in_flight) - len(shown)} more"
    else:
        who = "no agent call in flight"
    # Only the agent-label section shrinks to fit the cap; the prefix, the
    # "and K more" count and the silence suffix always stay whole.
    budget = MAX_AGENT_ERROR_CHARS - len(base) - len("; ") - len(more) - len(suffix)
    if len(who) > budget:
        who = who[: max(budget - 1, 0)] + "…"
    return f"{base}; {who}{more}{suffix}"


def _call_fingerprint(prompt: str, opts: dict, position: tuple) -> str:
    """Identity of one agent call for replay: its *position* in the run (see
    :class:`_CallScope`), the prompt, and every option that reaches the model,
    without the display-only ``label`` and ``phase``.

    The position keeps apart two branches that make the same call with the same
    options: each replays the answer its own call got, not the other branch's.
    Returns "" when the options cannot be serialized; a call without a
    fingerprint is never replayed and always runs live.
    """
    keyed = {k: v for k, v in opts.items() if k not in ("label", "phase")}
    try:
        blob = json.dumps(
            {"position": list(position), "prompt": prompt, "opts": keyed},
            sort_keys=True,
            default=str,
        )
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class _CallScope:
    """Where a call sits in its run: the branch path and the next ordinal in it.

    The root scope's path is ``()``. Each ``ctx.parallel`` / ``ctx.pipeline``
    fan-out takes one ordinal in the scope that starts it, and branch (or item)
    ``i`` runs in the scope ``path + (ordinal, i)``. A call's position is its
    scope's path plus the ordinal it takes there. The calls inside one branch run
    one after another, so a call's position is set by the script and its
    arguments, whatever order the scheduler starts the branches' calls in.
    """

    __slots__ = ("owner", "path", "_next")

    def __init__(self, owner: object, path: tuple) -> None:
        self.owner = owner
        self.path = path
        self._next = 0

    def take(self) -> int:
        ordinal = self._next
        self._next += 1
        return ordinal


#: The scope of the branch the running task belongs to; see ``_RunContext._scope``.
_CALL_SCOPE: "contextvars.ContextVar[Optional[_CallScope]]" = contextvars.ContextVar(
    "workflow_call_scope", default=None
)


@asynccontextmanager
async def _optional_slot(sem: Optional["asyncio.Semaphore"]) -> AsyncIterator[None]:
    """Hold ``sem`` for the duration of the block; a no-op when there is no cap."""
    if sem is None:
        yield
        return
    async with sem:
        yield


# Signature of the injected agent executor: (prompt, options) -> result string/dict.
AgentFn = Callable[[str, dict], Awaitable[Any]]

# Signature of the injected SEL audit sink (GATE B10). Defaults to the real
# ``kiro_crew.sel`` security event log; tests inject a capturing stub. Kept as a
# thin callable so the engine has no hard import of dashboard/security internals
# beyond the audit boundary, and so audit failures can never break a run.
#   audit(event_type, *, run_id, fields: dict) -> None
AuditFn = Callable[..., None]


def _default_audit(event_type: str, *, run_id: str, fields: dict) -> None:
    """Write a workflow audit record to the SEL security event log (B10).

    ``_sel`` is the optional app-layer SEL accessor resolved at module top (gate
    F1); when it's None (standalone engine without the app), this is a no-op.
    """
    if _sel is None:
        return
    try:
        _sel().log_tool_invocation(
            session_key=fields.get("runner", "") or run_id,
            source="workflow",
            tool_name=f"workflow.{event_type}",
            tool_kind="workflow",
            outcome=fields.get("outcome", "ok"),
            request_id=run_id,
            metadata=fields,
        )
    except Exception:  # noqa: BLE001 - audit must never break a run
        pass


def _guarded_audit(audit: AuditFn) -> AuditFn:
    """Wrap any audit sink so a raising sink can never break a run.

    ``_default_audit`` guards itself, but an *injected* sink (tests, alternate
    SEL backends) may raise. Wrapping at assignment makes every call site safe
    without a try/except at each one, so the documented invariant — "a broken
    audit sink must not fail the run" — holds for arbitrary injected sinks too.
    """

    def _audit(event_type: str, *, run_id: str, fields: dict) -> None:
        try:
            audit(event_type, run_id=run_id, fields=fields)
        except Exception:  # noqa: BLE001 - audit must never break a run
            pass

    return _audit


def _result_hash(value: Any) -> str:
    """Stable short hash of a run result for the audit trail (never the raw data)."""
    try:
        blob = json.dumps(value, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001
        try:
            blob = repr(value)
        except ValueError:
            # ``repr`` refuses an int past the interpreter's digit limit.
            blob = repr(json_plain(value))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


@dataclass
class RunResult:
    """Outcome of a workflow run: the script's return value + the full event stream."""

    run_id: str
    ok: bool
    result: Any
    events: list[WorkflowEvent]
    error: Optional[str] = None
    # Per-agent-call results (call_index → result) for resume/restart-subtree.
    # Populated on EVERY terminal path (success, ceiling, cancel, budget, crash),
    # so an interrupted run still hands back finished work even when ``result``
    # stays None.
    agent_results: dict = field(default_factory=dict)
    # call_index → bounded, redacted reason a call failed (see
    # ``describe_agent_error``). Empty for runs where every call succeeded.
    agent_errors: dict = field(default_factory=dict)
    # The script actually executed. Equals the input ``source`` unless the run
    # authored it from an ``intent`` — surfaced so a background run can
    # store the authored script on its handle for rerun/restart.
    source: str = ""
    # Operator-facing terminal error for the registry snapshot / Runs detail.
    # ``error`` stays a stable compatibility sentinel (e.g. "timeout" on a
    # ceiling, which status mapping keys off), while this carries the enriched
    # text — the stalled agent and silence duration — that otherwise lives only
    # on the ``run_failed`` event. A background run forwards THIS to the
    # registry, so the Runs detail and completion summary show the same
    # diagnostics the event stream does. Defaults to ``error`` when unset.
    terminal_error: Optional[str] = None

    def __post_init__(self) -> None:
        if self.terminal_error is None:
            self.terminal_error = self.error


# Signature of the injected authoring step: intent -> {ok, source, errors}.
# Kept as a narrow injected callable (NOT a hard import of the service) so the
# runner stays at the top of the layering and authoring uses the host's model
# plumbing. ``on_progress(msg)`` lets authoring stream human-readable progress.
AuthorFn = Callable[..., Awaitable[dict]]

# Signature of the per-call checkpoint hook:
#   on_agent_result(call_index: int, *, result: Any, ok: bool, error: str,
#                   fingerprint: str) -> None
# Called as soon as EACH agent call settles, so the host can persist it before the
# run ends and an interruption does not lose it. ``fingerprint`` (see
# ``_call_fingerprint``, "" when it has none) lands with the result, so a record
# holding a result also holds what a rerun needs to replay it.
AgentResultFn = Callable[..., None]


class _NoOpContextManager:
    """Lightweight sync context manager that does nothing.

    Returned by ctx.log() and ctx.nudge() so ``with ctx.log(...):`` doesn't crash
    even though those methods have no meaningful enter/exit semantics.
    """

    def __enter__(self) -> "_NoOpContextManager":
        return self

    def __exit__(self, *_: object) -> None:
        return None


class _PhaseContextManager(_NoOpContextManager):
    """Sync context manager returned by ctx.phase() — supports both bare-call and
    ``with ctx.phase("title"):`` patterns that LLMs naturally generate."""


class _RunContext:
    """Concrete ``WorkflowContext`` assembled per run (satisfies the frozen Protocol).

    Wires ``dsl.parallel/pipeline`` + ``Budget`` + ``AgentCounter`` + ``EventStream``.
    The ports native to Kiro Crew (cron/memory/learn/knowledge) are None unless the host
    wired them; ``agent`` delegates to the injected ``agent_fn``.
    """

    def __init__(
        self,
        *,
        run_id: str,
        args: dict,
        now: str,
        owner_dm: str,
        stream: EventStream,
        budget: Budget,
        counter: AgentCounter,
        agent_fn: AgentFn,
        concurrency: Optional[int],
        author: str = "",
        runner: str = "",
        session_key: str = "",
        audit: Optional[AuditFn] = None,
        ports: Optional[dict] = None,
        on_event: Optional[Callable[[WorkflowEvent], None]] = None,
        replay_results: Optional[dict] = None,
        replay_before: int = 0,
        on_agent_result: Optional[AgentResultFn] = None,
        replay_fingerprints: Optional[dict] = None,
        deadline: float = 0.0,
    ) -> None:
        self.args = args
        self.now = now
        self.owner_dm = owner_dm
        self._budget = budget
        # Originating session key (dashboard slot / channel key) for this run.
        # Threaded from start()/run_background() so session-bound native ports
        # (e.g. ``ctx.nudge`` → AutoNudge) know which session to act on. Empty
        # when the run was not launched from a nudge-able session.
        self._session_key = session_key

        # Ports native to Kiro Crew — injected per run; None when the host did
        # not grant/wire them (the frozen contract allows None, like AppContext).
        ports = ports or {}
        self.cron = ports.get("cron")
        self.memory = ports.get("memory")
        self.learn = ports.get("learn")
        self.knowledge = ports.get("knowledge")
        self._nudge_fn = ports.get("nudge")
        self._approve_fn = ports.get("approve")
        self._approve_takes_id = False
        self._approve_takes_timeout = False
        if self._approve_fn is not None:
            try:
                params = inspect.signature(self._approve_fn).parameters
                self._approve_takes_id = "approval_id" in params
                self._approve_takes_timeout = "timeout_secs" in params
            except (TypeError, ValueError):
                pass
        self._send_slack_fn = ports.get("send_slack")
        self._send_message_fn = ports.get("send_message")
        self._open_session_fn = ports.get("open_session")
        self._send_to_session_fn = ports.get("send_to_session")
        self._set_session_mode_fn = ports.get("set_session_mode")

        self._run_id = run_id
        self._approval_count = 0
        self._refused_approvals = 0
        self._approval_cap_logged = False
        self._deadline = deadline
        self._author = author
        self._runner = runner
        self._audit = _guarded_audit(audit or _default_audit)
        self._stream = stream
        self._counter = counter
        self._agent_fn = agent_fn
        self._concurrency = concurrency
        self._current_phase = ""
        self._events: list[WorkflowEvent] = []
        self._on_event = on_event
        # Resume / restart-subtree: cached agent results from a prior run,
        # replayed for call_index < replay_before; calls at/after re-execute live.
        # ``agent_results`` collects THIS run's results for the next resume.
        self._replay_results: dict[int, Any] = replay_results or {}
        self._replay_before = replay_before
        # A replayed call is matched to the prior run's call by fingerprint, not
        # by call_index. Inside ``parallel``/``pipeline`` a replayed call returns
        # without suspending, so the calls of a rerun start in a different order
        # than the prior run's did, and the same index names a different call.
        # The fingerprint includes the call's position in its branch
        # (``_CallScope``), so two branches that make the same call each get
        # their own result back. Every call in a run has its own position, so
        # no two calls of one run share a fingerprint.
        #
        # fingerprint → the prior call index with that fingerprint. Only prior
        # calls before ``replay_before`` that carry a fingerprint are eligible;
        # any other call runs live.
        prior_fingerprints = replay_fingerprints or {}
        self._replay_indices: dict[str, int] = {}
        for prior_index in sorted(k for k in self._replay_results if isinstance(k, int)):
            prior_fp = prior_fingerprints.get(prior_index)
            if prior_index < replay_before and isinstance(prior_fp, str) and prior_fp:
                self._replay_indices.setdefault(prior_fp, prior_index)
        self.agent_results: dict[int, Any] = {}
        # A rerun that replays earlier calls (``replay_before > 0``) cannot tell
        # which sessions the prior run opened or which messages it delivered, so
        # ``open_session`` / ``send_to_session`` are refused for the whole run
        # rather than guessed at. A fresh or edited run (``replay_before == 0``)
        # runs them live.
        self._prefix_rerun = replay_before > 0
        self._root_scope = _CallScope(self, ())
        self._failed_task_logs = 0
        self._refusal_logs = 0
        self._rerun_refusal_logs = 0
        self._budget_watch = BudgetWatch(budget.total, run_id=run_id)
        # call_index → why that call failed (bounded/redacted). Kept alongside
        # agent_results so "no result" is always accompanied by a reason.
        self.agent_errors: dict[int, str] = {}
        # The first step whose turn was stopped from outside (WorkflowStepInterrupted).
        # The step still resolves to None so the script runs on, but a run holding
        # one ends run_failed rather than run_finished.
        self.interrupted_error = ""
        # Per-call durable checkpoint sink (see ``AgentResultFn``).
        self._on_agent_result = on_agent_result
        self._execution_guard: Optional[Callable[[], Awaitable[None]]] = None
        # RUN-GLOBAL agent concurrency. ``parallel``/``pipeline`` each build their
        # OWN semaphore, so they bound one fan-out but not the run: nested or
        # sequentially overlapping combinators could exceed the configured cap, and
        # agent calls made outside any combinator are not bounded by them at all. This
        # semaphore lives on the context, so every ``ctx.agent()`` in the run queues
        # on the same slots. Held only across the model call itself, so no thunk
        # ever holds a slot while waiting for another thunk to release one.
        self._agent_slots: Optional[asyncio.Semaphore] = (
            asyncio.Semaphore(concurrency) if (concurrency and concurrency > 0) else None
        )
        # Agent calls that have started but not settled, keyed by agent_id. The
        # ceiling path reads this to name the calls that were in flight when a run
        # ran out the clock; an entry stays until the call settles (or is dropped
        # when the ceiling cancels the run mid-await, which is exactly what we
        # want to report). Each value carries the call's monotonic start.
        self._in_flight: dict[str, dict] = {}
        # Shared one-element holder of the monotonic stamp of the run's most
        # recent event, so the ceiling can say how long the run had been silent.
        # The runner points this at the same list its lifecycle ``emit`` bumps,
        # so in-script events (recorded here) and lifecycle events share one
        # silence measurement. None until the runner wires it.
        self._last_event_holder: Optional[list] = None

    @property
    def budget(self) -> Budget:
        """The host owns the binding; script aliases cannot replace its accounting."""
        return self._budget

    # --- event sink (shared with the runner) ---
    def _record(self, event: WorkflowEvent) -> None:
        self._events.append(event)
        # Stamp the run's last-activity time: in-script events (phase/log/agent)
        # land here, lifecycle events land through the runner's ``emit``; both
        # update the one holder so the ceiling reads a single run-wide silence.
        if self._last_event_holder is not None:
            self._last_event_holder[0] = time.monotonic()
        # Live fan-out: the registry / WS push consumes events as they happen.
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:  # noqa: BLE001 - a bad subscriber must not break the run
                pass

    # --- agent execution ---
    async def agent(
        self,
        prompt: str,
        *,
        label: Optional[str] = None,
        phase: Optional[str] = None,
        schema: Optional[dict] = None,
        model: Optional[str] = None,
        agent: Optional[str] = None,
        effort: Optional[str] = None,
        cwd: Optional[str] = None,
        session: Optional[str] = None,
        nudge: Optional[dict] = None,
        backend: Optional[str] = None,
        memory: bool = False,
    ) -> Any:
        # B6 cap + A4 ceiling are checked BEFORE the call so a script cannot run
        # past either limit. would_exceed lets us stop at the boundary cleanly.
        # Taken before the first await, so calls that start together in one
        # branch keep their start order.
        position = self._call_position()
        # The phase is read before the first await as well: a call belongs to the
        # phase current when it starts, not to one a sibling branch sets meanwhile.
        use_phase = phase or self._current_phase
        # The ordinal of the phase this call runs in; 0 when it names a phase of its
        # own (``phase=``) or runs before any ``ctx.phase``.
        phase_index = (
            self._stream.phase_index
            if self._current_phase and use_phase == self._current_phase
            else 0
        )
        guard = getattr(self, "_execution_guard", None)
        if guard is not None:
            await guard()
        self._counter.increment()
        if self.budget.would_exceed():
            raise BudgetExceeded("budget exhausted before agent call")

        call_index = self._counter.count - 1
        agent_id = f"a{call_index}"
        # str(): a script can pass a non-string prompt (a dict row, a number); the
        # label is display-only, and the call's own try records what agent_fn does.
        # json_plain: a script's label can be any value; the ceiling text and the
        # refusal log build its text, which Python refuses for a very large int.
        call_label = json_plain(label or _fallback_label(str(prompt)))
        self._record(
            self._stream.agent_started(
                self.now,
                agent_id=agent_id,
                label=call_label,
                phase=use_phase,
                call_index=call_index,
                phase_index=phase_index,
            )
        )
        # Mark this call in flight so the ceiling can name it if the run runs out
        # the clock before the call settles. Dropped once it settles below.
        self._in_flight[agent_id] = {
            "agent_id": agent_id,
            "label": call_label,
            "started_mono": time.monotonic(),
        }
        opts: dict[str, Any] = {
            "label": label,
            "phase": use_phase,
            "schema": schema,
            "model": model,
            "agent": agent,
            "effort": effort,
            "cwd": cwd,
            "session": session,
            "nudge": nudge,
        }
        # Only when named, so a call that names no backend keeps its fingerprint.
        if backend:
            opts["backend"] = backend
        # Same rule for memory: only an asking call names it.
        if memory is True:
            opts["memory"] = True
        fingerprint = _call_fingerprint(prompt, opts, position)
        replay_index = self._replay_indices.pop(fingerprint, None) if fingerprint else None
        # The executor reports each tool call the step starts through
        # ``_on_progress`` and hands every event to the call's ``_transcript``
        # (the run page's read-only step view), settled with the call. Added
        # after the fingerprint, so a replay still matches; a replayed call reports
        # and keeps none.
        report_progress, stop_progress = self._progress_reporter(agent_id)
        transcript = StepTranscript(
            self._run_id, agent_id, lambda t: _redact_then_cut(t, PROGRESS_MAX_TOOL_CHARS)
        )
        opts = {
            **opts,
            "_on_progress": report_progress,
            "_transcript": transcript,
            # A line about the step's session (``subagent_backend_guards.say_once``),
            # kept in the run's log when its chat has no tab to show it.
            "_on_notice": lambda t: self._record(self._stream.log(self.now, message=t)),
        }
        error = ""
        # A live call is one turn under its phase in the run's trace; a replayed one
        # streams nothing, so it emits nothing. Named by the script's own label or
        # the call id: the fallback label is prompt text and never reaches a span.
        trace_root = (
            None
            if replay_index is not None
            else trace_workflows.bind_agent(
                self._run_id, agent_id, label or agent_id, use_phase, phase_index
            )
        )
        try:
            if replay_index is not None:
                # Resume: replay the prior run's result for this same call (same
                # position in the same branch, same prompt and options: the
                # fingerprint) instead of re-calling the model.
                result = self._replay_results[replay_index]
                ok = result is not None
                if not ok:
                    error = "replayed a call that had already failed in the prior run"
            elif schema is not None:
                # Structured output (C1–C3): re-ask until the model yields
                # schema-valid JSON, or None after bounded retries. The producer
                # is the same injected agent_fn (so prod/stub both flow through).
                # Its text is what the schema validates, so a person-only directive
                # refused in a turn that returns reaches the run's stream through
                # ``_on_refusal`` instead (``agent_exec.step_text``). Added after
                # the fingerprint, so a replay still matches.
                step_opts = {
                    **opts,
                    "_on_refusal": lambda t: self._log_refusal(agent_id, call_label, t),
                }

                async def _produce(p: str) -> str:
                    out = await self._agent_fn(p, step_opts)
                    text = out if isinstance(out, str) else json.dumps(out)
                    # Each re-ask is its own model turn: meter the prompt it sent.
                    self._note_spend(p, text)
                    return text

                async with _optional_slot(self._agent_slots):
                    result = await run_with_schema(_produce, prompt, schema)
                ok = result is not None
                if not ok:
                    # Distinguishing this from an exception matters: it means the
                    # model answered but never matched the schema, which is a
                    # prompt/schema problem, not an infrastructure one.
                    error = "no schema-valid result after bounded re-asks"
            else:
                async with _optional_slot(self._agent_slots):
                    result = await self._agent_fn(prompt, opts)
                ok = result is not None
                if not ok:
                    error = "agent returned no result"
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - captured per call
            result, ok = None, False
            error = describe_agent_error(exc)
            if isinstance(exc, WorkflowStepInterrupted) and not self.interrupted_error:
                self.interrupted_error = error
        finally:
            transcript.settle()
            stop_progress()
            trace_workflows.release_agent(trace_root)
        # Settled: drop it from the in-flight set (only calls still running when
        # the ceiling fires should appear in the ceiling error).
        self._in_flight.pop(agent_id, None)
        # Record this call's result so a future resume can replay the prefix.
        self.agent_results[call_index] = result
        if error:
            self.agent_errors[call_index] = error
        if replay_index is None and schema is None:
            self._note_spend(prompt, result)  # a schema call metered each turn above
        # Checkpoint: hand the settled call to the host NOW so a later ceiling /
        # cancel / crash cannot discard work already paid for. The host records it
        # in memory; it reaches DISK on the record's existing write cadence, not
        # synchronously here (see RunRegistry.record_agent_result for why).
        # Best-effort — a failing sink never breaks a run.
        if self._on_agent_result is not None:
            try:
                self._on_agent_result(
                    call_index, result=result, ok=ok, error=error, fingerprint=fingerprint
                )
            except Exception:  # noqa: BLE001 - checkpointing must not break a run
                pass
        self._record(
            self._stream.agent_finished(
                self.now,
                agent_id=agent_id,
                result_summary=("" if result is None else str(result)[:120]),
                ok=ok,
                error=error,
            )
        )
        # B10: audit each agent call (author/runner/args carried at run level).
        self._audit(
            "agent_call",
            run_id=self._run_id,
            fields={
                "author": self._author,
                "runner": self._runner,
                "agent_id": agent_id,
                "call_index": call_index,
                "outcome": "ok" if ok else "failed",
                "has_schema": schema is not None,
                "error": error,
            },
        )
        # The script gets its own copy: editing a result in place must not change the
        # value stored for this call, which a rerun replays and a prior run still holds.
        try:
            return copy.deepcopy(result)
        except Exception:  # noqa: BLE001 - a result that cannot be copied is returned as is
            return result

    # --- scheduling (delegate to the dsl combinators with the run's cap) ---
    # Each combinator bounds ITS OWN fan-out (which also covers non-agent thunks);
    # ``agent()`` additionally holds a run-global slot. Both are needed: the
    # combinator limit preserves per-fan-out shape, the global slot is what stops
    # overlapping combinators from exceeding the cap in aggregate.
    async def parallel(self, thunks: list) -> list:
        group = self._call_position()

        def in_branch(index: int, thunk: Any) -> Callable[[], Awaitable[Any]]:
            async def run() -> Any:
                token = _CALL_SCOPE.set(_CallScope(self, group + (index,)))
                try:
                    return await _maybe_await(thunk if inspect.isawaitable(thunk) else thunk())
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    self._log_failed_task("parallel task", index, exc)
                    raise
                finally:
                    _CALL_SCOPE.reset(token)

            return run

        branches = [in_branch(i, t) for i, t in enumerate(thunks)]
        return await _parallel(branches, limit=self._concurrency)

    async def pipeline(self, items: list, *stages: Callable) -> list:
        group = self._call_position()
        # One scope per item, shared by its stages: an item's stages run one
        # after another, so its calls keep one ordinal sequence.
        chains: dict[int, _CallScope] = {}

        def in_chain(stage: Callable) -> Callable[[Any, Any, int], Awaitable[Any]]:
            async def run(prev: Any, item: Any, index: int) -> Any:
                chain = chains.setdefault(index, _CallScope(self, group + (index,)))
                token = _CALL_SCOPE.set(chain)
                try:
                    return await _call_stage(stage, prev, item, index)
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    self._log_failed_task("pipeline item", index, exc)
                    raise
                finally:
                    _CALL_SCOPE.reset(token)

            return run

        return await _pipeline(items, *[in_chain(s) for s in stages], limit=self._concurrency)

    # Failed-task log events per run, and refused-directive ones (counted apart):
    # enough to explain them, few enough that a pipeline over thousands of bad
    # items cannot flood the event stream and the checkpoints that re-serialize it.
    _FAILED_TASK_LOG_LIMIT = 20

    def _note_spend(self, prompt: Any, result: Any) -> None:
        warning = self._budget_watch.add(prompt, result)
        if warning:
            self._record(self._stream.log(self.now, message=warning))

    def _log_failed_task(self, where: str, index: int, exc: Exception) -> None:
        # The combinator resolves the task to None (A5); this event is the only
        # record of why, so a run of all-None results can be explained.
        self._failed_task_logs += 1
        if self._failed_task_logs > self._FAILED_TASK_LOG_LIMIT:
            return
        message = f"{where} {index} failed: {describe_agent_error(exc)}"
        if self._failed_task_logs == self._FAILED_TASK_LOG_LIMIT:
            message += " (further failed tasks in this run are not logged)"
        self._record(self._stream.log(self.now, message=message))

    def _progress_reporter(self, agent_id: str) -> tuple[Callable[..., None], Callable[[], None]]:
        """``(report, stop)`` for one live call's ``agent_progress`` events.

        ``report(title)`` is called with each tool call the step starts. The first
        is sent at once; a later one waits until :data:`PROGRESS_EVERY_SECS` have
        passed since the last event, on a timer, so the newest call is shown even
        when the step then hangs in it. ``report(title, new_call=False)`` renames
        the newest call (a refined title) through the same wait, and changes
        nothing when the title is the one already held. ``stop()`` cancels a
        pending send when the call settles, so no progress follows its
        ``agent_finished``.
        """
        started = time.monotonic()
        turns = 0
        tool = ""
        sent_at: Optional[float] = None
        timer: Optional[asyncio.TimerHandle] = None

        def send() -> None:
            nonlocal sent_at, timer
            timer = None
            sent_at = time.monotonic()
            self._record(
                self._stream.agent_progress(
                    self.now,
                    agent_id=agent_id,
                    turns=turns,
                    last_tool=tool,
                    elapsed_s=round(sent_at - started, 1),
                )
            )

        def report(title: str, new_call: bool = True) -> None:
            nonlocal turns, tool, timer
            shown = _redact_then_cut(str(title), PROGRESS_MAX_TOOL_CHARS)
            if new_call:
                turns += 1
            elif shown == tool:
                return
            tool = shown
            if timer is not None:
                return  # the pending send carries this call
            wait = 0.0
            if sent_at is not None:
                # Capped: on a clock that did not tick since the send, the sum rounds past it.
                wait = min(sent_at + PROGRESS_EVERY_SECS - time.monotonic(), PROGRESS_EVERY_SECS)
            if wait <= 0:
                send()
            else:
                timer = asyncio.get_running_loop().call_later(wait, send)

        def stop() -> None:
            if timer is not None:
                timer.cancel()

        return report, stop

    def _log_refusal(self, agent_id: str, label: str, refusal: str) -> None:
        # A ``schema=`` step's refused person-only directive; the SEL row the
        # refusal wrote records every one, past the cap too. The label and the
        # session key the refusal names are script-supplied, so each is bounded.
        self._refusal_logs += 1
        if self._refusal_logs > self._FAILED_TASK_LOG_LIMIT:
            return
        shown = _redact_then_cut(str(label), CEILING_MAX_LABEL_CHARS)
        message = f'agent {agent_id} "{shown}": {_redact_then_cut(refusal, MAX_AGENT_ERROR_CHARS)}'
        if self._refusal_logs == self._FAILED_TASK_LOG_LIMIT:
            message += " (further refusals in this run are not logged)"
        self._record(self._stream.log(self.now, message=message))

    def _scope(self) -> _CallScope:
        """The scope of the branch this task runs in, or the run's root scope."""
        scope = _CALL_SCOPE.get()
        return scope if scope is not None and scope.owner is self else self._root_scope

    def _call_position(self) -> tuple:
        """Take the next position in the current scope (see :class:`_CallScope`)."""
        scope = self._scope()
        return scope.path + (scope.take(),)

    async def workflow(self, name: str, args: Optional[dict] = None) -> Any:
        # Contract-only. ``workflow`` is not in CORE_CTX_SURFACE and no shipped host
        # wires a ``workflow`` port, so the pre-exec surface check rejects a script
        # that names it in the entrypoint. This stays reachable through the gap that
        # check leaves open on purpose: a helper handed the real ctx is not scanned.
        raise NotImplementedError("nested ctx.workflow() is not implemented")

    # --- progress / UI ---
    def phase(self, title: str) -> "_PhaseContextManager":
        """Set the current phase and emit a phase_started event.

        Returns a stateless context manager so BOTH calling styles work:
          ctx.phase("read")           # bare call — original pattern
          with ctx.phase("read"):     # context-manager — purely cosmetic grouping
              ...

        The CM is stateless: __exit__ does NOT end the phase or restore the
        previous one.  The phase persists until the next ctx.phase() call.
        """
        self._current_phase = title
        self._record(self._stream.phase_started(self.now, title=title))
        return _PhaseContextManager()

    def log(self, message: str) -> "_NoOpContextManager":
        """Log a message to the event stream.

        Returns a no-op context manager so ``with ctx.log(...):`` doesn't crash,
        even though ``ctx.log("x")`` bare-call is the intended pattern.
        """
        self._record(self._stream.log(self.now, message=message))
        return _NoOpContextManager()

    # --- ports native to Kiro Crew: delegate to injected port fns; clear error if a
    #     workflow uses a primitive the host did not wire/permit for this run. ---
    def nudge(self, *, idle_secs: int, message: str, max_cycles: int = 0) -> "_NoOpContextManager":
        if self._nudge_fn is None:
            raise RuntimeError("ctx.nudge is not available for this run (no nudge port wired)")

        def _notify(msg: str) -> None:
            # Surface arm/skip/deny outcomes in the run's event stream so the
            # Workflows UI shows what happened (never a silent no-op). Late
            # events (arm resolves after the run ends) are best-effort.
            try:
                self._record(self._stream.log(self.now, message=msg))
            except Exception:  # noqa: BLE001 - visibility must never break the run
                pass

        # The port is session-agnostic (shared across runs); pass THIS run's
        # originating session key so it arms a nudge loop on the right session.
        self._nudge_fn(
            session_key=self._session_key,
            idle_secs=idle_secs,
            message=message,
            max_cycles=max_cycles,
            notify=_notify,
        )
        return _NoOpContextManager()

    async def approve(self, prompt: str) -> bool:
        if self._approve_fn is None:
            raise RuntimeError("ctx.approve is not available for this run (no approve port wired)")
        self._approval_count += 1
        approval_id = f"wf:{self._run_id}:approval:{self._approval_count}"
        shown = _redact_then_cut(str(prompt), 4000)
        if self._refused_approvals < self._FAILED_TASK_LOG_LIMIT:
            recorded_request = True
            self._record(
                self._stream.approval_requested(self.now, prompt=shown, approval_id=approval_id)
            )
        else:
            recorded_request = False
            if (
                self._refused_approvals >= self._FAILED_TASK_LOG_LIMIT
                and not self._approval_cap_logged
            ):
                self._approval_cap_logged = True
                self._record(
                    self._stream.log(
                        self.now,
                        message="further refused approval requests in this run are not recorded",
                    )
                )
        kwargs: dict[str, Any] = {}
        if self._approve_takes_id:
            kwargs["approval_id"] = approval_id
        if self._approve_takes_timeout:
            # Leave a few seconds for the script to observe False before the
            # run's own wall-clock ceiling would cancel it.
            kwargs["timeout_secs"] = max(1, int(self._deadline - time.monotonic()) - 5)
        approved = (
            await self._approve_fn(shown, **kwargs) if kwargs else await self._approve_fn(shown)
        )
        if approved:
            if not recorded_request:
                # The call was admitted after the refusal cap. Its card is
                # already posted, so record the event it belongs to now.
                self._record(
                    self._stream.approval_requested(self.now, prompt=shown, approval_id=approval_id)
                )
            self._refused_approvals = 0
            return True
        self._refused_approvals += 1
        # A refused port can answer before its first await. A script imports
        # nothing, so a retry loop suspends only here: leave one loop turn so
        # Cancel, the wall-clock ceiling, and other chats can run.
        await asyncio.sleep(0)
        return False

    async def send_slack(self, target: str, text: str) -> None:
        if self._send_slack_fn is None:
            raise RuntimeError("ctx.send_slack is not available for this run (no slack port wired)")
        await self._send_slack_fn(target, text)

    async def send_message(self, channel: str, text: str) -> None:
        if self._send_message_fn is None:
            raise RuntimeError("ctx.send_message is not available (no message port wired)")
        await self._send_message_fn(channel, text)

    # --- dashboard sessions. The ports act AS the run's launching session
    #     (``_session_key``); the host decides every refusal, including a run that
    #     has no launching session. ---
    async def open_session(
        self, name: str = "", *, folder_id: str = "", agent: str = "", model: str = ""
    ) -> str:
        if self._open_session_fn is None:
            raise RuntimeError("ctx.open_session is not available for this run (no session port)")
        await self._refuse_on_prefix_rerun("open_session")
        guard = getattr(self, "_execution_guard", None)
        if guard is not None:
            await guard()
        # A session is an agent the run starts, so it spends the same lifetime cap
        # and stops at the same budget ceiling an ``agent()`` call does.
        self._counter.increment()
        if self.budget.would_exceed():
            raise BudgetExceeded("budget exhausted before open_session")
        return await self._open_session_fn(
            caller_session_key=self._session_key,
            name=name,
            folder_id=folder_id,
            agent=agent,
            model=model,
        )

    async def _refuse_on_prefix_rerun(self, verb: str) -> None:
        if not self._prefix_rerun:
            return
        message = (
            f"ctx.{verb} is refused on a rerun that replays earlier calls: the prior "
            "run's sessions and messages cannot be replayed safely. Rerun from call 0 "
            "or edit the script."
        )
        # A script imports nothing, so a retry loop around this call suspends only
        # inside it: the log lines are capped like the failed-task lines, and the
        # refusal leaves after one loop turn, so such a loop can neither flood the
        # event stream nor keep Cancel and the wall-clock ceiling from running.
        self._rerun_refusal_logs += 1
        if self._rerun_refusal_logs <= self._FAILED_TASK_LOG_LIMIT:
            line = message
            if self._rerun_refusal_logs == self._FAILED_TASK_LOG_LIMIT:
                line += " (further refusals in this run are not logged)"
            self._record(self._stream.log(self.now, message=line))
        await asyncio.sleep(0)
        raise RuntimeError(message)

    async def send_to_session(self, slot: str, message: str) -> dict:
        if self._send_to_session_fn is None:
            raise RuntimeError(
                "ctx.send_to_session is not available for this run (no session port)"
            )
        await self._refuse_on_prefix_rerun("send_to_session")
        guard = getattr(self, "_execution_guard", None)
        if guard is not None:
            await guard()
        # Each send starts (or queues) a turn, so it spends the same lifetime cap
        # and stops at the same budget ceiling an ``agent()`` call does.
        self._counter.increment()
        if self.budget.would_exceed():
            raise BudgetExceeded("budget exhausted before send_to_session")
        return await self._send_to_session_fn(
            caller_session_key=self._session_key, slot=slot, message=message
        )

    async def set_session_mode(self, slot: str, mode: str) -> dict:
        if self._set_session_mode_fn is None:
            raise RuntimeError(
                "ctx.set_session_mode is not available for this run (no session port)"
            )
        try:
            return await self._set_session_mode_fn(
                caller_session_key=self._session_key, slot=slot, mode=mode
            )
        except Exception:
            # The port can refuse before its first await, and a script imports
            # nothing, so a retry loop suspends only here: the refusal waits one turn.
            await asyncio.sleep(0)
            raise


class WorkflowRunner:
    """Validates, executes, and streams events for one workflow script.

    ``agent_fn`` is the injected agent executor (stub in tests). ``timeout_secs``
    is the B5 wall-clock ceiling — a runaway backstop, not a data-loss event: every
    terminal path returns the agent results collected so far. ``concurrency`` bounds
    agent calls RUN-GLOBALLY (and each ``parallel``/``pipeline`` fan-out); the
    dashboard passes its fixed workflow cap in prod, a test ``None`` for no limit.
    """

    def __init__(
        self,
        *,
        agent_fn: AgentFn,
        timeout_secs: int = DEFAULT_RUN_TIMEOUT_SECS,
        max_agents_per_run: int = DEFAULT_MAX_AGENTS_PER_RUN,
        concurrency: Optional[int] = None,
        audit: Optional[AuditFn] = None,
        ports: Optional[dict] = None,
        on_complete: Optional[Callable[[], Awaitable[None]]] = None,
        pre_terminal: Optional[Callable[[], Awaitable[None]]] = None,
        execution_guard: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        self._agent_fn = agent_fn
        self._timeout_secs = timeout_secs
        self._max_agents = max_agents_per_run
        self._concurrency = concurrency
        # B10 audit sink (default = real SEL) + native ports (default = none wired).
        self._audit = _guarded_audit(audit or _default_audit)
        self._ports = ports or {}
        # Optional async teardown fired once when a background run reaches its
        # terminal state (success/fail/cancel). Shuts down a per-run warm
        # session pool (agent_pool) so its warm sessions are released exactly when
        # the run ends. Best-effort — a teardown failure never changes the outcome.
        self._on_complete = on_complete
        # Optional async hook awaited BEFORE each terminal event is emitted, so
        # session-bound side effects (e.g. in-flight ctx.nudge arms) can land
        # their outcome logs inside the event stream's contract (terminal last).
        self._pre_terminal = pre_terminal
        self._execution_guard = execution_guard

    async def run(
        self,
        source: str,
        *,
        run_id: str,
        session_key: str = "",
        on_event: Optional[Callable[[WorkflowEvent], None]] = None,
        **kwargs: Any,
    ) -> RunResult:
        """Execute a workflow script end-to-end; the arguments are :meth:`_run`'s.

        While tracing is on the run is one trace (``tracing/workflows.py``): its root
        is opened here, around everything the run does, and records how it ended.
        """
        name = ""
        if trace_provider.peek() is not None and source:
            vr = validate(source)
            name = str((vr.meta or {}).get("name", "")) if vr.ok else ""
        with trace_workflows.run_root(run_id, name, session_key) as surface:
            res = await self._run(
                source,
                run_id=run_id,
                session_key=session_key,
                on_event=trace_workflows.observe(run_id, on_event),
                **kwargs,
            )
            if not res.ok:
                surface.status = (
                    trace_surfaces.STATUS_CANCELLED
                    if res.error == "cancelled"
                    else trace_surfaces.STATUS_FAILED
                )
            return res

    async def _run(
        self,
        source: str,
        *,
        run_id: str,
        now: str,
        args: Optional[dict] = None,
        owner_dm: str = "",
        session_key: str = "",
        budget_total: Optional[int] = None,
        script_hash: str = "",
        author: str = "",
        on_event: Optional[Callable[[WorkflowEvent], None]] = None,
        replay_results: Optional[dict] = None,
        replay_before: int = 0,
        intent: str = "",
        author_fn: Optional[AuthorFn] = None,
        on_source: Optional[Callable[[str], None]] = None,
        on_agent_result: Optional[AgentResultFn] = None,
        replay_fingerprints: Optional[dict] = None,
    ) -> RunResult:
        """Execute a workflow script end-to-end, returning result + event stream.

        ``on_event`` is fired for every event as it is produced — lifecycle
        (run_started/finished/…) AND in-script (phase/log/agent) — so a background
        registry / WS push can monitor the run live. It must never raise.

        ``replay_results`` + ``replay_before`` drive resume / restart-subtree:
        agent calls with ``call_index < replay_before`` reuse the cached prior
        result instead of re-calling the model; calls at/after re-execute live.

        ``intent`` + ``author_fn`` author the script *inside the run* when no
        ``source`` is given: authoring becomes a visible "Authoring" phase whose
        progress streams to ``on_event`` (sidebar + chat) — so ``workflow_run`` can
        return a run_id instantly instead of blocking on a slow synchronous author.
        """
        args = args or {}
        # B5: the run's ONE wall-clock deadline, taken before authoring so the
        # in-run author step and the script share the ceiling.
        deadline = time.monotonic() + self._timeout_secs
        stream = EventStream(run_id, clock=host_now_iso)
        events: list[WorkflowEvent] = []
        # Monotonic time of the run's most recent event. The ceiling reports how
        # long the run had been silent as ``now - last_event``. Seeded at run
        # start so a run that emits nothing still has a floor. Lifecycle events
        # bump it here; in-script events bump it via ``ctx._last_event_holder``.
        last_event_mono = [time.monotonic()]

        def emit(ev: WorkflowEvent) -> WorkflowEvent:
            """Append a lifecycle event AND fan it out to the live subscriber."""
            events.append(ev)
            last_event_mono[0] = time.monotonic()
            if on_event is not None:
                try:
                    on_event(ev)
                except Exception:  # noqa: BLE001 - subscriber must not break the run
                    pass
            return ev

        def ceiling_silence() -> dict:
            """The ceiling-only ``run_failed`` fields for the authoring path: no
            ctx.agent call exists yet, so ``in_flight`` is empty; ``last_event_s_ago``
            still reports how long the run had been silent."""
            return {
                "in_flight": [],
                "last_event_s_ago": round(time.monotonic() - last_event_mono[0], 1),
            }

        # B10: record run start (author/runner/args) up front, before any exec.
        self._audit(
            "run_started",
            run_id=run_id,
            fields={
                "author": author,
                "runner": owner_dm or run_id,
                "arg_keys": sorted(args.keys()),
                "script_hash": script_hash,
                "outcome": "started",
            },
        )
        # Beside the audit, and for the same reason: this is the one place every
        # run passes before executing anything, foreground or background
        # (``run_background`` drives this method). ``authored`` marks a run whose
        # script this run writes from an intent; ``replay`` marks a
        # restart-subtree that reuses cached agent results.
        emit_counter(
            WORKFLOW_RUNS,
            {
                "authored": bool(intent and not source),
                "replay": bool(replay_results and replay_before > 0),
            },
        )
        record_feature("workflow_run")

        # 0. Author-in-run: if we were handed an intent and no source, turn
        # the intent into a validated script HERE, as a visible "Authoring" phase.
        # This is why workflow_run(intent=…) can return a run_id instantly: the slow
        # model call(s) happen in the background run, streaming progress, not behind
        # a 30s synchronous HTTP author. We emit run_started first so the run shows
        # up live the instant it is scheduled.
        if not source and intent and author_fn is not None:
            emit(
                stream.run_started(
                    now, name="", args=args, script_hash=script_hash, budget_total=budget_total
                )
            )
            emit(stream.phase_started(now, title="Authoring"))
            emit(stream.log(now, message="Authoring workflow from your request…"))

            def _auth_progress(msg: str) -> None:
                emit(stream.log(now, message=msg))

            async def _author() -> Any:
                # Bound here, in the task that streams the author's turns: a root
                # bound by this task would be refused there, and the turns would
                # root unrelated traces.
                call = trace_workflows.bind_agent(
                    run_id, "author", "author", "Authoring", stream.phase_index
                )
                try:
                    return await author_fn(intent, on_progress=_auth_progress)
                finally:
                    trace_workflows.release_agent(call)

            # Authoring runs under the run's deadline with the same guard and the
            # same cancellation handling the script gets in _exec_validated: a
            # hung author ends at the ceiling, and a caller cancel is answered
            # with a result instead of escaping run().
            author_task: Optional["asyncio.Future[Any]"] = None
            try:
                author_task = asyncio.ensure_future(_author())
                done, _pending = await asyncio.wait(
                    {author_task}, timeout=max(0.0, deadline - time.monotonic())
                )
                if author_task not in done:
                    # Snapshot the silence BEFORE cancelling: draining the author's
                    # cleanup can emit a log (via on_progress) that bumps the
                    # last-event stamp, so a post-cleanup snapshot would read
                    # "no event for 0.0s". Capture at the ceiling, then clean up.
                    silence = ceiling_silence()
                    author_task.cancel()
                    await _drain_cleanup(author_task)
                    ceiling_text = _ceiling_error_text(
                        f"run exceeded {self._timeout_secs}s",
                        silence["in_flight"],
                        silence["last_event_s_ago"],
                    )
                    emit(stream.run_failed(now, error=ceiling_text, where="ceiling"))
                    return RunResult(
                        run_id,
                        ok=False,
                        result=None,
                        events=events,
                        error="timeout",
                        terminal_error=ceiling_text,
                    )
                authored = author_task.result()
            except asyncio.CancelledError:
                if author_task is not None:
                    if not author_task.done():
                        author_task.cancel()
                    await _drain_cleanup(author_task)
                emit(stream.run_cancelled(now, reason="cancelled"))
                return RunResult(run_id, ok=False, result=None, events=events, error="cancelled")
            except Exception as exc:  # noqa: BLE001 - authoring failure → failed run
                shown = describe_run_error(exc)
                emit(stream.run_failed(now, error=f"authoring error: {shown}", where="author"))
                return RunResult(
                    run_id, ok=False, result=None, events=events, error=f"authoring: {shown}"
                )
            if not authored.get("ok"):
                errs = "; ".join(authored.get("errors", []) or ["could not author a valid script"])
                emit(stream.log(now, message=f"Authoring failed: {errs}"))
                emit(stream.run_failed(now, error=errs, where="author"))
                return RunResult(run_id, ok=False, result=None, events=events, error=errs)
            source = authored.get("source", "")
            # Publish the authored script to the handle NOW (mid-run), so "View
            # source" works while the run is still executing — not only after it
            # finishes. Best-effort; a bad subscriber must not break the run.
            if on_source is not None and source:
                try:
                    on_source(source)
                except Exception:  # noqa: BLE001
                    pass
            emit(stream.log(now, message="Workflow authored — starting execution."))
            # Authored source is validated by the author step; defend anyway and
            # run_started was already emitted, so go straight to exec.
            vr = validate(source)
            if not vr.ok:
                emit(stream.run_failed(now, error="; ".join(vr.errors), where="validate"))
                return RunResult(
                    run_id,
                    ok=False,
                    result=None,
                    events=events,
                    error="; ".join(vr.errors),
                    source=source,
                )
            return await self._exec_validated(
                source,
                deadline=deadline,
                run_id=run_id,
                now=now,
                args=args,
                owner_dm=owner_dm,
                session_key=session_key,
                budget_total=budget_total,
                author=author,
                on_event=on_event,
                replay_results=replay_results,
                replay_before=replay_before,
                stream=stream,
                events=events,
                emit=emit,
                last_event_mono=last_event_mono,
                on_agent_result=on_agent_result,
                replay_fingerprints=replay_fingerprints,
            )

        # 1. Validate (B-group static). A bad script fails before any exec.
        vr = validate(source)
        if not vr.ok:
            emit(
                stream.run_started(
                    now, name="", args=args, script_hash=script_hash, budget_total=budget_total
                )
            )
            emit(stream.run_failed(now, error="; ".join(vr.errors), where="validate"))
            return RunResult(
                run_id, ok=False, result=None, events=events, error="; ".join(vr.errors)
            )

        name = (vr.meta or {}).get("name", "")
        emit(
            stream.run_started(
                now, name=name, args=args, script_hash=script_hash, budget_total=budget_total
            )
        )
        return await self._exec_validated(
            source,
            deadline=deadline,
            run_id=run_id,
            now=now,
            args=args,
            owner_dm=owner_dm,
            session_key=session_key,
            budget_total=budget_total,
            author=author,
            on_event=on_event,
            replay_results=replay_results,
            replay_before=replay_before,
            stream=stream,
            events=events,
            emit=emit,
            last_event_mono=last_event_mono,
            on_agent_result=on_agent_result,
            replay_fingerprints=replay_fingerprints,
        )

    async def _exec_validated(
        self,
        source: str,
        *,
        deadline: float,
        run_id: str,
        now: str,
        args: dict,
        owner_dm: str,
        session_key: str,
        budget_total: Optional[int],
        author: str,
        on_event: Optional[Callable[[WorkflowEvent], None]],
        replay_results: Optional[dict],
        replay_before: int,
        stream: EventStream,
        events: list[WorkflowEvent],
        emit: Callable[[WorkflowEvent], WorkflowEvent],
        last_event_mono: list,
        on_agent_result: Optional[AgentResultFn] = None,
        replay_fingerprints: Optional[dict] = None,
    ) -> RunResult:
        """Build the run context, exec the (already validated) script under the
        wall-clock guard, and emit the terminal event. Shared by the source-given
        and the author-in-run paths; assumes ``run_started`` was already emitted.
        *deadline* is the run's ``time.monotonic()`` deadline, taken when
        :meth:`run` starts, so the script gets only what authoring left of it.
        *last_event_mono* is the run's shared one-element last-event stamp (the
        same list :meth:`run`'s ``emit`` bumps), read by the ceiling to report
        how long the run had been silent.
        """
        # Defense-in-depth: re-validate before exec so a future refactor that
        # bypasses the caller's validate() step cannot reach exec unchecked.
        # This is cheap (AST parse, no I/O) and provides the hard invariant
        # that CodeQL/Semgrep look for at the exec site.
        vr = validate(source)
        if not vr.ok:
            emit(stream.run_failed(now, error="; ".join(vr.errors), where="validate"))
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error="; ".join(vr.errors),
                source=source,
            )

        # Host-aware ctx-surface enforcement: reject scripts referencing
        # primitives THIS host did not wire, before exec — closing the
        # advertised-but-unwired class at the enforcement layer (a hand-written
        # or rerun script would otherwise pass static validation and die
        # mid-run with ``RuntimeError("... no ... port wired")``).
        available = CORE_CTX_SURFACE | {n for n, f in self._ports.items() if f is not None}
        surface_errors = check_ctx_surface(source, available)
        if surface_errors:
            emit(stream.run_failed(now, error="; ".join(surface_errors), where="validate"))
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error="; ".join(surface_errors),
                source=source,
            )

        # 2. Build the run context + restricted exec namespace.
        ctx = _RunContext(
            run_id=run_id,
            # The script's own copy: it may edit ``ctx.args`` as scratch state, and
            # the run record, its ``run_started`` event and a rerun keep the args
            # the run was launched with.
            args=copy.deepcopy(args),
            now=now,
            owner_dm=owner_dm,
            stream=stream,
            budget=Budget(total=budget_total),
            counter=AgentCounter(self._max_agents),
            agent_fn=self._agent_fn,
            concurrency=self._concurrency,
            author=author,
            runner=owner_dm or run_id,
            session_key=session_key,
            audit=self._audit,
            ports=self._ports,
            on_event=on_event,
            replay_results=replay_results,
            replay_before=replay_before,
            on_agent_result=on_agent_result,
            replay_fingerprints=replay_fingerprints,
            deadline=deadline,
        )
        ctx._execution_guard = self._execution_guard
        ctx._events = events  # share the sink so phase/log/agent events land in order
        # Share the one last-event stamp so in-script events count as activity
        # toward the ceiling's silence measurement.
        ctx._last_event_holder = last_event_mono

        def ceiling_silence() -> dict:
            """The ceiling-only ``run_failed`` fields: the agent calls still in
            flight (naming the stalled call) and how long the run had been silent.
            An empty ``in_flight`` tells a script stuck in its own code apart from
            a silent agent."""
            now_mono = time.monotonic()
            in_flight = [
                {
                    "agent_id": info["agent_id"],
                    "label": info["label"],
                    "started_s_ago": round(now_mono - info["started_mono"], 1),
                }
                for info in ctx._in_flight.values()
            ]
            return {
                "in_flight": in_flight,
                "last_event_s_ago": round(now_mono - last_event_mono[0], 1),
            }

        safe_globals = build_safe_globals(ctx)

        async def _pre_terminal() -> bool:
            """Drain session-bound side effects (ctx.nudge arms) BEFORE the
            terminal event: the event-stream contract says terminal events are
            last, so outcome logs must precede run_finished/failed/cancelled.
            Best-effort — teardown must never mask the run outcome."""
            if self._pre_terminal is not None:
                try:
                    return await _drain_cleanup(asyncio.ensure_future(self._pre_terminal()))
                except Exception:  # noqa: BLE001
                    pass
            return False

        # 3. Execute the statically validated module in the B7 restricted namespace,
        # then await it under a wall clock. This is the engine's sole execution boundary.
        started = time.monotonic()
        task: Optional["asyncio.Task[Any]"] = None
        try:
            if self._execution_guard is not None:
                await self._execution_guard()
            exec(  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
                compile(source, f"<workflow:{run_id}>", "exec"), safe_globals
            )  # noqa: S102
            entry = safe_globals.get("workflow")
            if entry is None:
                raise RuntimeError("script defines no 'workflow' coroutine")
            # B5 wall-clock guard. We deliberately do NOT use ``asyncio.wait_for``:
            # on CPython 3.10 it can leak the inner ``CancelledError`` to the caller
            # when the timeout races task completion (reproducible under coverage
            # instrumentation and on a loaded fleet under 16-worker xdist). With
            # ``asyncio.wait(timeout=)`` the loop never cancels FOR us — the runner
            # owns the cancellation and always converts a timeout into a clean
            # ``run_failed`` (where="ceiling") instead of propagating cancellation.
            run_task: "asyncio.Task[Any]" = asyncio.ensure_future(entry(ctx))
            task = run_task  # keep an outer ref for the cancel handler below
            # What is left of the run's deadline: authoring, when it ran, already
            # spent its share, so the script never gets a second full ceiling.
            done, _pending = await asyncio.wait(
                {run_task}, timeout=max(0.0, deadline - time.monotonic())
            )
            if run_task not in done:
                # Snapshot the ceiling diagnostics BEFORE cancelling: cancel drains
                # the script's cleanup (a ``finally`` ctx.log() bumps the last-event
                # stamp, and the cancelled agent call is dropped from in_flight), so
                # a snapshot taken after cleanup would read "no event for 0.0s" and
                # an empty in_flight. Capture the true silence at the ceiling, then
                # run cleanup, then emit the pre-cancel snapshot.
                silence = ceiling_silence()
                # Runaway: cancel it and drain its cancellation quietly so no
                # CancelledError escapes and no "task was destroyed" warning fires.
                run_task.cancel()
                await _drain_cleanup(run_task)
                await _pre_terminal()
                ceiling_text = _ceiling_error_text(
                    f"run exceeded {self._timeout_secs}s",
                    silence["in_flight"],
                    silence["last_event_s_ago"],
                )
                emit(stream.run_failed(now, error=ceiling_text, where="ceiling"))
                return RunResult(
                    run_id,
                    ok=False,
                    result=None,
                    events=events,
                    error="timeout",
                    terminal_error=ceiling_text,
                    agent_results=dict(ctx.agent_results),
                    agent_errors=dict(ctx.agent_errors),
                    source=source,
                )
            result = run_task.result()  # re-raises the script's own exception, if any
            if self._execution_guard is not None:
                await self._execution_guard()
        except asyncio.CancelledError:
            # Drain owned work before publishing a terminal event, including any
            # cleanup logs/checkpoints and exceptions raised during cancellation.
            if task is not None:
                if not task.done():
                    task.cancel()
                await _drain_cleanup(task)
            await _pre_terminal()
            emit(stream.run_cancelled(now, reason="cancelled"))
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error="cancelled",
                agent_results=dict(ctx.agent_results),
                agent_errors=dict(ctx.agent_errors),
                source=source,
            )
        except BudgetExceeded as exc:
            await _pre_terminal()
            emit(stream.run_failed(now, error=str(exc), where="ceiling"))
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error=str(exc),
                agent_results=dict(ctx.agent_results),
                agent_errors=dict(ctx.agent_errors),
                source=source,
            )
        except BaseException as exc:  # script raised — captured, not propagated
            # ``BaseException`` is in the script's builtins, so a script can raise
            # one. A closing coroutine must not await, so it goes straight up; an
            # interrupt or exit of this process is recorded first, then goes up.
            if isinstance(exc, GeneratorExit):
                raise
            await _pre_terminal()
            shown = describe_run_error(exc)
            emit(stream.run_failed(now, error=shown, where="exec"))
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error=shown,
                agent_results=dict(ctx.agent_results),
                agent_errors=dict(ctx.agent_errors),
                source=source,
            )

        duration = time.monotonic() - started
        if await _pre_terminal():
            # The script returned, but no terminal outcome had been published.
            # Cleanup has already settled; do not invoke its hook a second time.
            emit(stream.run_cancelled(now, reason="cancelled"))
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error="cancelled",
                agent_results=dict(ctx.agent_results),
                agent_errors=dict(ctx.agent_errors),
                source=source,
            )
        if ctx.interrupted_error:
            # A step was cut off from outside: its None came from a stop, not from
            # the step's own answer, so the script's return value is not a result.
            emit(stream.run_failed(now, error=ctx.interrupted_error, where="interrupted"))
            return RunResult(
                run_id,
                ok=False,
                result=None,
                events=events,
                error=ctx.interrupted_error,
                agent_results=dict(ctx.agent_results),
                agent_errors=dict(ctx.agent_errors),
                source=source,
            )
        emit(stream.run_finished(now, result=result, duration_s=duration))
        # B10: record successful completion with a result hash (never the raw data).
        self._audit(
            "run_finished",
            run_id=run_id,
            fields={
                "author": author,
                "runner": owner_dm or run_id,
                "outcome": "ok",
                "result_hash": _result_hash(result),
                "agent_calls": ctx._counter.count,
            },
        )
        return RunResult(
            run_id,
            ok=True,
            result=result,
            events=events,
            agent_results=dict(ctx.agent_results),
            agent_errors=dict(ctx.agent_errors),
            source=source,
        )

    async def run_background(
        self,
        source: str,
        *,
        registry: "Any",
        run_id: str,
        now: str,
        name: str = "",
        args: Optional[dict] = None,
        owner_dm: str = "",
        session_key: str = "",
        budget_total: Optional[int] = None,
        script_hash: str = "",
        author: str = "",
        replay_results: Optional[dict] = None,
        replay_before: int = 0,
        replay_fingerprints: Optional[dict] = None,
        source_is_original: bool = True,
        execution_binding_version: int = 0,
        execution_context: Any = None,
        memory_mode: str = "persistent",
        workflow_id: str = "",
        workflow_slug: str = "",
        workflow_revision: int = 0,
        derived_from_workflow_id: str = "",
        derived_from_revision: int = 0,
        fallback_title: str = "",
        fallback_folder_id: str = "",
        intent: str = "",
        author_fn: Optional[AuthorFn] = None,
        admission_closed: Optional[Callable[[], bool]] = None,
    ) -> str:
        """Start this workflow as a BACKGROUND run tracked in ``registry``.

        Returns the ``run_id`` immediately; the run drives on the event loop and
        streams its events into the registry handle (so chat MCP tools and the
        Workflows tab can monitor/cancel it by id). On terminal state the registry
        fires its ``on_done`` (result-to-chat injection).

        ``replay_results``/``replay_before`` let a restart-subtree re-run
        replay the unchanged prefix from a prior run's cached agent results.

        ``intent``/``author_fn``: when ``source`` is empty, the script is
        authored *inside* the run (a visible "Authoring" phase) so this returns a
        run_id instantly instead of blocking on a slow synchronous author. The
        authored script is written back onto the handle for rerun/restart.
        """
        # Here, before the run is scheduled: the turn that launched it is still open.
        trace_workflows.pin_launcher(run_id, session_key)

        def _publish_source(src: str) -> None:
            # Write the authored script onto the handle the instant authoring
            # completes (mid-run), so "View source" works during execution.
            h = registry.get(run_id)
            if h is not None and src:
                h.source = src
                # Durably checkpoint the script now so an authored-in-run
                # workflow's source survives a restart even before it finishes.
                persist = getattr(registry, "persist_soon", None)
                if persist is not None:
                    try:
                        persist(run_id)
                    except Exception:  # noqa: BLE001
                        pass

        def _checkpoint_agent_result(
            call_index: int,
            *,
            result: Any,
            ok: bool = True,
            error: str = "",
            fingerprint: str = "",
        ) -> None:
            """Record ONE settled agent call on the run handle the moment it lands.

            This is what makes the wall-clock ceiling survivable: without it,
            results reach the handle only after the whole run finishes, so a run
            killed at the ceiling writes ``agent_results: {}`` and silently
            discards every payload it had already produced. Recording each call as
            it lands lets the terminal paths read them back and the terminal
            transition flush them to disk. A hard kill of the gateway mid-run can
            still lose whatever no write has covered yet.

            The call's ``fingerprint`` is recorded with its result, so a run the
            gateway's restart interrupted can still be restarted with replay.
            """
            record = getattr(registry, "record_agent_result", None)
            if record is None:  # pragma: no cover - registry always provides it
                return
            try:
                record(
                    run_id,
                    call_index,
                    result=result,
                    ok=ok,
                    error=error,
                    fingerprint=fingerprint,
                )
            except Exception:  # noqa: BLE001 - checkpointing must never break a run
                pass

        async def _factory(
            record: Callable[[WorkflowEvent], None],
        ) -> tuple[Any, str, Optional[str], dict]:
            try:
                res = await self.run(
                    source,
                    run_id=run_id,
                    now=now,
                    args=args,
                    owner_dm=owner_dm,
                    session_key=session_key,
                    budget_total=budget_total,
                    script_hash=script_hash,
                    author=author,
                    on_event=record,
                    replay_results=replay_results,
                    replay_before=replay_before,
                    intent=intent,
                    author_fn=author_fn,
                    on_source=_publish_source,
                    on_agent_result=_checkpoint_agent_result,
                    replay_fingerprints=replay_fingerprints,
                )
            finally:
                # Fire per-run teardown (e.g. warm-pool shutdown) on EVERY exit —
                # success, failure, or cancellation — so warm sessions are always
                # released. Best-effort: never let teardown mask the run outcome.
                if self._on_complete is not None:
                    try:
                        await _drain_cleanup(asyncio.ensure_future(self._on_complete()))
                    except Exception:  # noqa: BLE001 - teardown must not mask outcome
                        pass
            # Belt-and-suspenders: ensure the final source is on the handle even if
            # the mid-run publish was skipped (e.g. pre-authored source path).
            h = registry.get(run_id)
            if h is not None and res.source:
                h.source = res.source
            # run() captures its own CancelledError and returns error="cancelled"
            # (rather than re-raising) — map that to the cancelled terminal state
            # so the registry reflects a user cancel, not a generic failure.
            if res.ok:
                status = STATUS_FINISHED
            elif res.error == "cancelled":
                status = STATUS_CANCELLED
            else:
                status = STATUS_FAILED
            # Status keys off ``error`` (the stable sentinel, e.g. "timeout");
            # the registry snapshot gets ``terminal_error`` — the enriched
            # ceiling text (stalled agent + silence) when present, else the
            # plain error — so the Runs detail shows the same diagnostics as the
            # event stream, not a bare "timeout".
            return res.result, status, res.terminal_error, res.agent_results

        return await start_background_run(
            registry,
            _factory,
            run_id=run_id,
            name=name,
            author=author,
            session_key=session_key,
            source=source,
            source_is_original=source_is_original,
            execution_binding_version=execution_binding_version,
            execution_context=execution_context,
            memory_mode=memory_mode,
            args=args or {},
            workflow_id=workflow_id,
            workflow_slug=workflow_slug,
            workflow_revision=workflow_revision,
            derived_from_workflow_id=derived_from_workflow_id,
            derived_from_revision=derived_from_revision,
            fallback_title=fallback_title,
            fallback_folder_id=fallback_folder_id,
            admission_closed=admission_closed,
            timeout_secs=self._timeout_secs,
            budget_total=budget_total,
            now=now,
        )
