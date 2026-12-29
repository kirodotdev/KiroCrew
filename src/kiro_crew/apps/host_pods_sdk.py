"""``ctx.hosts.pod*``: a pod of an app's checkout on a host the app launched (App Kit level 109).

``ctx.hosts`` (``apps/hosts_sdk.py``) lets an app launch and remove its own hosts. This
module adds what an agent needs to check an unfinished change on such a host: start a
pod of a commit there, read it, and let the owner open it. Behind the same grant
(``permissions.hosts``), with the same refusals and one Security Event Log row per call.

* **Only the app's hosts, only its pods.** The job id resolves through
  ``AppHostsSDK._own_job`` (``launched_by``), so the owner's instances and another app's
  hosts answer ``unknown_host``. The instance id, profile and region come from the job.
  The pods an app started are recorded on that job (``LaunchJob.app_pods``, under the
  launch lock); every verb but ``up`` refuses another name (``unknown_pod``).
* **A closed verb list and a fixed argv.** The app picks a verb from :data:`VERBS` and
  names a pod, and for ``up`` a checkout and a commit. Every value is checked before
  anything runs, and the host runs fixed commands built in core
  (``cloud/host_pod_scripts.py``, ``cloud/host_pod_job.py``).
* **Through the lane's transport.** A lane says on its descriptor what its hosts offer
  (``RemoteProvisioner.pod_transport``): nothing (``pods_unsupported``), ``run`` alone, or
  ``run`` and ``forward``. A lane without ``forward`` cannot take a bundle
  (``pod_send_unsupported``) or open a pod (``pod_open_unsupported``). Its engine hands
  out the ``PodTransport`` (``platform/interfaces_pods.py``; ``pod_transport``). Core writes every script and reads every answer, and bounds
  every call into the lane with its own timeout (``transport_timed_out``); whatever a lane
  raises fails the call as ``host_failed`` with the type name on the row. The built-in
  lane's transport is Run Command and Session Manager (``cloud/ec2_pod_transport.py``).
* **The commit travels as bytes.** ``up`` packs the checkout's commits that its upstream's
  default branch lacks (``cloud/host_pod_bundle.py``; the upstream's URL and branch come
  from the checkout's own git config, never from the app, and the host fetches the rest
  from it) and sends them over a port forward to a
  receiver the host's job runs on its loopback (``cloud/host_pod_transport.py``). No
  script carries a byte of it, or any secret; an upstream other than the public one is
  named there by its SHA-256, and its URL goes first on that forward.
* **Reads without a credential.** :func:`pod_api` sends GET or HEAD only, refuses the
  routes ``ctx.pods`` refuses, runs the host's own ``kirocrew pod api`` (which spends
  the pod's token on the host and scrubs it), and passes the answer through
  ``redacted_for_app``.
* **The pod-token rule.** :func:`pod_open` hands a sign-in link to the machine owner's
  own dashboard request alone (``pods_sdk.host_owner_refusal``), at the pod's own
  browser origin (``dashboard.urls.pod_link_origin``, never the dashboard's host, so
  the browser sends the pod no dashboard cookie), through a forward whose relay listens at
  the pod's own port on ``127.0.0.1`` and ``[::1]`` and passes on only that link's
  requests (``host_pod_transport.open_browser_forward``). The forward closes after
  :data:`FORWARD_SECS`, on :func:`pod_close`, on ``down``, when the app is turned off,
  and when the host is asked to go (each removal pass closes them; a host that is
  ``removing`` takes no new pod call, and a confirmed removal empties ``app_pods``). An
  open still running when one of those closes its pod publishes nothing.
  The token never passes through a script: the host's handout gets only the SHA-256 of
  a one-time secret, and the secret and the token cross a second, short-lived forward
  (``host_pod_transport.fetch_token``).

Rows: ``hosts.pod.up``, ``hosts.pod.status``, ``hosts.pod.restart``, ``hosts.pod.down``,
``hosts.pod.logs``, ``hosts.pod.api``, ``hosts.pod.open`` and ``hosts.pod.close``, as
``app:<name>`` with source ``app_context``, naming the job, the pod and (for ``up``) the
commit, never a token. Open forwards live on the gateway's ``DashboardState``; nothing
here holds per-caller state.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import copy
import functools
import hashlib
import logging
import os
import random
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Optional, TypeVar

from kiro_crew.apps import host_pods_key as hpk
from kiro_crew.apps import host_pods_status_cache as status_cache
from kiro_crew.apps import hosts_sdk as hs

if TYPE_CHECKING:
    from kiro_crew.apps.hosts_sdk import AppHostsSDK

_T = TypeVar("_T")
logger = logging.getLogger(__name__)

#: The verbs :func:`pod` runs.
VERBS = ("up", "status", "restart", "down", "logs")
#: The most pods an app may have on one host.
MAX_PODS_PER_HOST = 3
#: How long the gateway waits for a host's ``down``: past the host's own bound on it
#: (``host_pod_job.DOWN_SECS``; a test pins it), so the host has stopped before this ends.
DOWN_WAIT_SECS = 600
#: The most open forwards an app may hold at once.
MAX_FORWARDS_PER_APP = 4
#: How long a forward :func:`pod_open` opened stays open: the pod token's lifetime.
FORWARD_SECS = 2 * 3600
#: The longest a pod's ``up`` job may stay in one phase on the host before the host job
#: fails it (``cloud/host_pod_job.PHASE_SECS``, its longest entry: ``provisioning``).
MAX_POD_PHASE_SECS = 1800
#: The most log lines :func:`pod` with ``logs`` returns.
MAX_LOG_LINES = 500

#: Refused: a verb not in :data:`VERBS`.
UNKNOWN_VERB = "unknown_verb"
#: Refused: no pod of that name was started on this host by this app.
UNKNOWN_POD = "unknown_pod"
#: Refused: the host is not up yet, or is being removed.
HOST_NOT_READY = "host_not_ready"
#: Refused: the host's lane carries no pods (its descriptor declares no ``pod_transport``).
PODS_UNSUPPORTED = "pods_unsupported"
#: Refused: the ``up`` needs a bundle sent, and the host's lane has no ``forward``.
POD_SEND_UNSUPPORTED = "pod_send_unsupported"
#: Refused: the owner's browser is not on the gateway machine, where ``pod_open``'s
#: loopback link leads.
POD_OPEN_NOT_LOCAL = "pod_open_not_local"
#: Refused: opening needs a ``forward``, and the host's lane has none.
POD_OPEN_UNSUPPORTED = "pod_open_unsupported"
#: Refused: the attached host's last preflight says it cannot run pods (nothing is sent).
HOST_CANNOT_RUN_PODS = "host_cannot_run_pods"
#: Refused: the app already has :data:`MAX_PODS_PER_HOST` pods on this host.
POD_LIMIT_REACHED = "pod_limit_reached"
#: Refused: an ``up`` of this pod is still running, or its forward is already opening.
POD_BUSY = "pod_busy"
#: Refused: the host runs a pod of that name from another checkout (the owner's own, say),
#: so nothing was done to it or read from it (``host_pod_job.NOT_OWN_POD``).
NOT_THIS_APPS_POD = "not_this_apps_pod"
#: Refused: the pod is not running, so there is nothing to open.
POD_NOT_UP = "pod_not_up"
#: The one method :func:`pod_api` sends to the pod, for a GET and a HEAD alike.
POD_READ_METHOD = "GET"
#: Refused: the app already holds :data:`MAX_FORWARDS_PER_APP` open forwards.
FORWARD_LIMIT_REACHED = "forward_limit_reached"

#: Keys of the host's ``pod status --json`` a status answer passes on when the host's
#: build prints them (a build may print none of them).
STATUS_PASS_KEYS = ("sign_in", "sign_in_problem", "backend", "not_enforced", "process")
#: What an ``up`` on an attached host says of the pod's sign-in when no key goes with it.
#: The pod there never reads the machine's own sign-in (its home is inside the host pods
#: folder, and an inherited key is dropped: ``host_pod_job_env.confined``); the key saved
#: for pods goes only as ``apps/host_pods_key.py`` says.
KEY_NOT_CARRIED = hpk.KEY_NOT_CARRIED
KEY_NOT_CARRIED_NOTE = hpk.KEY_NOT_CARRIED_NOTE
#: What an ``up`` that found the pod already running says when no key went with it: the
#: job left that pod, and whatever sign-in it has, as it was.
KEY_NOT_CARRIED_RUNNING_NOTE = (
    "The pod was already running, so it and its sign-in were left unchanged. No Kiro API "
    "key was carried to this machine."
)
#: The most characters one passed-on status value may have once encoded.
_MAX_PASSED_CHARS = 4000

_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}\Z")
#: What a host's answer may say in each field the app reads; any other value reaches the
#: app as ``unknown`` (a commit as ``""``, an error code as ``host_failed``). The phases
#: are the host job's (``host_pod_job.LIVE_PHASES``, ``up``, ``failed``; a test pins them).
_PHASES = frozenset(
    {"", "starting", "receiving", "fetching", "provisioning", "key_wait", "up", "failed"}
)
_POD_STATUSES = frozenset({"up", "down", "starting", "unknown"})
_UP_OUTCOMES = frozenset({"already_running", "rebuilding", "starting"})
_DOWN_OUTCOMES = frozenset({"stopped", "reclaimed", "nothing_found"})
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
#: The job's codes that are refusals (nothing was done), and the code each becomes.
_HOST_REFUSALS = {
    "pod_busy": POD_BUSY,
    "invalid_argument": hs.INVALID_ARGUMENT,
    NOT_THIS_APPS_POD: NOT_THIS_APPS_POD,
}


#: The host's answers about the commits a bundle was cut against, each named in its detail:
#: ``bases_gone`` it does not keep them, ``bases_pending`` another job there is still
#: bringing them, ``bases_better`` it keeps these, which the bundle was not cut against;
#: ``not_kept`` it keeps neither the commit nor a better base for an ``up`` that only asked
#: (a bundle it cannot send), and ``not_upstream`` the upstream's branch, at the commit
#: named, lacks the commit, so the bundle is cut against that commit instead.
_BASES_CODES = (
    "bases_gone",
    "bases_pending",
    "bases_better",
    "port_busy",
    "not_kept",
    "not_upstream",
)
#: The host's answers to ``start`` that say no pod of that name runs from it. After any
#: other failure (a lost answer, ``job_not_started``) the pod may still come up, so its name
#: stays on the job for ``down`` and for a detach.
_NOTHING_STARTED = frozenset(
    {
        hs.INVALID_ARGUMENT,
        "driver_unsupported",
        # The pod's name lock could not be opened: ``start`` launched nothing.
        "lock_failed",
        "no_linger",
        "no_python",
        "no_tools",
        "no_user_manager",
        "port_busy",
        # The pod of that name was started for another host record on that account.
        NOT_THIS_APPS_POD,
        # A later up or down of the name reached the host first (``host_pod_job.fence``).
        "superseded",
        # The host pods folder was cleaned away since this record's preflight.
        "host_folder_gone",
    }
)
#: The most times one ``up`` builds and starts again after such an answer.
_MAX_UP_TRIES = 3
#: Seconds the ``start`` call may take: the host waits up to 60 for a pending base.
_START_WAIT_SECS = 150
#: Seconds the ``url`` call may take: past the host's own bound on it
#: (``host_pod_job.URL_SECS``; a test pins it).
URL_WAIT_SECS = 90


class _BasesGone(Exception):
    """The host answered about the bundle's bases, or that the port asked for is taken
    (:data:`_BASES_CODES`); nothing started, so the caller tries again."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(code)
        self.code = code
        self.commits = tuple(c for c in detail.split(",") if _COMMIT_RE.match(c))


