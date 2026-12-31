"""Background run registry for dynamic workflows.

Lets a workflow run **outlive a single request** and be addressed by ``run_id``
from anywhere — chat MCP tools, the Workflows dashboard tab, and result-to-chat
injection all share one registry. Without this, a run is just a synchronous
``WorkflowRunner.run()`` call that nobody can monitor, cancel, or fetch later.

A ``RunHandle`` holds the live state of one run: status, the event list as it
grows, the final result/error, the originating session (for result injection),
and the ``asyncio.Task`` driving it (for cancellation). The registry schedules
runs on the running event loop and tracks them in-memory (bounded LRU).

Thread-safety: the registry is loop-affine — all mutation happens on the gateway
event loop, so no locks are needed for the in-process store. Snapshots returned
to callers are plain dicts (JSON-serializable, never the live objects).
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from kiro_crew import shutdown_event
from kiro_crew.strict_json import json_plain, json_portable

from . import WorkflowEvent

# Run lifecycle states (also the values surfaced to the UI / MCP status tool).
STATUS_RUNNING = "running"
STATUS_PAUSED = "paused"
STATUS_FINISHED = "finished"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
ACTIVE_STATUSES = frozenset({STATUS_RUNNING, STATUS_PAUSED})
_TERMINAL_EVENT_TYPES = frozenset({"run_finished", "run_failed", "run_cancelled"})

# Hard caps on the retained fallback-slot fields, applied where they are stored:
# a direct POST /api/workflows/run can bypass the MCP tool's bound, and the value
# would otherwise live in memory, every checkpoint and every run-list poll. The
# folder-id cap holds a 12-hex sidebar folder id with margin. FALLBACK_TITLE_MAX
# is the one source of the title cap: the injector's cleaner and the
# WORKFLOW_RUN_SCHEMA ``title`` field import it
# (the ``a-bound-bounds-every-field-it-retains`` rule).
FALLBACK_TITLE_MAX = 200
_FALLBACK_FOLDER_ID_MAX = 64

# Max concurrently-tracked runs kept in memory (oldest finished evicted first).
DEFAULT_MAX_RUNS = 200

# Callback fired (once) when a run reaches a terminal state, to inject the
# result back into the originating chat session.
#   on_done(run_id, snapshot: dict) -> None
OnDoneFn = Callable[[str, dict], None]

# Callback fired for each event as it is recorded (live WS push).
#   on_event(run_id, event_json: dict) -> None
OnEventFn = Callable[[str, dict], None]


async def _await_owned(task: "asyncio.Task[Any]") -> Any:
    """Drain owned work even under repeated cancellation, then propagate it."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


def _stored_limit(value: Any) -> Optional[int]:
    """A stored run limit, or None when absent or not a non-negative int (old records)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _stored_time(value: Any) -> Optional[float]:
    """A stored epoch time, or None when absent or not a positive finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) and value > 0 else None
    except OverflowError:  # an integer too large for a float is no time at all
        return None


def _int_key(k: Any) -> Any:
    """agent_results is keyed by call_index (int); JSON object keys are strings,
    so coerce back to int on load (keep non-numeric keys as-is, defensively)."""
    try:
        return int(k)
    except (TypeError, ValueError):
        return k


def _str_keyed(mapping: dict) -> dict:
    """JSON-safe view of a call_index-keyed map, ordered by key.

    Keys are stringified (JSON object keys must be strings) and sorted as strings
    rather than ints, so a restored handle whose key failed int-coercion (see
    ``_int_key``) can't raise on a mixed-type sort.
    """
    return {str(k): v for k, v in sorted(mapping.items(), key=lambda kv: str(kv[0]))}


