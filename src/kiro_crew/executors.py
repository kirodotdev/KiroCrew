"""Shared thread-pool executors for blocking work.

The event loop's *default* executor also serves the loop's own ``getaddrinfo``
(DNS) and every ``run_in_executor(None, ...)`` caller.  Long-running work piled
onto it starves DNS and turns a brief network blip into a multi-second loop
stall.  This module gives that work separate, bounded pools, and names the
default executor's threads ``mc-default`` so profilers like py-spy can
attribute blocking work to this gateway.

A started ``run_in_executor`` future cannot be cancelled, so each pool's size caps how many
wedged calls it can hold, and excess work queues among its own kind.  Every thread pool here
is an ``EnqueueOnlyThreadPoolExecutor``, whose ``submit`` only enqueues.  The main pools:

* :func:`maintenance_executor` -- the fast periodic sweeps (orphaned MCP/PID
  cleanup) and agent-overlay rewrites.  These MUST stay responsive: the orphan
  sweeps reap the leaked kiro-cli/MCP children whose mass death wedges the
  loop, so they are the recovery action every other pool is kept away from.
* :func:`subprocess_executor` -- teardown that can block on a wedged kernel
  resource: ``os.close`` on a PTY controller fd whose shell is in uninterruptible
  sleep, and the ``ps``/``pgrep`` spawns + ``os.kill`` sweep in
  :mod:`kiro_crew.acp.client`.  Its own pool so a storm of wedged teardowns
  cannot starve the orphan sweep that recovers from the wedge.
* :func:`cron_executor` -- user cron commands and scripts, which run for
  minutes (``job.timeout`` defaults to 300s) with several in flight at once.
* :func:`discovery_executor` -- browser-triggerable read-only filesystem scans
  for dashboard list endpoints (``GET /api/skills``, ``/api/agents/installed``,
  ``/api/prompts``): seconds each on a large catalog, one per open tab.
* :func:`static_asset_executor` -- the React build's files, so a full default
  executor cannot stop the dashboard's scripts from loading.
* :func:`local_auth_executor` -- the local-owner process check, for
  ``/api/token/local`` and the relay viewer token route, so a full default
  executor cannot hold that check for minutes.
* :func:`channel_settings_executor` -- the config, credential and SDK reads behind
  ``GET /api/<channel>/config``. The Messaging Channels page sends ten at once, so
  while they hang they hold every connection the browser has to the gateway.
* :func:`result_check_executor` -- the ``submit_result`` tool's schema check
  (``crew_api_structured_output.submit``), whose ``pattern`` checks run seconds
  of bounded child processes, so retried app turns queue among themselves.
* :func:`crew_stream_executor` -- work under the lock of the Crew API's event streams.
  A write holds that lock until the disk answers, so while one hangs its waiters
  queue among themselves and leave the default executor's threads alone.
* :func:`crew_revoke_executor` -- the owner's revoke of a Crew API grant, so that it
  starts at once even when a disk that hangs has taken every default thread.
* :func:`relay_viewer_executor` -- the relay viewer routes' settings, credential,
  initial sign-in and marker reads, plus control-plane DNS, so the desktop app's
  Crew token mint does not wait behind unrelated work. Refresh-lock work stays
  on the default executor so blocked marker reads cannot deadlock a refresh.
* :func:`image_executor` -- Pillow decode/resize/encode for the MCP gateway's
  tool-result image budget (:mod:`kiro_crew.mcp_gateway.image_budget`):
  seconds of CPU per oversized raster, paced by what a brokered server returns.
* :func:`stt_executor` -- in-process speech-to-text
  (:mod:`kiro_crew.stt.engine`).  A model load takes seconds (the first also
  compiles a GPU pipeline) and a caller that times out does not free the
  thread, so a wedged load may only starve other STT work, never the
  PTY-teardown workers of :func:`subprocess_executor`.
* the ``mc-app`` pool -- the default-executor calls an installed app's route
  handler makes (:data:`APP_ROUTE_SCOPE`, ``configure_default_executor(app_pool=True)``),
  so an app whose handlers wait on slow reads queues its own calls, not the
  gateway's.

Long-term, this work should move into a dedicated supervised process (the
VS Code extension-host model), so a wedge there cannot touch the dashboard
event loop; these bounded pools are the in-process containment until then.
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import logging
import os
import threading
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from typing import TYPE_CHECKING, Any, Awaitable, Callable, TypeVar

from kiro_crew.config.paths import data_home, run_with_data_home
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.subprocess_pool import SubprocessPoolExecutor

if TYPE_CHECKING:
    from kiro_crew.embed_admission_wait import Admission

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

__all__ = [
    "APP_ROUTE_SCOPE",
    "CronQueueTimeout",
    "configure_default_executor",
    "maintenance_executor",
    "prepare_app_pool",
    "subprocess_executor",
    "cron_executor",
    "cron_queue_depth",
    "discovery_executor",
    "local_auth_executor",
    "result_check_executor",
    "crew_stream_executor",
    "submit_crew_stream",
    "crew_revoke_executor",
    "crew_revoke_pool_off_loop",
    "warm_crew_executors",
    "system_metrics_executor",
    "relay_viewer_executor",
    "embed_executor",
    "memory_background_executor",
    "image_executor",
    "stt_executor",
    "path_resolve_executor",
    "path_probe_executor",
    "path_transfer_executor",
    "crew_log_executor",
    "memory_preparation_executor",
    "governance_executor",
    "identity_executor",
    "guard_executor",
    "cron_gate_executor",
    "tool_gate_executor",
    "run_in_tool_gate_pool",
    "CronGateTimeout",
    "CronGateWorkTimeout",
    "run_in_cron_pool",
    "run_in_cron_gate_pool",
    "cron_gate_budget",
    "run_in_embed_pool",
    "run_in_memory_background_pool",
    "acquire_embed_admission",
    "EmbedAdmissionTimeout",
    "run_with_recall_deadline",
    "recall_executor",
    "shutdown_maintenance_executor",
]

# Four covers the periodic sweeps + agent-overlay rewrites; bounded so a burst
# of maintenance work cannot spawn unbounded threads.
_MAX_MAINT_WORKERS = 4

# One mass shutdown (close_all over the warm pool + active sessions) enqueues
# several teardowns per client, each of which can block on a wedged kernel
# resource.  Sized above the maintenance pool so wedged teardowns queue among
# themselves; bounded because each wedged close/spawn pins its thread.
_MAX_SUBPROCESS_WORKERS = 8

# Windows-only: the thread that owns a ``kiro-cli`` readiness spawn's PRIVATE
# event loop, so ``CreateProcess`` -- which CPython runs synchronously inside the
# subprocess transport's constructor -- happens there instead of on the gateway
# loop.  NOT :func:`subprocess_executor`: the offloaded loop awaits the Windows
# descendant scan, which submits into that pool, so sharing it would let
# concurrent spawns deadlock on workers their own scans need.  Two is enough
# because ``_probe_lock`` serializes the readiness probes, leaving the rarer
# update spawn as the only concurrent caller.  A spawn wedged behind an
# endpoint-protection filter driver holds its worker for the caller's full
# timeout (10s for a probe, 120s for an update).
_MAX_KIRO_SPAWN_WORKERS = 2

# Cron jobs can run 300s (the default timeout) and several can be due in the
# same tick, so they queue among themselves here instead of evicting the
# maintenance sweeps.  The gateway replaces this default with the owner's
# ``cron.max_workers`` at boot (:func:`size_cron_pool_for_gateway`).
_MAX_CRON_WORKERS = 4

# How long a cron call may sit in the queue before it is reported as
# never-started.  Much larger than a typical job.timeout on purpose: waiting
# behind a busy worker and then running is correct, so this only bounds a
# wedged job holding a worker indefinitely.  Reaching it means the pool was
# starved for a quarter of an hour, a fleet problem rather than a job defect,
# which the distinct CronQueueTimeout text makes legible.
_CRON_QUEUE_WAIT_SECS = 900

# Dashboard discovery scans can take seconds on a large catalog and several run
# at once (multiple tabs / pollers), so they queue among themselves here rather
# than occupying the orphan-sweep workers.
_MAX_DISCOVERY_WORKERS = 4

# The React build's files (``/assets``, ``/fonts``, the service worker, ...):
# open, chunked reads and close. Each call is short, but a page load fetches
# dozens of chunks at once and the routes answer unauthenticated GETs, so they
# get a pool of their own: a busy default executor cannot leave the dashboard
# blank, and a flood of asset requests queues among itself.
_MAX_STATIC_ASSET_WORKERS = 4

# The token mint's local-owner check is one short ``/proc`` peer lookup, run only
# after the local secret matched, so two threads cover every legitimate caller.
_MAX_LOCAL_AUTH_WORKERS = 2

# One result check can run a bounded child process per ``pattern`` string, seconds in
# all, and the tool retries while the first check still runs; two workers let one
# app turn's check overlap another's, and a burst of retries queues among itself.
_MAX_RESULT_CHECK_WORKERS = 2

# Work under the lock of the Crew API's event streams. One thread at a time gets that
# lock, so more threads only wait. A chosen number, not a measured one.
_MAX_CREW_STREAM_WORKERS = 4

# The owner's revokes. One whose write hangs keeps its thread, and each later one waits
# a bounded time for the record's lock. A chosen number, not a measured one.
_MAX_CREW_REVOKE_WORKERS = 4

# ``/api/system`` coalesces its collections behind one lock, so only one runs at a
# time and a second thread would never be used.
_MAX_SYSTEM_METRICS_WORKERS = 1

# Four workers let the relay viewer's short file reads and control-plane DNS
# overlap while keeping externally paced requests bounded.
_MAX_RELAY_VIEWER_WORKERS = 4

# Memory filesystem work and explicit embedding requests stay off the default
# executor used by DNS. Prompt construction shares this pool but never embeds.
# run_in_embed_pool admits work before submission, so a burst waits as cancellable
# coroutines instead of growing ThreadPoolExecutor's unbounded work-item queue.
_MAX_EMBED_WORKERS = 8

# History consolidation (minutes on the memory database) and the embedding
# backfill (walks the whole store) get their own small pool, so a few of them
# cannot fill mc-embed and queue turn context (build_message) behind them.
# Consolidation is admitted at most this many at a time.
_MAX_MEMORY_BACKGROUND_WORKERS = 2
# The gateway's embedding backfill (hours, paced) and member repair loop hold a
# thread each through ``run_in_executor`` without admission; these extra threads
# are theirs, so consolidation keeps its two workers while they run.
_MEMORY_BACKGROUND_LOOP_THREADS = 2
# An app's batch embed (``ctx.embed.embed_batch``, paced, minutes) has its own
# admission key with this many slots and its own thread, so consolidation never
# waits behind an app's queue of batches.
_APP_EMBED_BATCH_WORKERS = 1

# Governance checks for EXTERNALLY-triggered surfaces: the per-inbound-message
# channels gate (every Slack/Discord/Telegram/Webex/WeCom message + approval
# callback)
# and the dashboard governance GETs.  These walk the ProfileStore (filesystem)
# and may do a synchronous SEL write, and their rate is driven by REMOTE senders
# — a burst of inbound messages could otherwise occupy every mc-maint worker and
# starve the orphan sweeps.  Own bounded pool so externally-paced governance I/O
# queues among ITSELF, never evicting the maintenance sweeps.
_MAX_GOVERNANCE_WORKERS = 4

# The channel settings GETs. A browser sends at most six requests at a time and
# each read takes milliseconds, so four workers serve several open tabs.
_MAX_CHANNEL_SETTINGS_WORKERS = 4

# Every turn awaits its pid-mapping and session-token writes before it starts.
# The cleanup sweeps can hold every mc-maint worker for minutes, so these writes
# get their own pool and never queue behind housekeeping.
_MAX_IDENTITY_WORKERS = 2

# The host memory guard's pass (its process-tree scans and its stop) runs while memory
# is critical, so it never queues behind the cleanup sweeps on mc-maint either.  The
# pass is single-flight and runs its steps one after another, so one worker is enough.
_MAX_GUARD_WORKERS = 1

# Cron FIRE-TIME gates get their OWN pool, not the governance one above, because
# that pool is paced by REMOTE senders (one submit per inbound message, plus the
# dashboard GETs).  A cron gate is awaited INSIDE the job's armed wake deadline
# and a message job carries no _pool_queue_allowance, so an inbound backlog
# ahead of it could expire the deadline before the job dispatches.  Here a cron
# gate queues only behind other cron gates, which the schedule paces.
_MAX_CRON_GATE_WORKERS = 4

# Ceiling on how long a fire-time gate may spend QUEUED before it counts as
# starvation; the call site also caps it against the job's wake budget.  Unlike
# the execution pool, a gate that outlives the wake deadline is never useful:
# the deadline kills the run anyway and the caller cannot tell starvation from
# an overrun.  The gate's bound must fire FIRST, so the run reads as "never
# started" and a one-shot is not consumed by a run that never dispatched.
_CRON_GATE_WAIT_SECS = 30

# The gate's bound must land STRICTLY below the wake deadline.  A bare
# max(1.0, ...) floor returns 1.0 for a 1s budget, so the outer deadline wins
# the tie and an undispatched one-shot is consumed; no floor gives a 2s budget a
# 0.25s gate that can time out on a healthy pool.  So the floor stays for budgets
# that can afford it and is clamped to a fraction of the budget.
_CRON_GATE_MIN_SECS = 1.0
_CRON_GATE_HEADROOM = 0.75

# How the gate's single budget is DIVIDED between waiting for a worker and
# running.  :func:`run_in_cron_pool` charges *timeout* to EXECUTION alone, so
# handing one value to both phases spends it twice and lets the gate outrun
# :func:`cron_gate_budget`: the wake deadline then fires first, nothing raises,
# and the one-shot is consumed.  The two shares sum to exactly 1.0.
#
# Weighted toward EXECUTION: gates queue only behind other gates, so a healthy
# claim costs microseconds and the queue bound binds only under starvation.  A
# claimed gate cut off near zero raises :class:`CronGateTimeout`, so the
# one-shot is retained and never fires; a fixed share keeps execution's slice a
# floor instead of whatever the queue left over.
_CRON_GATE_QUEUE_SHARE = 0.25

# The tool-call security gate (``HookManager.on_tool_call``) awaited from a
# coroutine.  Its path tier waits on the ``mc-pathres`` resolver child on the
# calling thread for up to the resolve budget plus grace, the thread cannot be
# interrupted once it starts, and the rate is set by agents (one call per tool
# request across every live session).  On the loop's default executor a few
# stalled resolutions would hold the threads the loop also uses for getaddrinfo
# and every other ``to_thread`` caller, so the gate gets its own pool and its
# calls queue only behind other gate calls.
#
# Four workers.  The resolver children are shared with every other gate caller
# (memory reads, prompt reads, the loop), so a much larger pool here buys nothing
# during a stall: once a prefix is charged, its later calls are refused from the
# cooldown without a child.  A healthy gate call costs milliseconds, so four is a ceiling on how
# many calls can be stalled at once, not on throughput.  It also stays below the
# default executor's smallest size (``min(32, cpu_count + 4)`` is at least 5), so
# a full gate pool is never larger than the pool it is kept off.
_MAX_TOOL_GATE_WORKERS = 4

# How long one tool-gate call may wait for a ``mc-toolgate`` worker before it is
# refused unjudged.  Bounds the WAIT only: a call a worker has claimed runs to
# its own verdict, which the path tier already bounds.  Sized from the 100-agent
# load run against two numbers: healthy queue waits
# are milliseconds, so the bound never binds outside starvation, and a worker on
# dead mounts spends at most the judgment's 12 s resolver budget on one call,
# plus one anchor wait already in flight when the deadline runs out: either a
# root-key wait of its budget plus grace, or a target rebuild of up to 12 s.
# Every request checks the deadline before submission. A stalled anchor charges
# the home prefix, so later calls are refused from its cooldown with no wait;
# only in the first seconds of a wedge on the home mount can a call queued behind
# four such workers miss the bound, and it is then refused unjudged.
_TOOL_GATE_QUEUE_WAIT_SECS = 15.0

# Pillow work for the gateway's tool-result image budget is CPU-bound (a
# decode plus up to seven LANCZOS resize+encode passes per oversized raster,
# seconds each) and paced by whatever a brokered MCP server returns.  Two
# workers bound the CPU it can burn while letting one slow raster overlap one
# fast one; excess images queue among THEMSELVES here, never evicting the
# maintenance sweeps or head-of-line blocking any other pool's work.
_MAX_IMAGE_WORKERS = 2

# Copying a file a brokered MCP server named in its own temp folder
# (``mcp_gateway.temp_result_copy``) takes as long as the file is big, and the
# server chooses the file. Its own pool, so a slow copy queues only behind other
# copies, never in front of the maintenance pool's result and sweep work.
_MAX_TEMP_COPY_WORKERS = 2

# STT inference is the longest work here: minutes of CPU on a meeting-length
# recording, and the first call for a model size can block on a multi-GB weight
# download.  Each in-flight call holds a quantised model in RAM (GBs for
# large-v3), so the worker count is a MEMORY ceiling: two lets a queued recording
# start while one finishes, and more could OOM a small host.
_MAX_STT_WORKERS = 2

# Symlink resolution for the sensitive-path gates (``security._candidate_forms``).
# ``os.path.realpath`` walks every component with ``lstat``, and a component that
# lands on a stalled automount (macOS ``/home`` autofs backed by an unreachable
# directory server, a dead NFS/SSHFS mount, a disconnected Windows mapped drive)
# blocks in the kernel for as long as the mount does -- effectively unbounded.
# The gate runs SYNCHRONOUSLY inside ``on_tool_call`` on the event loop, so that
# block was a loop wedge -> watchdog dump-then-exit (ten identical crash dumps
# on a corp macOS around a VPN transition, the path tokens being the remote
# side of an ``ssh host 'cd /home/...'`` command that never existed locally).
# The caller bounds its wait and REFUSES the path on timeout (fail-closed --
# a lexical-only fallback would let a symlink into a credential store ride a
# stall; only a resolution that FAILS with OSError keeps the lexical forms).
#
# The work runs in CHILD INTERPRETERS (``kiro_crew.subprocess_pool``), not on
# threads, and the caller's own thread does the round trip.  A thread pool could
# bound the wait but not the cost: ``realpath`` is pure Python and reacquires the
# GIL twice per path component, so beside CPU-bound sibling threads a rebuild
# costing 0.9ms idle measured 873ms with one contender and 4.0s with four -- none
# of it filesystem latency -- and a thread wedged in the kernel could never be
# reclaimed, so each stall pinned a worker for good.  A child pays one GIL handoff
# for the whole answer and is KILLED at the deadline, so a timed-out resolution
# costs one respawn (~11ms), never a pinned worker.  Measurements and the
# reasoning are in ``subprocess_pool/executor.py``.
#
# The knob sizes the number of children.  One sustains ~45k resolutions/s idle, but a caller holds
# its child for the whole round trip INCLUDING its own wait for the GIL to read the answer, so under
# CPU load the count of children is how many GIL-starved callers fit before the next one is refused
# for want of a free child.  ``scripts/measure_path_gate_under_load.py`` with 32 busy threads and 16
# callers making 20 checks each admitted 111 of 320 with 2 children, 229 with 4, and all 320 with 8
# or 16, so the GATEWAY's default is 8, the smallest count that cleared the lease wait.  Each child
# is about 9 to 13 MiB resident while in use (an idle pool stops it until a request), so every other
# process (each ``mcp-*`` server, app backend) defaults to the floor of 2, kept for wedge isolation:
# while one child is stuck on a dead mount (until the deadline reclaims it), another serves every
# healthy prefix.  Read at import and again at gateway boot (the pool is a singleton); a bad value
# keeps the default, since a gateway that will not start is worse than one with the shipped size.
_PATH_RESOLVE_WORKERS_ENV = "KIROCREW_PATH_RESOLVE_WORKERS"
_PATH_RESOLVE_WORKERS_DEFAULT = _PATH_RESOLVE_WORKERS_MIN = 2
_PATH_RESOLVE_WORKERS_GATEWAY_DEFAULT = 8
_PATH_RESOLVE_WORKERS_MAX = 64


def _path_resolve_worker_count(default: int = _PATH_RESOLVE_WORKERS_DEFAULT) -> int:
    """The pool size the knob sets, else *default*; a bad value warns and keeps *default*."""
    raw = os.environ.get(_PATH_RESOLVE_WORKERS_ENV, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "%s=%r is not an integer; using the default of %d resolver worker(s)",
            _PATH_RESOLVE_WORKERS_ENV,
            raw,
            default,
        )
        return default
    if not _PATH_RESOLVE_WORKERS_MIN <= value <= _PATH_RESOLVE_WORKERS_MAX:
        logger.warning(
            "%s=%d is outside %d..%d; using the default of %d resolver worker(s)",
            _PATH_RESOLVE_WORKERS_ENV,
            value,
            _PATH_RESOLVE_WORKERS_MIN,
            _PATH_RESOLVE_WORKERS_MAX,
            default,
        )
        return default
    return value


def size_path_resolver_for_gateway() -> None:
    """Give this process the gateway's pool size; call before :func:`path_resolve_executor`."""
    global _MAX_PATH_RESOLVE_WORKERS
    _MAX_PATH_RESOLVE_WORKERS = _path_resolve_worker_count(_PATH_RESOLVE_WORKERS_GATEWAY_DEFAULT)