# ── checks ──


def _pod_name(value: Any, row: hs._Row) -> str:
    from kiro_crew.pod import runtime as rt

    if not isinstance(value, str) or not _NAME_RE.match(value):
        raise hs._refuse(row, hs.INVALID_ARGUMENT, "a pod name is 1 to 40 of a-z, 0-9 and -")
    try:
        return rt.validate_new_name(value)
    except rt.PodError:
        raise hs._refuse(row, hs.INVALID_ARGUMENT, "the pod name is not a pod name") from None


def _checkout(value: Any, row: hs._Row) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or not os.path.isabs(value):
        raise hs._refuse(row, hs.INVALID_ARGUMENT, "checkout is not an absolute path")
    return value


def _commit(value: Any, row: hs._Row) -> str:
    if not isinstance(value, str) or not _COMMIT_RE.match(value):
        raise hs._refuse(row, hs.INVALID_ARGUMENT, "commit is not 40 lowercase hex digits")
    return value


def _lines(value: Any, row: hs._Row) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LOG_LINES:
        raise hs._refuse(row, hs.INVALID_ARGUMENT, f"lines is a whole number 1 to {MAX_LOG_LINES}")
    return value


def lane_pod_parts(provider_id: str) -> tuple[str, ...]:
    """What lane *provider_id*'s descriptor says its hosts offer pods. Blocking (the seam read).

    ``()`` for a lane the deployment does not offer, one that declares nothing valid, or one
    this gateway cannot run (``hosts_sdk.runs_here``, the rule ``offered_lanes`` applies).
    """
    from kiro_crew.cloud.attach_engine import ATTACH_REMOTE_PROVISIONER
    from kiro_crew.platform.interfaces_pods import pod_parts
    from kiro_crew.platform.provisioner_listing import offered_provisioners

    # Core's own attach lane is known without reading the deployment's lanes, whose listing
    # loads cloud configuration: a read of an attached host stays off that file read.
    if provider_id == ATTACH_REMOTE_PROVISIONER.id:
        lanes = [ATTACH_REMOTE_PROVISIONER]
    else:
        lanes = offered_provisioners()
    for lane in lanes:
        if lane.id == provider_id:
            if not hs.runs_here(lane):
                return ()
            return pod_parts(getattr(lane, "pod_transport", ()))
    return ()


def pods_offered(parts: tuple[str, ...]) -> Any:
    """What an app reads of *parts*: ``False``, or ``{"send", "open"}``."""
    from kiro_crew.platform.interfaces_pods import POD_FORWARD

    if not parts:
        return False
    return {"send": POD_FORWARD in parts, "open": POD_FORWARD in parts}


def _ready(job: Any, row: hs._Row, parts: tuple[str, ...]) -> None:
    """Refuse unless *job*'s lane carries pods and it is a finished, standing host.

    A host asked to go (``removal_requested_at``) is refused too, before the lane confirms
    it gone: its forwards are closed and no new pod call starts on it.
    """
    from kiro_crew.cloud import launch_job as lj

    if not parts:
        raise hs._refuse(row, PODS_UNSUPPORTED, "this host's lane carries no pods")
    from kiro_crew.cloud.attach_engine import is_attached

    _refuse_going(job, row)
    standing = job.instance_id or (is_attached(job) and job.profile)
    if job.status != lj.DONE or not standing:
        raise hs._refuse(row, HOST_NOT_READY, f"the host is {job.status}")


def can_run_pods(job: Any) -> bool:
    """Whether an ``up`` may be tried on *job*: its lane carries pods, and on an attached host
    the last preflight passed. Blocking (the seam read)."""
    from kiro_crew.cloud.attach_engine import is_attached

    if not lane_pod_parts(job.provider_id):
        return False
    if not is_attached(job):
        return True
    preflight = (getattr(job, "attach", None) or {}).get("preflight")
    return isinstance(preflight, dict) and preflight.get("ok") is True


def _preflight_refusal(job: Any, row: hs._Row) -> None:
    """Refuse an ``up`` on an attached host whose last preflight says it cannot run pods."""
    from kiro_crew.cloud.attach_engine import is_attached

    if not is_attached(job) or can_run_pods(job):
        return
    preflight = (getattr(job, "attach", None) or {}).get("preflight")
    missing = preflight.get("missing") if isinstance(preflight, dict) else None
    said = " ".join(str(m) for m in missing) if isinstance(missing, list) and missing else ""
    raise hs._refuse(
        row,
        HOST_CANNOT_RUN_PODS,
        (said or "The host has not passed a preflight.")
        + " Fix it on the host, then check the host again.",
    )


def _own_pod(job: Any, name: str, row: hs._Row) -> None:
    if name not in job.app_pods:
        raise hs._refuse(row, UNKNOWN_POD)


# ── the job's pod list ──


def _pending_names(state: Any) -> set[tuple[str, str]]:
    """Names whose up or down is still running: another up or down of one is refused."""
    names = getattr(state, "app_host_pod_pending_names", None)
    if names is None:
        names = state.app_host_pod_pending_names = set()
    return names


def pod_work_runs(state: Any, job_id: str) -> bool:
    """Whether an up or down of host *job_id* is still running."""
    return any(jid == job_id for jid, _ in _pending_names(state))


def _calls(state: Any) -> dict[str, int]:
    """How many calls that may reach each host run now (:func:`_host` counts them)."""
    calls = getattr(state, "app_host_calls_running", None)
    if calls is None:
        calls = state.app_host_calls_running = {}
    return calls


