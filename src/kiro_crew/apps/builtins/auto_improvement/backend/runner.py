"""Run supervisor — owns the spine :class:`~..spine.driver.Driver` on a worker thread.

## Why a thread and not a task

The spine is synchronous by design: every measurement is a bounded ``subprocess``
that must be timed with nothing else contending for the host (the A/B discipline is
strictly serial on purpose). Making it async would either be a lie — ``asyncio``
cannot make a blocking ``pytest`` run yield — or would let concurrent work
contaminate the very timings the ruler exists to trust.

So the driver runs on ONE ``threading.Thread`` and the async gateway never touches
it directly. Routes call :meth:`RunSupervisor.start` / :meth:`status` / :meth:`stop`
inside ``asyncio.to_thread``. They are cheap, lock-guarded operations over in-memory
state, except that building the supervisor, and :meth:`status` for a run live outside
this supervisor, read the run record back from disk. The thread pushes progress INTO
that state through the driver's ``on_progress`` sink.
The only synchronization is one :class:`threading.Lock` around a small mutable
:class:`RunState`, held for microseconds and never across a subprocess call.

## Refusals, up front

A run is refused (never half-started) when the clone's push is not mechanically
disabled, when no repository is configured, or when a run is already active. The
push check is the app's #1 safety control and it is re-asserted HERE, before the
thread starts, so a refusal is a synchronous 409 the user sees rather than an
exception buried in a worker thread's traceback. The driver asserts it again at
``run()``; both checks call the same profile predicate, so they cannot disagree.

## Defaults are deliberately small

``max_cycles=3``, a per-run wall-clock cap, a cost cap, and a single wide/deep
proposer fan-out. A first run should finish and produce a legible verdict, not spend
an afternoon and $50. Every one of these is overridable from config.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.dashboard.crash_dump_store import current_process_identity, pid_identity_alive

from ..spine.candidate_admission import parse_command
from . import clone_setup, deps, store

logger = logging.getLogger(__name__)

#: Activity ring buffer size. Bounded because the driver emits an event per stage per
#: candidate per cycle and this state is polled, never drained — an unbounded list is a
#: slow memory leak for a run left going overnight.
#: Live-activity ring size. 5000, matching upstream, which raised it from exactly this
#: 200 after operators found a multi-cycle run scrolled its early work off-screen — the
#: agent's own reasoning is the primary diagnostic for "why did this candidate die?", and
#: a single propose stage emits hundreds of lines. Observed here too: the wide+deep
#: authoring of one candidate evicted the whole discovery phase. Still bounded (a deque
#: maxlen) so a runaway run cannot grow memory without limit; ~5000 small dicts is a few
#: MB at worst and the status endpoint serializes only what the UI asks for.
ACTIVITY_MAXLEN = 5000

#: Starting budget. Every value is overridable from config.
#:
#: ``max_cycles`` is deliberately GENEROUS relative to ``max_hours``, because the cycle
#: cap is the one that silently starves a run: discovery emits several surfaces per
#: cycle but only ``wide + deep`` of them are ever attempted, so a low cycle cap leaves
#: the rest sitting at ``seen`` forever — they are not rejected, just never tried.
#: Measured on this app's own dogfood: 17 of 31 findings (55%) were never attempted, and
#: the run still stopped with 0.72h of its 1.5h unused. Let TIME (and quiescence) end a
#: run — that is what those bounds are for — rather than an arbitrary cycle count.
DEFAULT_MAX_CYCLES = 25
DEFAULT_MAX_HOURS = 2.0
DEFAULT_MAX_COST_USD = 5.0

#: How long :meth:`RunSupervisor.stop` waits for the driver to finish its current
#: candidate. The spine stops between candidates, not mid-measurement, so a stop lands
#: after at most one gate+measure — bounded, but not instant.
STOP_JOIN_TIMEOUT_S = 30.0

STATUS_IDLE = "idle"
STATUS_RUNNING = "running"
STATUS_CALIBRATING = "calibrating"
STATUS_STOPPING = "stopping"
STATUS_DONE = "done"
#: A run or calibration that ended because a stop was asked for (the Stop button,
#: disabling the app, gateway shutdown) rather than by finishing on its own.
STATUS_STOPPED = "stopped"
STATUS_ERROR = "error"

#: Filename of the last run's terminal record, written beside the archive's own
#: ``run.meta.json``.
#:
#: A SIBLING file rather than a field inside ``run.meta.json`` on purpose. That document is
#: owned by :mod:`..spine.archive` and written from inside ``driver.run()`` after preflight,
#: so a run that ends before the archive writes has no metadata document to carry the field
#: -- and an offline run, the case this record exists to explain, is exactly such a run. A
#: record that is missing precisely when it is needed is not a record.
TERMINAL_RECORD_NAME = "run.state.json"

#: Statuses a persisted record is allowed to claim when it is read back at startup.
#:
#: A record is written twice per run: by ``start()`` before the run's thread exists, marked
#: ``in_flight`` and naming the process that wrote it, and at the TERMINAL transition, which
#: overwrites it. Restoring ``running`` from disk would make a fresh process report a live run
#: with no thread behind it -- the same "UI spins forever" lie ``status()`` already guards
#: against for a torn-down thread -- so a non-terminal record is never restored as this
#: process's own run. An ``in_flight`` record whose run has nothing behind it any more -- its
#: writer is gone, or it names this process but no run of this process wrote it -- is a run a
#: restart cut off and is read back as an error; one whose run is still live elsewhere is
#: reported as running; any other non-terminal record is stale, hand-edited or unjudgeable here
#: and is ignored. See :func:`_in_flight_writer_alive`.
_PERSISTABLE_STATUSES = frozenset({STATUS_DONE, STATUS_STOPPED, STATUS_ERROR})

#: The error a run reports after a restart cut it off before its terminal transition.
INTERRUPTED_BY_RESTART = "interrupted by a restart before it finished"


class _CalibrationStopped(Exception):
    """Internal signal that a Stop click landed between calibration phases.

    Caught in :meth:`RunSupervisor._calibrate_loop` and recorded as a clean stop
    rather than a failure — a stopped calibration has proven no ruler and writes
    none, but it is not an error the operator needs to see reported.
    """


class AgentRunnerOffline(Exception):
    """A run finished its cycles with no agent runner, so it attempted no work.

    Carried as an exception, and raised nowhere, so the offline outcome can be recorded
    through :meth:`RunSupervisor._fail` -- the ONE redaction site for anything that reaches
    ``RunState.error`` and therefore the ``GET /run`` response. A second hand-rolled terminal
    assignment beside it is exactly the drift
    ``test_every_terminal_error_site_goes_through_the_helper`` exists to prevent.

    PUBLIC name, unusually for a signal class, because ``_fail`` composes
    ``f"{type(exc).__name__}: {detail}"`` -- the class name is rendered to the operator, so it
    is part of the user-visible contract rather than an implementation detail.
    """


@dataclass
class RunState:
    """Everything :meth:`RunSupervisor.status` reports. Mutated only under the lock."""

    status: str = STATUS_IDLE
    run_id: str = ""
    cycle: int = 0
    kept: int = 0
    drafted: int = 0
    error: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    stage: str = ""
    #: Bounded newest-last event log the UI polls.
    activity: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=ACTIVITY_MAXLEN))
    #: The last ``preflight`` event's measured numbers (band, baseline n, canary delta).
    preflight: dict[str, Any] = field(default_factory=dict)
    #: The last ``budget``/``quiescence`` snapshots, for the dashboard's cards.
    budget: dict[str, Any] = field(default_factory=dict)
    quiescence: dict[str, Any] = field(default_factory=dict)
    #: Terminal run counters, copied off the spine's ``Stats`` when the loop returns.
    stats: dict[str, Any] = field(default_factory=dict)
    #: WHY this run has no agent runner, or ``""`` when one came online.
    #:
    #: Carried per-run rather than on the supervisor because it decides this run's TERMINAL
    #: STATUS: an offline run's discovery early-returns an empty candidate list, so the loop
    #: quiesces and ``driver.run()`` returns cleanly — a clean return with no reason set reads
    #: as ``done``. Set from :meth:`RunSupervisor._build_runner` via :meth:`RunSupervisor.start`.
    offline_reason: str = ""
    #: Where THIS run's terminal record belongs, bound when the run started.
    #:
    #: Load-bearing, not a cache. :func:`_terminal_record_path` resolves
    #: ``store.results_dir()``, which is scoped to the ACTIVE repository+branch workspace, and
    #: the terminal write happens after the run has gone non-active -- at which point a
    #: retarget is admitted again (``routes._ACTIVE_RUN_STATUSES`` holds only the in-flight
    #: statuses). Resolving at write time could therefore file this run's outcome under a
    #: DIFFERENT repository and leave its own workspace with no record at all. Bound at the
    #: same instant as the driver's ``archive_root``, so the record and the archive can never
    #: land in different workspaces.
    record_path: Path | None = None
    #: True when this state was read back from the in-flight record of a run that is live
    #: outside this supervisor.
    #:
    #: That is a DIFFERENT live process -- the gateway, when this one is the stdio MCP server, or
    #: an old gateway still alive during an overlapping restart -- or, only where one process
    #: builds more than one supervisor, a run another supervisor of this process started (see
    #: :data:`_LIVE_RUNS`). A record naming this process with no such run behind it is never this
    #: state: it reads as interrupted. The owner holds the run's thread, so
    #: :meth:`RunSupervisor.status` does not apply its "no thread behind it" guard to this state,
    #: and re-reads the record instead of serving it from memory: the answer then follows the run
    #: to its terminal record, or to the interrupted error once the writer is gone. A run this
    #: process starts replaces the state, which clears this.
    owned_elsewhere: bool = False


#: Stands in for one activity string the redactor could not scan. A placeholder rather than a
#: dropped field, so the feed keeps its shape and the operator still sees the run progressing.
_UNSCANNED = "[withheld: redaction unavailable]"


def _credentials_are_unconfined() -> str:
    """Return a refusal reason unless effective strict isolation or risk consent permits a run.

    The provider inherits ``agent.sandbox``, clamped by the governance floor. Only
    ``strict`` hides all required credential stores: ``cc`` leaves SSH and GitHub CLI
    credentials visible, while ``auto`` and ``standard`` also expose AWS credentials.
    Repository-controlled instructions must not reach those credentials unattended.

    An unreadable config fails closed. The operator can acknowledge the residual risk
    with ``acceptUnsandboxedAgentRisk`` (default OFF, only the explicit boolean ``True``
    opts in). An empty result therefore means either strict isolation or explicit consent.
    """
    if _unsandboxed_agent_accepted():
        return ""
    try:
        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.sandbox import effective_sandbox_mode

        mode = effective_sandbox_mode(KiroCrewConfig.load().agent.sandbox)
    except Exception as exc:  # noqa: BLE001 — an unverifiable sandbox is an unconfined one
        return f"the gateway sandbox setting could not be read ({type(exc).__name__})"
    if mode != "strict":
        return (
            f"the gateway sandbox is {mode or 'unset'!r} — the auto-improvement "
            f"provider path requires a sandbox.min_level governance floor of 'strict' "
            f"(credential-hiding profile) "
            f"or the explicit acceptUnsandboxedAgentRisk opt-in"
        )
    return ""


def _unsandboxed_agent_accepted() -> bool:
    """The ``acceptUnsandboxedAgentRisk`` flag. OFF unless explicitly turned on.

    Fail-closed and compared with ``is True`` (not truthiness) so a stray string or ``1``
    does not opt in — same contract as ``pr_watchers._watcher_egress_accepted``.
    """
    config = store.read_json(store.config_path(), {}) or {}
    return bool(config.get("acceptUnsandboxedAgentRisk") is True)


def _refuse_without_gate_pytest() -> None:
    """Refuse a run or calibration when the gate interpreter cannot run pytest.

    Otherwise every candidate is recorded as the agent's invalid test while no test
    ever ran. ``RuntimeError`` so the start route answers 409 with the message.
    """
    problem = deps.gate_pytest_problem()
    if problem:
        raise RuntimeError(f"refusing to start: {problem}")


def _terminal_record_path() -> Path:
    """Where the ACTIVE workspace's last terminal record lives, beside the archive's metadata.

    Resolved per call, never module-cached: ``store.results_dir()`` is scoped to the active
    repository+branch, so a cached value would point a second target's record at the first
    one's directory.

    Who calls it matters. :meth:`RunSupervisor._hydrate_terminal_record` calls it live, and
    should: it answers "what happened in the workspace I am looking at NOW". A RUN must not --
    it binds the answer once, into ``RunState.record_path``, so a retarget cannot move its
    outcome to another repository between the terminal transition and the write.
    """
    return store.results_dir() / TERMINAL_RECORD_NAME


#: The ``pid_t`` ceiling. A larger PID on disk is not a process, and ``os.kill`` overflows on it.
_PID_MAX = 2**31 - 1


class _LiveRuns:
    """Run ids THIS process image started whose terminal record is not written yet.

    The in-app restart ends in ``os.execv``, which replaces the image but keeps the PID and the
    process start time, so the in-flight record of a run it cut off still names this process,
    and :func:`pid_identity_alive` calls that writer alive. A fresh import is the one thing an
    exec guarantees (``safety_override._IMAGE_TOKEN`` relies on the same fact), so this registry
    is empty in the new image: a record naming this process whose run is not here has no thread
    behind it. Counted, because two supervisors of one process can mint the same id in one second.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def add(self, run_id: str) -> None:
        with self._lock:
            self._counts[run_id] = self._counts.get(run_id, 0) + 1

    def discard(self, run_id: str) -> None:
        with self._lock:
            left = self._counts.get(run_id, 0) - 1
            if left > 0:
                self._counts[run_id] = left
            else:
                self._counts.pop(run_id, None)

    def __contains__(self, run_id: object) -> bool:
        with self._lock:
            return run_id in self._counts