_MAX_PATH_RESOLVE_WORKERS = _path_resolve_worker_count()

# Dashboard file endpoints take a path from the REQUEST, so which mount it lands
# on is the caller's choice, and a probe on an unresponsive mount blocks its
# thread for as long as the kernel takes.  Two pools, split by how long a
# healthy call holds a worker, so that a burst of large transfers cannot starve
# the millisecond validation probes behind them:
#
# * ``mc-pathprobe`` -- validation and stats (``realpath``, ``isfile``,
#   ``isdir``).  Milliseconds when healthy, so eight workers is a ceiling on how
#   many can be WEDGED at once, not on ordinary throughput.
# * ``mc-pathxfer`` -- the calls that hold a worker for the length of a transfer:
#   the shared open-and-check envelope's bounded full read, the search walk, the
#   browse listings, the spreadsheet and document parses.  Bounded by their own
#   caps when healthy, wedged exactly like a stat when not.
#
# Both are reached only through the dashboard's admission gate
# (``handlers.files._run_path_probe`` -> :func:`run_in_cron_pool`), which
# refuses with a typed error when no worker frees within its queue budget, so
# saturating either pool degrades the file surface alone and never the default
# executor the rest of the gateway shares.
_MAX_PATH_PROBE_WORKERS = 8
_MAX_PATH_TRANSFER_WORKERS = 8
# ONE worker, and the count is the contract: ``wheel_apply.run_wheel_apply``
# admits one managed-venv apply per process (a second answers busy before it is
# submitted), and that apply holds the layout's exclusive update lock for its
# whole run. Busy from ANOTHER process is the lock's answer, not this pool's.
_MAX_UPDATE_WORKERS = 1