@dataclass
class RunHandle:
    """Live state of one background workflow run."""

    run_id: str
    name: str
    status: str = STATUS_RUNNING
    events: list[WorkflowEvent] = field(default_factory=list)
    result: Any = None
    error: Optional[str] = None
    author: str = ""
    session_key: str = ""  # originating chat session (for result injection)
    task: Optional["asyncio.Task[Any]"] = None
    source: str = ""  # the script (so a resume/restart can re-run it)
    # False when the durable store had to redact source bytes (or provenance is
    # unknown). Such source remains usable for display/rerun, but not promotion.
    source_is_original: bool = True
    execution_binding_version: int = 0
    execution_context: Any = None
    memory_mode: str = "persistent"
    args: dict = field(default_factory=dict)
    # Opt-in titling/filing for the fallback ``workflow-<run_id>`` slot a run
    # falls back to when its originating session is gone. Both are empty by
    # default, which keeps the ``Workflow: <name>`` title and the unfiled
    # default. ``fallback_folder_id`` is an ALREADY-RESOLVED folder id (the
    # workflow_run tool resolves a path to an id up front); the injector files
    # the fallback slot under it only when that folder still exists.
    fallback_title: str = ""
    fallback_folder_id: str = ""
    # The limits the run was launched with, kept so a rerun runs under them too.
    timeout_secs: Optional[int] = None
    budget_total: Optional[int] = None
    # When the run was admitted (epoch seconds): the one start time every run has, kept
    # across a restart so the run list keeps its order. None on an older record.
    admitted_at: Optional[float] = field(default_factory=time.time)
    # The run's ``ctx.now``, kept so a rerun that replays calls sees the same prompts
    # (and so the same fingerprints) the prior run built. "" on an older record.
    now: str = ""
    agent_results: dict = field(default_factory=dict)  # call_index → result (resume cache)
    # call_index → bounded reason that call failed. Kept next to agent_results so a
    # missing payload always comes with an explanation instead of a bare ok=False.
    agent_errors: dict = field(default_factory=dict)
    # call_index → that call's fingerprint. A rerun replays a cached result only
    # into a call with the same fingerprint; a record without them replays nothing.
    agent_fingerprints: dict = field(default_factory=dict)
    source_format: str = "python"
    driver: str = "workflow"
    task_id: str = ""
    capabilities: tuple[str, ...] = ()
    completion_injection: bool = True
    workflow_id: str = ""
    workflow_slug: str = ""
    workflow_revision: int = 0
    derived_from_workflow_id: str = ""
    derived_from_revision: int = 0
    # Off-loop persistence coordination belongs to the run identity itself. It
    # is live-only state and therefore intentionally absent from snapshots.
    _pending_checkpoints: set[asyncio.Task] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    _persist_lock: Optional[asyncio.Lock] = field(
        default=None, init=False, repr=False, compare=False
    )
    _persist_generation: int = field(default=0, init=False, repr=False, compare=False)
    # When this process saw the run end, as the registry's ended counter; 0 for a
    # run still going or one a load restored. Eviction drops the lowest first.
    _ended_order: int = field(default=0, init=False, repr=False, compare=False)
    # Someone asked for this run to be cancelled (:meth:`RunRegistry.cancel`), so a
    # gateway stop in the same moment does not hand it to the next start.
    _cancel_requested: bool = field(default=False, init=False, repr=False, compare=False)
    # A record of this run reached the store, so the next start finds the run.
    _stored: bool = field(default=False, init=False, repr=False, compare=False)
    # The paused reopen's write while it is pending: the run is not evicted meanwhile.
    _reopen: Optional["asyncio.Task[Any]"] = field(
        default=None, init=False, repr=False, compare=False
    )
    # Live durability health, separate from the workflow function's outcome.
    _persistence_error: Optional[str] = field(default=None, init=False, repr=False, compare=False)
    # ``(events, length, last event, status, (phase, last_log, ended_at))`` as
    # :meth:`_progress` last walked them.
    _progress_memo: Optional[
        tuple[
            list[WorkflowEvent],
            int,
            Optional[WorkflowEvent],
            str,
            tuple[str, str, Optional[str]],
        ]
    ] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Bound the retained fallback-slot fields at the one point every
        # construction path passes through (start, restore, rerun, tests), so a
        # body value that skipped the MCP schema cannot be stored, checkpointed
        # or polled back unbounded. Non-strings are coerced to "" rather than
        # trusted. REDACT the full title BEFORE the length cap: cutting first
        # could slice a credential below the redactor's matching threshold, so a
        # partial token would then survive checkpoint and snapshot redaction and
        # reach disk/the dashboard. Redacting the whole string first closes that.
        if isinstance(self.fallback_title, str) and self.fallback_title:
            from kiro_crew.security import redact_credentials, redact_exfiltration_urls

            try:
                cleaned, _ = redact_exfiltration_urls(self.fallback_title)
                cleaned, _ = redact_credentials(cleaned)
            except Exception:
                cleaned = ""
            self.fallback_title = cleaned[:FALLBACK_TITLE_MAX]
        else:
            self.fallback_title = ""
        self.fallback_folder_id = (
            self.fallback_folder_id[:_FALLBACK_FOLDER_ID_MAX]
            if isinstance(self.fallback_folder_id, str)
            else ""
        )

    @property
    def allows_persistence(self) -> bool:
        """Admission fixes privacy before the first checkpoint is scheduled."""
        context_mode = getattr(self.execution_context, "memory_mode", self.memory_mode)
        return self.memory_mode == "persistent" and context_mode == "persistent"

    def snapshot(self, *, include_events: bool = True, include_result: bool = True) -> dict:
        """JSON-serializable view of this run (never leaks the asyncio.Task).

        ``include_result=False`` omits the ``result`` payload. A finished run's
        result can be hundreds of KB (a report, an RCA, a large JSON blob), so
        the LIST view leaves it out and the detail view
        (``GET /api/workflows/runs/{id}``) carries the payload — the same split
        ``events``/``source``/``partial_results`` already follow. Completion
        injection (``on_done``) and the single-run endpoints keep the default
        and still see the full result.
        """
        phase, last_log, ended_at = self._progress()
        snap: dict[str, Any] = {
            "run_id": self.run_id,
            "name": self.name,
            "status": self.status,
            "error": "; ".join(filter(None, (self._persistence_error, self.error))) or None,
            "author": self.author,
            "session_key": self.session_key,
            "source_format": self.source_format,
            "execution_binding_version": self.execution_binding_version,
            **(
                {"execution_context": self.execution_context.to_record()}
                if self.execution_context
                else {}
            ),
            "memory_mode": self.memory_mode,
            "driver": self.driver,
            "task_id": self.task_id,
            "capabilities": list(self.capabilities),
            "completion_injection": self.completion_injection,
            "fallback_title": self.fallback_title,
            "fallback_folder_id": self.fallback_folder_id,
            "workflow_id": self.workflow_id,
            "workflow_slug": self.workflow_slug,
            "workflow_revision": self.workflow_revision,
            "derived_from": (
                {
                    "workflow_id": self.derived_from_workflow_id,
                    "revision": self.derived_from_revision,
                }
                if self.derived_from_workflow_id and self.derived_from_revision
                else None
            ),
            "event_count": len(self.events),
            # Live progress for the compact list view (sidebar + chat indicator):
            # the current phase title and most recent narrator line, derived from
            # the event stream so no extra plumbing is needed.
            "phase": phase,
            "last_log": last_log,
            # When the run reached its terminal state, so a reader can tell a
            # failure from minutes ago from one weeks old. None while active.
            "ended_at": ended_at,
        }
        if self._persistence_error and not self.error:
            snap["error_code"] = "workflow_checkpoint_failed"
        if include_result:
            snap["result"] = self.result
        # Partials are work that outlived a run which ENDED WITHOUT a usable return
        # value (ceiling / cancel / crash). Keyed on STATUS, not ``result is None``:
        # a finished run may legitimately return None, and an active run has no
        # result yet. Counts ride in the compact view, payloads only in detail.
        ended_without_result = self.status not in ACTIVE_STATUSES | {STATUS_FINISHED}
        # A failed call keeps its agent_results slot (the resume cache) but its
        # reason is under agent_errors, so partials cover only calls with no
        # recorded failure and never double-count one.
        partials = (
            {k: v for k, v in self.agent_results.items() if k not in self.agent_errors}
            if ended_without_result
            else {}
        )
        if partials:
            snap["partial_result_count"] = len(partials)
        if self.agent_errors:
            snap["agent_error_count"] = len(self.agent_errors)
        # Settled per-call outputs of a FINISHED run: the count in the compact
        # view, payloads only in detail. An active run omits them (still churning)
        # and a failed/cancelled run reports partial_results instead. A record of
        # settled calls, not a claim the run produced a validated artifact.
        finished_results = self.agent_results if self.status == STATUS_FINISHED else {}
        if finished_results:
            snap["agent_result_count"] = len(finished_results)
        if include_events:
            snap["events"] = [e.to_json() for e in self.events]
            # The authored/executed script — included only in the FULL snapshot
            # (detail view) so the UI can show "View source", edit, and rerun. Kept
            # out of the compact list to keep that payload small.
            snap["source"] = self.source
            if partials:
                snap["partial_results"] = _str_keyed(partials)
            if self.agent_errors:
                snap["agent_errors"] = _str_keyed(self.agent_errors)
            if finished_results:
                snap["agent_results"] = _str_keyed(finished_results)
        return snap

    def _progress(self) -> tuple[str, str, Optional[str]]:
        """``(phase, last_log, ended_at)``, walked from the events once per change.

        The run list rebuilds every retained run's compact view on each poll, and
        the walk visits every event past the latest phase and log. Events are only
        appended (or a reopened host run's terminal event popped), so a walk is
        reused while the list, its length, its last event and the status are the
        ones it read. Identity, not equality: comparing lists by value walks them.
        """
        events = self.events
        length = len(events)
        last = events[-1] if events else None
        status = self.status
        memo = self._progress_memo
        if (
            memo is not None
            and memo[0] is events
            and memo[1] == length
            and memo[2] is last
            and memo[3] == status
        ):
            return memo[4]
        progress = (self._current_phase(), self._last_log(), self._ended_at())
        self._progress_memo = (events, length, last, status, progress)
        return progress

    def _latest(self, event_type: str, key: str) -> str:
        """``data[key]`` of the most recent event of ``event_type``, else ``""``."""
        for e in reversed(self.events):
            if e.type == event_type:
                return e.data.get(key, "")
        return ""

    def _current_phase(self) -> str:
        """Title of the most recent ``phase_started`` event (live progress)."""
        return self._latest("phase_started", "title")

    def _ended_at(self) -> str | None:
        """Terminal-event timestamp, or last activity for an ended run without one."""
        for e in reversed(self.events):
            if e.type in _TERMINAL_EVENT_TYPES:
                return e.ts
        # Restored interruptions and driver exceptions can lack a terminal event;
        # their last recorded activity stays stable across gateway restarts.
        if self.status not in ACTIVE_STATUSES and self.events:
            return self.events[-1].ts
        return None

    def _last_log(self) -> str:
        """Most recent narrator ``log`` message (live progress)."""
        return self._latest("log", "message")

    # --- durable persistence: full JSON form for the on-disk store ---
    # Distinct from ``snapshot`` (a UI view): this round-trips the COMPLETE run so a
    # restored handle supports list/result/rerun/restart-subtree across restarts.
    # JSON only (never pickle). The asyncio.Task is intentionally dropped.
    def to_store_json(self) -> dict:
        return {
            "run_id": self.run_id,
            "name": self.name,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "author": self.author,
            "session_key": self.session_key,
            "source_format": self.source_format,
            "execution_binding_version": self.execution_binding_version,
            **(
                {"execution_context": self.execution_context.to_record()}
                if self.execution_context
                else {}
            ),
            "memory_mode": self.memory_mode,
            "driver": self.driver,
            "task_id": self.task_id,
            "capabilities": list(self.capabilities),
            "completion_injection": self.completion_injection,
            "fallback_title": self.fallback_title,
            "fallback_folder_id": self.fallback_folder_id,
            "timeout_secs": self.timeout_secs,
            "budget_total": self.budget_total,
            "admitted_at": self.admitted_at,
            "now": self.now,
            "workflow_id": self.workflow_id,
            "workflow_slug": self.workflow_slug,
            "workflow_revision": self.workflow_revision,
            "derived_from": (
                {
                    "workflow_id": self.derived_from_workflow_id,
                    "revision": self.derived_from_revision,
                }
                if self.derived_from_workflow_id and self.derived_from_revision
                else None
            ),
            "source": self.source,
            "source_is_original": self.source_is_original,
            "args": self.args,
            "agent_results": {str(k): v for k, v in self.agent_results.items()},
            "agent_errors": {str(k): v for k, v in self.agent_errors.items()},
            "agent_fingerprints": {str(k): v for k, v in self.agent_fingerprints.items()},
            "events": [e.to_json() for e in self.events],
        }

    @classmethod
    def from_store_json(cls, obj: dict) -> "RunHandle":
        from kiro_crew.execution_context import execution_from_record

        # A run stored before records were kept strict JSON can hold Infinity/NaN,
        # which Python reads back but the dashboard cannot parse.
        obj = json_portable(obj)
        status = obj.get("status", STATUS_FINISHED)
        error = obj.get("error")
        derived_from = obj.get("derived_from") or {}
        # A run that was still "running" when the gateway died can never resume in
        # this process — mark it failed (interrupted) so the registry isn't stuck
        # with a zombie and eviction can reclaim it. Give it a clear error if the
        # stored record had none (it never reached a terminal transition).
        if status == STATUS_RUNNING:
            status = STATUS_FAILED
            error = error or "interrupted: gateway restarted while running"
        return cls(
            run_id=obj["run_id"],
            name=obj.get("name", ""),
            status=status,
            events=[WorkflowEvent.from_json(e) for e in obj.get("events", [])],
            result=obj.get("result"),
            error=error,
            author=obj.get("author", ""),
            session_key=obj.get("session_key", ""),
            source_format=obj.get("source_format", "python"),
            execution_binding_version=obj.get("execution_binding_version", 0),
            execution_context=execution_from_record(obj) if obj.get("execution_context") else None,
            memory_mode=obj.get("memory_mode", "persistent"),
            driver=obj.get("driver", "workflow"),
            task_id=obj.get("task_id", ""),
            capabilities=tuple(obj.get("capabilities") or ()),
            completion_injection=obj.get("completion_injection", True) is True,
            fallback_title=obj.get("fallback_title", ""),
            fallback_folder_id=obj.get("fallback_folder_id", ""),
            timeout_secs=_stored_limit(obj.get("timeout_secs")),
            budget_total=_stored_limit(obj.get("budget_total")),
            admitted_at=_stored_time(obj.get("admitted_at")),
            now=obj["now"] if isinstance(obj.get("now"), str) else "",
            workflow_id=obj.get("workflow_id", ""),
            workflow_slug=obj.get("workflow_slug", ""),
            workflow_revision=int(obj.get("workflow_revision") or 0),
            derived_from_workflow_id=str(derived_from.get("workflow_id") or ""),
            derived_from_revision=int(derived_from.get("revision") or 0),
            source=obj.get("source", ""),
            # Legacy records lack provenance and therefore fail closed.
            source_is_original=obj.get("source_is_original") is True,
            args=obj.get("args") or {},
            agent_results={_int_key(k): v for k, v in (obj.get("agent_results") or {}).items()},
            agent_errors={_int_key(k): v for k, v in (obj.get("agent_errors") or {}).items()},
            agent_fingerprints={
                _int_key(k): v
                for k, v in (obj.get("agent_fingerprints") or {}).items()
                if isinstance(v, str)
            },
        )