def host_calls_run(state: Any, job_id: str) -> bool:
    """Whether a call of an app that may run a script on host *job_id* still runs."""
    return _calls(state).get(job_id, 0) > 0


def _call_ended(row: hs._Row) -> None:
    if row.host_call is not None:
        state, jid = row.host_call
        calls = _calls(state)
        calls[jid] -= 1
        if calls[jid] <= 0:
            del calls[jid]
        row.host_call = None


def _fits(job: Any, job_id: str, name: str, pending: set, row: hs._Row) -> None:
    """Refuse an up of *name* on *job* that is going, not ready, or past the pod limit,
    counting the new names other ups of the host still hold (*pending*)."""
    from kiro_crew.cloud import launch_job as lj

    # What may have changed after the caller's ready check: a removal, or a sign-in
    # started again, whose worker saves its own copy of the job.
    _refuse_going(job, row)
    if job.status != lj.DONE:
        raise hs._refuse(row, HOST_NOT_READY, f"the host is {job.status}")
    # A Check may have replaced the preflight since: admit on the one that holds now.
    _preflight_refusal(job, row)
    held = set(job.app_pods) | {n for jid, n in pending if jid == job_id and n != name}
    if name not in job.app_pods and len(held) >= MAX_PODS_PER_HOST:
        raise hs._refuse(row, POD_LIMIT_REACHED, f"at most {MAX_PODS_PER_HOST} pods a host")


async def _reserve(state: Any, job_id: str, name: str, row: hs._Row) -> None:
    """Mark *name*'s up running under the launch lock, refused as :func:`_fits` says; the
    caller drops the mark when its up ends. The name goes on the job only right before the
    first ``start`` is sent (:func:`_record`): a gateway that stops while the bundle is
    built leaves no name for a job the host never got."""
    hc = hs._hc()
    store = await hc._astore(state)
    pending = _pending_names(state)
    async with hc._launch_lock(state):
        if (job_id, name) in pending:
            raise hs._refuse(row, POD_BUSY, "an up or down of this pod is still running")
        fresh = await asyncio.to_thread(store.get, job_id)
        if fresh is None:
            raise hs._refuse(row, hs.UNKNOWN_HOST)
        _fits(fresh, job_id, name, pending, row)
        pending.add((job_id, name))


async def _record(state: Any, job_id: str, name: str, row: hs._Row) -> bool:
    """Put *name* on the job, synced to disk, right before a ``start`` of it is sent;
    return whether it was new. Refused as :func:`_fits` says: nothing may start on a host
    its owner detached while the bundle was built.

    ``LaunchJobStore.update`` reads and saves under the store's own lock, which the sign-in
    worker's saves take too, so neither writes back a copy older than the other's.
    """
    hc = hs._hc()
    store = await hc._astore(state)
    added = False

    def change(fresh: Any) -> None:
        nonlocal added
        _fits(fresh, job_id, name, _pending_names(state), row)
        # A name already there is a rebuild: the pod runs again once this up starts it.
        if name not in fresh.app_pods:
            fresh.app_pods = [*fresh.app_pods, name]
            added = True

    async with hc._launch_lock(state):
        if await asyncio.to_thread(store.update, job_id, change, durable=True) is None:
            raise hs._refuse(row, hs.UNKNOWN_HOST)
    return added


def _refuse_going(job: Any, row: hs._Row) -> None:
    if job.removed_at or job.removal_requested_at:
        raise hs._refuse(row, HOST_NOT_READY, "the host is being removed")


async def _still_standing(state: Any, job_id: str, row: hs._Row) -> None:
    """Refuse when the host was asked to go since the up began: a bundle's build may have
    waited long for its worker, and nothing may start on a host its owner detached."""
    store = await hs._hc()._astore(state)
    fresh = await asyncio.to_thread(store.get, job_id)
    if fresh is None:
        raise hs._refuse(row, hs.UNKNOWN_HOST)
    _refuse_going(fresh, row)


async def _release(state: Any, job_id: str, name: str) -> None:
    """Drop *name* from the job's pod list under the launch lock."""
    hc = hs._hc()
    store = await hc._astore(state)

    def change(fresh: Any) -> None:
        fresh.app_pods = [p for p in fresh.app_pods if p != name]

    async with hc._launch_lock(state):
        await asyncio.to_thread(store.update, job_id, change, durable=True)


# ── calls to the host ──


#: Workers for the calls into a host's lane (a script, a forward, a bundle, a token) and
#: for an ``up``'s local bundle build: a host that stops answering or a slow checkout holds
#: these, never the gateway's shared pool, so a few slow calls cannot slow the dashboard.
#: Calls past it wait their turn.
MAX_HOST_POD_WORKERS = 4

_lane_pool: Optional[Any] = None  # process-cache-ok: worker threads, no per-test data
_lane_pool_lock = threading.Lock()


def _lane_executor() -> Any:
    """The lane calls' pool, created on first use. Threads are named ``kc-host-pods``."""
    global _lane_pool
    if _lane_pool is None:
        with _lane_pool_lock:
            if _lane_pool is None:
                from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

                _lane_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_HOST_POD_WORKERS, thread_name_prefix="kc-host-pods"
                )
                atexit.register(_lane_pool.shutdown, wait=False, cancel_futures=True)
    return _lane_pool