_lock = threading.Lock()
_pool: ThreadPoolExecutor | None = None
_subprocess_pool: ThreadPoolExecutor | None = None
_kiro_spawn_pool: ThreadPoolExecutor | None = None
_mcp_probe_pool: ThreadPoolExecutor | None = None
_cron_pool: ThreadPoolExecutor | None = None
_discovery_pool: ThreadPoolExecutor | None = None
_static_asset_pool: ThreadPoolExecutor | None = None
_local_auth_pool: ThreadPoolExecutor | None = None
_result_check_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_crew_stream_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_crew_revoke_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_system_metrics_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_relay_viewer_pool: ThreadPoolExecutor | None = None
_embed_pool: ThreadPoolExecutor | None = None
_memory_background_pool: ThreadPoolExecutor | None = None
_recall_pool: ThreadPoolExecutor | None = None
_image_pool: ThreadPoolExecutor | None = None
_temp_copy_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_stt_pool: ThreadPoolExecutor | None = None
_governance_pool: ThreadPoolExecutor | None = None
_channel_settings_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_channel_settings_build: Future[ThreadPoolExecutor] | None = None  # the latest off-loop build
# Never held with _lock: this build runs beside event-loop lookups of the other pools.
_channel_settings_lock = threading.Lock()
_identity_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_guard_pool: ThreadPoolExecutor | None = None  # process-cache-ok: threads, no test data
_cron_gate_pool: ThreadPoolExecutor | None = None
_tool_gate_pool: ThreadPoolExecutor | None = None
_path_resolve_pool: SubprocessPoolExecutor | None = None
_path_probe_pool: ThreadPoolExecutor | None = None
_path_transfer_pool: ThreadPoolExecutor | None = None
_crew_log_pool: ThreadPoolExecutor | None = None
_update_pool: ThreadPoolExecutor | None = None


#: The app whose route handler is running in this context, or None. Set by
#: ``RouteRegistry._call_handler`` around the handler. A task the handler starts and a
#: thread ``asyncio.to_thread`` runs for it copy the context, so they carry it too.
APP_ROUTE_SCOPE: ContextVar[str | None] = ContextVar("kiro_crew_app_route_scope", default=None)