class RunRegistry:
    """In-memory, loop-affine registry of background workflow runs.

    When a ``store`` is provided the registry mirrors each run to disk so
    runs survive a gateway restart: it saves on register, on terminal transition,
    and (throttled) as events accumulate; deletes on eviction; and ``load_persisted``
    rehydrates everything on startup. The in-memory ``OrderedDict`` stays the source
    of truth — the store is a best-effort durable mirror.
    """

    def __init__(self, *, max_runs: int = DEFAULT_MAX_RUNS, store: Any = None) -> None:
        self._runs: "OrderedDict[str, RunHandle]" = OrderedDict()
        self._max_runs = max_runs
        self._on_done: Optional[OnDoneFn] = None
        self._on_event: Optional[OnEventFn] = None
        self._store = store
        # Persist live runs at most every N events (terminal state always flushes),
        # so a long fan-out run doesn't write its file on every single event.
        self._save_every = 5
        # Runs a load found still ``running`` and failed: the restart ended them
        # before any terminal transition could notify their chats. Drained once by
        # :meth:`notify_runs_ended_by_restart`.
        self._ended_by_restart: list[RunHandle] = []
        # Counts terminal transitions, so eviction follows end order, not admission.
        self._ended_count = 0
        # Set once by :meth:`begin_shutdown`.
        self._shutdown_started = False

    # --- wiring (set by the gateway at startup) ---
    def set_on_done(self, cb: Optional[OnDoneFn]) -> None:
        self._on_done = cb

    def set_on_event(self, cb: Optional[OnEventFn]) -> None:
        self._on_event = cb

    def _persist(self, handle: RunHandle) -> None:
        if self._store is None or not handle.allows_persistence:
            return
        handle._persistence_error = self._persist_snapshot(handle.run_id, handle.to_store_json())
        handle._stored = handle._stored or handle._persistence_error is None

    def _persist_snapshot(self, run_id: str, payload: dict[str, Any]) -> Optional[str]:
        """Return sanitized durability health; the caller owns loop-affine state."""
        try:
            self._store.save(run_id, payload)
        except Exception:  # noqa: BLE001 - preserve execution, but never hide storage failure
            return (
                "Workflow checkpoint could not be saved. Copy needed results before restart; "
                "check storage access and free space. A later checkpoint retries automatically."
            )
        return None

    def persist_soon(self, run_id: str) -> None:
        """Queue a sync callback's checkpoint; terminal settlement owns its drain."""
        handle = self._runs.get(run_id)
        if handle is None or self._store is None or not handle.allows_persistence:
            return
        task = asyncio.create_task(self.persist_async(run_id))
        handle._pending_checkpoints.add(task)
        task.add_done_callback(handle._pending_checkpoints.discard)

    # --- lifecycle ---
    async def register_async(self, handle: RunHandle, *, persist: bool = True) -> None:
        """Register on-loop, await eviction/writes, and roll back cancelled admission."""
        self._runs[handle.run_id] = handle
        self._runs.move_to_end(handle.run_id)

        async def _register() -> None:
            await self._evict_async()
            if persist:
                await self.persist_async(handle.run_id)

        try:
            await _await_owned(asyncio.create_task(_register()))
        except BaseException:
            await _await_owned(asyncio.create_task(self.delete_async(handle.run_id)))
            raise

    def _eviction_candidate(self) -> Optional[str]:
        """The terminal run that ended longest ago; never a running run or one being reopened.

        Runs a load restored share order 0, so they go first, oldest admitted first.
        """
        terminal = [
            h for h in self._runs.values() if h.status not in ACTIVE_STATUSES and h._reopen is None
        ]
        if not terminal:
            return None
        return min(terminal, key=lambda h: h._ended_order).run_id

    async def _evict_async(self) -> None:
        while len(self._runs) > self._max_runs:
            rid = self._eviction_candidate()
            if rid is None:
                break
            await self.delete_async(rid)

    def register(self, handle: RunHandle, *, persist: bool = True) -> None:
        self._runs[handle.run_id] = handle
        self._runs.move_to_end(handle.run_id)
        self._evict()
        if persist:
            self._persist(handle)

    def _evict(self) -> None:
        while len(self._runs) > self._max_runs:
            rid = self._eviction_candidate()
            if rid is None:
                break  # all running — keep them
            self.delete(rid)

    def record_event(self, run_id: str, event: WorkflowEvent, *, persist: bool = True) -> None:
        h = self._runs.get(run_id)
        if h is None:
            return
        h.events.append(event)
        if self._on_event is not None:
            try:
                self._on_event(run_id, event.to_json())
            except Exception:  # noqa: BLE001 - a bad subscriber must not break the run
                pass
        # Throttled durable checkpoint while running, so a restart mid-run keeps
        # most of the event stream (and the authored source, recorded at start).
        if persist and self._store is not None and len(h.events) % self._save_every == 0:
            self._persist(h)

    async def record_event_async(self, run_id: str, event: WorkflowEvent) -> None:
        """Record an event and move any throttled checkpoint write off-loop."""
        self.record_event(run_id, event, persist=False)
        handle = self._runs.get(run_id)
        if (
            handle is not None
            and self._store is not None
            and len(handle.events) % self._save_every == 0
        ):
            await self.persist_async(run_id)

    def record_agent_result(
        self,
        run_id: str,
        call_index: int,
        *,
        result: Any,
        ok: bool = True,
        error: str = "",
        fingerprint: str = "",
    ) -> None:
        """Checkpoint ONE settled agent call onto the handle, as the call returns.

        Called by the runner after each ``ctx.agent()`` call. Landing each result on
        the handle as the call returns — rather than only in ``_drive`` after the
        whole run finishes — is what makes the wall-clock ceiling survivable: a run
        killed by the ceiling still holds every payload it has already paid for, the
        terminal paths read them back, and ``mark_terminal`` flushes the completed
        record to disk.

        The call's ``fingerprint`` (its identity for replay, "" when it has none)
        lands in the same step as its result, so any write that holds the result
        also holds the fingerprint, and a rerun of a run that a gateway restart
        interrupted can still replay that call.

        Deliberately does NOT force a store write of its own. ``store.save``
        re-serializes and re-redacts the ENTIRE run record, so writing once per
        agent call would add O(N) work over a record that grows with every payload.
        Live callbacks queue those writes off-loop. Disk durability rides the
        existing cadence — ``record_event`` checkpoints every ``_save_every``
        events, and each agent call emits two events —
        plus the guaranteed flush at ``mark_terminal``. The trade is explicit: a
        hard gateway kill can lose the newest payloads that no flush has covered
        yet, exactly as it can already lose the newest events.
        """
        h = self._runs.get(run_id)
        if h is None:
            return
        h.agent_results[call_index] = json_portable(result)
        if fingerprint:
            h.agent_fingerprints[call_index] = fingerprint
        if error or not ok:
            h.agent_errors[call_index] = error or "agent call failed (no reason recorded)"

    def _transition_terminal(
        self, run_id: str, status: str, *, result: Any = None, error: Optional[str] = None
    ) -> Optional[RunHandle]:
        h = self._runs.get(run_id)
        if h is None or h.status not in ACTIVE_STATUSES:
            return None  # idempotent: only the first terminal transition counts
        h.status = status
        h.result = json_plain(result)
        h.error = error
        self._ended_count += 1
        h._ended_order = self._ended_count
        return h

    def _notify_done(self, run_id: str, handle: RunHandle) -> None:
        if handle.completion_injection and self._on_done is not None:
            try:
                self._on_done(run_id, handle.snapshot(include_events=False))
            except Exception:  # noqa: BLE001
                pass

    def notify_runs_ended_by_restart(self) -> None:
        """Send each run a load failed for the restart its completion notice, once.

        The load runs before the host can deliver a notice, so the host calls this
        after it publishes the service. The load writes the failed status back, so
        a later load reads the run as terminal and never collects it again. A run
        its host reopened since the load is active and is skipped.
        """
        handles, self._ended_by_restart = self._ended_by_restart, []
        for handle in handles:
            if handle.status not in ACTIVE_STATUSES:
                self._notify_done(handle.run_id, handle)

    def begin_shutdown(self) -> None:
        """Leave every run the stop cuts from here on to the next start. One-way: only
        for a stop past the point where it could be called off.

        A stop closes the sessions a step runs in, so the step fails and its run with
        it. That outcome would be told to a chat whose turn dies with this process,
        and the next start would find nothing left to tell.
        """
        self._shutdown_started = True

    async def settle_driven_run(
        self, run_id: str, status: str, *, result: Any = None, error: Optional[str] = None
    ) -> None:
        """Store the outcome its driver gave a run, or leave the run to the next start.

        A stored run that did not finish and that nobody cancelled stays ``running`` once
        the gateway has begun to stop (:meth:`begin_shutdown`, or the stop signal): the
        next start fails it and tells its chat (:meth:`notify_runs_ended_by_restart`),
        as after a killed gateway. A run no store holds (kept in memory
        only, or never written) has no next start.
        """
        handle = self._runs.get(run_id)
        if (
            (self._shutdown_started or shutdown_event.is_set())
            and status != STATUS_FINISHED
            and handle is not None
            and handle.status == STATUS_RUNNING
            and not handle._cancel_requested
            and self._store is not None
            and handle.allows_persistence
        ):
            await self.persist_async(run_id)
            # An older record is enough: the next start tells the chat from it, and a
            # notice from here as well would be the second one.
            if handle._stored:
                return
        await self.mark_terminal_async(run_id, status, result=result, error=error)

    def mark_terminal(
        self, run_id: str, status: str, *, result: Any = None, error: Optional[str] = None
    ) -> None:
        h = self._transition_terminal(run_id, status, result=result, error=error)
        if h is None:
            return
        # Durable flush on terminal state — the final result + full stream + the
        # authored script are now complete and reusable across restarts.
        self._persist(h)
        self._notify_done(run_id, h)

    async def mark_terminal_async(
        self, run_id: str, status: str, *, result: Any = None, error: Optional[str] = None
    ) -> None:
        """Drain checkpoints and flush the selected outcome before notifying."""

        async def _finish() -> None:
            handle = self._runs.get(run_id)
            if handle is not None and handle._pending_checkpoints:
                await asyncio.gather(*handle._pending_checkpoints)
            h = self._transition_terminal(run_id, status, result=result, error=error)
            if h is None:
                return
            await self.persist_async(run_id)
            self._notify_done(run_id, h)

        await _await_owned(asyncio.create_task(_finish()))

    def persist(self, run_id: str) -> None:
        """Public hook: force-persist a run (e.g. after its source is set mid-run)."""
        h = self._runs.get(run_id)
        if h is not None:
            self._persist(h)

    async def persist_async(self, run_id: str, *, name: Optional[str] = None) -> bool:
        """Snapshot on-loop and serialize the durable mirror off-loop per run.

        A ``name`` is never skipped for a newer checkpoint and reaches the live handle
        once its write lands. False: the run left the registry or its write failed.
        """
        handle = self._runs.get(run_id)
        if handle is None:
            return False
        if self._store is None or not handle.allows_persistence:
            handle.name = name if name is not None else handle.name
            return True
        handle._persist_generation += 1
        generation = handle._persist_generation
        if handle._persist_lock is None:
            handle._persist_lock = asyncio.Lock()
        lock = handle._persist_lock
        # With no write in flight the record is copied now, as of this moment,
        # and that copy is written even if a newer checkpoint arrives before its
        # turn. Behind a write in flight it is copied only once this checkpoint
        # holds the lock and is still the newest, so a replaced one copies nothing.
        # A pending paused reopen counts as that write: its record is not shown yet.
        payload = None if lock.locked() or handle._reopen is not None else handle.to_store_json()

        async def _write_latest() -> bool:
            async with lock:
                if self._runs.get(run_id) is not handle:
                    return False
                if not handle.allows_persistence:
                    handle.name = name if name is not None else handle.name
                    return True
                if payload is not None:
                    record = payload
                elif name is not None or generation == handle._persist_generation:
                    record = handle.to_store_json()
                else:
                    # shortcut: the newer checkpoint copies this change and records its
                    # own write's health; wait for it here if a caller needs that result.
                    return True
                # Every snapshot carries the committed name, read under the lock.
                record = {**record, "name": handle.name if name is None else name}
                handle._persistence_error = await asyncio.to_thread(
                    self._persist_snapshot, run_id, record
                )
                handle._stored = handle._stored or handle._persistence_error is None
                if handle._persistence_error is None and name is not None:
                    handle.name = name
                return handle._persistence_error is None

        # A worker cannot be stopped after dispatch. Retain its lock and drain
        # even repeated cancellations before allowing a successor checkpoint.
        return bool(await _await_owned(asyncio.create_task(_write_latest())))

    def delete(self, run_id: str) -> bool:
        """Forget one run and its durable record."""
        handle = self._runs.pop(run_id, None)
        if handle is None:
            return False
        if self._store is not None:
            try:
                self._store.delete(run_id)
            except Exception:  # noqa: BLE001 - in-memory deletion stays authoritative
                pass
        return True

    async def delete_async(self, run_id: str) -> bool:
        """Forget one run while keeping durable deletion off the event loop."""
        handle = self._runs.pop(run_id, None)
        if handle is None:
            return False
        if self._store is not None:
            handle._persist_generation += 1
            if handle._persist_lock is None:
                handle._persist_lock = asyncio.Lock()
            lock = handle._persist_lock

            async def _delete_after_writes() -> None:
                async with lock:
                    try:
                        await asyncio.to_thread(self._store.delete, run_id)
                    except Exception:  # noqa: BLE001 - memory deletion is authoritative
                        pass

            await _await_owned(asyncio.create_task(_delete_after_writes()))
        return True

    def set_status(self, run_id: str, status: str, *, persist: bool = True) -> bool:
        """Move a host-driven run between non-terminal lifecycle states."""
        if status not in ACTIVE_STATUSES:
            raise ValueError(f"unsupported active workflow status: {status}")
        handle = self._runs.get(run_id)
        if handle is None or handle.status not in ACTIVE_STATUSES:
            return False
        handle.status = status
        if persist:
            self._persist(handle)
        return True

    def reopen_host_run(self, run_id: str, *, task_id: str = "", persist: bool = True) -> bool:
        """Reopen a persisted host run while preserving its stable identity.

        A TaskRunner project can survive a gateway restart or be retried after a
        terminal outcome. The host remains authoritative for that lifecycle, so
        its shared projection reconciles onto the existing run instead of
        minting a second history entry.
        """
        handle = self._runs.get(run_id)
        if handle is None or handle.driver == "workflow":
            return False
        if task_id and handle.task_id and handle.task_id != task_id:
            return False
        # A reopened host run continues one journal identity. Its prior terminal
        # marker described the interrupted attempt, but leaving it in place would
        # put a terminal event in the middle of the retried stream.
        if handle.events and handle.events[-1].type in _TERMINAL_EVENT_TYPES:
            handle.events.pop()
        handle.status = STATUS_RUNNING
        handle.result = None
        handle.error = None
        if task_id:
            handle.task_id = task_id
        if persist:
            self._persist(handle)
        return True

    async def reopen_host_run_paused_async(self, run_id: str, *, task_id: str) -> bool:
        """Reopen an ended host run paused, saved before memory shows it (``OSError`` if not).

        Like ``persist_async``, it queues on the run's write lock as the newest checkpoint
        and copies the record only once it holds that lock.
        """
        if (handle := self._runs.get(run_id)) is None:
            return False
        handle._persist_generation += 1
        lock = handle._persist_lock = handle._persist_lock or asyncio.Lock()

        def _state() -> tuple[Any, ...]:
            return (list(handle.events), handle.status, handle.result, handle.error, handle.task_id)

        async def _commit() -> bool:
            async with lock:
                if self._runs.get(run_id) is not handle:
                    return False
                ended = _state()
                if not self.reopen_host_run(run_id, task_id=task_id, persist=False):
                    return False
                handle.status = STATUS_PAUSED
                if self._store is None or not handle.allows_persistence:
                    return True
                new = _state()
                record = handle.to_store_json()
                handle.events[:], handle.status, handle.result, handle.error, handle.task_id = ended
                handle._persistence_error = await asyncio.to_thread(
                    self._persist_snapshot, run_id, record
                )
                if handle._persistence_error is not None:
                    raise OSError(handle._persistence_error)
                handle.events[:], handle.status, handle.result, handle.error, handle.task_id = new
                return self._runs.get(run_id) is handle

        handle._reopen = asyncio.create_task(_commit())
        try:
            return bool(await _await_owned(handle._reopen))
        finally:
            handle._reopen = None

    def load_persisted(self) -> int:
        """Rehydrate runs from the store on startup. Returns the count loaded.

        Idempotent-ish: only fills run_ids not already in memory. Runs that were
        mid-flight when the gateway died are demoted to failed (see
        ``RunHandle.from_store_json``) — they can't resume in a new process.
        """
        if self._store is None:
            return 0
        loaded = 0
        # A failed inventory is not an empty store: allocation must not restart
        # at zero and overwrite legacy runs that have no immutable binding yet.
        for obj in self._store.load_all():
            handle = self._restore_persisted_record(obj)
            if handle is None:
                continue
            loaded += 1
            # from_store_json demoted a stored "running" record to failed; persist
            # that so the durable record matches memory. Only running->failed
            # writes, so repeated restarts converge, and to_store_json carries the
            # full record so nothing is lost in the writeback.
            if obj.get("status") == STATUS_RUNNING:
                self._persist(handle)
                self._ended_by_restart.append(handle)
        self._evict()
        return loaded

    def _restore_persisted_record(self, obj: dict) -> Optional[RunHandle]:
        """Install one missing record on the owning loop, without disk I/O."""
        try:
            rid = obj.get("run_id")
            if not rid or rid in self._runs:
                return None
            handle = RunHandle.from_store_json(obj)
        except Exception:  # noqa: BLE001 - skip a bad record
            return None
        self._runs[rid] = handle
        return handle

    async def load_persisted_async(self) -> int:
        """Rehydrate an UNPUBLISHED startup registry, with all store I/O off-loop.

        The caller must not expose this registry to runs/host reopen until this
        returns. Cancellation drains the owned load (including writes/deletes)
        before propagating, so a retry cannot race an abandoned store worker.
        """
        if self._store is None:
            return 0

        async def _load() -> int:
            loaded = 0
            records = await asyncio.to_thread(self._store.load_all)
            for obj in records:
                handle = self._restore_persisted_record(obj)
                if handle is None:
                    continue
                loaded += 1
                if obj.get("status") == STATUS_RUNNING:
                    await self.persist_async(handle.run_id)
                    self._ended_by_restart.append(handle)
            # Same oldest-terminal eviction as the sync API, but await deletion
            # through the per-run write queue instead of doing disk I/O on-loop.
            await self._evict_async()
            return loaded

        load_task = asyncio.create_task(_load())
        cancelled = False
        while not load_task.done():
            try:
                await asyncio.shield(load_task)
            except asyncio.CancelledError:
                # Repeated cancellation must not detach the uninterruptible I/O.
                cancelled = True
        loaded = load_task.result()
        if cancelled:
            raise asyncio.CancelledError
        return loaded

    # --- queries ---
    def has_pending_work_for(self, session_key: str) -> bool:
        """Whether this session still owns execution or a terminal handoff.

        A terminal status can precede its durable flush and completion callback.
        The driving task keeps that handoff pending until it actually exits.
        """
        return bool(session_key) and any(
            handle.session_key == session_key
            and (
                handle.status == STATUS_RUNNING
                or (handle.task is not None and not handle.task.done())
            )
            for handle in self._runs.values()
        )

    def get(self, run_id: str) -> Optional[RunHandle]:
        return self._runs.get(run_id)

    def handles(self) -> list[RunHandle]:
        """Every run this registry holds, oldest first (a copy of the list)."""
        return list(self._runs.values())

    def status(self, run_id: str, *, include_events: bool = False) -> Optional[dict]:
        h = self._runs.get(run_id)
        return h.snapshot(include_events=include_events) if h else None

    def list(self) -> list[dict]:
        # Newest first; compact (no event bodies, no result payloads) for the
        # list view — the detail snapshot carries the result.
        return [
            h.snapshot(include_events=False, include_result=False)
            for h in reversed(self._runs.values())
        ]

    async def cancel(self, run_id: str) -> bool:
        h = self._runs.get(run_id)
        if h is not None and h._reopen is not None:
            # Decide on the state a pending paused reopen writes; its failure keeps it ended.
            await asyncio.wait({h._reopen})
            h = self._runs.get(run_id)
        if h is None or h.status != STATUS_RUNNING or h.task is None:
            return False
        # The event commits the outcome before background completion cleanup.
        # Keep status pending until cleanup settles, but do not accept a cancel
        # that could contradict the already-published terminal event.
        if h.events and h.events[-1].type in _TERMINAL_EVENT_TYPES:
            return False
        h._cancel_requested = True
        h.task.cancel()
        return True