#: Added by :meth:`RunSupervisor.start` before it writes the in-flight record, discarded only
#: after the run's terminal record is written, so a reader never finds the in-flight record of a
#: live run of this process without its entry.
_LIVE_RUNS = _LiveRuns()


def _in_flight_writer_alive(record: dict[str, Any]) -> bool | None:
    """Whether the run an in-flight record names is still live: ``True``, ``False`` or ``None``.

    ``False`` when nothing is behind the run any more, which is a run a restart cut off: the
    writer is confirmed gone -- its PID names no process, or names a later one -- or the record
    names THIS process but no run of this process image wrote it, as after an in-place restart
    (see :class:`_LiveRuns`). ``True`` while the run is live elsewhere: a reader in another
    process (the stdio MCP server reads this same file) is looking at that process's run, or a
    second supervisor of this process at a run the first started. ``None`` when nothing here can
    tell: the PID belongs to another PID domain (another host sharing the data home, a replaced
    container), or the record names no writer this module would have written. The judgement of
    another process is :func:`pid_identity_alive`, the one
    ``cron_inflight.RunningMarker.owner_alive`` makes for a cron run's in-flight marker.
    """
    pid = record.get("pid")
    domain = record.get("pid_domain")
    start = record.get("pid_start")
    if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid <= _PID_MAX:
        return None
    if not isinstance(domain, str) or not (start is None or isinstance(start, str)):
        return None
    alive = pid_identity_alive(pid, domain, start)
    if alive and pid == os.getpid():
        return str(record.get("run_id") or "") in _LIVE_RUNS
    return alive


def _left_by_this_process(record: dict[str, Any]) -> bool:
    """Whether a record names exactly this process: its PID, PID domain and start identity.

    Only this process image, or the one an in-place restart replaced with it, can write all
    three. For an in-flight record with no run of this image behind it, that is the exec case.
    """
    if record.get("pid") != os.getpid():
        return False
    domain, start = current_process_identity()
    return (
        start is not None
        and record.get("pid_domain") == domain
        and record.get("pid_start") == start
    )


def _a_run_thread_is_alive() -> bool:
    """Whether a run's worker thread is alive in this process, under any supervisor.

    A run's thread outlives an app disable or update: the unload re-imports this module with an
    empty `_LIVE_RUNS`, so that run's in-flight record alone reads as one a restart cut off. The
    prefix is the thread name `start()` gives a run (`auto-improvement-<run_id>`).
    """
    return any(t.name.startswith("auto-improvement-run-") for t in threading.enumerate())


def _sweepable_clone(config: dict[str, Any]) -> Path | None:
    """The clone a new run may clear a killed run's worktrees from, or ``None``.

    Only the clone setup-clone recorded in ``config["clone"]`` (a key only that setup path
    writes), and only while it is exactly the folder setup-clone makes for the configured
    ``target_url`` and carries the identity setup-clone writes for that repository: any other
    repository is the person's. And none while an earlier run's
    thread is alive in this process or any workspace's in-flight record names a writer that
    may still be alive, because a run that is still stopping owns its worktrees. Called
    before this run's own thread and in-flight record exist.
    """
    recorded = str(config.get("clone") or "").strip()
    if not recorded:
        return None
    clone = Path(recorded).resolve()
    spec, _err = clone_setup.validate_target_url(str(config.get("target_url") or ""))
    # The resolved clone itself must sit in the scratch folder: a link planted there resolves
    # to its target, and that target's parent is not the scratch folder.
    if spec is None or clone.name != spec.dir_name:
        return None
    if clone.parent != store.scratch_path().resolve():
        return None
    try:
        identity = clone_setup._local_config_values(clone, clone_setup._CLONE_IDENTITY_KEY)
    except clone_setup.IsolationProbeError:
        return None
    if identity != [clone_setup._clone_identity(spec)]:
        return None
    if _a_run_thread_is_alive():
        logger.info(
            "%s: an earlier run's thread is still live; its worktrees are kept", store.APP_NAME
        )
        return None
    for path in (store.data_dir() / "repos").glob(f"*/results/{TERMINAL_RECORD_NAME}"):
        record = store.read_json(path, None)
        if not (isinstance(record, dict) and record.get("in_flight") is True):
            continue
        if _in_flight_writer_alive(record) is not False:
            logger.info(
                "%s: run %s may still be live; its worktrees are kept",
                store.APP_NAME,
                record.get("run_id") or "?",
            )
            return None
    return clone