class _AppRoutingExecutor(EnqueueOnlyThreadPoolExecutor):
    """The default executor, which sends calls made under :data:`APP_ROUTE_SCOPE` to its app pool.

    ``asyncio.to_thread`` and ``run_in_executor(None, ...)`` call ``submit`` on the
    loop's thread in the caller's context, so the scope read here is the caller's.
    The app pool has the same cap as this one, so an app's handlers lose no
    capacity they had: they only stop sharing it with the gateway's own calls.

    The app pool is built on the first app-route dispatch (:func:`prepare_app_pool`),
    on a worker thread, because building one starts threads and the gateway's boot
    path must not wait on that. Until it exists, calls under the scope run here. The
    loop shuts this executor down when it closes, and that shuts the app pool down
    with it; once shut down, no app pool is built.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._app_lock = threading.Lock()
        self._app_pool: EnqueueOnlyThreadPoolExecutor | None = None
        self._app_closed = False

    def build_app_pool(self) -> None:
        """Build the ``mc-app`` pool once. Starts threads, so call it off the loop."""
        with self._app_lock:
            if self._app_pool is None and not self._app_closed:
                self._app_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=None, thread_name_prefix="mc-app"
                )

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> Any:
        apps = self._app_pool
        if apps is not None and APP_ROUTE_SCOPE.get() is not None:
            return apps.submit(fn, *args, **kwargs)
        return super().submit(fn, *args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        super().shutdown(wait, cancel_futures=cancel_futures)
        with self._app_lock:
            self._app_closed = True
            apps = self._app_pool
        if apps is not None:
            apps.shutdown(wait, cancel_futures=cancel_futures)


#: Each loop's routing default executor, for :func:`prepare_app_pool`. Weak, so a
#: closed loop drops out.
_app_routers: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _AppRoutingExecutor] = (
    weakref.WeakKeyDictionary()
)


async def prepare_app_pool() -> None:
    """Build this loop's ``mc-app`` pool on a worker thread, once. Never raises.

    A no-op on a loop that did not ask for one (``configure_default_executor()``
    without *app_pool*) and once it is built. If building fails, app calls keep
    running on the default pool and the next dispatch tries again.
    """
    router = _app_routers.get(asyncio.get_running_loop())
    if router is None or router._app_pool is not None:
        return
    try:
        await asyncio.to_thread(router.build_app_pool)
    except Exception:  # noqa: BLE001 - the shared pool still serves the call
        logger.warning("mc-app pool could not start; app calls share mc-default", exc_info=True)


def configure_default_executor(*, app_pool: bool = False) -> None:
    """Name the event loop's default executor threads.

    Call once per event loop at startup, BEFORE any ``asyncio.to_thread`` or
    ``run_in_executor(None, ...)`` runs.  Creates a fresh pool for the current
    loop; the loop owns the pool and shuts it down when it closes.

    Effects:

    * Keeps Python's default cap (``min(32, cpu_count + 4)``).
    * Names threads ``mc-default`` so they appear labeled in profilers like
      py-spy, instead of the anonymous ``ThreadPoolExecutor-N_M``.
    * Its ``submit`` only enqueues (:class:`EnqueueOnlyThreadPoolExecutor`).
    * With *app_pool*, the calls an app's route handler makes run on a second pool
      of the same cap, named ``mc-app`` (:class:`_AppRoutingExecutor`). Only the
      gateway, which serves app routes, asks for it. That pool is not built here:
      the first app-route dispatch builds it off the loop (:func:`prepare_app_pool`),
      so startup does no more than it did.

    It does NOT keep the default executor free for the loop's own I/O: most
    blocking call sites still route onto it.
    """
    loop = asyncio.get_running_loop()
    pool: EnqueueOnlyThreadPoolExecutor
    if app_pool:
        pool = _AppRoutingExecutor(max_workers=None, thread_name_prefix="mc-default")
        _app_routers[loop] = pool
    else:
        pool = EnqueueOnlyThreadPoolExecutor(max_workers=None, thread_name_prefix="mc-default")
        _app_routers.pop(loop, None)
    loop.set_default_executor(pool)


def maintenance_executor() -> ThreadPoolExecutor:
    """Return the process-wide maintenance thread pool, creating it on first use.

    Threads are named ``mc-maint`` for easy identification in watchdog stack
    dumps.  Distinct from asyncio's default executor so blocking maintenance
    work cannot starve the event loop's DNS resolution.  Reserved for the fast
    periodic sweeps + overlay rewrites -- cron uses :func:`cron_executor`.
    """
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_MAINT_WORKERS,
                    thread_name_prefix="mc-maint",
                )
                atexit.register(shutdown_maintenance_executor)
    return _pool


def subprocess_executor() -> ThreadPoolExecutor:
    """Return the process-wide subprocess/PTY-teardown pool, creating it on first use.

    Threads are named ``mc-subproc``.  Separate from :func:`maintenance_executor`
    so a teardown call that blocks on a wedged kernel resource (PTY ``os.close``
    on an uninterruptible-sleep shell, a hung ``ps``/``pgrep`` spawn) cannot
    occupy the workers the orphan-reaping sweep needs to recover from the wedge.
    """
    global _subprocess_pool
    if _subprocess_pool is None:
        with _lock:
            if _subprocess_pool is None:
                _subprocess_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_SUBPROCESS_WORKERS,
                    thread_name_prefix="mc-subproc",
                )
                atexit.register(shutdown_maintenance_executor)
    return _subprocess_pool


def kiro_spawn_executor() -> ThreadPoolExecutor:
    """Return the process-wide Kiro CLI readiness-spawn pool, creating it on first use.

    Threads are named ``mc-kirospawn``.  Windows-only in practice: a worker here
    owns one ``kiro_prerequisite._run_process`` call's private event loop, so the
    ``CreateProcess`` that CPython runs synchronously inside the subprocess
    transport's constructor happens on this thread rather than on the gateway
    loop.

    Separate from :func:`subprocess_executor` for a reason stronger than
    isolation: the offloaded loop awaits
    ``platform_compat.descendant_termination_handles_async``, which submits into
    THAT pool.  One shared pool would let ``_MAX_SUBPROCESS_WORKERS``
    concurrent spawns each hold a worker while waiting on a scan queued behind
    them -- a deadlock, not merely contention.  See
    :data:`_MAX_KIRO_SPAWN_WORKERS` for why it is bounded at two.
    """
    global _kiro_spawn_pool
    if _kiro_spawn_pool is None:
        with _lock:
            if _kiro_spawn_pool is None:
                _kiro_spawn_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_KIRO_SPAWN_WORKERS,
                    thread_name_prefix="mc-kirospawn",
                )
                atexit.register(shutdown_maintenance_executor)
    return _kiro_spawn_pool


def mcp_probe_executor() -> ThreadPoolExecutor:
    """Local MCP probe pool: one private event loop per worker, 5 = PROBE_MAX_CONCURRENCY."""
    global _mcp_probe_pool
    if _mcp_probe_pool is None:
        with _lock:
            if _mcp_probe_pool is None:
                _mcp_probe_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=5, thread_name_prefix="mc-mcpprobe"
                )
                atexit.register(shutdown_maintenance_executor)
    return _mcp_probe_pool


def cron_executor() -> ThreadPoolExecutor:
    """Return the process-wide cron execution thread pool, creating it on first use.

    Threads are named ``mc-cron``.  Separate from :func:`maintenance_executor`
    so long-running, concurrent cron command/script jobs queue among themselves
    instead of occupying the maintenance threads the orphan-reaping sweeps need.
    """
    global _cron_pool
    if _cron_pool is None:
        with _lock:
            if _cron_pool is None:
                _cron_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_CRON_WORKERS,
                    thread_name_prefix="mc-cron",
                )
                atexit.register(shutdown_maintenance_executor)
    return _cron_pool


def size_cron_pool_for_gateway(size: object) -> None:
    """Give this process the owner's ``cron.max_workers``; call before :func:`cron_executor`.

    The gateway calls it with the config it loaded at boot, so the size is read
    off the event loop and once. Anything but a whole number of 1 or more keeps
    the current size.
    """
    global _MAX_CRON_WORKERS
    if isinstance(size, int) and not isinstance(size, bool) and size >= 1:
        _MAX_CRON_WORKERS = size


def cron_queue_depth() -> int:
    pool = _cron_pool
    if pool is None:
        return 0
    try:
        return max(0, int(pool._work_queue.qsize()))
    except (AttributeError, NotImplementedError, TypeError, ValueError):
        return -1


def discovery_executor() -> ThreadPoolExecutor:
    """Return the process-wide dashboard-discovery pool, creating it on first use.

    Threads are named ``mc-discovery``.  Separate from :func:`maintenance_executor`
    so browser-triggerable, seconds-long read-only filesystem scans (skills /
    agents / SOP listing for the dashboard) can never occupy the workers the
    orphan-reaping sweeps need to recover from an event-loop wedge.
    """
    global _discovery_pool
    if _discovery_pool is None:
        with _lock:
            if _discovery_pool is None:
                _discovery_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_DISCOVERY_WORKERS,
                    thread_name_prefix="mc-discovery",
                )
                atexit.register(shutdown_maintenance_executor)
    return _discovery_pool


def static_asset_executor() -> ThreadPoolExecutor:
    """Return the pool that serves the React build's files, creating it on first use.

    Threads are named ``mc-static``. Kept off the default executor so the
    dashboard's scripts and styles still load when other work holds every
    default worker; ``/`` already resolves on :func:`discovery_executor`, and
    without this the page would load its shell and stay blank.
    """
    global _static_asset_pool
    if _static_asset_pool is None:
        with _lock:
            if _static_asset_pool is None:
                _static_asset_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_STATIC_ASSET_WORKERS,
                    thread_name_prefix="mc-static",
                )
                atexit.register(shutdown_maintenance_executor)
    return _static_asset_pool


def local_auth_executor() -> ThreadPoolExecutor:
    """Return the pool for the local-owner process check, creating it on first use.

    Threads are named ``mc-localauth``. Kept off the default executor so the
    check does not wait behind unrelated blocking work: a ``/api/token/local``
    mint that queues there for minutes outlives the short token it asked for.
    """
    global _local_auth_pool
    if _local_auth_pool is None:
        with _lock:
            if _local_auth_pool is None:
                _local_auth_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_LOCAL_AUTH_WORKERS,
                    thread_name_prefix="mc-localauth",
                )
                atexit.register(shutdown_maintenance_executor)
    return _local_auth_pool


def result_check_executor() -> ThreadPoolExecutor:
    """Return the pool for ``submit_result``'s schema check, creating it on first use.

    Threads are named ``mc-result``. Kept off the default executor: a schema with
    ``pattern`` strings runs one bounded child process per string, so a few app
    turns could otherwise hold every default worker for many seconds.
    """
    global _result_check_pool
    if _result_check_pool is None:
        with _lock:
            if _result_check_pool is None:
                _result_check_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_RESULT_CHECK_WORKERS,
                    thread_name_prefix="mc-result",
                )
                atexit.register(shutdown_maintenance_executor)
    return _result_check_pool


def crew_stream_executor() -> ThreadPoolExecutor:
    """Return the pool for work under the Crew API event streams' lock, creating it on
    first use.

    Threads are named ``mc-crewstream``. Never submit here what a holder of that lock
    waits for. Exit does not wait for these threads: one can be in a write that hangs.
    """
    global _crew_stream_pool
    if _crew_stream_pool is None:
        with _lock:
            if _crew_stream_pool is None:
                _crew_stream_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_CREW_STREAM_WORKERS,
                    thread_name_prefix="mc-crewstream",
                    join_at_exit=False,
                )
                atexit.register(shutdown_maintenance_executor)
    return _crew_stream_pool


def submit_crew_stream(work: Callable[[], _T]) -> Future[_T]:
    """Run *work* on the :func:`crew_stream_executor` pool; callable on the event loop.

    The gateway's start builds the pool (:func:`warm_crew_executors`). One missing all the
    same is built on a :func:`subprocess_executor` worker, because the constructor starts
    threads; if it cannot be built, the future holds the error and *work* never runs.

    *work* runs on the data home resolved here, on the caller's thread: it runs when a
    thread of the pool is free, and a caller that is cancelled or does not wait leaves it
    queued, so read on that thread the home could already be another one."""
    work = functools.partial(run_with_data_home, data_home(), work)
    if (pool := _crew_stream_pool) is not None:
        return pool.submit(work)
    asked: Future[_T] = Future()

    def run() -> None:
        if asked.set_running_or_notify_cancel():
            try:
                asked.set_result(work())
            except BaseException as exc:  # noqa: BLE001 - the future's, as in any pool
                asked.set_exception(exc)

    def build() -> None:
        try:
            crew_stream_executor().submit(run)
        except (RuntimeError, MemoryError) as exc:
            logger.warning("Crew API stream work dropped, no pool: %s", type(exc).__name__)
            if asked.set_running_or_notify_cancel():
                asked.set_exception(exc)

    subprocess_executor().submit(build)
    return asked


def crew_revoke_executor() -> ThreadPoolExecutor:
    """Return the pool for the owner's revoke of a Crew API grant, creating it on first use.

    Threads are named ``mc-crewrevoke``. Exit does not wait for these threads: one can be
    in a write that hangs.
    """
    global _crew_revoke_pool
    if _crew_revoke_pool is None:
        with _lock:
            if _crew_revoke_pool is None:
                _crew_revoke_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_CREW_REVOKE_WORKERS,
                    thread_name_prefix="mc-crewrevoke",
                    join_at_exit=False,
                )
                atexit.register(shutdown_maintenance_executor)
    return _crew_revoke_pool


async def crew_revoke_pool_off_loop() -> ThreadPoolExecutor:
    """Return the :func:`crew_revoke_executor` pool. The gateway's start builds it
    (:func:`warm_crew_executors`); one missing all the same is built on a
    :func:`subprocess_executor` worker, because the constructor starts threads."""
    while (pool := _crew_revoke_pool) is None:
        await asyncio.wrap_future(subprocess_executor().submit(crew_revoke_executor))
    return pool


def warm_crew_executors() -> None:
    """Build the Crew API's stream and revoke pools, off the event loop, so that no later
    call on it starts their threads. Never raises: a pool that cannot be built now is built
    on its first use."""
    for build in (crew_stream_executor, crew_revoke_executor):
        try:
            build()
        except (RuntimeError, MemoryError) as exc:
            logger.warning("Crew API pool not built at start: %s", str(exc) or type(exc).__name__)


def system_metrics_executor() -> ThreadPoolExecutor:
    """Return the pool for ``/api/system``'s metrics collection, creating it on first use.

    Threads are named ``mc-sysmetrics``. Kept off :func:`subprocess_executor`: every
    spawn and PTY teardown in the gateway queues there, and on a busy host that queue
    can hold a collection past a proxy's upstream timeout, though on Linux the
    collection reads ``/proc`` and starts no subprocess. Off
    the default executor too, so the subprocesses the collection does start on a host
    without ``/proc`` cannot delay the getaddrinfo calls the event loop files there.
    """
    global _system_metrics_pool
    if _system_metrics_pool is None:
        with _lock:
            if _system_metrics_pool is None:
                _system_metrics_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_SYSTEM_METRICS_WORKERS,
                    thread_name_prefix="mc-sysmetrics",
                )
                atexit.register(shutdown_maintenance_executor)
    return _system_metrics_pool


def relay_viewer_executor() -> ThreadPoolExecutor:
    """Return the pool for the relay viewer routes' blocking reads, creating it on first use.

    Threads are named ``mc-relayview``. Kept off the default executor so the
    Crew token mint's settings, credential, initial sign-in and marker reads do
    not queue there; the control-plane client also uses it for DNS.
    """
    global _relay_viewer_pool
    if _relay_viewer_pool is None:
        with _lock:
            if _relay_viewer_pool is None:
                _relay_viewer_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_RELAY_VIEWER_WORKERS,
                    thread_name_prefix="mc-relayview",
                )
                atexit.register(shutdown_maintenance_executor)
    return _relay_viewer_pool


def image_executor() -> ThreadPoolExecutor:
    """Return the process-wide Pillow image-budget pool, creating it on first use.

    Threads are named ``mc-image``.  Separate from :func:`maintenance_executor`
    so seconds-long, externally-paced Pillow decode/resize work on brokered MCP
    tool-result images can never occupy the workers the orphan-reaping sweeps
    need to recover from a wedge.
    """
    global _image_pool
    if _image_pool is None:
        with _lock:
            if _image_pool is None:
                _image_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_IMAGE_WORKERS,
                    thread_name_prefix="mc-image",
                )
                atexit.register(shutdown_maintenance_executor)
    return _image_pool


def temp_copy_executor() -> ThreadPoolExecutor:
    """Return the pool that copies files out of MCP servers' temp folders (``mc-temp-copy``)."""
    global _temp_copy_pool
    if _temp_copy_pool is None:
        with _lock:
            if _temp_copy_pool is None:
                _temp_copy_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_TEMP_COPY_WORKERS,
                    thread_name_prefix="mc-temp-copy",
                )
                atexit.register(shutdown_maintenance_executor)
    return _temp_copy_pool


def stt_executor() -> ThreadPoolExecutor:
    """Return the process-wide STT inference pool, creating it on first use.

    Threads are named ``mc-stt``.  Separate from :func:`subprocess_executor` for the
    reason a started ``run_in_executor`` future cannot be cancelled: a wedged model
    load (or a first-run weight download inside the library constructor) holds its
    worker until the process exits, and on the PTY-teardown pool that would consume
    one of the eight workers whose whole purpose is absorbing a teardown storm.
    Here it can only starve other STT work, which is the containment we want.

    Callers bound their own wait (``stt.timeout_secs``); that releases the CALLER,
    never the thread — see :func:`kiro_crew.transcribe_local._transcribe_local`.
    """
    global _stt_pool
    if _stt_pool is None:
        with _lock:
            if _stt_pool is None:
                _stt_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_STT_WORKERS,
                    thread_name_prefix="mc-stt",
                )
                atexit.register(shutdown_maintenance_executor)
    return _stt_pool


def path_resolve_executor() -> SubprocessPoolExecutor:
    """Return the process-wide sensitive-path symlink-resolution pool, creating it on first use.

    A :class:`SubprocessPoolExecutor` whose children run
    ``security/_child_realpath.py``; its fallback threads are named ``mc-pathres``.
    Serves ``security._candidate_forms`` and the anchor rebuild, whose
    ``os.path.realpath`` / ``Path.resolve`` would otherwise run on the event loop
    and block in the kernel for as long as a stalled automount did, or on a thread
    pool whose GIL handoffs are the budget's real cost under load.  The caller
    reaches a child with ``call_op`` from its OWN thread and bounds the
    wait (``security._PATH_RESOLVE_TIMEOUT_SECS``); a child that misses the
    deadline is killed and respawned, and the path is refused (fail-closed; only a
    resolution that FAILS keeps the lexical forms).  Its own pool rather than
    :func:`subprocess_executor` so a wedged mount can only ever cost path
    resolution, never PTY teardown or the loop's DNS.
    """
    global _path_resolve_pool
    if _path_resolve_pool is None:
        with _lock:
            if _path_resolve_pool is None:
                _path_resolve_pool = SubprocessPoolExecutor(
                    workers=_MAX_PATH_RESOLVE_WORKERS,
                    thread_name_prefix="mc-pathres",
                    # A spare per app-row listing kind (security.paths_targets._listed_rows).
                    submit_workers=_MAX_PATH_RESOLVE_WORKERS + 2,
                )
                atexit.register(shutdown_maintenance_executor)
    return _path_resolve_pool