async def start_background_run(
    registry: RunRegistry,
    run_coro_factory: Callable[[Callable[[WorkflowEvent], None]], Awaitable[Any]],
    *,
    run_id: str,
    name: str,
    author: str = "",
    session_key: str = "",
    source: str = "",
    source_is_original: bool = True,
    execution_binding_version: int = 0,
    execution_context: Any = None,
    memory_mode: str = "persistent",
    args: Optional[dict] = None,
    workflow_id: str = "",
    workflow_slug: str = "",
    workflow_revision: int = 0,
    derived_from_workflow_id: str = "",
    derived_from_revision: int = 0,
    fallback_title: str = "",
    fallback_folder_id: str = "",
    admission_closed: Optional[Callable[[], bool]] = None,
    timeout_secs: Optional[int] = None,
    budget_total: Optional[int] = None,
    now: str = "",
) -> str:
    """Schedule a workflow run on the loop, register a handle, return its run_id.

    ``run_coro_factory(record)`` returns the awaitable that drives the run; it is
    called with a ``record(event)`` sink so events land in the handle (and fan out
    to ``on_event``) as they happen. The driver should return ``(result, status,
    error, agent_results)`` — or raise, which is captured as a failed run.
    ``source``/``args`` are stored on the handle so a resume/restart-subtree can
    re-run the same script.
    """
    handle = RunHandle(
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
        timeout_secs=timeout_secs,
        budget_total=budget_total,
        now=now,
    )
    await registry.register_async(handle)
    if admission_closed is not None and admission_closed():
        await registry.delete_async(run_id)
        return ""

    def record(event: WorkflowEvent) -> None:
        registry.record_event(run_id, event, persist=False)
        if len(handle.events) % registry._save_every == 0:
            registry.persist_soon(run_id)

    async def _drive() -> None:
        try:
            result, status, error, agent_results = await run_coro_factory(record)
            # MERGE, never replace: per-call checkpoints already landed on the handle
            # while the run was executing, and a terminal path that hands back a
            # partial (or empty) map must not erase them.
            if agent_results:
                handle.agent_results.update(json_portable(agent_results))
        except asyncio.CancelledError:
            await registry.settle_driven_run(run_id, STATUS_CANCELLED, error="cancelled")
            raise
        except BaseException as exc:  # noqa: BLE001 - capture, never crash the loop
            # Never leave the run "running" with a dead driver: Cancel would then
            # report success on a task that is already gone. A closing coroutine
            # must not await; an interrupt or exit is marked, then goes on up.
            if isinstance(exc, GeneratorExit):
                raise
            await registry.settle_driven_run(run_id, STATUS_FAILED, error=repr(exc))
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
        else:
            # The runner has already selected its outcome. Cancellation while
            # flushing must drain that outcome, not reinterpret success as cancel.
            await registry.settle_driven_run(run_id, status, result=result, error=error)

    handle.task = asyncio.ensure_future(_drive())
    return run_id