async def _on_lane(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Run the blocking lane call *fn* on :func:`_lane_executor`, as ``pods_sdk`` does.

    The pool is built on a worker thread (building starts threads); a host that refuses
    it a thread runs *fn* on the shared pool instead, and the next call tries again.
    """
    context = contextvars.copy_context()
    pool = _lane_pool
    if pool is None:
        try:
            pool = await asyncio.to_thread(_lane_executor)
        except RuntimeError as exc:
            logger.warning("host pod pool unavailable (%s); the shared pool runs it", exc)
            return await asyncio.to_thread(fn, *args, **kwargs)
    call = functools.partial(context.run, fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(pool, call)


def _hidden(row: hs._Row) -> str:
    """The owner's profile name a failure on *row* must not show the app (``_host`` sets it)."""
    return str(getattr(row, "hide", "") or "")


async def _transport(state: Any, job: Any, row: hs._Row) -> Any:
    """The ``PodTransport`` *job*'s lane hands out for its host; refuse a lane without one."""
    # Every failure of this call names no profile of the owner's (``hosts_sdk._failed``).
    row.hide = hs._owner_profile(job)

    def make() -> Any:
        from kiro_crew.cloud import attach_engine
        from kiro_crew.cloud import host_pod_transport as tr

        if attach_engine.is_attached(job):
            engine: Any = attach_engine.engine_for_job(job)
        else:
            engine = hs._hc()._engine(state, job.provider_id)
        factory = getattr(engine, "pod_transport", None)
        if not callable(factory):
            return None
        made = factory(
            instance_id=job.instance_id, tag=job.tag, profile=job.profile, region=job.region
        )
        return None if made is None else tr.owned_by(made, job.id)

    try:
        transport = await asyncio.to_thread(make)
    except Exception as exc:  # noqa: BLE001 - a lane's failure is the call's failure
        raise hs._failed(row, exc, _hidden(row)) from None
    if transport is None:
        raise hs._refuse(row, PODS_UNSUPPORTED, "this host's lane carries no pods")
    return transport


def _lane_failed(row: hs._Row, exc: BaseException) -> hs.AppHostFailed:
    """A call into the lane that failed: core's timeout by its code, else the type name."""
    from kiro_crew.cloud import host_pod_transport as tr

    if isinstance(exc, tr.TransportTimedOut):
        row.outcome, row.error = "failure", tr.TRANSPORT_TIMED_OUT
        text = hs._hide_name(hs._redacted(str(exc)), _hidden(row))
        failed = hs.AppHostFailed(f"{tr.TRANSPORT_TIMED_OUT}: {text}")
    else:
        failed = hs._failed(row, exc, _hidden(row))
    return failed


async def _verb(
    transport: Any, verb: str, *args: str, row: hs._Row, wait: int = 90
) -> dict[str, Any]:
    """Run *verb* on the host; map the job's refusals and the lane's failures for the app."""
    from kiro_crew.cloud import host_pod_transport as tr

    try:
        return await _on_lane(tr.run_verb, transport, verb, *args, total_wait=wait)
    except tr.HostPodError as exc:
        raise _host_refused(row, exc.code, exc.detail) from None
    except Exception as exc:  # noqa: BLE001 - whatever the lane raised fails this call
        raise _lane_failed(row, exc) from None


def _host_refused(row: hs._Row, code: str, detail: str) -> Exception:
    """The job's own refusal *code* as the app reads it; a code off :data:`_CODE_RE` is
    ``host_failed``."""
    code = code if _CODE_RE.match(code) else hs.HOST_FAILED
    if code in _BASES_CODES:
        return _BasesGone(code, detail)
    refusal = _HOST_REFUSALS.get(code)
    if refusal:
        return hs._refuse(row, refusal, hs._redacted(detail))
    row.outcome, row.error = "failure", code
    shown = hs._hide_name(hs._redacted(detail), _hidden(row))
    return hs.AppHostFailed(f"{code}: {shown}".rstrip(": "))


async def _answer(
    lane: Any, parts: Any, verb: str, name: str, arg: str, path: str, row: hs._Row
) -> dict[str, Any]:
    """The read *verb* (``status``, ``logs``, ``api``) of pod *name*, carried by a forward.

    Its answer can hold the pod's own text, and a script's output may be kept where others
    read it (the built-in lane keeps it in the account's command history), so the host
    job holds the answer for the one connection that proves a one-time secret, as the
    token's handout does (:func:`_take_token`); the script carries the secret's SHA-256
    only. A lane with no forwards is refused :data:`POD_SEND_UNSUPPORTED` before any
    script runs: there the script's output would carry that text.
    """
    from kiro_crew.cloud import host_pod_transport as tr
    from kiro_crew.platform.interfaces_pods import POD_FORWARD

    if POD_FORWARD not in parts:
        raise hs._refuse(row, POD_SEND_UNSUPPORTED, f"a pod's {verb} needs a lane with forwards")
    secret = secrets.token_hex(32)
    digest = hashlib.sha256(secret.encode("ascii")).hexdigest()
    request = {"arg": arg, "path": path}
    # The script names the read alone: its arguments go over the forward.
    doc = await _on_lane(
        _listen_then_take,
        lane,
        lambda port: ("answer", name, port, digest, verb),
        lambda port: tr.fetch_answer(lane, port, secret, request),
        row,
    )
    if not doc.get("ok"):
        raise _host_refused(row, str(doc.get("code") or ""), str(doc.get("detail") or ""))
    return doc


async def _status_read(
    state: Any, jid: str, name: str, lane: Any, parts: Any, row: hs._Row
) -> dict[str, Any]:
    """Pod *name*'s status from the host, kept as its lane allows (``status_cache``).

    On a lane that bills each call (``status_cache.billed``) a read that finds another
    read of the pod running waits for that one's answer, and on its failure takes that
    read's outcome onto its own row, instead of paying for a Run Command and a session.
    """

    async def read(on: hs._Row) -> dict[str, Any]:
        generation = status_cache.generation(state, jid, name)
        answer = await _answer(lane, parts, "status", name, "-", "-", on)
        keep = status_cache.keep_secs(lane, answer)
        status_cache.remember(state, jid, name, answer, keep, observed=generation)
        return answer

    if not status_cache.billed(lane):
        return await read(row)
    shared = status_cache.in_flight(state, jid, name)
    if shared is None:
        own = hs._Row(row.operation, row.resources)
        own.hide = row.hide
        shared = status_cache.share(state, jid, name, asyncio.ensure_future(read(own)), own)
    task, own = shared
    try:
        return copy.deepcopy(await asyncio.shield(task))
    except (hs.AppHostRefused, hs.AppHostFailed):
        row.outcome, row.error = own.outcome, own.error
        raise


def _resources(job_id: str, name: str, extra: str = "") -> str:
    return f"job={job_id} pod={name}" + (f" {extra}" if extra else "")


def _prepared(row: hs._Row, job_id: Any, name: Any) -> tuple[str, str]:
    """The host id and the pod name, checked, before anything else is read."""
    jid = hs._job_id(job_id, row)
    pod = _pod_name(name, row)
    row.resources = _resources(jid, pod)
    return jid, pod


async def _host(
    sdk: "AppHostsSDK", row: hs._Row, jid: str, *, boots: bool = False
) -> tuple[Any, Any, Any, Any]:
    """The grant, the gateway state, the app's own ready host, its transport and its parts.

    On an attached host a pending removal of the pods' key runs first
    (``host_pods_key.pending_first``); a verb that boots a pod is refused while it fails.
    """
    from kiro_crew.cloud.attach_engine import is_attached

    await sdk._granted(row)
    state = sdk._state(row)
    # Counted before the record is read: a detach that marks the host after that read
    # waits for this call (``hosts_attach._after_running_ups``); one before it is refused.
    _calls(state)[jid] = _calls(state).get(jid, 0) + 1
    row.host_call = (state, jid)
    job = await sdk._own_job(state, jid, row)
    parts = await asyncio.to_thread(lane_pod_parts, job.provider_id)
    _ready(job, row, parts)
    if is_attached(job):
        error = await hpk.pending_first(state, job)
        if error and boots:
            raise hs._refuse(
                row,
                hpk.KEY_REMOVE_FAILED,
                f"The pods' key could not be removed from this host ({error}); nothing was "
                "started. Check the host, then try again.",
            )
    return state, job, await _transport(state, job, row), parts


async def _run_call(sdk: "AppHostsSDK", row: hs._Row, body: Callable[[], Awaitable[_T]]) -> _T:
    """Run *body*, recording its outcome on *row*, and write the row."""
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    async def audited() -> _T:
        try:
            result = await body()
            row.outcome = "allowed"
            return result
        except (hs.AppHostRefused, hs.AppHostFailed):
            raise
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            raise hs._failed(row, exc, _hidden(row)) from None
        finally:
            _call_ended(row)
            await sdk._finish(row)

    return await run_to_completion(audited())


# ── pod ──


async def pod(
    sdk: "AppHostsSDK",
    job_id: Any,
    verb: Any,
    name: Any,
    *,
    checkout: Any = "",
    commit: Any = "",
    lines: Any = 50,
    fetch_bases: Any = False,
) -> dict[str, Any]:
    """Run *verb* of :data:`VERBS` for pod *name* on host *job_id*; see the module text."""
    shown = verb if isinstance(verb, str) and verb in VERBS else "<invalid>"
    row = hs._Row(f"hosts.pod.{shown}", "job=<invalid>")

    async def body() -> dict[str, Any]:
        if shown == "<invalid>":
            raise hs._refuse(row, UNKNOWN_VERB, f"verbs are {', '.join(VERBS)}")
        jid, pod_name = _prepared(row, job_id, name)
        if verb == "up":
            path, sha = _checkout(checkout, row), _commit(commit, row)
            if not isinstance(fetch_bases, bool):
                raise hs._refuse(row, hs.INVALID_ARGUMENT, "fetch_bases is True or False")
            row.resources = _resources(jid, pod_name, f"commit={sha[:12]}")
            state, job, lane, parts = await _host(sdk, row, jid, boots=True)
            _preflight_refusal(job, row)
            status_cache.forget(state, jid, pod_name)
            try:
                return await _up(
                    state, job, lane, pod_name, path, sha, row, fetch_bases=fetch_bases, parts=parts
                )
            finally:
                status_cache.forget(state, jid, pod_name)
        count = _lines(lines, row) if verb == "logs" else 0
        state, job, lane, parts = await _host(sdk, row, jid, boots=verb == "restart")
        _own_pod(job, pod_name, row)
        if verb == "status":
            answer = status_cache.read(state, jid, pod_name)
            if answer is None:
                answer = await _status_read(state, jid, pod_name, lane, parts, row)
            view = _status_view(jid, pod_name, answer)
            from kiro_crew.cloud.attach_engine import is_attached

            if is_attached(job):
                view.update(hpk.status_sign_in(answer))
                if hpk.awaits_pack(answer) and not hpk.delivering(state, jid, pod_name):
                    # A gateway that restarted while the host waits: watch it again.
                    hpk.start_delivery(state, job, pod_name)
            return view
        if verb in ("restart", "down"):
            # A kept status answer is about the pod before this call changed it.
            status_cache.forget(state, jid, pod_name)
        if verb == "restart":
            answer = await _verb(lane, "restart", pod_name, row=row, wait=240)
            status_cache.forget(state, jid, pod_name)
            fields = _pod_fields(_dict(answer.get("pod")))
            if fields["status"] == "up" and fields["health"] != 200:
                fields["status"] = "starting"
            return {"job_id": jid, "name": pod_name, **fields}
        if verb == "logs":
            answer = await _answer(lane, parts, "logs", pod_name, str(count), "-", row)
            return {
                "job_id": jid,
                "name": pod_name,
                "pod_log": hs._redacted(str(answer.get("pod_log") or "")),
                "job_log": hs._redacted(str(answer.get("job_log") or "")),
            }
        # Marked under the launch lock, as an up's reservation is: an up of this name may
        # still start its job, and one let through during this down would start a pod the
        # down then forgets, so each refuses while the other runs.
        async with hs._hc()._launch_lock(state):
            running = _pending_names(state)
            if (jid, pod_name) in running:
                raise hs._refuse(row, POD_BUSY, "an up or down of this pod is still running")
            # A detach that began since the ready check stops the pod itself.
            await _still_standing(state, jid, row)
            running.add((jid, pod_name))
        try:
            await close_forward(state, sdk.app_name, jid, pod_name)
            try:
                answer = await _verb(lane, "down", pod_name, row=row, wait=DOWN_WAIT_SECS)
            except hs.AppHostRefused:
                # The pod of that name there was started for another host record: nothing
                # of this one runs under it, so the name goes and that pod stays.
                if row.error == NOT_THIS_APPS_POD:
                    await _release(state, jid, pod_name)
                raise
            status_cache.forget(state, jid, pod_name)
            await _release(state, jid, pod_name)
        finally:
            _pending_names(state).discard((jid, pod_name))
        return {
            "job_id": jid,
            "name": pod_name,
            "outcome": _known(answer, "outcome", _DOWN_OUTCOMES),
        }

    return await _run_call(sdk, row, body)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _known(doc: dict[str, Any], key: str, known: frozenset, empty: str = "") -> str:
    """*doc*'s *key* when it is one of *known*, *empty* when it is missing, else ``unknown``."""
    value = doc.get(key)
    if value is None or value == "":
        return empty
    return value if isinstance(value, str) and value in known else "unknown"


def _commit_of(doc: dict[str, Any], key: str = "commit") -> str:
    value = doc.get(key)
    return value if isinstance(value, str) and _COMMIT_RE.match(value) else ""


def _pod_fields(doc: dict[str, Any]) -> dict[str, Any]:
    port = doc.get("port")
    health = doc.get("health")
    return {
        "status": _known(doc, "status", _POD_STATUSES, "down"),
        "port": port if isinstance(port, int) and not isinstance(port, bool) else 0,
        "health": health if isinstance(health, int) and not isinstance(health, bool) else 0,
    }


def _passed(value: Any) -> Any:
    """*value* with every string redacted, or ``None`` when it is not plain JSON or too big."""
    import json

    def scrub(item: Any) -> Any:
        if isinstance(item, str):
            return hs._redacted(item)
        if isinstance(item, list):
            return [scrub(v) for v in item]
        if isinstance(item, dict):
            return {str(k): scrub(v) for k, v in item.items()}
        return item

    try:
        clean = scrub(value)
        size = len(json.dumps(clean))
    except (TypeError, ValueError, RecursionError):
        return None
    return clean if size <= _MAX_PASSED_CHARS else None


def _epoch(value: Any) -> float:
    """*value* as epoch seconds, or ``0.0`` when it is not a finite non-negative number."""
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if math.isfinite(value) and value >= 0 else 0.0


def _status_view(jid: str, name: str, answer: dict[str, Any]) -> dict[str, Any]:
    pod_doc = _dict(answer.get("pod"))
    view = {
        "job_id": jid,
        "name": name,
        "phase": _known(answer, "phase", _PHASES),
        "commit": _commit_of(answer),
        "job_running": answer.get("job_running") is True,
        "error": hs._redacted(str(answer.get("error") or "")),
        "log_tail": hs._redacted(str(answer.get("log_tail") or "")),
        "phase_since": _epoch(answer.get("phase_since")),
        "updated_at": _epoch(answer.get("updated_at")),
        **_pod_fields(pod_doc),
    }
    for key in STATUS_PASS_KEYS:
        if key in pod_doc:
            view[key] = _passed(pod_doc[key])
    return view


async def _remember_sent(
    state: Any, job_id: str, commit: str = "", *, forget: tuple = (), add: tuple = ()
) -> list:
    """Record *commit* and *add* as kept on host *job_id*, drop *forget*; return the list.

    ``LaunchJob.app_pod_tips`` is a hint kept on the gateway; the host's refs are the truth.
    A bundle cut against one of them names it to the host, which refuses ``bases_gone``
    unless it keeps it. Only a commit the host said it does not keep is ever dropped
    (*forget*); one it is still bringing (``bases_pending``) stays.
    """
    from kiro_crew.cloud import host_pod_bundle as hb

    hc = hs._hc()
    store = await hc._astore(state)
    new = tuple(c for c in (*add, commit) if c)

    def change(fresh: Any) -> None:
        tips = [c for c in fresh.app_pod_tips if c not in new and c not in forget]
        fresh.app_pod_tips = (tips + list(new))[-hb.MAX_SENT_BASES :]

    async with hc._launch_lock(state):
        fresh = await asyncio.to_thread(store.update, job_id, change)
        return [] if fresh is None else list(fresh.app_pod_tips)


async def _up(
    state: Any,
    job: Any,
    lane: Any,
    name: str,
    checkout: str,
    commit: str,
    row: hs._Row,
    *,
    fetch_bases: bool = False,
    parts: tuple[str, ...] = ("run", "forward"),
) -> dict:
    from kiro_crew.cloud import host_pod_bundle as hb
    from kiro_crew.cloud import host_pod_scripts as hps
    from kiro_crew.cloud import host_pod_transport as tr
    from kiro_crew.cloud import host_pod_upstream as hpu
    from kiro_crew.cloud.attach_engine import is_attached
    from kiro_crew.platform.interfaces_pods import POD_FORWARD

    attached = is_attached(job)
    carry = await asyncio.to_thread(hpk.carry, job) if attached else None
    timings: dict[str, float] = {}
    tips = [c for c in job.app_pod_tips if _COMMIT_RE.match(c)]
    skip: set[str] = set()
    stale = ""
    sent = added = answered = False
    await _reserve(state, job.id, name, row)
    try:
        port = random.SystemRandom().randint(*tr.RECEIVER_PORTS)
        for attempt in range(1, _MAX_UP_TRIES + 1):
            clock = time.monotonic()
            try:
                # On the pod pool: a build holds its worker for up to its git deadlines.
                bundle = await _on_lane(
                    hb.build,
                    checkout,
                    commit,
                    sent=tuple(c for c in tips if c not in skip),
                    fetch_bases=fetch_bases,
                    upstream_tip=stale,
                )
            except hb.BundleRefused as exc:
                raise hs._refuse(row, exc.code, hs._redacted(exc.detail)) from None
            timings["build"] = round(timings.get("build", 0) + time.monotonic() - clock, 1)
            # One up fetches the versions a thin bundle needs at most once, whatever the tries.
            fetch_bases = fetch_bases and not bundle.fill_ran
            upstream = bundle.upstream_url or hps.REPO_URL
            # Another upstream's URL may grant access by itself: it crosses the forward,
            # and the script names it by its SHA-256 (``host_pod_scripts.upstream_ref``).
            carried = hps.upstream_ref(upstream) != upstream
            if carried and POD_FORWARD not in parts:
                raise hs._refuse(
                    row,
                    POD_SEND_UNSUPPORTED,
                    "this host's lane cannot send this upstream's address: up a commit of "
                    "the public repository",
                )
            # A bundle this up cannot send (over the cap, or a lane with no forward) still
            # asks the host first: it may keep the commit, or a base that makes it smaller.
            cannot: tuple[str, ...] = ()
            if bundle.mode == "bundle" and bundle.too_large:
                cannot = ("bundle_too_large", bundle.too_large)
            elif bundle.mode == "bundle" and POD_FORWARD not in parts:
                cannot = (
                    POD_SEND_UNSUPPORTED,
                    "this host's lane cannot send a bundle or an upstream other than the "
                    "public one: up a commit of the public repository",
                )
            added = await _record(state, job.id, name, row) or added
            clock = time.monotonic()
            sent = True
            try:
                # The host checks the commits the bundle was cut against, whether it keeps
                # the commit itself and which of ``asks`` it keeps, all in this one call.
                answer = await _verb(
                    lane,
                    "start",
                    name,
                    commit,
                    "bundle" if bundle.mode == "bundle" else "github",
                    # A size of 0 only asks (the host answers ``not_kept`` and starts nothing).
                    str(port if (bundle.mode == "bundle" and not cannot) or carried else 0),
                    str(0 if cannot else len(bundle.data)),
                    bundle.sha256 or "-",
                    hps.upstream_ref(upstream),
                    ",".join(bundle.bases) or "-",
                    bundle.branch or "main",
                    ",".join(bundle.asks) or "-",
                    "key" if carry is not None and carry.send else "-",
                    row=row,
                    wait=_START_WAIT_SECS,
                )
            except _BasesGone as exc:
                sent = False
                named = exc.commits or bundle.bases
                if exc.code == "not_kept" and cannot:
                    raise hs._refuse(row, cannot[0], hs._redacted(cannot[1])) from None
                if attempt == _MAX_UP_TRIES:
                    row.outcome, row.error = "failure", exc.code
                    raise hs.AppHostFailed(
                        f"{exc.code}: the host could not take what this up was cut against"
                    ) from None
                if exc.code == "port_busy":
                    # The host's receiver port is taken: the next try picks another.
                    port = random.SystemRandom().randint(*tr.RECEIVER_PORTS)
                elif exc.code == "bases_gone":
                    tips = await _remember_sent(state, job.id, forget=tuple(named))
                elif exc.code == "bases_better":
                    tips = await _remember_sent(state, job.id, add=tuple(named))
                    skip.difference_update(named)
                elif exc.code == "not_upstream":
                    # The upstream's branch lacks the commit this checkout's copy of it has:
                    # send it, cut against the branch's commit the host named.
                    stale = exc.commits[0] if exc.commits else stale
                else:
                    skip.update(named)
                continue
            finally:
                timings["start"] = round(timings.get("start", 0) + time.monotonic() - clock, 1)
            break
        outcome = _known(answer, "outcome", _UP_OUTCOMES)
        answered = True
        if outcome != "already_running":
            # The pod is rebuilt or started: an open link to it would reach nothing. A pod
            # left running keeps the owner's open link.
            await close_forward(state, job.launched_by, job.id, name)
        held = outcome == "already_running" or answer.get("mode") == "present"
        sending = bundle.mode == "bundle" and not held
        if sending or (carried and outcome != "already_running"):
            # The job's receiver takes the upstream's URL line first when it is carried.
            head = upstream.encode("ascii") + b"\n" if carried else b""
            clock = time.monotonic()
            try:
                await _on_lane(tr.send_bundle, lane, port, head + (bundle.data if sending else b""))
            except Exception as exc:  # noqa: BLE001 - whatever the lane raised fails the up
                raise _lane_failed(row, exc) from None
            timings["send"] = round(time.monotonic() - clock, 1)
        if bundle.mode == "bundle":
            await _remember_sent(state, job.id, commit)
    except BaseException:
        # ``row.error`` is the host's own code when it answered the start with a refusal.
        started = sent and row.error not in _NOTHING_STARTED
        if added and not started:
            await _release(state, job.id, name)
        if started and not answered:
            # A start whose answer was lost may have rebuilt the pod: its link goes too.
            await close_forward(state, job.launched_by, job.id, name)
        raise
    finally:
        _pending_names(state).discard((job.id, name))
    mode = "present" if held else bundle.mode
    sent_bytes = 0 if held else len(bundle.data)
    fill = hb.checked_fill(bundle.fill) if bundle.mode == "bundle" else None
    logger.info(
        "host pod up job=%s pod=%s mode=%s outcome=%s pack=%s bytes=%d bases=%d timings=%s",
        job.id,
        name,
        mode,
        outcome or "-",
        bundle.pack or "-",
        sent_bytes,
        len(bundle.bases),
        timings,
    )
    view = {
        "job_id": job.id,
        "name": name,
        "commit": commit,
        "mode": mode,
        "outcome": outcome or "starting",
        "pack": "" if held else bundle.pack,
        "sent_bytes": sent_bytes,
        "cut_against": [] if held else list(bundle.bases),
        "pack_note": "" if held else hs._redacted(bundle.note),
        # The note's command as data, never through the redactor (its masks match every
        # 40-hex object id): only ids and a remote name from this gateway's own git reads.
        **({} if held or fill is None else {"fill": fill}),
        "upstream": hpu.shown(upstream),
        "branch": bundle.branch or "main",
        "timings": timings,
        "phase": ("fetching" if mode == "bundle" else _known(answer, "phase", _PHASES)),
    }
    if outcome == "rebuilding":
        view["previous_commit"] = _commit_of(answer, "previous_commit")
    if outcome == "already_running":
        view.update(_pod_fields(_dict(answer.get("pod"))))
    if carry is not None:
        view.update(_up_sign_in(state, job, name, carry, outcome, answer))
    return view


def _up_sign_in(
    state: Any, job: Any, name: str, carry: "hpk.Carry", outcome: str, answer: dict
) -> dict[str, Any]:
    """What an ``up`` on an attached host says of the pods' key, and its delivery started."""
    if outcome == "already_running":
        # Nothing restarts: the pod runs with what its own wait delivered, read as its
        # ``status`` reads it; another pod's key on the host does not sign this one in,
        # and a key withdrawn since it arrived is held until the pod boots again.
        seen = hpk.status_sign_in(answer)
        if seen["key_delivered"] is True or seen["sign_in_note"] == hpk.KEY_WITHDRAWN_NOTE:
            return {k: seen[k] for k in ("key_delivered", "sign_in_code", "sign_in_note")}
        if carry.send:
            return {
                "key_delivered": False,
                "sign_in_code": hpk.KEY_NOT_CARRIED,
                "sign_in_note": hpk.KEY_NOT_CARRIED_NOTE,
            }
        note = KEY_NOT_CARRIED_RUNNING_NOTE if carry.code == hpk.KEY_NOT_CARRIED else carry.note
        return {"key_delivered": False, "sign_in_code": carry.code, "sign_in_note": note}
    if carry.send:
        hpk.start_delivery(state, job, name)
    return {"key_delivered": False, "sign_in_code": carry.code, "sign_in_note": carry.note}


# ── the pod's API ──


async def pod_api(
    sdk: "AppHostsSDK", job_id: Any, name: Any, method: Any, path: Any, body: Any = None
) -> dict[str, Any]:
    """One GET or HEAD to pod *name*'s API on host *job_id*: ``{"status", "body"}``."""
    from kiro_crew.apps import pods_sdk
    from kiro_crew.cloud import host_pod_scripts as hps
    from kiro_crew.dashboard.instance_pane_route_class import (
        app_refused_read,
        is_credential_route,
        is_owner_only_read,
    )
    from kiro_crew.pod import runtime as rt

    verb = method if type(method) is str else ""
    row = hs._Row("hosts.pod.api", "job=<invalid>")

    async def call() -> dict[str, Any]:
        jid, pod_name = _prepared(row, job_id, name)
        if verb not in pods_sdk.READ_METHODS:
            raise hs._refuse(row, pods_sdk.WRITE_NOT_ALLOWED)
        if not isinstance(path, str):
            raise hs._refuse(row, hs.INVALID_ARGUMENT, "the path is not a string")
        try:
            normalized = rt.api_path(path)
        except rt.PodError as exc:
            raise hs._refuse(row, hs.INVALID_ARGUMENT, str(exc)) from None
        recorded = normalized.split("?", 1)[0][: pods_sdk.MAX_RECORDED_PATH_CHARS]
        row.resources = _resources(jid, pod_name, f"method={verb} path={recorded}")
        if not hps.API_PATH.match(normalized):
            raise hs._refuse(row, hs.INVALID_ARGUMENT, "the path holds a character not allowed")
        if body is not None:
            raise hs._refuse(row, hs.INVALID_ARGUMENT, "a read carries no body")
        if is_credential_route(verb, normalized) or is_owner_only_read(verb, normalized):
            kind = app_refused_read(verb, normalized)
            # No ``kirocrew pod api`` here: that command reaches this computer's pods only.
            detail = f"{kind} is the owner's to read" if kind else ""
            raise hs._refuse(row, pods_sdk.CREDENTIAL_ROUTE, detail)
        _state, job, lane, parts = await _host(sdk, row, jid)
        _own_pod(job, pod_name, row)
        # The pod sees GET for either read, as on the local path (``pods_sdk.api``): a
        # handler a GET route serves may take HEAD as its write. The host job is told the
        # method, so a HEAD's body is dropped there, before the transport's size limit.
        answer = await _answer(lane, parts, "api", pod_name, verb, normalized, row)
        status = answer.get("status")
        status = status if isinstance(status, int) and not isinstance(status, bool) else 0
        row.resources = _resources(jid, pod_name, f"method={verb} path={recorded} status={status}")
        from kiro_crew.apps.app_redaction import redacted_for_app

        text = "" if verb == "HEAD" else redacted_for_app(str(answer.get("body") or ""))
        return {"status": status, "body": text}

    return await _run_call(sdk, row, call)


# ── the owner's browser ──


class _Forward:
    """One forward for the owner's browser, and how it closes."""

    def __init__(self, forward: Any, local_port: int) -> None:
        self.forward = forward
        self.local_port = local_port
        self.expires_at = 0.0
        self.timer: Optional[asyncio.TimerHandle] = None
        self.at_exit: Callable[[], None] = lambda: _kill(forward)


class _Opening:
    """One ``pod_open`` still running. A close or a removal of its pod meanwhile sets
    :attr:`stopped` (the refusal's code and text), and the open then publishes nothing."""

    def __init__(self) -> None:
        self.stopped: Optional[tuple[str, str]] = None


#: Every forward open for an owner's browser, whichever gateway state holds it, from the
#: moment it opens (its token not taken yet) until its kill has returned.
_OPEN: set["_Forward"] = set()  # process-cache-ok: live forwards, closed on every exit
PRE_EXEC_NAME = "app-host-pod-forwards"
#: What an open stopped by a close of its pod, or by its app's disable, is refused with.
_CLOSED_MEANWHILE = (POD_BUSY, "the pod's link was closed while it opened")


def _keep_open(entry: "_Forward") -> None:
    """Track *entry* and make sure the stops that end every forward are set.

    An ``atexit`` hook alone does not run when the gateway ends in ``os._exit`` or
    restarts in place (``os.execv``), and the new gateway does not know the forward, so
    ``pod_close``, ``down`` and the time limit cannot end it there. The second signal's
    force exit runs no pre-exec stop, so it has a blocking one of its own.
    """
    from kiro_crew.pre_exec_stops import register_force_exit_stop, register_pre_exec_stop

    _OPEN.add(entry)
    atexit.register(entry.at_exit)
    register_pre_exec_stop(PRE_EXEC_NAME, close_every_forward)
    register_force_exit_stop(PRE_EXEC_NAME, close_every_forward_blocking)


def _untrack(entry: "_Forward") -> None:
    if entry.timer is not None:
        entry.timer.cancel()
    atexit.unregister(entry.at_exit)
    _OPEN.discard(entry)


async def _end(entry: "_Forward") -> None:
    """Kill *entry*'s forward. It stays tracked until the kill returns, so an exec or an
    exit meanwhile still ends it."""
    if entry.timer is not None:
        entry.timer.cancel()
    await asyncio.to_thread(_kill, entry.forward)
    _untrack(entry)


async def close_every_forward() -> None:
    """Close every open forward, all at once (the gateway is about to exec or exit), so
    one stuck close does not use up the others' time. Safe to repeat."""
    await asyncio.gather(*(_end(entry) for entry in list(_OPEN)))


def close_every_forward_blocking() -> None:
    """:func:`close_every_forward` for the force exit's own thread, where the loop may be
    stuck: every kill at once, waited for at most one ``FORWARD_GRACE_SECS`` in all."""
    from kiro_crew.cloud import host_pod_transport as tr

    stops = [threading.Thread(target=e.at_exit, daemon=True) for e in list(_OPEN)]
    for stop in stops:
        stop.start()
    deadline = time.monotonic() + tr.FORWARD_GRACE_SECS + 1.0
    for stop in stops:
        stop.join(max(0.0, deadline - time.monotonic()))


def _kill(forward: Any) -> None:
    """End *forward*. Blocking, at most ``FORWARD_GRACE_SECS``. It runs on the shared pool,
    not :func:`_on_lane`, so an expired link closes on time while every pod worker is busy."""
    from kiro_crew.cloud import host_pod_transport as tr

    tr.close_forward(forward)


def _alive(entry: "_Forward") -> bool:
    try:
        return bool(entry.forward.alive())
    except Exception:  # noqa: BLE001 - a forward that cannot say is not carrying a tab
        return False


def _forwards(state: Any) -> dict[tuple[str, str, str], _Forward]:
    table = getattr(state, "app_host_pod_forwards", None)
    if not isinstance(table, dict):
        table = {}
        state.app_host_pod_forwards = table
    return table


async def _drop(
    state: Any, key: tuple[str, str, str], *, expected: Optional[_Forward] = None
) -> bool:
    """Close the published forward at *key* (*expected* alone, when given)."""
    table = _forwards(state)
    if expected is not None and table.get(key) is not expected:
        return False
    entry = table.pop(key, None)
    if entry is None:
        return False
    await _end(entry)
    return True


async def _close_where(
    state: Any, match: Callable[[tuple[str, str, str]], bool], why: tuple[str, str]
) -> bool:
    """Stop every open still running and close every forward whose key *match*es; True if
    any was found. The opens are stopped first, with no ``await`` before it, so one that
    runs on publishes nothing (:func:`_open`), and nothing is kept once this returns."""
    found = False
    for key, opening in _opening(state).items():
        if match(key) and opening.stopped is None:
            opening.stopped, found = why, True
    for key in [k for k in _forwards(state) if match(k)]:
        found = await _drop(state, key) or found
    return found


async def close_forward(state: Any, app: str, job_id: str, name: str) -> bool:
    """Close the forward of *app*'s pod *name* on host *job_id*, and stop an open of it
    still running; return whether either was there."""
    key = (app, job_id, name)
    return await _close_where(state, lambda k: k == key, _CLOSED_MEANWHILE)


async def close_job_forwards(state: Any, job_id: str) -> None:
    """Close every forward to host *job_id*, whoever opened it (a removal calls it)."""
    why = (HOST_NOT_READY, "the host is being removed")
    await _close_where(state, lambda k: k[1] == job_id, why)


async def close_app_forwards(app: str, *, state: Any = None) -> None:
    """Close every forward *app* opened (the app is turned off or removed). Never raises:
    the disable teardown calls it, and it must complete."""
    try:
        if state is None:
            from kiro_crew.slack.handler import get_dashboard_state

            state = get_dashboard_state()
        if state is not None:
            await _close_where(state, lambda k: k[0] == app, _CLOSED_MEANWHILE)
    except Exception:  # noqa: BLE001 - the teardown must complete regardless
        logger.warning("could not close the pod links of app %s", app, exc_info=True)


def browser_here(request: Any) -> bool:
    """Whether *request* came from this gateway machine, before any token exists.

    ``dashboard.origin.is_direct_local_request`` (a loopback peer with no forwarding
    header, not admitted by the SSM listener or the entry port) whose ``Host`` names the
    port it arrived on (``origin.names_its_own_port``: a relay from another computer such
    as ``cloud connect`` delivers the browser's own port), or a request on the
    dashboard's own unix socket (``request_is_unix_socket``: the pod CLI's and the local
    clients' transport, peer-checked) with no forwarding header. A relay that keeps the
    port number still reads as local; its browser gets a link whose hand-over target is
    worth nothing on its own computer (:func:`_open`).
    """
    from kiro_crew.dashboard import origin

    try:
        if origin.is_direct_local_request(request):
            return origin.names_its_own_port(request)
        forwarded = any(h in request.headers for h in origin._PROXY_FORWARD_HEADERS)
        return (
            not forwarded
            and not origin.is_ssm_request(request)
            and not origin.is_entry_request(request)
            and origin.request_is_unix_socket(request)
        )
    except Exception:  # noqa: BLE001 - a request whose origin cannot be read is not local
        return False


async def pod_open(sdk: "AppHostsSDK", job_id: Any, name: Any, *, request: Any) -> dict[str, Any]:
    """Open pod *name* for the machine owner's own *request*: ``{"url", "local_port", "expires_at"}``."""
    from kiro_crew.apps import pods_sdk
    from kiro_crew.platform.interfaces_pods import POD_FORWARD

    row = hs._Row("hosts.pod.open", "job=<invalid>")
    app = sdk.app_name

    async def call() -> dict[str, Any]:
        jid, pod_name = _prepared(row, job_id, name)
        key = (app, jid, pod_name)
        # Listed before the first check waits: a close, or the app turned off, stops this
        # open from then on.
        pending = _opening(sdk._state(row))
        if key in pending:
            raise hs._refuse(row, POD_BUSY, "an open of this pod is still running")
        opening = pending[key] = _Opening()
        try:
            return await admitted(jid, pod_name, key, opening)
        finally:
            if pending.get(key) is opening:
                del pending[key]

    async def admitted(
        jid: str, pod_name: str, key: tuple[str, str, str], opening: _Opening
    ) -> dict[str, Any]:
        state, job, lane, parts = await _host(sdk, row, jid)
        _own_pod(job, pod_name, row)
        if POD_FORWARD not in parts:
            raise hs._refuse(row, POD_OPEN_UNSUPPORTED, "this host's lane carries no forwards")
        code = await pods_sdk.host_owner_refusal(request, f"{app}.host_pod_open")
        if code:
            raise hs._refuse(row, code)
        if not browser_here(request):
            # The link is the gateway machine's loopback: from any other computer it
            # would send the pod's token to that computer's own port.
            raise hs._refuse(row, POD_OPEN_NOT_LOCAL, "open it from the gateway machine")
        # A forward whose session ended carries no tab: it frees its slot.
        for k, entry in list(_forwards(state).items()):
            if k[0] == app and k != key and not _alive(entry):
                await _drop(state, k, expected=entry)
        opening_now = _opening(state).keys()
        held = {k for k in _forwards(state).keys() | opening_now if k[0] == app and k != key}
        if len(held) >= MAX_FORWARDS_PER_APP:
            raise hs._refuse(row, FORWARD_LIMIT_REACHED, f"at most {MAX_FORWARDS_PER_APP} open")
        return await _open(state, key, lane, row, opening)

    return await _run_call(sdk, row, call)


def _opening(state: Any) -> dict[tuple[str, str, str], _Opening]:
    """``(app, job_id, name)`` of each ``pod_open`` still running."""
    pending = getattr(state, "app_host_pod_opening", None)
    if pending is None:
        pending = state.app_host_pod_opening = {}
    return pending


async def _open(
    state: Any, key: tuple[str, str, str], lane: Any, row: hs._Row, opening: _Opening
) -> dict[str, Any]:
    from kiro_crew.cloud import host_pod_transport as tr
    from kiro_crew.dashboard.urls import pod_link_origin

    app, jid, pod_name = key
    where = await _verb(lane, "url", pod_name, row=row, wait=URL_WAIT_SECS)
    port = where.get("port")
    if where.get("status") != "up" or not isinstance(port, int) or not 0 < port < 65536:
        raise hs._refuse(row, POD_NOT_UP)
    # One link name per host: a pod of the same name, and so the same port, on another host
    # gets a cookie jar of its own in the browser, and the forward passes on that name alone.
    link = pod_link_origin(port, jid)
    held = _forwards(state).get(key)
    if held is not None and held.local_port == port and _alive(held):
        # A reopen keeps the forward the owner's tab already uses, so a reopen that fails
        # leaves that tab working.
        entry = _Forward(held.forward, port)
    else:
        held = None
        await _drop(state, key)
        try:
            forward, local_port = await _on_lane(
                tr.open_browser_forward, lane, port, link.split("://", 1)[1]
            )
        except tr.LinkNameUnsupported as exc:
            raise hs._refuse(row, POD_OPEN_UNSUPPORTED, str(exc)) from None
        except Exception as exc:  # noqa: BLE001 - whatever the lane raised fails the open
            raise _lane_failed(row, exc) from None
        entry = _Forward(forward, local_port)
        # Tracked from here, so an exec while the token is taken still ends it.
        _keep_open(entry)
    try:
        token = await _take_token(lane, pod_name, row)
        if opening.stopped is not None:
            # A close or a removal of this pod came while this open ran (_close_where).
            raise hs._refuse(row, *opening.stopped)
        if not _alive(entry) or (held is not None and _forwards(state).get(key) is not held):
            raise _lane_failed(row, tr.TransportFailed("the port forward closed"))
    except BaseException:
        if held is None:
            await _end(entry)
        raise
    if held is not None:
        _untrack(held)
        _keep_open(entry)
    entry.expires_at = time.time() + FORWARD_SECS
    _forwards(state)[key] = entry
    loop = asyncio.get_running_loop()
    entry.timer = loop.call_later(
        FORWARD_SECS,
        lambda: loop.create_task(_drop(state, key, expected=entry)),
    )
    row.resources = _resources(jid, pod_name, f"local_port={entry.local_port}")
    return {
        # The pod's own browser origin, never the dashboard's host, so the browser sends
        # the pod no dashboard cookie (``dashboard.urls.pod_link_origin``). The link holds
        # a hand-over target, never the token: only a browser that reaches this machine's
        # relay is sent on to it (``host_pod_link_relay.LinkRelay.hand_over``).
        "url": entry.forward.link_url(token),
        "local_port": entry.local_port,
        "expires_at": entry.expires_at,
    }


async def _take_token(lane: Any, name: str, row: hs._Row) -> str:
    """The pod's sign-in token, carried by a forward and never by a script.

    The host's handout is started with the SHA-256 of a one-time secret, which is all the
    script (and whatever the lane keeps of it) holds; the secret goes to the handout over
    a forward, and the token comes back on it. The secret lives in this call only.
    """
    from kiro_crew.cloud import host_pod_transport as tr

    secret = secrets.token_hex(32)
    digest = hashlib.sha256(secret.encode("ascii")).hexdigest()
    return await _on_lane(
        _listen_then_take,
        lane,
        lambda port: ("handout", name, port, digest),
        lambda port: tr.fetch_token(lane, port, secret),
        row,
    )


def _listen_then_take(
    lane: Any,
    script: Callable[[str], tuple[str, ...]],
    take: Callable[[int], _T],
    row: hs._Row,
) -> _T:
    """Start a host listener with the verb *script* names, then *take* from it. Blocking.

    Both run on the one lane worker this is handed to: the listener lives
    ``HANDOUT_SECS`` from its start, and a second submission would queue behind every
    other app's slow lane call while it expires. A taken port (``port_busy``) is tried
    again on another; the job's other refusals and the lane's failures map as in
    :func:`_verb`.
    """
    from kiro_crew.cloud import host_pod_transport as tr

    low, high = tr.HANDOUT_PORTS
    for attempt in range(1, _MAX_UP_TRIES + 1):
        port = random.SystemRandom().randint(low, high)
        try:
            tr.run_verb(lane, *script(str(port)), total_wait=90)
            break
        except tr.HostPodError as exc:
            refused = _host_refused(row, exc.code, exc.detail)
            if not isinstance(refused, _BasesGone):
                raise refused from None
            # Only ``port_busy`` reaches here: the next try picks another port.
            if attempt == _MAX_UP_TRIES:
                row.outcome, row.error = "failure", refused.code
                raise hs.AppHostFailed(
                    f"{refused.code}: no free handout port on the host"
                ) from None
        except Exception as exc:  # noqa: BLE001 - whatever the lane raised fails this call
            raise _lane_failed(row, exc) from None
    try:
        return take(port)
    except tr.HostPodError as exc:
        # The host refused on the forward (a mint that failed): its own code, at once.
        raise _host_refused(row, exc.code, exc.detail) from None
    except Exception as exc:  # noqa: BLE001 - whatever the lane raised fails this call
        raise _lane_failed(row, exc) from None


async def pod_close(sdk: "AppHostsSDK", job_id: Any, name: Any) -> dict[str, Any]:
    """Close the forward :func:`pod_open` opened for pod *name*: ``{"closed": bool}``."""
    row = hs._Row("hosts.pod.close", "job=<invalid>")

    async def call() -> dict[str, Any]:
        jid, pod_name = _prepared(row, job_id, name)
        await sdk._granted(row)
        state = sdk._state(row)
        await sdk._own_job(state, jid, row)
        return {"closed": await close_forward(state, sdk.app_name, jid, pod_name)}

    return await _run_call(sdk, row, call)


__all__ = [
    "FORWARD_LIMIT_REACHED",
    "FORWARD_SECS",
    "HOST_CANNOT_RUN_PODS",
    "HOST_NOT_READY",
    "KEY_NOT_CARRIED",
    "KEY_NOT_CARRIED_NOTE",
    "MAX_FORWARDS_PER_APP",
    "MAX_LOG_LINES",
    "MAX_PODS_PER_HOST",
    "MAX_POD_PHASE_SECS",
    "PODS_UNSUPPORTED",
    "POD_OPEN_UNSUPPORTED",
    "POD_SEND_UNSUPPORTED",
    "POD_OPEN_NOT_LOCAL",
    "STATUS_PASS_KEYS",
    "POD_BUSY",
    "POD_LIMIT_REACHED",
    "POD_NOT_UP",
    "UNKNOWN_POD",
    "UNKNOWN_VERB",
    "VERBS",
    "can_run_pods",
    "close_app_forwards",
    "close_forward",
    "close_job_forwards",
    "lane_pod_parts",
    "pod",
    "pod_api",
    "pod_close",
    "pod_open",
    "pods_offered",
]