def path_probe_executor() -> ThreadPoolExecutor:
    """Return the dashboard request-path PROBE pool, creating it on first use.

    Threads are named ``mc-pathprobe``.  Serves the validation and stat half of
    the dashboard file endpoints (see :data:`_MAX_PATH_PROBE_WORKERS`).  Callers
    go through ``handlers.files._run_path_probe``, never ``submit`` directly:
    the gate is what turns a full pool into a refusal instead of an unbounded
    queue.
    """
    global _path_probe_pool
    if _path_probe_pool is None:
        with _lock:
            if _path_probe_pool is None:
                _path_probe_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_PATH_PROBE_WORKERS,
                    thread_name_prefix="mc-pathprobe",
                )
                atexit.register(shutdown_maintenance_executor)
    return _path_probe_pool


def path_transfer_executor() -> ThreadPoolExecutor:
    """Return the dashboard request-path TRANSFER pool, creating it on first use.

    Threads are named ``mc-pathxfer``.  Serves the calls that hold a worker for
    the length of a bounded transfer rather than a stat (see
    :data:`_MAX_PATH_TRANSFER_WORKERS`); same gate, same refusal, separate
    workers so transfers queue behind transfers and probes behind probes.
    """
    global _path_transfer_pool
    if _path_transfer_pool is None:
        with _lock:
            if _path_transfer_pool is None:
                _path_transfer_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_PATH_TRANSFER_WORKERS,
                    thread_name_prefix="mc-pathxfer",
                )
                atexit.register(shutdown_maintenance_executor)
    return _path_transfer_pool


def crew_log_executor() -> ThreadPoolExecutor:
    """Return the process-wide append-only crew log writer pool, creating it on first use.

    Threads are named ``mc-crewlog``, one per writer lane, so the pool is sized from
    ``WriterLimits.lanes`` of the default limits and the number exists once. An
    append-only crew log assigns ``seq`` by reading the file's own tail under its
    lock, and a turn's entries thread under the ``seq`` its ``turn/started``
    returned, so one unit's entries must reach the file in the order they were
    produced. The writer keeps that: a lane holds one unit at a time and no other
    lane touches a held unit. Several workers only let DIFFERENT units be written
    side by side, so one slow unit's fsync does not hold every other session.

    Serves :mod:`kiro_crew.crew_log.emit`, whose storage call takes the
    per-unit lock, reads a bounded tail to assign ``seq`` and ``fsync``s the
    appended line. Those otherwise run on the gateway's own event loop: a
    ``flock`` that waits and an ``fsync`` that enters the kernel, once per tool
    frame and once per turn, on the single loop that also drives the liveness
    heartbeat.

    Its OWN pool rather than :func:`maintenance_executor`, for the reason
    :func:`path_resolve_executor` has one: an ``fsync`` on a wedged or full
    filesystem holds its worker until the kernel returns, and a started
    ``run_in_executor`` future cannot be cancelled. Here that can only delay
    other crew log writes -- which are fail-soft and never block a turn -- while on
    the maintenance pool it would occupy a worker the orphan-reaping sweeps need
    to recover from an event-loop wedge.
    """
    global _crew_log_pool
    if _crew_log_pool is None:
        with _lock:
            if _crew_log_pool is None:
                # Lazy: the writer module stays off the boot path until the pool exists.
                from kiro_crew.crew_log.writer import DEFAULT_LIMITS

                _crew_log_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=DEFAULT_LIMITS.lanes,
                    thread_name_prefix="mc-crewlog",
                )
                atexit.register(shutdown_maintenance_executor)
    return _crew_log_pool


def memory_preparation_executor() -> ThreadPoolExecutor:
    """Return a NEW one-worker pool for one gateway's memory preparation pass.

    Threads are named ``mc-memprep``. The caller owns the pool and shuts it
    down once its one job has been submitted and awaited.

    Memory preparation keeps chat admission closed after a restart and takes
    about 1.5s on a large store; on the default executor it would queue behind
    every boot task (MCP probes, remote reconnects, app loading) for minutes.

    A fresh pool per pass because a stopped pass's worker cannot be cancelled:
    a shared single slot would queue the next gateway's pass behind it.
    """
    return EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-memprep")


def update_executor() -> ThreadPoolExecutor:
    """Return the process-wide pool the managed-venv shadow apply runs on.

    Threads are named ``mc-update``, and there is exactly ONE
    (:data:`_MAX_UPDATE_WORKERS`). An apply downloads a wheel and builds a full
    venv, which takes minutes, and a started ``run_in_executor`` future cannot
    be cancelled, so on the loop's default executor it would hold a worker the
    loop's own DNS resolution needs for that whole time.
    """
    global _update_pool
    if _update_pool is None:
        with _lock:
            if _update_pool is None:
                _update_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_UPDATE_WORKERS,
                    thread_name_prefix="mc-update",
                )
                atexit.register(shutdown_maintenance_executor)
    return _update_pool


def embed_executor() -> ThreadPoolExecutor:
    """Return the process-wide memory/embedding pool, creating it on first use.

    Threads are named ``mc-embed``. Separate from asyncio's default executor so
    memory I/O and explicit retrieval cannot occupy the workers used for DNS
    resolution. ``run_in_embed_pool`` admits work before creating executor jobs;
    native inference has its own bounded queue in ``embeddings``.
    """
    global _embed_pool
    if _embed_pool is None:
        with _lock:
            if _embed_pool is None:
                _embed_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_EMBED_WORKERS,
                    thread_name_prefix="mc-embed",
                )
                atexit.register(shutdown_maintenance_executor)
    return _embed_pool


def memory_background_executor() -> ThreadPoolExecutor:
    """Return the background memory pool (consolidation, backfill), creating it once.

    Threads are named ``mc-membg``. See :data:`_MAX_MEMORY_BACKGROUND_WORKERS`,
    :data:`_MEMORY_BACKGROUND_LOOP_THREADS` and :data:`_APP_EMBED_BATCH_WORKERS`.
    """
    global _memory_background_pool
    if _memory_background_pool is None:
        with _lock:
            if _memory_background_pool is None:
                _memory_background_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=(
                        _MAX_MEMORY_BACKGROUND_WORKERS
                        + _MEMORY_BACKGROUND_LOOP_THREADS
                        + _APP_EMBED_BATCH_WORKERS
                    ),
                    thread_name_prefix="mc-membg",
                )
                atexit.register(shutdown_maintenance_executor)
    return _memory_background_pool


def governance_executor() -> ThreadPoolExecutor:
    """Return the process-wide governance-check pool, creating it on first use.

    Threads are named ``mc-gov``.  Separate from :func:`maintenance_executor` so
    the externally-paced per-inbound-message channels gate (and the dashboard
    governance GETs) — which walk the ProfileStore and may do a synchronous SEL
    write — can never occupy the workers the orphan-reaping sweeps need.  A remote
    burst of inbound messages queues among ITSELF here instead of starving the
    maintenance sweeps.
    """
    global _governance_pool
    if _governance_pool is None:
        with _lock:
            if _governance_pool is None:
                _governance_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_GOVERNANCE_WORKERS,
                    thread_name_prefix="mc-gov",
                )
                atexit.register(shutdown_maintenance_executor)
    return _governance_pool


def channel_settings_executor() -> ThreadPoolExecutor:
    """Return the process-wide channel settings read pool, creating it on first use.

    Threads are named ``mc-chanset``. Separate from the default executor, so the
    Messaging Channels page still answers while that pool is full. The constructor
    starts threads, so event-loop code awaits :func:`channel_settings_pool_off_loop`.
    """
    global _channel_settings_pool
    pool = _channel_settings_pool
    if pool is None:
        with _channel_settings_lock:
            pool = _channel_settings_pool
            if pool is None:
                pool = _channel_settings_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_CHANNEL_SETTINGS_WORKERS,
                    thread_name_prefix="mc-chanset",
                )
                atexit.register(shutdown_maintenance_executor)
    return pool  # not the global: a shutdown may have cleared it since


async def channel_settings_pool_off_loop() -> ThreadPoolExecutor:
    """Return the :func:`channel_settings_executor` pool, built off the event loop if missing.

    The build borrows one :func:`subprocess_executor` worker, never the default
    executor, which may be full. Callers that arrive during a build share it, and
    the shield keeps it going for the others when one of them is cancelled. If it
    fails they all raise, and the next call starts a new build. The pool is read
    again after the build, so one shut down meanwhile is never returned.
    """
    global _channel_settings_build
    while (pool := _channel_settings_pool) is None:
        build = _channel_settings_build
        if build is None or build.done():
            build = subprocess_executor().submit(channel_settings_executor)
            _channel_settings_build = build
        await asyncio.shield(asyncio.wrap_future(build))
    return pool


def identity_executor() -> ThreadPoolExecutor:
    """Return the process-wide turn-identity pool, creating it on first use.

    Threads are named ``mc-identity``.  Runs the pid-mapping and session-token
    writes a turn awaits before it starts, apart from :func:`maintenance_executor`.
    """
    global _identity_pool
    if _identity_pool is None:
        with _lock:
            if _identity_pool is None:
                _identity_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_IDENTITY_WORKERS,
                    thread_name_prefix="mc-identity",
                )
                atexit.register(shutdown_maintenance_executor)
    return _identity_pool


def guard_executor() -> ThreadPoolExecutor:
    """Return the process-wide memory-guard pool, creating it on first use.

    Threads are named ``mc-guard``.  Runs the guard pass's ``/proc`` walks and its
    stop, apart from :func:`maintenance_executor`.
    """
    global _guard_pool
    if _guard_pool is None:
        with _lock:
            if _guard_pool is None:
                _guard_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_GUARD_WORKERS,
                    thread_name_prefix="mc-guard",
                )
                atexit.register(shutdown_maintenance_executor)
    return _guard_pool


def cron_gate_executor() -> ThreadPoolExecutor:
    """Return the process-wide cron fire-time gate pool, creating it on first use.

    Threads are named ``mc-crongate``.  Separate from :func:`governance_executor`
    because the two are paced by different things: that pool's rate is set by
    remote senders, this one's by the cron schedule.  A cron gate awaited inside
    an already-armed wake deadline must not queue behind an inbound-traffic
    burst, so it queues among other cron gates instead.  See
    :data:`_MAX_CRON_GATE_WORKERS`.
    """
    global _cron_gate_pool
    if _cron_gate_pool is None:
        with _lock:
            if _cron_gate_pool is None:
                _cron_gate_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_CRON_GATE_WORKERS,
                    thread_name_prefix="mc-crongate",
                )
                atexit.register(shutdown_maintenance_executor)
    return _cron_gate_pool