def _as_count(value: Any) -> int:
    """A non-negative counter read back off disk, or ``0``.

    Not :func:`_pos_int`: that helper substitutes its default for anything ``<= 0`` because
    its callers are budget caps where zero is meaningless. Here zero is the MOST important
    value -- ``cycle: 0`` is what an offline run records -- so it must survive the round trip.

    ``OverflowError`` is in the tuple, not only ``TypeError``/``ValueError``: this reads
    JSON off disk, ``json.loads`` turns ``1e309`` into ``float('inf')``, and ``int(inf)``
    raises ``OverflowError`` -- which the usual two-name tuple does NOT catch. Measured.
    Raised by the GPT review of this branch.
    """
    try:
        out = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return out if out > 0 else 0


def _redact_activity(value: Any) -> Any:
    """Redact credentials / exfiltration URLs from anything entering the activity feed.

    The feed is an EGRESS PATH the drift guard cannot see: it walks redactor call sites,
    and this module had none. Every entry is served verbatim by ``RunSupervisor.status()``
    -> ``GET /run`` -> ``activityLine`` in the browser, and the strings inside are raw
    model output — assistant text and the ``command`` of a bash tool call. A credential
    the discovery agent reads out of the target clone and quotes in its turn would cross
    to the dashboard unscanned, which is exactly the class of text
    ``pr_watchers._redact`` and ``routes._redact_for_display`` already scan.

    Recursive because the agent event is a nested dict (``{"agent": {"detail": ...}}``);
    redacting only the top level would miss the field that actually carries the text.

    FAIL-CLOSED. An earlier revision failed OPEN here, reasoning that this feed is the
    operator's only live view and "nothing here leaves the host". The second half was wrong:
    ``status()`` puts this list straight into the ``GET /run`` JSON, so it is served to a
    browser — the same egress boundary ``routes._redact_for_display`` already fails CLOSED on.
    Measured with a raising redactor: ``aws_secret_access_key=…`` reached the response payload
    verbatim. Raised by the GPT review of this branch.

    Failing closed does NOT blank the feed — that was the real concern behind the original
    choice. Each unscannable STRING becomes a fixed placeholder while the event's structure,
    timestamps and every other field survive, so the operator still sees that a run is
    progressing and what kind of step it is on.
    """
    # Function-local ON PURPOSE despite `top-level-imports`. The `try/except` around
    # the import IS the fail-closed mechanism: if
    # the redactor cannot be imported, this returns a placeholder and the run keeps going with
    # nothing unscanned served. Hoisted to module scope, the same failure becomes an
    # ImportError at MODULE LOAD, which takes the whole app's backend down instead of
    # degrading one field — strictly worse for an egress guard whose entire job is to never
    # fail open. The rule's own intent (make dependencies visible) is served by this comment.
    try:
        from kiro_crew.security import redact
    except Exception:  # noqa: BLE001 - cannot scan → do not serve unscanned agent text
        return _UNSCANNED if isinstance(value, str) else value
    if isinstance(value, str):
        try:
            return redact(value)
        except Exception:  # noqa: BLE001
            return _UNSCANNED
    if isinstance(value, dict):
        return {k: _redact_activity(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_activity(v) for v in value]
    return value


class RunSupervisor:
    """Owns at most one in-flight spine run and the state the routes report on."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = RunState()
        self._thread: threading.Thread | None = None
        #: Set under ``_lock`` from the moment a worker is committed to until it is
        #: actually running, closing the window where ``Thread.is_alive()`` is still False
        #: for an assigned-but-unstarted thread. See :meth:`_in_flight`.
        self._reserved = False
        self._driver: Any = None
        self._stop_requested = False
        #: Bumped under ``_lock`` by every :meth:`stop`. A start records it when it is
        #: admitted and launches only if it is unchanged, so a stop that lands while the
        #: driver is still being built (no thread to signal yet) still holds.
        self._stop_seq = 0
        #: WHY the last :meth:`_build_runner` call produced no agent runner, or ``""``.
        #: Written on EVERY call so it is self-clearing: a previous offline run cannot leak
        #: its reason into a later run whose runner came online. Read by :meth:`start`, which
        #: copies it onto that run's :class:`RunState`.
        self._offline_reason = ""
        self._hydrate_terminal_record()

    def _hydrate_terminal_record(self, *, replacing: RunState | None = None) -> None:
        """Seed ``_state`` from the last run's persisted record.

        Called from ``__init__``, and again from :meth:`status` only while ``_state`` is a run
        that is live outside this supervisor (``replacing`` is that state). Reading once at
        construction is what keeps :meth:`status` a cheap in-memory read for every run of this
        supervisor. Without it the record would be
        written and never shown: a gateway restart after a failed run reports ``idle``, which is
        the "nothing persisted, no trace after a restart" half of the reported defect --
        persisting a record nobody reads back fixes nothing.

        An ``in_flight`` record is judged by :func:`_in_flight_writer_alive`. Nothing behind it --
        its writer gone, or the record naming this process with no run of this process behind
        it, as after an in-place restart -- it is a run a restart cut off and reads as an error.
        Live elsewhere -- the stdio MCP server reading during a gateway run -- it reads as
        running, re-read on each :meth:`status`. Not judgeable here, it is ignored. A record
        naming exactly this process from before an in-place restart is also written back as the
        interrupted terminal record, since only this image can tell that its writer is gone.

        Best-effort by construction. A missing, unreadable or malformed record, a non-terminal
        one not marked ``in_flight``, or an ``in_flight`` one whose writer cannot be judged leaves
        the supervisor idle, which is the pre-existing behaviour, and this NEVER raises:
        it runs inside the process-wide singleton every run route resolves through, so a
        failure here would take out run reporting entirely rather than degrade it -- and
        because ``get_supervisor()`` caches only on success, one raise would 500 EVERY
        subsequent request, not just the first. That guarantee is STRUCTURAL: the whole body is
        inside the ``try``, not just the read, so a coercion that turns out to be non-total
        (``int(float('inf'))`` raising ``OverflowError`` was exactly that) degrades to idle
        instead of wedging the app.

        COST, stated plainly: this is the only I/O in the supervisor's construction. The
        gateway builds the singleton once, in the app's startup hook, and any other first caller
        of ``get_supervisor()`` pays the same: two small reads, the ``store`` directory
        ``mkdir``s and, for an in-flight record, a PID probe, plus one write after an in-place
        restart. Once per process, on a document of a few hundred bytes, and off the event loop:
        every coroutine that resolves the supervisor does so inside ``asyncio.to_thread``. The
        alternative -- reading on the idle path of :meth:`status` -- pays it on every poll. Only a
        run that is live outside this supervisor pays it per :meth:`status` call: the MCP server
        while the gateway's run is live, and a gateway only while another process that wrote the
        record is still alive, as in an overlapping restart.
        """
        try:
            record = store.read_json(_terminal_record_path(), None)
            if not isinstance(record, dict):
                self._adopt(RunState(), replacing)
                return
            status = str(record.get("status") or "")
            in_flight = record.get("in_flight") is True
            writer_alive = _in_flight_writer_alive(record) if in_flight else None
            if (in_flight and writer_alive is None) or (
                not in_flight and status not in _PERSISTABLE_STATUSES
            ):
                self._adopt(RunState(), replacing)
                return
            interrupted = writer_alive is False
            owned_elsewhere = writer_alive is True
            numbers = (
                record.get("cycle"),
                record.get("kept"),
                record.get("drafted"),
                record.get("started_at"),
                record.get("finished_at"),
            )
            if any(isinstance(n, float) and not math.isfinite(n) for n in numbers):
                # A non-finite number means the document is corrupt, and coercing it is worse
                # than declining it: `json.loads` turns `1e309` into `inf`, which passes
                # `_pos_float`'s `> 0` guard untouched and would be re-serialized into the
                # `GET /run` response as the literal `Infinity` -- not valid JSON, so the
                # browser's `JSON.parse` rejects the WHOLE payload and the app shows nothing.
                # Declining the record leaves the supervisor idle, which is what every other
                # corrupt-record path already does.
                logger.warning(
                    "%s: ignoring the terminal run record -- it carries a non-finite number",
                    store.APP_NAME,
                )
                self._adopt(RunState(), replacing)
                return
            if interrupted:
                # A run a restart cut off is reported as failed, never as live: no thread of any
                # process is behind it, and it is not resumed.
                status = STATUS_ERROR
            elif owned_elsewhere:
                status = STATUS_RUNNING
            self._adopt(
                RunState(
                    status=status,
                    run_id=str(record.get("run_id") or ""),
                    cycle=_as_count(record.get("cycle")),
                    kept=_as_count(record.get("kept")),
                    drafted=_as_count(record.get("drafted")),
                    error=INTERRUPTED_BY_RESTART if interrupted else str(record.get("error") or ""),
                    started_at=_pos_float(record.get("started_at"), 0.0),
                    finished_at=_pos_float(record.get("finished_at"), 0.0),
                    offline_reason=str(record.get("offline_reason") or ""),
                    owned_elsewhere=owned_elsewhere,
                ),
                replacing,
            )
            if interrupted and replacing is None and _left_by_this_process(record):
                # The record names this very image: an in-place restart cut the run off and kept
                # the PID and start time, so for a reader in another process (the stdio MCP
                # server) that writer is alive and the run reads as live. Only this image knows it
                # is not, so it saves the outcome it just read, once, from its first read.
                self._persist_terminal_state()
        except Exception:  # noqa: BLE001 -- see docstring: must not break every run route
            logger.warning(
                "%s: could not restore the terminal run record", store.APP_NAME, exc_info=True
            )

    def _adopt(self, restored: RunState, replacing: RunState | None) -> None:
        """Install a state read back from disk, unless a run of this supervisor owns ``_state``.

        ``replacing`` is the state a re-read in :meth:`status` was taken for. The record is read
        outside the lock, and a run this supervisor starts meanwhile replaces that state and may
        already have written the record, so the read is dropped instead of filed over it.
        """
        with self._lock:
            if replacing is None or self._state is replacing:
                self._state = restored

    # ── progress sink (called from the worker thread) ─────────────────────────

    def _on_progress(self, event: dict[str, Any]) -> None:
        """Absorb one driver progress event into :class:`RunState`.

        Runs on the WORKER thread, so every field it touches is written under the lock.
        Total-ordering matters for the counters: ``cycle`` may arrive without a stage and
        vice versa, so each key is applied independently rather than replacing the state.
        """
        with self._lock:
            st = self._state
            if "cycle" in event:
                try:
                    st.cycle = int(event["cycle"])
                except (TypeError, ValueError):
                    pass
            if "stage" in event:
                st.stage = str(event.get("stage") or "")
            if isinstance(event.get("preflight"), dict):
                st.preflight = dict(event["preflight"])
            if isinstance(event.get("budget"), dict):
                st.budget = dict(event["budget"])
            if isinstance(event.get("quiescence"), dict):
                st.quiescence = dict(event["quiescence"])
            if isinstance(event.get("cr_filed"), dict):
                st.drafted += 1
            st.activity.append({"t": time.time(), **_redact_activity(event)})

    def _on_agent_activity(self, event: dict[str, Any]) -> None:
        """Agent-turn feed (tool uses, assistant text) — the same ring buffer.

        Without this the UI shows "proposing fixes…" for twenty minutes with no sign
        the agent is alive. Tagged so the frontend can render it differently.
        """
        with self._lock:
            self._state.activity.append({"t": time.time(), "agent": _redact_activity(event)})

    # ── construction (blocking; called from the route's worker thread) ────────

    def _build_runner(self, *, stop_check) -> Any:
        """Build the app's member team on the gateway, or return None (offline).

        ``import kiro_crew.acp`` FIRST: there is a known circular import that only
        resolves when the acp package is imported before ``create_provider_factory()``
        is reached. Importing it here, ahead of the availability probe, is what keeps
        this from failing on a cold gateway.
        """
        import kiro_crew.acp  # noqa: F401  # circular import — must precede the factory

        from ..spine.agent_runner import SessionAgentRunner

        if SessionAgentRunner.available():
            # Unattended repository execution requires effective strict isolation or
            # explicit risk consent before constructing the member team. Lesser profiles
            # expose credentials. Watchers retain their separate egress acknowledgement.
            unconfined = _credentials_are_unconfined()
            if unconfined:
                logger.warning(
                    "%s: refusing the provider-backed agent runner — %s, so an agent-run "
                    "command could read credential stores and exfiltrate. Running OFFLINE. "
                    "Set the governance `sandbox.min_level` floor to 'strict', "
                    "or set `acceptUnsandboxedAgentRisk` to acknowledge the residual risk.",
                    store.APP_NAME,
                    unconfined,
                )
                self._offline_reason = (
                    f"the provider-backed agent runner was refused because {unconfined}"
                )
                return None
            from .crew import build_runner

            try:
                runner = build_runner(stop_check=stop_check, on_activity=self._on_agent_activity)
            except Exception as exc:
                self._offline_reason = f"member team unavailable: {exc}"
                logger.warning("%s: %s", store.APP_NAME, self._offline_reason)
                return None
            # Verify both app-owned role templates before dispatching any assignment.
            # FAIL CLOSED on the returned bool: an unknown agent name does not error, it
            # silently activates the DEFAULT agent — which carries the full kirocrew-core
            # toolset including `spawn_sub_agents`. Ignoring this result lets an unwritable
            # agent dir quietly widen an unattended agent's tool scope to everything, which
            # is the opposite of what registering it is for.
            if not runner.ensure_agent_registered():
                # OFFLINE, not the subprocess fallback. Falling through here lets a
                # configured provider whose agent registration failed downgrade silently
                # to `claude -p` — bypassing the provider's own permission gate even
                # though a provider EXISTS. The hole is reachable, not theoretical:
                # `available()` True with `ensure_agent_registered()` False is a state
                # `_build_runner` sees here. The fallback is only defensible when there
                # is NO provider to route through.
                logger.warning(
                    "%s: could not register the tool-restricted agent — running OFFLINE "
                    "rather than falling back to the subprocess agent, because a provider "
                    "is configured and its permission gate must not be bypassed",
                    store.APP_NAME,
                )
                self._offline_reason = (
                    "the tool-restricted member templates could not be registered, and falling "
                    "back to the subprocess agent would bypass the configured provider's "
                    "permission gate"
                )
                return None
            self._offline_reason = ""
            return runner
        # NO subprocess fallback. The fallback's stated purpose — "the only path that authors
        # fixes when no in-process provider is configured" — describes a state that cannot
        # occur.
        # `SessionAgentRunner.available()` is `cfg.create_provider_factory() is not None`, and
        # `create_provider_factory` has exactly two returns (`AcpProvider(...)` and `_acp`) and
        # NEVER returns None — verified by inspecting its source. So `available()` is False only
        # when the config load or the factory RAISES, i.e. a broken install rather than an
        # unconfigured one, and in that state shelling out to `claude -p` with
        # `--dangerously-skip-permissions` is the wrong answer anyway: it runs an unattended
        # agent outside the provider's permission gate precisely when the platform is unhealthy.
        # Running OFFLINE (no fabricated fixes) is the honest outcome. Removing the selection
        # rather than the class keeps `AgentRunner` available for a future caller that can route
        # it properly.
        logger.warning(
            "%s: no provider-backed agent runner available — running offline (the subprocess "
            "fallback is deliberately not used: it would bypass the provider permission gate)",
            store.APP_NAME,
        )
        self._offline_reason = (
            "no provider-backed agent runner is available: SessionAgentRunner.available() is "
            "False, which means the gateway config load or the provider-factory construction "
            "raised rather than that no provider is configured"
        )
        return None

    def _build_driver(self, config: dict[str, Any]) -> Any:
        """Build the profile + driver for ``config``. Raises on a refusal condition.

        Every path in here is blocking (git, config load, provider probe), which is why
        the routes call ``start`` through :func:`asyncio.to_thread`.

        Holds the CLONE LOCK for the duration. This function runs ``git checkout -B`` on
        the shared clone — the exact operation ``commit.clone_lock`` exists to serialize —
        and the run-status gate is not a substitute: a run is not yet "running" while this
        is still doing git work, so a Start click could land inside the draft route's
        materialize → commit → draft window and move HEAD under it. The lock is an
        ``RLock`` precisely so a caller that already holds it does not self-deadlock here —
        which is what lets :meth:`_calibrate_loop` hold the lock across its whole body and
        still reach the profile build. Note this method's lock does NOT reach that path on
        its own: calibration has its own checkout and does not call through here.
        Raised by the GPT review.
        """
        from ..profiles import build_profile
        from ..spine.driver import BudgetCaps, Driver
        from .commit import clone_lock

        with clone_lock():
            return self._build_driver_locked(config, build_profile, BudgetCaps, Driver)

    def _build_driver_locked(
        self, config: dict[str, Any], build_profile: Any, BudgetCaps: Any, Driver: Any
    ) -> Any:
        """The body of :meth:`_build_driver`, which owns the clone lock. Split out so the
        lock acquisition is a single visible statement rather than an indent over 100
        lines — and so a future edit cannot add an early ``return`` that skips it."""
        candidate_admission = parse_command(config.get("candidateAdmissionCommand"))
        _refuse_without_gate_pytest()

        # Put the clone on the CONFIGURED branch BEFORE building the profile. A fresh
        # clone sits on the repo default (main); a run targeting another branch would
        # otherwise measure and try to fix the WRONG tree — dogfooding on
        # feat/auto-improvement-app against a main clone matched zero allowlisted files
        # because main has no app subtree.
        #
        # Ordering is load-bearing, not cosmetic: the profile resolves `scopeDiffBase`
        # in its CONSTRUCTOR via `scoped_relpaths(clone, base)`, which diffs
        # `base...HEAD`. Built before the checkout, HEAD is still the default branch, so
        # that diff comes back empty, `scoped_relpaths` returns None ("no scope"), and
        # the edit fence silently widens from "what this branch changed" to the whole
        # repo. Checking out first makes the scope reflect the branch actually under
        # test.
        clone_dir = str(config.get("clone") or "").strip()
        branch = str(config.get("branch") or "").strip() or "main"
        if clone_dir:
            clone_path = Path(clone_dir)
            # These preconditions precede checkout because checkout itself touches refs and
            # the worktree. Preserve the established PermissionError contract for a live
            # push URL instead of surfacing it later as a wrong-revision RuntimeError.
            if not clone_setup._repository_is_safe(clone_path):
                raise PermissionError(
                    "refusing to start: repository metadata failed safety verification — "
                    "re-run repository setup"
                )
            if not clone_setup._push_disabled(clone_path):
                raise PermissionError(
                    "refusing to start: the clone's push is not disabled — re-run repository setup"
                )
            # Best-effort: log a failure but still start, EXCEPT when a diff scope was
            # requested — there, a failed checkout would compute the scope against the
            # wrong HEAD, and silently running unscoped is the outcome the operator was
            # trying to avoid by setting it.
            ok, note = clone_setup.checkout_branch(clone_path, branch)
            if not ok:
                # RAISE on any failed checkout, not only when scopeDiffBase is set.
                # `checkout_branch` already tries the remote-tracking ref AND a local ref
                # (see its own fallbacks), so a False here means the configured branch is
                # reachable NOWHERE — and starting an edit-and-push loop against whatever
                # HEAD the clone happens to hold would discover, edit, and push the WRONG
                # branch's code, the exact silent-wrong-branch harm the checkout exists to
                # prevent. A scopeDiffBase makes it worse (a mis-scoped edit fence), but the
                # base case is already unsafe.
                scoped = str(config.get("scopeDiffBase") or "").strip()
                extra = (
                    " and the configured scopeDiffBase would resolve against the wrong HEAD"
                    if scoped
                    else ""
                )
                raise RuntimeError(
                    f"refusing to start: could not check out {branch} ({note}) — the run "
                    f"would operate on the wrong revision{extra}"
                )
            logger.info("%s: %s", store.APP_NAME, note)

        profile = build_profile(config)  # raises ValueError when no clone is configured

        # The #1 safety control, re-asserted before anything is spawned. Same predicate
        # the driver uses, so the two checks cannot drift apart.
        if not profile.isolation.push_disabled():
            raise PermissionError(
                "refusing to start: the clone's push is not disabled — re-run repository setup"
            )

        caps = BudgetCaps(
            max_cycles=_pos_int(config.get("maxCycles"), DEFAULT_MAX_CYCLES),
            max_hours=_pos_float(config.get("maxHours"), DEFAULT_MAX_HOURS),
            max_cost_usd=_pos_float(config.get("maxCostUsd"), DEFAULT_MAX_COST_USD),
            # Consecutive no-keep cycles before the run calls the region mined out.
            # Exposed because it, not maxCycles, is the RIGHT way to end a run early:
            # it stops when there is nothing left to find instead of at an arbitrary
            # count. Left at the spine's default (3) unless configured.
            quiesce_after=_pos_int(config.get("quiesceAfter"), BudgetCaps.quiesce_after),
            # One wide + one deep proposal per cycle by default: each deep proposal is a
            # real agent call, and a 6-wide fan-out on a first run spends six times the
            # money to learn the same thing about whether the loop works at all.
            proposer_wide=_opt_int(config.get("proposerWide"), 1),
            proposer_deep=_opt_int(config.get("proposerDeep"), 1),
            measure_reps=_opt_int(config.get("measureReps"), None),
            reproduce_reps=_opt_int(config.get("reproduceReps"), None),
            band_cap_ms=_opt_float(config.get("bandCapMs"), None),
        )

        stop_check = self._stop_check
        agent_runner = self._build_runner(stop_check=stop_check)

        scratch = store.scratch_dir()
        return Driver(
            profile=profile,
            clone=Path(profile.clone_path),
            branch=branch,
            archive_root=store.results_dir(),
            ledger_path=store.ledger_path(),
            pr_queue_dir=store.pr_queue_dir(),
            # Worktrees are disposable and can be large — scratch, never the data dir
            # (which the do-not-pollute snapshot watches).
            worktree_root=scratch / "worktrees",
            caps=caps,
            on_progress=self._on_progress,
            agent_runner=agent_runner,
            logger=logging.getLogger("auto_improvement.driver"),
            # STRICT by default (03_metric §7.1): a canary that does not clear the band
            # means the ruler was never proven on this target, and a perf "win" measured
            # by an unproven ruler is exactly the unmeasured change this app exists to
            # refuse. It defaulted to advisory on the argument that strictness would also
            # halt bug-track runs — but `Driver.run` skips Phase-1 preflight entirely for
            # the bug track, so a strict canary never reaches one. With no cost to pay,
            # the contract wins; the flag stays as an explicit operator opt-out for a
            # target whose suite genuinely cannot force a measurable win.
            canary_advisory=_as_bool(config.get("canaryAdvisory"), False),
            direct_commit=_as_bool(config.get("directCommit"), False),
            candidate_admission=candidate_admission,
            own_clone=_sweepable_clone(config),
        )

    def _in_flight(self) -> bool:
        """Whether a run or calibration owns the supervisor. Caller must hold ``_lock``.

        Checks an explicit RESERVATION as well as thread liveness, because
        ``Thread.is_alive()`` is False for a thread that has been created and assigned but not
        yet ``start()``ed — and both entry points assigned under the lock and started after
        releasing it. In that window every liveness guard read "inactive", so two concurrent
        requests could both pass and two workers would mutate the same clone and overwrite
        each other's ``RunState``. Verified directly: an unstarted thread reports not-alive.
        Raised by the GPT review.
        """
        if self._reserved:
            return True
        return self._thread is not None and self._thread.is_alive()

    def _stop_check(self) -> bool:
        with self._lock:
            return self._stop_requested

    # ── the public API the routes call ────────────────────────────────────────

    def stop_seq(self) -> int:
        """The current stop count. Pass it to :meth:`start` as ``admitted_at``."""
        with self._lock:
            return self._stop_seq

    def start(self, config: dict[str, Any], *, admitted_at: int | None = None) -> dict[str, Any]:
        """Build the driver and launch the loop on a worker thread.

        Returns ``{"run_id", "status"}`` on success. Raises :class:`RuntimeError` when a
        run is already active or a :meth:`stop` landed after admission,
        :class:`ValueError` when no repository is configured, and
        :class:`PermissionError` when the clone's push is not disabled — the routes map
        each to a 409 with the message intact.

        ``admitted_at`` is a :meth:`stop_seq` reading taken when the caller admitted the
        request; omitted, admission is the entry to this call.

        Order matters: the driver is built (and every refusal raised) BEFORE the thread
        is created, so a refusal leaves the supervisor exactly as it was.
        """
        with self._lock:
            if admitted_at is None:
                admitted_at = self._stop_seq
            if self._in_flight():
                raise RuntimeError(f"a run is already active (run_id={self._state.run_id})")

        driver = self._build_driver(config)
        run_id = f"run-{int(time.time())}"
        # Bind this run's terminal-record path NOW, immediately after `_build_driver` bound the
        # driver's `archive_root` to `store.results_dir()`. Both name the active workspace, so
        # binding them at the same instant is what guarantees the record and the archive cannot
        # end up in different repositories' subtrees. Resolved outside the lock because
        # `store.results_dir()` touches the filesystem. See `RunState.record_path`.
        record_path = _terminal_record_path()

        with self._lock:
            # Re-check under the lock: two concurrent POSTs could both pass the probe
            # above while the slow _build_driver ran outside it.
            if self._in_flight():
                raise RuntimeError(f"a run is already active (run_id={self._state.run_id})")
            if self._stop_seq != admitted_at:
                # A stop (or the app being disabled) landed while the driver was built.
                raise RuntimeError("the run was stopped before it started")
            self._driver = driver
            self._stop_requested = False
            self._state = RunState(
                status=STATUS_RUNNING,
                run_id=run_id,
                started_at=time.time(),
                # Captured from the just-built driver's runner selection. Read here rather
                # than in the worker thread so the run OWNS the reason from the moment it
                # exists, and a later ``_build_runner`` call cannot change this run's answer.
                offline_reason=self._offline_reason,
                record_path=record_path,
            )
            self._state.activity.append({"t": time.time(), "note": f"run {run_id} starting"})
            if self._offline_reason:
                # Surfaced at the START, not only at the end. The feed is the operator's live
                # view, and the ``logger.warning`` that names this reason goes to the
                # process's stdout/stderr pipe -- which a supervised gateway does not capture
                # into its log file -- so without this entry the reason exists nowhere the
                # operator can reach. A run in this state cannot discover anything: the
                # profile's discovery early-returns an empty candidate list on a ``None``
                # runner, so every cycle is empty by construction.
                self._state.activity.append(
                    {
                        "t": time.time(),
                        "error": _redact_activity(
                            f"agent runner OFFLINE -- this run cannot discover anything: "
                            f"{self._offline_reason}"
                        ),
                    }
                )
            thread = threading.Thread(
                target=self._run_loop,
                args=(driver, run_id),
                name=f"auto-improvement-{run_id}",
                daemon=True,  # never block gateway shutdown on a long measurement
            )
            self._thread = thread
            self._reserved = True
        # Written before the thread exists, so the run's own terminal write always lands after
        # it and overwrites it. A restart in between leaves this record, and the next process
        # reports the run as interrupted instead of showing nothing. The record names this
        # process, so a reader in another one (the stdio MCP server) sees a live run, not that.
        # Registered first, so no reader finds this record while the run is missing from
        # `_LIVE_RUNS` and calls it the leftover of an in-place restart.
        _LIVE_RUNS.add(run_id)
        self._persist_terminal_state(in_flight=True)
        try:
            thread.start()
        except BaseException as exc:
            # A spawn failure must not wedge the supervisor as permanently busy, and must not
            # leave the in-flight record behind: the next process would report a run that never
            # started as cut off by a restart. Record the failure as the run's terminal state.
            # The reservation is released only once that record is written. A `calibrate()` or
            # `start()` admitted earlier would own `_state`: `_fail` would mark the newcomer
            # failed, and the write would file the newcomer's snapshot as this run's record.
            # The thread is dropped first because it never ran: a `stop()` meanwhile finds no
            # run, rather than writing `stopping` over the failure before it is saved.
            with self._lock:
                self._thread = None
            try:
                self._fail(exc)
                self._persist_terminal_state()
            finally:
                _LIVE_RUNS.discard(run_id)
                with self._lock:
                    self._reserved = False
            raise
        return {"run_id": run_id, "status": STATUS_RUNNING}

    def calibrate(self, config: dict[str, Any]) -> dict[str, Any]:
        """Run Phase 1 — prove the ruler — on a worker thread.

        Collects untouched-baseline samples through the profile's ruler, computes
        ``noise_band = max(2sigma, floor)``, then forces the canary (a known win)
        and requires it to clear that band. Writes ``ruler/ruler.json`` either
        way: ``calibrated`` on success, ``canary_failed`` on an untrustworthy
        harness. Reporting a failed canary honestly is the point — a run that
        optimizes against a metric it cannot trust produces confident nonsense.

        Refuses when anything is already in flight, mirroring :meth:`start`, so
        two calibrations cannot interleave writes to the same ruler file.
        """
        with self._lock:
            if self._in_flight():
                raise RuntimeError(f"a run is already active (run_id={self._state.run_id})")
            admitted_at = self._stop_seq
        _refuse_without_gate_pytest()

        run_id = f"cal-{int(time.time())}"
        with self._lock:
            if self._in_flight():
                raise RuntimeError(f"a run is already active (run_id={self._state.run_id})")
            if self._stop_seq != admitted_at:
                # A stop (or the app being disabled) landed during the pytest probe.
                raise RuntimeError("the calibration was stopped before it started")
            self._stop_requested = False
            self._state = RunState(
                status=STATUS_CALIBRATING, run_id=run_id, started_at=time.time(), stage="calibrate"
            )
            self._state.activity.append(
                {"t": time.time(), "note": f"calibration {run_id} starting"}
            )
            thread = threading.Thread(
                target=self._calibrate_loop,
                args=(dict(config or {}),),
                name=f"auto-improvement-{run_id}",
                daemon=True,
            )
            self._thread = thread
            self._reserved = True
        try:
            thread.start()
        except BaseException:
            # A spawn failure must not wedge the supervisor as permanently busy.
            with self._lock:
                self._reserved = False
            raise
        return {"run_id": run_id, "status": STATUS_CALIBRATING}

    def _calibrate_loop(self, config: dict[str, Any]) -> None:
        """Worker body. Catches everything: an escaping exception would leave the
        UI reporting ``calibrating`` forever."""
        with self._lock:
            # The thread is RUNNING now, so `is_alive()` can carry the answer from here and the
            # reservation is not needed. Released first so an early return or raise below
            # cannot leave the supervisor permanently busy.
            self._reserved = False
        try:
            from .commit import clone_lock

            # The WHOLE body under the clone lock, not just the checkout. Calibration is the
            # longest clone-holding operation in the app: a checkout followed by
            # `baseline_samples` running the target's entire suite N times. Locking only the
            # checkout would look correct while leaving the part that actually needs a stable
            # tree exposed — a manual draft mutating the clone mid-baseline yields a ruler
            # calibrated against two different revisions. `_build_driver`'s lock does NOT
            # cover this path: calibration has its own checkout and never goes through it.
            with clone_lock():

                from ..profiles import build_profile
                from ..spine.preflight import compute_noise_band
                from . import progress as progress_mod
                from . import store as store_mod

                # Same ordering requirement as `_build_driver`: calibration MEASURES the
                # suite, so it has to measure the branch the run will actually work on. A
                # baseline and noise band collected on the default branch would then be used
                # to judge candidates on a feature branch — comparing against a ruler built
                # from different code. Best-effort here (a failed checkout still calibrates
                # against current HEAD, as before) because calibration writes a ruler the
                # operator can inspect and re-run, rather than starting an edit loop.
                clone_dir = str(config.get("clone") or "").strip()
                branch = str(config.get("branch") or "").strip() or "main"
                if clone_dir:
                    ok, note = clone_setup.checkout_branch(Path(clone_dir), branch)
                    if not ok:
                        # RAISE rather than calibrate against an arbitrary HEAD: a ruler proven
                        # on the wrong branch's code is misleading, and `checkout_branch` only
                        # returns False when the branch exists nowhere. The operator fixes the
                        # branch and re-runs.
                        raise RuntimeError(
                            f"refusing to calibrate: could not check out {branch} ({note}) — "
                            "the ruler would be proven against the wrong revision"
                        )

                profile = build_profile(config)
                # Duck-wire the supervisor's stop flag onto the ruler so a Stop click
                # can interrupt calibration between measurement reps, exactly as the
                # driver does for the Phase-1 preflight path (`Driver._preflight`).
                # `calibrate` builds NO driver, so without this the ruler never sees a
                # stop and a Stop click during a long baseline flips the status to
                # `stopping` while the suite runs to completion — the "stuck
                # calibrating" symptom. The ruler treats it as optional.
                try:
                    profile.ruler.stop_check = self._stop_check  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 — a frozen/slotted ruler just runs to completion
                    pass
                clone = Path(str(config.get("clone") or ""))
                reps = _pos_int(config.get("calibrationReps"), 5)

                # Between-phase cancellation. `baseline_samples` and `measure_canary`
                # are each a multi-rep suite run, so honoring the stop only between
                # baseline reps still leaves the canary to run in full; check the flag
                # at every phase boundary and abort cleanly.
                self._raise_if_stopped()
                self._note(f"collecting {reps} baseline sample(s)")
                samples = profile.ruler.baseline_samples(base_src=clone, reps=reps)
                # A stop lands as a short/empty sample list from the ruler's own
                # between-rep check; treat that as the stop it is, not as the genuine
                # "harness produced nothing" error below.
                self._raise_if_stopped()
                if not samples:
                    raise RuntimeError("the ruler returned no baseline samples")

                raw_cap = config.get("bandCapMs")
                cap: float | None = None
                if raw_cap not in (None, ""):
                    try:
                        cap = float(str(raw_cap))
                    except (TypeError, ValueError):
                        # A garbled cap must not abort calibration; an absent cap is the
                        # documented default (no ceiling on the measured band).
                        cap = None
                band = compute_noise_band(
                    samples,
                    floor=float(getattr(profile.calibration, "noise_floor", 0.0) or 0.0),
                    cap=cap,
                )
                self._note(f"noise band = {band}")

                self._raise_if_stopped()
                self._note("running the canary (a known win must clear the band)")
                canary = profile.ruler.measure_canary(base_src=clone)
                observed = float(getattr(canary, "primary_delta", 0.0) or 0.0)
                # Reuse the SPINE's predicate rather than re-deriving it. A local
                # `abs(observed) > band` ignores both `canary.ok` and the ruler's improving
                # DIRECTION — so `POST /calibrate` writes `status="calibrated"` for two cases that
                # prove the opposite: against the spine's rule at band=10, a REGRESSION of +25
                # (minimize) clears, and so does a measurement with `ok=False`. A canary is the
                # one measurement whose sign we know a priori, so direction-blindness here defeats
                # the whole point of proving the ruler. `_canary_clears_band` already handles ok /
                # None / direction and is what Phase-1 preflight uses; a second copy is exactly how
                # the two drift apart.
                from ..spine.preflight import _canary_clears_band

                cleared = _canary_clears_band(
                    canary,
                    band=band,
                    direction=str(getattr(profile.ruler, "direction", "minimize") or "minimize"),
                )
                status = "calibrated" if cleared else "canary_failed"

                primary = {
                    "name": getattr(profile.ruler, "primary_name", ""),
                    "unit": getattr(profile.ruler, "unit", ""),
                    "direction": getattr(profile.ruler, "direction", "minimize"),
                    "label": getattr(profile.ruler, "primary_name", ""),
                }
                median = sorted(samples)[len(samples) // 2]
                ruler_doc = {
                    "status": status,
                    "primary": primary,
                    "noiseBand": {
                        "value": band,
                        "unit": primary["unit"],
                        "method": "max(2sigma, floor)",
                    },
                    "anchors": [{"name": "baseline", "value": median}],
                    "canary": {
                        "result": status,
                        "observedDelta": observed,
                        "clearedBand": cleared,
                    },
                    "battery": samples,
                    "measured": {"reps": len(samples), "median": median},
                }
                # Write to the workspace the worker was LAUNCHED for, not the one live config
                # names right now. `store_mod.ruler_dir()` re-reads config.json, and this runs
                # on a background thread: if the operator retargets (or starts another repo's
                # calibration) while this one measures, the bare call would drop this ruler into
                # a DIFFERENT workspace, overwriting its ruler with one calibrated on unrelated
                # code. Deriving the path from the captured `config` pins it.
                ruler_path = (
                    store_mod.data_dir()
                    / "repos"
                    / store_mod.workspace_key(config)
                    / "ruler"
                    / "ruler.json"
                )
                # Last boundary before the ruler write: a stop that landed during the
                # canary must not persist a ruler. A stopped calibration has proven
                # nothing, and a stale `calibrated` file would let a later run start on
                # an unproven ruler.
                self._raise_if_stopped()
                ruler_path.parent.mkdir(parents=True, exist_ok=True)
                store_mod.write_json_atomic(ruler_path, ruler_doc)

                with self._lock:
                    self._state.preflight = {
                        "noiseBand": band,
                        "baselineReps": len(samples),
                        "canaryDelta": observed,
                        "canaryCleared": cleared,
                    }
                    self._state.status = STATUS_DONE if cleared else STATUS_ERROR
                    self._state.stage = ""
                    self._state.finished_at = time.time()
                    if not cleared:
                        # An untrustworthy ruler is a REPORTED outcome, not a crash: the
                        # operator needs to see that the harness cannot measure.
                        #
                        # NOT routed through `_fail`/`_redact_activity`, and safe not to be:
                        # every interpolated value is numeric by construction (`observed` is
                        # a `float(...)`, `band` comes from `compute_noise_band`), so this
                        # string cannot carry agent-influenced text. It is also not an
                        # exception. `_fail` is for messages built from `str(exc)`, which is
                        # where untrusted content actually enters. Marked so the structural
                        # guard can tell "reviewed and safe" from "missed".
                        self._state.error = (  # redaction-exempt: numeric-only message
                            f"canary did not clear the noise band (|{observed}| <= {band}) — "
                            "the harness cannot detect a known win, so no run is trustworthy"
                        )
                    self._state.activity.append(
                        {"t": time.time(), "note": f"calibration finished: {status}"}
                    )
                # Confirm the write landed the way a reader will see it — the ruler file
                # is the contract every other component gates on, so a silent
                # disagreement here would let a run start on an uncalibrated ruler.
                if progress_mod.ruler_calibrated() != cleared:
                    logger.error(
                        "%s: ruler.json disagrees with the calibration result (expected %s)",
                        store.APP_NAME,
                        cleared,
                    )
        except _CalibrationStopped:
            # A Stop click, not a failure: record a clean terminal state. A stopped
            # calibration wrote no ruler this run (the phase-boundary checks abort
            # before the write), and — like the failure path below — it leaves any
            # ruler an earlier calibration proved untouched: a stop is as often "this
            # is taking too long" as "supersede this", so aborting must not destroy
            # prior work the operator would have to re-pay a full suite run to rebuild.
            self._mark_stopped()
        except BaseException as exc:  # noqa: BLE001 - a failure is state, not a crash
            logger.exception("%s: calibration failed", store.APP_NAME)
            self._fail(exc)

    def _raise_if_stopped(self) -> None:
        """Abort the current measurement phase if a stop has been requested.

        Raised at each calibration phase boundary so a Stop click lands between
        measurement phases rather than after the whole baseline-then-canary run
        finishes on its own. The boundary before the ruler write is best-effort: a
        stop in the window between it and the write still persists a fully proven
        ruler, which is correct — that calibration actually completed.
        """
        if self._stop_check():
            raise _CalibrationStopped

    def _mark_stopped(self) -> None:
        """Record a cooperative calibration stop as a clean terminal state (no error)."""
        with self._lock:
            self._state.status = STATUS_STOPPED
            self._state.stage = ""
            self._state.finished_at = time.time()
            self._state.activity.append({"t": time.time(), "note": "calibration stopped"})

    def _fail(self, exc: BaseException) -> None:
        """Record a TERMINAL failure: status, redacted message, finish time, feed entry.

        One helper for all three sites because the message crosses an egress boundary.
        ``status()`` puts ``error`` straight into the ``GET /run`` JSON and ``SetupPanel``
        renders it verbatim, while an exception message routinely quotes what failed — a git
        url, a subprocess argv, a path. When a run dies on an agent-influenced value holding
        a credential, that credential reached the browser: ``activity`` beside it was scanned,
        this field was not. ``_redact_activity`` is FAIL-CLOSED, so an unscannable message
        becomes a placeholder rather than being served raw; the exception TYPE is composed in
        afterwards so the operator can still tell what kind of failure it was. Raised by the
        GPT review.
        """
        detail = _redact_activity(str(exc))
        message = f"{type(exc).__name__}: {detail}"
        with self._lock:
            self._state.status = STATUS_ERROR
            self._state.error = message
            self._state.finished_at = time.time()
            self._state.activity.append({"t": time.time(), "error": message})

    def _note(self, text: str) -> None:
        """Append a progress note the UI's activity feed shows."""
        with self._lock:
            self._state.activity.append({"t": time.time(), "note": text})

    def _persist_terminal_state(self, *, in_flight: bool = False) -> None:
        """Write this run's terminal status/error/counters to disk. Call WITHOUT ``_lock``.

        With ``in_flight`` it is the record ``start()`` writes before the run's thread starts:
        the same fields with the run's live status, plus ``in_flight: true`` and the writer's
        ``pid``, ``pid_domain`` and ``pid_start`` -- the identity ``cron_inflight`` records for
        a cron run. :meth:`_hydrate_terminal_record` reads it back as a run a restart cut off
        once that writer is gone, and as that process's live run while it is alive. The terminal
        write overwrites it with a record that carries none of those keys.

        The half of the fix that outlives the process. :class:`RunState` is in-memory only, so
        before this a run's terminal status and error died with the gateway: a restart reported
        ``idle`` with no trace on disk that a run had ended at cycle 0, or why. Read back by
        :meth:`_hydrate_terminal_record` in a later process.

        The SNAPSHOT is taken under the lock and the WRITE happens outside it, because
        ``store.write_json_atomic`` fsyncs and this module's contract is that ``_lock`` is held
        for microseconds and never across blocking I/O -- every ``status()`` poll waits on it.

        Deliberately does NOT carry ``activity``: that feed is a bounded in-memory ring of raw
        model output, scanned by :func:`_redact_activity` on the way in for DISPLAY, and
        persisting it would turn a display buffer into a durable copy of agent text. What
        happened to the run is already in ``status`` and ``error``.

        Best-effort. A failed write is logged and swallowed: the outcome is already correct in
        memory, and losing the durable copy must not turn a reported failure into a second one.

        The destination is the path the RUN bound at ``start()``, not one resolved here. By the
        time this runs the terminal status is already set, so the run reads as non-active and a
        repository retarget is admitted again -- resolving now could file this outcome under a
        different repository and leave its own workspace with no record. See
        ``RunState.record_path``; the live fallback covers only a state ``start()`` cannot
        produce.
        """
        with self._lock:
            st = self._state
            path = st.record_path
            record = {
                "run_id": st.run_id,
                "status": st.status,
                "error": st.error,
                "cycle": st.cycle,
                "kept": st.kept,
                "drafted": st.drafted,
                "started_at": st.started_at,
                "finished_at": st.finished_at,
                "offline_reason": st.offline_reason,
            }
            if in_flight:
                record["in_flight"] = True
        try:
            if in_flight:
                # Read outside the lock: the start identity is a read of this process's own
                # kernel record, and `_lock` is never held across I/O.
                pid_domain, pid_start = current_process_identity()
                record.update(pid=os.getpid(), pid_domain=pid_domain, pid_start=pid_start)
            store.write_json_atomic(path or _terminal_record_path(), record)
        except Exception:  # noqa: BLE001 -- a durability failure must not mask the outcome
            logger.warning(
                "%s: could not persist the %s run record",
                store.APP_NAME,
                "in-flight" if in_flight else "terminal",
                exc_info=True,
            )

    def _run_loop(self, driver: Any, run_id: str) -> None:
        """The worker thread body. Catches EVERYTHING: an escaping exception here would
        kill the thread silently and leave the UI reporting ``running`` forever.

        ``run_id`` leaves :data:`_LIVE_RUNS` only after the terminal record is written, so the
        in-flight record is never on disk with the run already gone from the registry."""
        with self._lock:
            # The thread is RUNNING now, so `is_alive()` can carry the answer from here and the
            # reservation is not needed. Released first so an early return or raise below
            # cannot leave the supervisor permanently busy.
            self._reserved = False
        try:
            stats = driver.run()
            with self._lock:
                self._state.stats = _stats_dict(stats)
                self._state.kept = int(getattr(stats, "kept", 0) or 0)
                self._state.stage = ""
                offline = self._state.offline_reason
                if not offline:
                    # A driver that returns after a stop request ended because it was
                    # asked to, not because it finished its cycles.
                    stopped = self._stop_requested
                    self._state.status = STATUS_STOPPED if stopped else STATUS_DONE
                    self._state.finished_at = time.time()
                    self._state.activity.append(
                        {"t": time.time(), "note": "run stopped" if stopped else "run finished"}
                    )
            if offline:
                # A clean return is NOT success here. With no agent runner the profile's
                # discovery early-returns an empty candidate list, so every cycle finds
                # nothing, the budget's quiescence break fires after `quiesce_after` empty
                # cycles, and `driver.run()` returns its stats normally. Reporting that as
                # DONE made a run that could not even LOOK indistinguishable from one that
                # looked and found nothing -- and DONE is what every downstream reader takes
                # as "this worked".
                #
                # STATUS_ERROR (which is what `_fail` records) rather than a new `offline`
                # status, deliberately. `error` is the ONLY terminal status the UI renders a
                # message for -- `SetupPanel` falls through to the idle label for anything
                # else -- so a novel status would still show the operator nothing, reproducing
                # the very defect this fixes. It is also what the sibling subsystem already
                # uses for an absent runner (`pr_watchers` records `runner unavailable: ...`
                # as STATUS_ERROR), and nothing in this app auto-retries on a terminal status
                # (the only `start()` caller is the POST /run handler, and the app declares no
                # crons), so a hard failure cannot provoke a retry loop against a runner that
                # is simply absent.
                #
                # Through `_fail` rather than assigning here: that helper is the single
                # redaction site for anything reaching `RunState.error`, which `status()`
                # serializes into `GET /run`.
                self._fail(AgentRunnerOffline(f"the run did no work because {offline}"))
            self._persist_terminal_state()
        except BaseException as exc:  # noqa: BLE001 — a run failure is state, not a crash
            logger.exception("%s: run failed", store.APP_NAME)
            self._fail(exc)
            self._persist_terminal_state()
        finally:
            _LIVE_RUNS.discard(run_id)

    def status(self) -> dict[str, Any]:
        """A JSON-ready snapshot. Cheap and lock-guarded for this supervisor's own runs.

        ``activity`` is copied out as a list so the caller can serialize it without
        racing the worker thread's next append.

        A run that is live outside this supervisor (``RunState.owned_elsewhere``) is re-read
        first rather than served from memory: its truth is its owner's record, so the answer
        follows it to the run's outcome, or to the interrupted error once the writer is gone.
        Only that state pays the read (see :meth:`_hydrate_terminal_record`), and because it can
        happen, a coroutine calls this inside ``asyncio.to_thread``, as every route does.
        """
        with self._lock:
            observed = self._state if self._state.owned_elsewhere else None
        if observed is not None:
            self._hydrate_terminal_record(replacing=observed)
        with self._lock:
            st = self._state
            alive = self._thread is not None and self._thread.is_alive()
            # A thread that died without setting a terminal status (only possible if the
            # interpreter tore it down) must not be reported as still running. An OFFLINE run
            # is not `done` on this path either: the thread never reached the terminal
            # transition, but the run still had no agent runner, and reporting the same lie
            # here would just move it one branch over. A run live outside this supervisor has its
            # thread there, so a missing thread here says nothing about it.
            status = st.status
            if status in (STATUS_RUNNING, STATUS_STOPPING) and not alive and not st.owned_elsewhere:
                clean = not st.error and not st.offline_reason
                if not clean:
                    status = STATUS_ERROR
                else:
                    status = STATUS_STOPPED if status == STATUS_STOPPING else STATUS_DONE
            return {
                "status": status,
                "run_id": st.run_id,
                "cycle": st.cycle,
                "stage": st.stage,
                "kept": st.kept,
                "drafted": st.drafted,
                "error": st.error,
                "started_at": st.started_at,
                "finished_at": st.finished_at,
                "preflight": dict(st.preflight),
                "budget": dict(st.budget),
                "quiescence": dict(st.quiescence),
                "stats": dict(st.stats),
                "activity": list(st.activity),
            }

    def stop(self) -> dict[str, Any]:
        """Request a clean stop and wait, bounded, for the thread to finish.

        The spine stops BETWEEN candidates — it will not abandon a measurement midway —
        so this can return with the thread still winding down. That is reported honestly
        as ``stopping`` rather than waited out: holding an HTTP request open for a
        fifteen-minute suite would just time out at the proxy.
        """
        with self._lock:
            self._stop_seq += 1
            thread = self._thread
            driver = self._driver
            # `_reserved` covers a thread assigned but not yet started (see `_in_flight`).
            if thread is None or not (thread.is_alive() or self._reserved):
                return {
                    "status": self._state.status,
                    "run_id": self._state.run_id,
                    "stopped": False,
                    "note": "no active run",
                }
            # A run that already reached its terminal status is only writing its record.
            # It keeps that outcome and gets no stop signal, but is still joined below so a
            # shutdown waits for the record to land.
            settled_status = self._state.status
            settled = settled_status in _PERSISTABLE_STATUSES
            if not settled:
                self._stop_requested = True
                self._state.status = STATUS_STOPPING
                self._state.activity.append({"t": time.time(), "note": "stop requested"})
            run_id = self._state.run_id

        if driver is not None and not settled:
            try:
                driver.request_stop()
            except Exception:  # noqa: BLE001 — a stop must never raise at the caller
                logger.debug("request_stop failed", exc_info=True)

        try:
            thread.join(timeout=STOP_JOIN_TIMEOUT_S)
        except RuntimeError:
            # Not started yet; `_stop_requested` is already set for it to read.
            pass
        stopped = not thread.is_alive()
        if settled:
            # The outcome was decided before the join; a run started since then is not
            # this one, so report the snapshot rather than re-reading the state.
            return {"status": settled_status, "run_id": run_id, "stopped": stopped}
        with self._lock:
            return {
                "status": self._state.status if stopped else STATUS_STOPPING,
                "run_id": run_id,
                "stopped": stopped,
            }


# ── config coercion ─────────────────────────────────────────────────────────
#
# Config arrives from JSON on disk, so a value can be a string, null, or nonsense.
# Each helper falls back to the default rather than raising: a bad config value should
# start a run with sane budgets, not 500 the Start button.


def _pos_int(value: Any, default: int) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        return default
    return out if out > 0 else default


def _pos_float(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out > 0 else default


def _opt_int(value: Any, default: int | None) -> int | None:
    try:
        out = int(value)
    except (TypeError, ValueError):
        return default
    return out if out > 0 else default


def _opt_float(value: Any, default: float | None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out > 0 else default


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _stats_dict(stats: Any) -> dict[str, Any]:
    """Copy the spine's ``Stats`` into a plain dict (it is a dataclass, but this keeps
    the route's JSON independent of the spine's field set)."""
    keys = (
        "cycles",
        "discovered",
        "deduped",
        "gated_out",
        "not_kept",
        "kept",
        "filed",
        "errors",
        "cost_usd",
    )
    return {k: getattr(stats, k, 0) for k in keys}


# ── module singleton ────────────────────────────────────────────────────────
#
# One supervisor per gateway process: "is a run active?" must be a single answer, and
# routes are registered on the shared aiohttp app with no per-request state to hang it
# off. Created lazily under a lock so two concurrent first requests cannot each make one.

_SUPERVISOR: RunSupervisor | None = None
_SUPERVISOR_LOCK = threading.Lock()


def get_supervisor() -> RunSupervisor:
    """The process-wide :class:`RunSupervisor`."""
    global _SUPERVISOR
    with _SUPERVISOR_LOCK:
        if _SUPERVISOR is None:
            _SUPERVISOR = RunSupervisor()
        return _SUPERVISOR