def tool_gate_executor() -> ThreadPoolExecutor:
    """Return the process-wide tool-call gate pool, creating it on first use.

    Threads are named ``mc-toolgate``.  Separate from the loop's default executor
    because a gate call can hold its worker for the full path-resolve budget on a
    stalled mount, and the default executor also serves the loop's DNS lookups.
    See :data:`_MAX_TOOL_GATE_WORKERS`.
    """
    global _tool_gate_pool
    if _tool_gate_pool is None:
        with _lock:
            if _tool_gate_pool is None:
                _tool_gate_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_TOOL_GATE_WORKERS,
                    thread_name_prefix="mc-toolgate",
                )
                atexit.register(shutdown_maintenance_executor)
    return _tool_gate_pool


async def run_in_tool_gate_pool(
    func: Callable[..., _T],
    /,
    *args: Any,
    on_queue_timeout: Callable[[float], _T],
    **kwargs: Any,
) -> _T:
    """Await ``func(*args, **kwargs)`` on :func:`tool_gate_executor`.

    The form of the tool gate a coroutine uses:
    ``await run_in_tool_gate_pool(hooks.on_tool_call, title, on_queue_timeout=..., **kwargs)``.
    The gate's path tier resolves agent-supplied paths in the ``mc-pathres`` child
    and waits for the answer on the CALLING thread, for up to the resolve budget
    plus its grace. Called inline from a coroutine, that wait parks the whole
    loop -- every other session's stream, the websockets and the stall watchdog.
    On this pool the same synchronous call runs on a worker and the loop keeps
    serving; the verdict, fail-closed refusal on a stall included, is unchanged.
    The resolve deadline is armed on the thread that waits, so the hop is not
    charged against the budget. Synchronous callers keep calling the gate inline.

    The wait for a worker is bounded by :data:`_TOOL_GATE_QUEUE_WAIT_SECS`. A call
    no worker claimed in that time never runs, and the caller gets
    ``on_queue_timeout(waited)`` instead: its own refusal, because the gate never
    judged the call and so cannot have allowed it. Required, so no caller can
    forget the fail-closed answer. A call a worker claimed runs to its verdict
    (:func:`run_in_cron_pool`'s two phases, which tell queued from claimed).

    Copies the caller's context onto the worker the way ``asyncio.to_thread``
    does, so context variables the gate reads (``uncounted_gate`` among them)
    see the caller's values.
    """
    call = functools.partial(copy_context().run, func, *args, **kwargs)
    try:
        return await run_in_cron_pool(
            call,
            timeout=None,
            queue_timeout=_TOOL_GATE_QUEUE_WAIT_SECS,
            executor=tool_gate_executor(),
        )
    except CronQueueTimeout as exc:
        logger.warning(
            "tool gate refused a call unjudged: no mc-toolgate worker freed in %.1fs",
            exc.waited,
        )
        return on_queue_timeout(exc.waited)


class CronQueueTimeout(asyncio.TimeoutError):
    """A cron job never got a worker slot before its queue budget ran out.

    Subclasses :class:`asyncio.TimeoutError` on purpose: a caller that has not
    been taught about the queue phase still lands in its existing timeout
    handling rather than raising something nothing catches.  Callers that DO
    distinguish the two must order ``except CronQueueTimeout`` first.
    """

    def __init__(self, waited: float) -> None:
        # Short waits get decimals: `:.0f` would show a 0.3s wait as "queued 0s",
        # which reads as "did not wait at all".
        shown = f"{waited:.2f}" if waited < 10 else f"{waited:.0f}"
        super().__init__(f"queued {shown}s, never ran")
        self.waited = waited


class CronGateTimeout(CronQueueTimeout):
    """A fire-time gate exhausted its own EXECUTION bound without a verdict.

    Subclasses :class:`CronQueueTimeout` deliberately.  The gate's two bounds
    mean the same thing to a caller -- no verdict was reached, so the run never
    got to its dispatch decision -- and the callers already translate
    ``CronQueueTimeout`` into the ``run_never_started`` retention marker.  Making
    this a subclass is what reaches that handler WITHOUT widening it to every
    :class:`asyncio.TimeoutError`, which would also swallow
    :class:`CronGateWorkTimeout` below and retain a job that did reach its
    decision.
    """

    def __init__(self, waited: float) -> None:
        shown = f"{waited:.2f}" if waited < 10 else f"{waited:.0f}"
        # Deliberately NOT the "queued ..., never ran" wording: this call DID get
        # a worker, so reporting it as queued would misdescribe the fault.
        Exception.__init__(self, f"ran {shown}s without a verdict")
        self.waited = waited


class CronGateWorkTimeout(asyncio.TimeoutError):
    """The gate's own work raised a timeout -- it reached its work and failed there.

    Still an :class:`asyncio.TimeoutError` so any caller that already handles
    timeouts is unaffected, but deliberately NOT a :class:`CronQueueTimeout`: the
    gate got a worker and ran, so this is a failed dispatch DECISION, not a run
    that never started.  Marking it never-started would retain a job whose gate
    did execute, which is the opposite error to the one
    :class:`CronGateTimeout` fixes.
    """


async def run_in_cron_pool(
    func: Callable[..., _T],
    /,
    *args: Any,
    timeout: float | None,
    queue_timeout: float | None = None,
    executor: ThreadPoolExecutor | None = None,
) -> _T:
    """Run *func* on :func:`cron_executor`, charging *timeout* to EXECUTION only.

    ``loop.run_in_executor`` only SUBMITS work.  The cron pool is bounded at
    ``_MAX_CRON_WORKERS``, so when every worker is busy the call sits in the
    pool's queue having run no code at all -- yet ``asyncio.wait_for`` starts
    its stopwatch the moment it is awaited.  Timing the whole await therefore
    spends the job's own budget on queue wait and kills jobs that never ran a
    line, reporting them as if the job itself had overrun.

    So wait for a worker to actually pick the call up FIRST, untimed by
    *timeout*, and only then apply *timeout* to the execution, so a job delayed
    by transient contention runs instead of dying.

    The two phases fail differently, which is the other half of the point: a
    pool starved for the whole *queue_timeout* raises
    :class:`CronQueueTimeout` (``queued Ns, never ran``) rather than
    masquerading as N separate jobs that each overran.

    A call a worker claims right AT the deadline is routed to the execution
    phase rather than reported as a queue timeout.  It really did get a worker,
    and a thread cannot be interrupted, so calling it "never ran" would both
    misreport it and free the caller to start an overlapping run beside the one
    still executing.

    *queue_timeout* defaults to :data:`_CRON_QUEUE_WAIT_SECS`.  It is
    deliberately NOT derived from *timeout*: a 30s job behind a wedged worker
    should wait well past 30s and then run, not be killed on its own clock for
    something it did not do.

    *timeout* ``None`` leaves the execution phase unbounded, for a caller whose
    work bounds itself (the tool gate, :func:`run_in_tool_gate_pool`).

    *executor* defaults to :func:`cron_executor`.  It exists so the fire-time
    gate can reuse this two-phase discipline on its own pool
    (:func:`run_in_cron_gate_pool`) rather than carry a second copy of it: only
    the CONCURRENT future's ``cancel()`` can tell queued from claimed, and that
    is the subtle part worth having in one place.
    """
    loop = asyncio.get_running_loop()
    if queue_timeout is None:
        queue_timeout = _CRON_QUEUE_WAIT_SECS
    started: asyncio.Future[None] = loop.create_future()

    def _mark_started() -> None:
        # May already be cancelled if the queue budget expired in the meantime.
        if not started.done():
            started.set_result(None)

    def _signal_then_run() -> _T:
        loop.call_soon_threadsafe(_mark_started)
        return func(*args)

    # submit() + wrap_future() is precisely what run_in_executor does
    # internally; spelled out here to keep a reference to the CONCURRENT
    # future.  Only its cancel() reports whether a worker had already claimed
    # the call: the asyncio wrapper's cancel() returns True either way, because
    # it cancels the wrapper locally while the worker thread runs on.
    call = (executor or cron_executor()).submit(_signal_then_run)
    fut = asyncio.wrap_future(call, loop=loop)
    queued_at = loop.time()
    deadline = queued_at + queue_timeout
    while not started.done():
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        try:
            # shield: a wait_for timeout cancels whatever it was waiting on,
            # and this future has to survive to be waited on again.
            await asyncio.wait_for(asyncio.shield(started), timeout=remaining)
        except asyncio.TimeoutError:
            # A wake is NOT proof the deadline passed.  BaseEventLoop._run_once
            # dispatches a timer once `handle._when < time() + _clock_resolution`,
            # so it may fire up to one clock resolution EARLY -- 15.6ms on
            # Windows, ~0 on Linux.  Re-check the deadline instead of trusting
            # it, which is what makes `waited >= queue_timeout` hold by
            # construction rather than by tolerance.
            pass
        except asyncio.CancelledError:
            # The shield above absorbs a cancel so `started` survives to be
            # re-waited, which also means a caller cancelling this coroutine
            # would otherwise escape with the call still sitting in the pool
            # queue -- it would then run long after the caller gave up.  Cancel
            # the submitted call before re-raising; that is a no-op once a
            # worker has claimed it, so a job already in flight is never killed.
            call.cancel()
            raise
    if not started.done() and call.cancel():
        # Raise only when the cancel WON.  On the concurrent future that means
        # no worker had claimed the call, which is the one case where "never
        # ran" is true.  `started` cannot decide it alone: _mark_started is
        # delivered by call_soon_threadsafe, so it trails the worker's real
        # claim and still reads False for a call that is already executing.
        raise CronQueueTimeout(loop.time() - queued_at)
    # Cancel lost, so a worker claimed the call and it IS running.  A thread
    # cannot be interrupted, so it will run to completion whatever we report --
    # and reporting a queue timeout here would release the caller's overlap
    # guard while the command runs, letting the next fire duplicate its side
    # effects.  It got a worker, so it belongs in the execution phase, bounded
    # by `timeout` exactly as a call claimed a millisecond earlier would be.
    return await asyncio.wait_for(fut, timeout=timeout)


def cron_gate_budget(wake_budget: float) -> float:
    """Total seconds a fire-time gate may spend queued, given the job's wake budget.

    Capped against the wake budget on purpose, and this is the one place the
    codebase derives a queue bound from the caller's own clock -- the opposite of
    :func:`run_in_cron_pool`'s default, for a stated reason.  There, waiting past
    the budget and then running is the outcome you want.  Here the gate is
    awaited INSIDE the already-armed wake deadline, so a gate that outlives that
    deadline cannot help: the deadline kills the run either way, and the caller
    is then left unable to distinguish starvation from a genuine overrun -- which
    is exactly the state in which a ``delete_after_run`` job is consumed by a run
    that never dispatched.  Bounding below the wake budget makes the gate's own
    bound fire first, so the run is reported as never-started and retained.

    A quarter of the budget leaves the remaining three quarters for the dispatch
    the gate is a precondition for.

    The result is STRICTLY below *wake_budget* for every positive budget: the
    :data:`_CRON_GATE_MIN_SECS` floor is clamped by :data:`_CRON_GATE_HEADROOM`,
    so a 1s budget cannot get a gate that expires with the wake deadline.
    """
    if wake_budget <= 0:
        return 0.0
    preferred = min(float(_CRON_GATE_WAIT_SECS), max(_CRON_GATE_MIN_SECS, wake_budget / 4.0))
    return min(preferred, wake_budget * _CRON_GATE_HEADROOM)


async def run_in_cron_gate_pool(func: Callable[..., _T], /, *args: Any, timeout: float) -> _T:
    """Run a cron fire-time gate on :func:`cron_gate_executor`, bounded both ways.

    Two differences from awaiting ``run_in_executor`` directly:

    * the gate does not share a pool with externally-paced inbound traffic, so
      an inbound burst cannot put a FIFO backlog ahead of it; and
    * the wait is BOUNDED, raising :class:`CronQueueTimeout` when the gate never
      got a worker, which is the signal the callers translate into a
      retention marker so an undispatched one-shot is not consumed.

    *timeout* is the gate's TOTAL, split across the two phases by
    :data:`_CRON_GATE_QUEUE_SHARE` rather than handed to each of them: for a
    policy check there is no equivalent of "wait a long time, then run" -- a
    verdict that arrives after the wake deadline is worthless either way -- and
    ``run_in_cron_pool`` charges *timeout* to EXECUTION alone, so giving it to
    both bounds spent the budget twice and let the gate outlive the very deadline
    it was sized to stay inside.  Abandoning a CLAIMED gate is safe in a way
    abandoning a claimed command is not: the gate dispatches no job work, so
    nothing duplicates.  The residual is audit noise only -- a gate thread that
    completes after we stopped waiting may still emit its SEL
    ``governance_decision`` for a run that then did not dispatch.

    Which exception surfaces matters, because the callers key the retention
    marker off it.  ``run_in_cron_pool`` raises :class:`CronQueueTimeout` for the
    queue phase but a PLAIN :class:`asyncio.TimeoutError` for the execution
    phase, so a gate that got a worker and then overran its bound bypassed the
    callers' ``except CronQueueTimeout`` entirely and its one-shot was consumed.
    The execution bound is therefore re-raised as :class:`CronGateTimeout`, a
    subclass, so it reaches that handler.  A timeout raised from INSIDE the
    gate's own work is wrapped as :class:`CronGateWorkTimeout` in the worker
    thread first, so it can never be mistaken for this bound -- that one is a
    failed dispatch decision, not a run that never started.
    """

    def _guard_gate_work(*args: Any) -> _T:
        try:
            return func(*args)
        except CronGateWorkTimeout:
            raise
        except asyncio.TimeoutError as exc:
            # Wrapped in the WORKER THREAD, before the bound below can see it:
            # asyncio.TimeoutError is builtins.TimeoutError on 3.11+, so a socket
            # or subprocess timeout inside a governance check is otherwise
            # type-identical to our own bound expiring.
            raise CronGateWorkTimeout(str(exc) or repr(exc)) from exc
        except TimeoutError as exc:
            # The SAME wrapping for 3.10 (in the CI matrix), where
            # asyncio.TimeoutError is a DISTINCT class from builtins.TimeoutError,
            # so the clause above misses the plain TimeoutError a store or socket
            # read raises. Unreachable on 3.11+, where the two classes are one.
            #
            # A separate clause rather than `except (asyncio.TimeoutError,
            # TimeoutError)`: under --target-version py314 black rewrites
            # `except (A, B):` into PEP 758's `except A, B:`, a SyntaxError on
            # <=3.13 -- that is, on the exact interpreter this clause exists for.
            raise CronGateWorkTimeout(str(exc) or repr(exc)) from exc

    queued_at = asyncio.get_running_loop().time()
    # Split, not duplicated -- see :data:`_CRON_GATE_QUEUE_SHARE`.  The two bounds
    # sum to exactly *timeout*, so the gate's TOTAL stays inside the budget that
    # was sized to land below the wake deadline; subtracting rather than scaling
    # the second share is what keeps that sum exact.
    queue_bound = timeout * _CRON_GATE_QUEUE_SHARE
    try:
        return await run_in_cron_pool(
            _guard_gate_work,
            *args,
            timeout=timeout - queue_bound,
            queue_timeout=queue_bound,
            executor=cron_gate_executor(),
        )
    except CronQueueTimeout:
        # Queue starvation already carries the right type and wording.
        raise
    except CronGateWorkTimeout:
        # The gate's own work failing must stay distinguishable from the bound.
        # Kept as a separate clause rather than a tuple: under --target-version
        # py314 black rewrites `except (A, B):` to PEP 758's `except A, B:`, which
        # the interpreters this still runs on cannot parse.
        raise
    except asyncio.TimeoutError as exc:
        raise CronGateTimeout(asyncio.get_running_loop().time() - queued_at) from exc


RECALL_TIMEOUT_SECS = 9.0  # Finish before the MCP HTTP client's ten-second timeout.


def recall_executor() -> ThreadPoolExecutor:
    """Retrieval cannot occupy the workers needed for prompt preparation."""
    global _recall_pool
    if _recall_pool is None:
        with _lock:
            if _recall_pool is None:
                _recall_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_EMBED_WORKERS, thread_name_prefix="mc-recall"
                )
                atexit.register(shutdown_maintenance_executor)
    return _recall_pool


async def run_with_recall_deadline(awaitable: Awaitable[_T]) -> _T:
    """Bound an entire recall, including cold store opening and pool admission.

    The deadline's owner logs one WARNING when it expires, naming the phase the
    recall was in and the time spent in each.
    """
    import time

    from kiro_crew.embeddings import EmbeddingWork, ScanAbandoned, embedding_work

    inherited = embedding_work.get()
    now = time.monotonic()
    work = inherited or EmbeddingWork(
        now + RECALL_TIMEOUT_SECS, phases=[("authorize", now)], stop_scans=True
    )
    token = embedding_work.set(work)
    try:
        try:
            timeout = max(0.0, work.deadline - time.monotonic())
            return await asyncio.wait_for(awaitable, timeout=timeout)
        except ScanAbandoned as exc:
            # The scan saw this deadline pass before wait_for did: the same timeout.
            raise asyncio.TimeoutError(str(exc)) from exc
    except asyncio.TimeoutError:
        if inherited is None:
            logger.warning("Memory recall timed out in %s", work.phase_report())
        raise
    finally:
        if inherited is None:
            work.cancelled.set()
        embedding_work.reset(token)


class EmbedAdmissionTimeout(asyncio.TimeoutError):
    """The memory-admission semaphore did not free a slot within a caller's deadline.

    Raised by :func:`acquire_embed_admission` and a bounded :func:`run_in_embed_pool`
    when a pre-prompt build a person is waiting on (the dashboard's, a chat channel's)
    could not enter the embed pool in time, so the caller can surface its message, a
    retryable reply, instead of waiting unbounded. Subclasses
    :class:`asyncio.TimeoutError` so a caller that only handles timeouts catches it.
    """


#: How long a chat-channel turn waits to ENTER the pool for its prompt build.
TURN_BUILD_ADMISSION_TIMEOUT_SECS = 60.0
#: :class:`EmbedAdmissionTimeout`'s message, which a chat surface shows as is.
_ADMISSION_BUSY = "Memory is busy, so this message could not be prepared. Try again in a moment."


def _loop_admission(loop: asyncio.AbstractEventLoop, admission_key: str, workers: int) -> Admission:
    """The per-loop admission semaphore stored under *admission_key*, created once.

    One object per (loop, key), sized to *workers* on first use. Both the direct
    reserve path (:func:`acquire_embed_admission` via :func:`_memory_admission`)
    and the submit path (:func:`_run_admitted`) go through here, so a given key's
    semaphore has exactly ONE creator and a pre-reserved slot and an unreserved
    build always contend on the same object.
    """
    admission = getattr(loop, admission_key, None)
    if admission is None:
        from kiro_crew.embed_admission_wait import Admission  # lazy: MCP listing budget

        admission = Admission(workers)
        setattr(loop, admission_key, admission)
    return admission


def _memory_admission(loop: asyncio.AbstractEventLoop) -> Admission:
    """The per-loop MEMORY-build admission semaphore, created on first use.

    One shared object per event loop, so :func:`run_in_embed_pool` and
    :func:`acquire_embed_admission` gate on the SAME semaphore for a given loop.
    It is the ``_kirocrew_memory_admission`` slot :func:`_run_admitted` also
    gates on for an unreserved memory build, so a pre-reserved slot and an
    unreserved build contend on one object. Both reach it through
    :func:`_loop_admission`, the single creator. Recall work gates on its own
    ``_kirocrew_recall_admission`` slot inside :func:`_run_admitted`; only the
    memory build is pre-reserved, so this helper serves that one.
    """
    return _loop_admission(loop, "_kirocrew_memory_admission", _MAX_EMBED_WORKERS)


class _AdmissionSlot:
    """A reserved memory-admission slot whose release happens EXACTLY once.

    Ownership of the release moves to the build FUTURE once work is submitted
    (:meth:`hand_off`), because a submitted future cannot be cancelled once its
    thread starts: the slot must stay taken until the thread actually finishes
    (or the queued future is cancelled), which only the future's done-callback
    waits for. The reservation's owner -- the turn's settle step, which calls
    :meth:`release` on a pre-submit cleanup path -- releases it ONLY when no
    future took it (:attr:`handed_off` is False): a timeout, or an error before
    submit. So a cancelled caller whose build thread is still running does NOT
    free the slot early; the done-callback does, when the thread ends.
    :meth:`release` is still idempotent as a backstop.
    """

    def __init__(self, sem: Admission, token: object) -> None:
        self._sem = sem
        self._token = token
        self._released = False
        self._handed_off = False

    def hand_off(self) -> None:
        """A submitted future now owns the release; the owner must not do it."""
        self._handed_off = True

    @property
    def handed_off(self) -> bool:
        return self._handed_off

    def release(self) -> None:
        """Release the slot once; later calls are no-ops."""
        if not self._released:
            self._released = True
            self._sem.give_back(self._token)


async def acquire_embed_admission(timeout: float) -> _AdmissionSlot:
    """Reserve one memory embed-pool slot within *timeout* seconds, else raise.

    The bound a caller that cannot afford the pool's unbounded wait uses. It
    acquires the same per-loop semaphore :func:`run_in_embed_pool` waits on and
    returns an :class:`_AdmissionSlot` the caller passes as
    ``run_in_embed_pool(..., _admission_held=slot)`` so the build takes no SECOND
    slot. The slot is released ONCE -- by the build future's done-callback when
    the build was submitted (its worker thread can outlive a cancelled caller, so
    the slot must track the thread), otherwise by the caller on a cleanup path
    where no build was submitted, gated on ``not slot.handed_off`` so it never
    frees a slot a running build thread still holds. A saturated pool that never
    frees a slot raises :class:`EmbedAdmissionTimeout` rather than hanging -- and
    because this returns before the caller consumes any one-shot input, a timeout
    leaves nothing to restore. ``release`` is synchronous, so a caller can settle
    the slot from a suspension-free cleanup path.
    """
    from kiro_crew.embed_admission_wait import acquire  # lazy: MCP listing budget

    sem = _memory_admission(asyncio.get_running_loop())
    try:
        token = await acquire(sem, "a reserved prompt build", timeout)
    except asyncio.TimeoutError as exc:
        raise EmbedAdmissionTimeout(_ADMISSION_BUSY) from exc
    return _AdmissionSlot(sem, token)


async def run_in_embed_pool(
    func: Callable[..., _T],
    /,
    *args: Any,
    _admission_held: _AdmissionSlot | None = None,
    _admission_timeout: float | None = None,
    **kwargs: Any,
) -> _T:
    """Offload bounded memory work, waiting without rejecting ordinary prompts.

    Submission is bounded to the worker count for this gateway event loop. A
    cancelled caller releases a slot only when its underlying thread actually
    finishes (or the queued future is successfully cancelled).

    Two callers bound their admission wait. One that reserved its slot through
    :func:`acquire_embed_admission` passes it as *_admission_held*, so this takes
    no second one; once submitted, the build future's done-callback owns its
    release (the slot tracks the THREAD), and the owner releases it, gated on
    ``not slot.handed_off``, only when nothing was submitted. One that reserved
    nothing passes *_admission_timeout*: a pool still saturated after that many
    seconds raises :class:`EmbedAdmissionTimeout` and submits nothing.
    """
    from contextvars import copy_context

    from kiro_crew.embeddings import embedding_work

    recall = embedding_work.get() is not None

    # One admission path for both cases. An unreserved call (recall, or a memory
    # build that did not pre-reserve) acquires the per-loop semaphore keyed on
    # its kind; a pre-reserved slot skips the acquire. Recall gates on
    # "_kirocrew_recall_admission", a memory build on "_kirocrew_memory_admission"
    # -- the same key, and so the same semaphore object, that
    # acquire_embed_admission reserves on, so a pre-reserved MEMORY slot takes no
    # second slot. Either way the build future's done-callback frees the slot
    # when the thread finishes (or the queued future is cancelled), so it tracks
    # the THREAD, not the awaiting caller.
    return await _run_admitted(
        recall_executor if recall else embed_executor,
        "_kirocrew_recall_admission" if recall else "_kirocrew_memory_admission",
        _MAX_EMBED_WORKERS,
        copy_context(),
        functools.partial(func, *args, **kwargs),
        held=_admission_held,
        timeout=_admission_timeout,
    )


async def run_in_memory_background_pool(
    func: Callable[..., _T], /, *args: Any, **kwargs: Any
) -> _T:
    """Offload background memory work (consolidation, backfill) to ``mc-membg``.

    Same admission shape as :func:`run_in_embed_pool`, with a budget of its own,
    so a backlog of background passes waits among itself and never holds an
    ``mc-embed`` worker that turn context needs.
    """
    from contextvars import copy_context

    return await _run_admitted(
        memory_background_executor,
        "_kirocrew_memory_background_admission",
        _MAX_MEMORY_BACKGROUND_WORKERS,
        copy_context(),
        functools.partial(func, *args, **kwargs),
    )


async def _run_admitted(
    executor_of: Callable[[], ThreadPoolExecutor],
    admission_key: str,
    workers: int,
    context: Any,
    call: Callable[[], _T],
    *,
    held: _AdmissionSlot | None = None,
    timeout: float | None = None,
) -> _T:
    """Submit *call* once this loop's per-pool admission has a free slot.

    The single admission path. An unreserved call (*held* is ``None``) acquires
    the per-loop semaphore keyed on *admission_key* and the build future's
    done-callback releases it. When *held* is an :class:`_AdmissionSlot` the
    caller already reserved a slot on this same per-loop semaphore (through
    :func:`acquire_embed_admission`), so this acquires NO new one: a pre-reserved
    slot just skips the acquire. On submit the slot's release is handed off to
    the build future's done-callback, which frees it when the thread finishes or
    the queued future is cancelled -- a submitted future cannot be cancelled once
    its thread starts, so the slot must track the THREAD. The reservation's owner
    then skips its own release (gated on ``not slot.handed_off``), so a cancelled
    caller never frees a slot a running build still holds. If submission never
    happens (an error before submit) an unreserved call releases the slot it took;
    a *held* slot is NOT handed off and stays with its owner's cleanup path.
    """
    loop = asyncio.get_running_loop()
    if held is None:
        from kiro_crew.embed_admission_wait import acquire  # lazy: MCP listing budget

        admission = _loop_admission(loop, admission_key, workers)
        holder = getattr(call, "func", call)
        try:
            token = await acquire(
                admission, getattr(holder, "__qualname__", type(holder).__name__), timeout
            )
        except asyncio.TimeoutError as exc:
            raise EmbedAdmissionTimeout(_ADMISSION_BUSY) from exc
        # An unreserved call releases the per-loop semaphore it just acquired.
        release: Callable[[], None] = functools.partial(admission.give_back, token)
    else:
        # A pre-reserved slot holds the semaphore; its guarded release goes to the build future.
        release = held.release
    try:
        future = executor_of().submit(context.run, call)
    except BaseException:
        # Nothing was submitted. An unreserved call frees the slot it acquired;
        # a pre-reserved slot stays with its owner's cleanup path to release.
        if held is None:
            release()
        raise

    if held is not None:
        # The future now owns the held slot's release.
        held.hand_off()

    def finished(_future: object) -> None:
        try:
            loop.call_soon_threadsafe(release)
        except RuntimeError:
            # The owning loop has closed; no new task can await its admission.
            pass

    future.add_done_callback(finished)
    return await asyncio.wrap_future(future, loop=loop)


def shutdown_maintenance_executor() -> None:
    """Shut down all maintenance pools if they were created.  Idempotent.

    The default executor pool is NOT included here -- it is owned by each event
    loop and shut down by asyncio when the loop closes.
    """
    global _pool, _subprocess_pool, _cron_pool, _discovery_pool, _embed_pool, _recall_pool
    global _memory_background_pool
    global _static_asset_pool, _local_auth_pool, _system_metrics_pool, _relay_viewer_pool
    global _governance_pool, _identity_pool, _image_pool, _cron_gate_pool, _tool_gate_pool, _stt_pool
    global _temp_copy_pool, _guard_pool, _channel_settings_pool
    global _path_resolve_pool
    global _path_probe_pool, _path_transfer_pool
    global _crew_log_pool, _kiro_spawn_pool, _mcp_probe_pool, _update_pool
    global _result_check_pool, _crew_stream_pool, _crew_revoke_pool
    with _lock:
        pool, _pool = _pool, None
        subprocess_pool, _subprocess_pool = _subprocess_pool, None
        kiro_spawn_pool, _kiro_spawn_pool = _kiro_spawn_pool, None
        mcp_probe_pool, _mcp_probe_pool = _mcp_probe_pool, None
        cron_pool, _cron_pool = _cron_pool, None
        discovery_pool, _discovery_pool = _discovery_pool, None
        static_asset_pool, _static_asset_pool = _static_asset_pool, None
        local_auth_pool, _local_auth_pool = _local_auth_pool, None
        result_check_pool, _result_check_pool = _result_check_pool, None
        crew_stream_pool, _crew_stream_pool = _crew_stream_pool, None
        crew_revoke_pool, _crew_revoke_pool = _crew_revoke_pool, None
        system_metrics_pool, _system_metrics_pool = _system_metrics_pool, None
        relay_viewer_pool, _relay_viewer_pool = _relay_viewer_pool, None
        embed_pool, _embed_pool = _embed_pool, None
        memory_background_pool, _memory_background_pool = _memory_background_pool, None
        recall_pool, _recall_pool = _recall_pool, None
        governance_pool, _governance_pool = _governance_pool, None
        identity_pool, _identity_pool = _identity_pool, None
        guard_pool, _guard_pool = _guard_pool, None
        image_pool, _image_pool = _image_pool, None
        temp_copy_pool, _temp_copy_pool = _temp_copy_pool, None
        cron_gate_pool, _cron_gate_pool = _cron_gate_pool, None
        tool_gate_pool, _tool_gate_pool = _tool_gate_pool, None
        stt_pool, _stt_pool = _stt_pool, None
        path_resolve_pool, _path_resolve_pool = _path_resolve_pool, None
        path_probe_pool, _path_probe_pool = _path_probe_pool, None
        path_transfer_pool, _path_transfer_pool = _path_transfer_pool, None
        crew_log_pool, _crew_log_pool = _crew_log_pool, None
        update_pool, _update_pool = _update_pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
    if subprocess_pool is not None:
        subprocess_pool.shutdown(wait=False, cancel_futures=True)
    if kiro_spawn_pool is not None:
        kiro_spawn_pool.shutdown(wait=False, cancel_futures=True)
    if mcp_probe_pool is not None:
        mcp_probe_pool.shutdown(wait=False, cancel_futures=True)
    if cron_pool is not None:
        cron_pool.shutdown(wait=False, cancel_futures=True)
    if discovery_pool is not None:
        discovery_pool.shutdown(wait=False, cancel_futures=True)
    if static_asset_pool is not None:
        static_asset_pool.shutdown(wait=False, cancel_futures=True)
    if local_auth_pool is not None:
        local_auth_pool.shutdown(wait=False, cancel_futures=True)
    if result_check_pool is not None:
        result_check_pool.shutdown(wait=False, cancel_futures=True)
    if crew_stream_pool is not None:
        crew_stream_pool.shutdown(wait=False, cancel_futures=True)
    if crew_revoke_pool is not None:
        crew_revoke_pool.shutdown(wait=False, cancel_futures=True)
    if system_metrics_pool is not None:
        system_metrics_pool.shutdown(wait=False, cancel_futures=True)
    if relay_viewer_pool is not None:
        relay_viewer_pool.shutdown(wait=False, cancel_futures=True)
    if embed_pool is not None:
        embed_pool.shutdown(wait=False, cancel_futures=True)
    if memory_background_pool is not None:
        memory_background_pool.shutdown(wait=False, cancel_futures=True)
    if recall_pool is not None:
        recall_pool.shutdown(wait=False, cancel_futures=True)
    if governance_pool is not None:
        governance_pool.shutdown(wait=False, cancel_futures=True)
    # After the subprocess pool's stop, which cancels a build still queued there. A build
    # past the queue but not yet at this lock makes a new pool, as any getter called now does.
    with _channel_settings_lock:
        channel_settings_pool, _channel_settings_pool = _channel_settings_pool, None
    if channel_settings_pool is not None:
        channel_settings_pool.shutdown(wait=False, cancel_futures=True)
    if identity_pool is not None:
        identity_pool.shutdown(wait=False, cancel_futures=True)
    if guard_pool is not None:
        guard_pool.shutdown(wait=False, cancel_futures=True)
    if image_pool is not None:
        image_pool.shutdown(wait=False, cancel_futures=True)
    if temp_copy_pool is not None:
        temp_copy_pool.shutdown(wait=False, cancel_futures=True)
    if cron_gate_pool is not None:
        cron_gate_pool.shutdown(wait=False, cancel_futures=True)
    if tool_gate_pool is not None:
        tool_gate_pool.shutdown(wait=False, cancel_futures=True)
    if stt_pool is not None:
        stt_pool.shutdown(wait=False, cancel_futures=True)
    if path_resolve_pool is not None:
        path_resolve_pool.shutdown(wait=False, cancel_futures=True)
    if path_probe_pool is not None:
        path_probe_pool.shutdown(wait=False, cancel_futures=True)
    if path_transfer_pool is not None:
        path_transfer_pool.shutdown(wait=False, cancel_futures=True)
    if crew_log_pool is not None:
        crew_log_pool.shutdown(wait=False, cancel_futures=True)
    if update_pool is not None:
        update_pool.shutdown(wait=False, cancel_futures=True)
