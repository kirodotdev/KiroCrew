"""The pods' Kiro API key on a machine attached for an app: when it goes, and when it leaves.

A pod on an attached machine never reads that machine's own sign-in
(``host_pod_job_env.confined``). It signs in with the key saved for pods
(``POD_KIRO_API_KEY``) only when all three hold at the ``up``:

* pods sign in with that key (``pods.sign_in`` is ``api_key``) and a key the Settings form
  accepts is saved (``pod_key_seam.pod_key_to_send``);
* the owner acknowledged, for that host, the attach sentence that says a pod there receives
  the key (``attach_engine.ATTACH_KEY_NOTICE``): an attach, or a ``host.check`` with
  ``acknowledged: true``, made while pods used the key, on a page that echoed that sentence
  or on a card or channel the owner answered (``LaunchJob.attach["key_acknowledged"]``);
* the host is attached (a launched host gets the key with its own sign-in,
  ``cloud/launch_api_key.py``).

Then the ``up`` starts the host job with ``KEY`` set, and :func:`start_delivery` runs on the
gateway: it reads the pod's ``status`` every :data:`POLL_SECS` until the job waits in
``key_wait`` (``host_pod_job_key``), checks the three again, seals a pod pack to the receive
key the host printed (``api_key_seal.pod_pack``, bound to the job's run, the pod and that
key) and sends it with the ``key`` verb on the script's standard input. A wait nobody
answers ends after 90 seconds (``host_pod_job.PHASE_SECS["key_wait"]``) and the pod starts
signed out.

The key leaves every attached host again when pods stop using it: after a pod sign-in
change that leaves no key to send, :func:`remove_everywhere` marks each host that may hold
one ``key_remove_pending`` and runs ``key_remove`` on them at once; a host that cannot be
reached keeps the mark, with its last error, and :func:`pending_first` runs the removal
before anything else on its next pod verb or check (``up`` and ``restart`` are refused
``pod_key_remove_failed`` while it fails). Every detach runs it too
(``hosts_attach.detach``).

A host owes the removal while its record holds the mark, while the saved mode is not
``api_key``, or while it may hold a key other than the one an ``up`` sends now: each
delivery records a digest of the key it sends (``key_sent_fps``) before it sends it, so a
key replaced by any writer (the command line, ``.env`` edited by hand, a gateway stop
between a save and its marks) is owed at the next contact. A host whose record holds only
the key an ``up`` sends now owes nothing: a mode switched away and back with no contact in
between leaves it as the next ``up`` would. One lock per host orders every removal and
delivery (:func:`_key_lock`), and a removal that waited for it reads the record again and
runs only while one is still owed, so a removal decided before a newer delivery never
takes that key off.

The key is never logged, written to a row or put in an answer; the rows
(``hosts.pod.key``, ``hosts.pod.key_remove``) name the job, the pod and the outcome.
Delivery tasks live on the gateway's ``DashboardState``; nothing here holds per-caller state.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

#: What an ``up`` and a ``status`` on an attached host say of the pod's sign-in.
KEY_PENDING = "pod_key_pending"
KEY_NOT_CARRIED = "pod_key_not_carried"
KEY_NOT_ACKNOWLEDGED = "pod_key_not_acknowledged"
#: Refused: booting a pod while the host's pending removal of the key still fails.
KEY_REMOVE_FAILED = "pod_key_remove_failed"
MODE_UNREADABLE_NOTE = "Could not read the saved pod sign-in mode."
#: Why a removal is not confirmed: its host's record cannot be read, or the host is being
#: detached and only that detach takes the key off.
RECORD_UNREADABLE_NOTE = "Could not read this host's record."
DETACH_PENDING_NOTE = "The host is being detached; its detach removes the key."
#: The host job's code for a ``key_wait`` that ended without a pack.
KEY_WAIT_TIMED_OUT = "key_wait_timed_out"

KEY_NOT_CARRIED_NOTE = (
    "No Kiro API key was carried to this machine, so the pod starts signed out. It never "
    "uses this machine's own Kiro Crew sign-in."
)
KEY_PENDING_NOTE = (
    "The Kiro API key saved for pods goes to this machine, sealed, when the pod is ready "
    "for it; status says whether it arrived. It never uses this machine's own sign-in."
)
KEY_NOT_ACKNOWLEDGED_NOTE = (
    "Pods sign in with the Kiro API key saved for them, but the owner has not read that "
    "this machine receives it, so the pod starts signed out. Ask for host.check with "
    "acknowledged: true: the owner reads that sentence first."
)
KEY_DELIVERED_NOTE = "The pod signs in with the Kiro API key saved for pods."
KEY_WITHDRAWN_NOTE = (
    "The Kiro API key saved for pods was taken off this machine, so the pod runs signed "
    "out. It never uses this machine's own Kiro Crew sign-in."
)
#: A running pod that booted with the key keeps it in memory until it restarts or stops.
KEY_HELD_UNTIL_RESTART = "pod_key_held_until_restart"
KEY_HELD_UNTIL_RESTART_NOTE = (
    "The Kiro API key saved for pods was taken off this machine, but this pod booted with "
    "it and keeps using it until it restarts or stops; then it runs signed out."
)

#: A running pod whose boot recorded no sign-in mode: only the host's delivery is known.
KEY_BOOT_UNRECORDED = "pod_key_boot_unrecorded"
KEY_BOOT_UNRECORDED_NOTE = (
    "The Kiro API key saved for pods reached this machine for this pod, but its boot did "
    "not record which sign-in it used. Restart the pod to boot it with the sign-in this "
    "machine gives it now."
)
#: The host job's code for a delivery a removal of the key ended (``host_pod_job_key``).
KEY_REMOVED_CODE = "key_removed"

#: Seconds between two ``key_status`` reads while the host job is not yet waiting.
POLL_SECS = 10.0
#: The longest a delivery watches one ``up`` (the host job's own ``JOB_MAX_SECS``).
DELIVER_SECS = 3600.0
#: The wait core gives the ``key`` and ``key_remove`` verbs.
KEY_VERB_SECS = 60
#: The host job's phases before ``key_wait``; any other phase ends a delivery.
_BEFORE_WAIT = ("starting", "receiving", "fetching", "provisioning")
_RUN_RE = re.compile(r"[0-9a-f]{32}\Z")
_PUBLIC_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
#: The host's refusal of a pack for a wait that is closed (``host_pod_job_key``).
_NOT_WAITING = "key_not_waiting"
#: The most characters of a failed removal's error the record keeps.
_ERROR_CHARS = 300


class Carry(NamedTuple):
    """Whether an ``up`` carries the key, and what its answer says (code and note)."""

    send: bool
    code: str
    note: str


def _key_lock(state: Any, job_id: str) -> Any:
    """The lock that orders the key's deliveries and removals on host *job_id*."""
    from kiro_crew.loop_lock import LoopBoundLock

    table = getattr(state, "app_host_pod_key_locks", None)
    if not isinstance(table, dict):
        table = state.app_host_pod_key_locks = {}
    return table.setdefault(job_id, LoopBoundLock())


def _digest(job_id: str, key: str) -> str:
    """What the record keeps of a key sent to host *job_id*: never the key itself."""
    return hashlib.sha256(f"kirocrew-pod-key\0{job_id}\0{key}".encode()).hexdigest()


def _sent(job: Any) -> list:
    seen = _facts(job).get("key_sent_fps")
    return [fp for fp in seen if isinstance(fp, str)] if isinstance(seen, list) else []


def _facts(job: Any) -> dict:
    facts = getattr(job, "attach", None)
    return facts if isinstance(facts, dict) else {}


def saved_key_mode() -> bool | None:
    """Whether the saved mode is ``api_key``, or ``None`` if it cannot be read. Blocking."""
    from kiro_crew.cloud import pod_key_seam

    pods = pod_key_seam._pod_sign_in()
    if pods is None:
        return None
    try:
        return pods.saved_mode() == pod_key_seam.POD_MODE_API_KEY
    except Exception:  # noqa: BLE001 - an unread mode is not a confirmed withdrawal
        return None


def pods_use_key() -> bool:
    return saved_key_mode() is True


def carry(job: Any) -> Carry:
    """What an ``up`` on attached host *job* does with the pods' key. Blocking."""
    from kiro_crew.cloud import pod_key_seam

    if not pod_key_seam.has_pod_key_to_send():
        return Carry(False, KEY_NOT_CARRIED, KEY_NOT_CARRIED_NOTE)
    if _facts(job).get("key_acknowledged") is not True:
        return Carry(False, KEY_NOT_ACKNOWLEDGED, KEY_NOT_ACKNOWLEDGED_NOTE)
    return Carry(True, KEY_PENDING, KEY_PENDING_NOTE)


def status_sign_in(answer: dict) -> dict:
    """``key_delivered``, ``sign_in_code``, ``sign_in_note`` and ``key_error`` of a status.

    ``key_state`` is this pod's delivery history; the pod signs in with the key only while
    the host still holds it (``key_saved``), the rule its ``pod up`` follows
    (``host_pod_job_key.up_sign_in``). A key the owner withdrew after it arrived reads as
    signed out once the pod boots again; until then a running pod whose last boot recorded
    the key (``pod.sign_in``, the boot record the removal leaves alone) still holds it, on
    a ``status`` and on an ``up`` that left the pod running. A running pod whose last boot
    recorded another sign-in booted signed out: a key the host holds now (another pod's
    delivery) does not sign it in until it boots again.
    """
    from kiro_crew.pod.sign_in import MODE_API_KEY

    state = str(answer.get("key_state") or "")
    error = str(answer.get("key_error") or "")
    seen = answer.get("pod")
    pod = seen if isinstance(seen, dict) else {}
    running = answer.get("phase") == "up"
    booted = str(pod.get("sign_in") or "") if running else ""
    # A running pod whose boot recorded the key holds it even when a rebuild that has not
    # replaced it yet blanked this pod's delivery history.
    delivered = state == "delivered" or booted == MODE_API_KEY
    if delivered and running and not booted:
        # Only an explicit ``api_key`` boot record says the pod uses the key.
        return {
            "key_delivered": True,
            "sign_in_code": KEY_BOOT_UNRECORDED,
            "sign_in_note": KEY_BOOT_UNRECORDED_NOTE,
        }
    if delivered and answer.get("key_saved") is True and booted in ("", MODE_API_KEY):
        return {"key_delivered": True, "sign_in_code": "", "sign_in_note": KEY_DELIVERED_NOTE}
    if delivered and booted == MODE_API_KEY:
        return {
            "key_delivered": True,
            "sign_in_code": KEY_HELD_UNTIL_RESTART,
            "sign_in_note": KEY_HELD_UNTIL_RESTART_NOTE,
        }
    if delivered or error == KEY_REMOVED_CODE:
        # A removal ends this pod's delivery on the host too (``host_pod_job_key.remove``).
        return {
            "key_delivered": False,
            "sign_in_code": KEY_NOT_CARRIED,
            "sign_in_note": KEY_WITHDRAWN_NOTE,
        }
    if answer.get("phase") == "key_wait":
        return {
            "key_delivered": False,
            "sign_in_code": KEY_PENDING,
            "sign_in_note": KEY_PENDING_NOTE,
        }
    view = {
        "key_delivered": False,
        "sign_in_code": KEY_NOT_CARRIED,
        "sign_in_note": KEY_NOT_CARRIED_NOTE,
    }
    if error:
        view["key_error"] = error if re.fullmatch(r"[a-z_]{1,40}", error) else "key_failed"
    return view


def _audit(job: Any, operation: str, outcome: str, resources: str, error: str = "") -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{job.launched_by}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def _transport(job: Any) -> Any:
    """*job*'s lane transport to the attached host."""
    from kiro_crew.cloud import attach_engine
    from kiro_crew.cloud import host_pod_transport as tr

    lane = attach_engine.engine_for_job(job).pod_transport(
        instance_id="", tag="", profile=job.profile, region=""
    )
    return tr.owned_by(lane, job.id)


async def _fresh(state: Any, job_id: str) -> Any:
    from kiro_crew.apps import hosts_sdk as hs

    store = await hs._hc()._astore(state)
    return await asyncio.to_thread(store.get, job_id)


async def _note(state: Any, job_id: str, facts: dict) -> Any:
    from kiro_crew.apps import hosts_attach as ha

    return await ha.update_facts(state, job_id, facts)


# ── the delivery ──


def _tasks(state: Any) -> dict:
    table = getattr(state, "app_host_pod_key_tasks", None)
    if not isinstance(table, dict):
        table = {}
        state.app_host_pod_key_tasks = table
    return table


def start_delivery(state: Any, job: Any, name: str) -> None:
    """Watch pod *name*'s ``up`` on attached host *job* and hand it the key. On the loop."""
    key = (job.id, name)
    table = _tasks(state)
    old = table.get(key)
    if old is not None and not old.done():
        old.cancel()
    task = asyncio.get_running_loop().create_task(_deliver(state, job.id, name))
    table[key] = task
    task.add_done_callback(lambda done: table.pop(key, None) if table.get(key) is done else None)


def awaits_pack(answer: dict) -> bool:
    """Whether a ``status`` answer is a wait still open for a pack.

    The host keeps the phase ``key_wait`` for up to half a second after a pack opened (its
    wait reads the state twice a second), with ``key_state`` already ``delivered``: that
    is a closed wait, so nothing seals a second pack for it.
    """
    return answer.get("phase") == "key_wait" and not answer.get("key_state")


def delivering(state: Any, job_id: str, name: str) -> bool:
    task = _tasks(state).get((job_id, name))
    return task is not None and not task.done()


def stop_deliveries(state: Any, job_id: str) -> None:
    """Cancel every delivery to host *job_id* (a detach, a removal)."""
    for key, task in list(_tasks(state).items()):
        if key[0] == job_id and not task.done():
            task.cancel()


async def _waiting(transport: Any, name: str) -> dict:
    """The status that says the pod waits for its key, or ``{}`` once it never will."""
    from kiro_crew.cloud import host_pod_transport as tr

    loop = asyncio.get_running_loop()
    deadline = loop.time() + DELIVER_SECS
    while loop.time() < deadline:
        try:
            # Not ``status``: its answer carries the pod's error and log, and this script's
            # output may be kept where others read it.
            answer = await asyncio.to_thread(tr.run_verb, transport, "key_status", name)
        except Exception:  # noqa: BLE001 - an unanswered read is tried again
            answer = {"phase": "starting"}
        phase = answer.get("phase")
        if phase == "key_wait":
            return answer if awaits_pack(answer) else {}
        if phase not in _BEFORE_WAIT:
            return {}
        await asyncio.sleep(POLL_SECS)
    return {}


async def _deliver(state: Any, job_id: str, name: str) -> None:
    job = await _fresh(state, job_id)
    if job is None or job.removed_at:
        return
    transport = await asyncio.to_thread(_transport, job)
    # A status read already in flight when the pack opened may still start this delivery;
    # its own read then finds the wait closed, and it seals nothing.
    answer = await _waiting(transport, name)
    if answer:
        await _send(state, job_id, name, transport, answer)


async def _send(state: Any, job_id: str, name: str, transport: Any, answer: dict) -> None:
    """Seal a pack for the wait *answer* names and send it with the ``key`` verb.

    A second send for the same wait (two deliveries that raced) is refused on the host
    (``key_not_waiting``: the first pack's outcome is already recorded under the key lock)
    and changes nothing; its row says ``denied`` with that code.
    """
    run, public = str(answer.get("key_run") or ""), str(answer.get("key_public") or "")
    if not (_RUN_RE.match(run) and _PUBLIC_RE.match(public)):
        return
    async with _key_lock(state, job_id):
        await _send_locked(state, job_id, name, transport, run, public)


def _stopped(job: Any) -> bool:
    """Whether a delivery to *job* must stop: gone, going, or marked for the removal."""
    return bool(
        job is None
        or job.removed_at
        or job.removal_requested_at
        or _facts(job).get("key_remove_pending")
    )


async def _send_locked(
    state: Any, job_id: str, name: str, transport: Any, run: str, public: str
) -> None:
    from kiro_crew.cloud import api_key_seal as seal
    from kiro_crew.cloud import host_pod_transport as tr
    from kiro_crew.cloud import pod_key_seam

    resources = f"job={job_id} pod={name}"
    job = await _fresh(state, job_id)
    if job is None or job.removed_at or job.removal_requested_at:
        return
    if not (await asyncio.to_thread(carry, job)).send:
        _audit(job, "hosts.pod.key", "denied", resources, "not_carried")
        return
    # Publish the possible holder before reading a key we could send. A withdrawal
    # then either sees this host or wins the read below. The host serializes the
    # key verb with removal, which also closes this particular wait.
    job = await _note(state, job_id, {"key_sent_at": time.time()})
    if _stopped(job):
        return
    key = await asyncio.to_thread(pod_key_seam.pod_key_to_send)
    if not key:
        return
    # Which key may be on the host, before it can be: a removal compares it with the key
    # an ``up`` sends then.
    fp = _digest(job_id, key)
    job = await _note(state, job_id, {"key_sent_fps": sorted({*_sent(job), fp})})
    if _stopped(job):
        return
    try:
        pack = seal.seal(
            seal.pod_pack(key, pod_key_seam.POD_MODE_API_KEY, run=run, pod=name, public=public),
            public,
        )
    except seal.SealError:
        _audit(job, "hosts.pod.key", "failure", resources, "seal_failed")
        return
    try:
        await asyncio.to_thread(
            tr.run_verb, transport, "key", name, run, stdin=pack, total_wait=KEY_VERB_SECS
        )
    except tr.HostPodError as exc:
        outcome = "denied" if exc.code == _NOT_WAITING else "failure"
        _audit(job, "hosts.pod.key", outcome, resources, exc.code)
        return
    except Exception as exc:  # noqa: BLE001 - the pod starts signed out; the row says why
        _audit(job, "hosts.pod.key", "failure", resources, type(exc).__name__)
        return
    await _note(state, job_id, {"key_delivered": True, "key_delivered_at": time.time()})
    _audit(job, "hosts.pod.key", "allowed", resources)


# ── the removal ──


def may_hold_key(job: Any) -> bool:
    """Whether *job*'s host may hold the pods' key: this record sent one, owes a removal,
    or its last preflight found one in the folder (``key_found``), which an earlier
    attachment of that folder under any address may have left."""
    facts = _facts(job)
    return bool(
        facts.get("key_delivered")
        or facts.get("key_sent_at")
        or facts.get("key_remove_pending")
        or facts.get("key_found")
    )


def _shown_error(exc: BaseException) -> str:
    from kiro_crew.apps import hosts_sdk as hs
    from kiro_crew.cloud import host_pod_transport as tr

    if isinstance(exc, tr.HostPodError):
        text = f"{exc.code}: {exc.detail}" if exc.detail else exc.code
    else:
        text = f"{type(exc).__name__}: {exc}"
    return (hs._redacted(text) or type(exc).__name__)[:_ERROR_CHARS]


def removed_facts() -> dict:
    """What a host's record says once the key is off it."""
    return {
        "key_delivered": False,
        "key_sent_at": 0,
        "key_sent_fps": [],
        "key_found": False,
        "key_remove_pending": False,
        "key_remove_error": "",
        "key_remove_at": time.time(),
    }


def _owed(job: Any) -> bool | None:
    """Whether attached host *job* owes the key's removal; ``None`` when the saved mode
    cannot be read. Blocking."""
    from kiro_crew.cloud import pod_key_seam

    if not may_hold_key(job):
        return False
    if _facts(job).get("key_remove_pending"):
        return True
    mode = saved_key_mode()
    if mode is None:
        return None
    if not mode:
        return True
    sent = _sent(job)
    if not sent:
        return False
    key = pod_key_seam.pod_key_to_send()
    # No key to compare is not a withdrawal here: an unread ``.env`` reads as none.
    return bool(key) and any(fp != _digest(job.id, key) for fp in sent)


async def _noted(state: Any, job_id: str, facts: dict) -> bool:
    """Write *facts*; False when a record still stands that they could not reach."""
    from kiro_crew.apps import hosts_sdk as hs

    if await _note(state, job_id, facts) is not None:
        return True
    store = await hs._hc()._astore(state)
    return job_id not in await asyncio.to_thread(store.unreadable_ids)


#: A removal whose outcome the host's record could not keep.
_NOT_RECORDED = "record_unreadable: the host's record could not keep the outcome"


async def remove_on(state: Any, job: Any, *, detaching: bool = False, if_owed: bool = False) -> str:
    """Run ``key_remove`` on attached host *job*; ``""`` once gone, else the error, which
    stays on the record with ``key_remove_pending``. With *if_owed* the record is read
    again under the host's key lock, and nothing runs, and no delivery stops, unless a
    removal is still owed (:func:`_owed`); a mode that cannot be read answers
    :data:`MODE_UNREADABLE_NOTE`.

    One removal of a host runs at a time. Only *detaching* (the detach's own) runs on a
    host that is being detached: another one that comes later finds the mark and leaves
    the key to that detach, and one already under way ends before the detach's starts, so
    no removal reaches the host after the detach drained it.
    """
    if not if_owed:
        stop_deliveries(state, job.id)
    async with _key_lock(state, job.id):
        if not detaching:
            fresh = await _fresh(state, job.id)
            if fresh is not None and fresh.removed_at:
                return ""  # its detach is done, and said then what stayed on the host
            if fresh is None:
                return RECORD_UNREADABLE_NOTE
            if fresh.removal_requested_at:
                return DETACH_PENDING_NOTE
            if if_owed:
                owed = await asyncio.to_thread(_owed, fresh)
                if owed is None:
                    return MODE_UNREADABLE_NOTE
                if not owed:
                    return ""
                job = fresh
                stop_deliveries(state, job.id)
        return await _remove_now(state, job)


async def _remove_now(state: Any, job: Any) -> str:
    from kiro_crew.cloud import host_pod_transport as tr

    try:
        transport = await asyncio.to_thread(_transport, job)
        await asyncio.to_thread(tr.run_verb, transport, "key_remove", total_wait=KEY_VERB_SECS)
    except Exception as exc:  # noqa: BLE001 - a removal that failed is kept to run again
        error = _shown_error(exc)
        facts = {"key_remove_pending": True, "key_remove_error": error}
        await _note(state, job.id, {**facts, "key_remove_at": time.time()})
        _audit(job, "hosts.pod.key_remove", "failure", f"job={job.id}", error.split(":")[0])
        return error
    _audit(job, "hosts.pod.key_remove", "allowed", f"job={job.id}")
    if not await _noted(state, job.id, removed_facts()):
        return _NOT_RECORDED
    return ""


async def pending_first(state: Any, job: Any) -> str:
    """Run *job*'s pending removal before anything else; ``""`` when none is left."""
    if not may_hold_key(job):
        return ""
    return await remove_on(state, job, if_owed=True)


class Marked(NamedTuple):
    """What :func:`mark_for_removal` found: every host that may hold the key, the ids it
    marked itself, and the launch records it could not read."""

    jobs: list
    newly: list
    unreadable: list


async def mark_for_removal(state: Any, *, unless_unreadable: bool = False) -> Marked:
    """Persist the obligation before remote I/O or a change that would hide a withdrawal.

    *unless_unreadable* marks nothing while a launch record cannot be read: one of them
    may be a host that holds the key, which no mark could then reach."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    hc = ha._hc()
    # Attached jobs need no launch recovery. Examining their records makes no remote call.
    store = hc._store(state)

    def mark() -> Marked:
        every, unreadable = store.snapshot()
        if unreadable and unless_unreadable:
            return Marked([], [], unreadable)
        jobs = [j for j in ha.attached_jobs(every) if may_hold_key(j)]
        newly = []
        for job in jobs:
            if not _facts(job).get("key_remove_pending"):
                job.attach = {**job.attach, "key_remove_pending": True}
                store.save(job, durable=True)
                newly.append(job.id)
        return Marked(jobs, newly, unreadable)

    async with hc._launch_lock(state):
        return await drained_to_thread(mark)


async def unmark(state: Any, job_ids: list) -> None:
    """Take back the marks of a change that was not saved: a mark no removal tried yet."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    hc = ha._hc()
    store = hc._store(state)

    def clear() -> None:
        for job_id in job_ids:
            job = store.get(job_id)
            facts = _facts(job)
            # A removal that ran since either cleared the mark or left its error.
            if (
                job is not None
                and facts.get("key_remove_pending")
                and not facts.get("key_remove_error")
            ):
                job.attach = {**job.attach, "key_remove_pending": False}
                store.save(job, durable=True)

    async with hc._launch_lock(state):
        await drained_to_thread(clear)


async def remove_marked(state: Any, marked: Marked) -> dict:
    """Run the removal on every host *marked* names: ``{"removed", "pending"}``, and
    ``unreadable`` for the launch records no mark could reach."""
    jobs = marked.jobs
    errors = await asyncio.gather(*(remove_on(state, j, if_owed=True) for j in jobs))
    outcome = {
        "removed": [j.id for j, e in zip(jobs, errors) if not e],
        "pending": [j.id for j, e in zip(jobs, errors) if e],
    }
    if marked.unreadable:
        outcome["unreadable"] = list(marked.unreadable)
    return outcome


async def remove_everywhere(state: Any) -> dict:
    """Take the key off every attached host that may hold one (:func:`remove_marked`)."""
    return await remove_marked(state, await mark_for_removal(state))


async def after_sign_in_change(state: Any) -> dict:
    """After a pod sign-in change: the hosts' removal when no key is left to send."""
    from kiro_crew.cloud import pod_key_seam

    if await asyncio.to_thread(pod_key_seam.has_pod_key_to_send):
        return {"removed": [], "pending": []}
    return await remove_everywhere(state)


def view(job: Any) -> dict:
    """The host view's key facts (``hosts_sdk._attach_view``)."""
    facts = _facts(job)
    return {
        "key_acknowledged": facts.get("key_acknowledged") is True,
        "key_delivered": facts.get("key_delivered") is True,
        "key_remove_pending": facts.get("key_remove_pending") is True,
        "key_remove_error": str(facts.get("key_remove_error") or ""),
    }


__all__ = [
    "Carry",
    "KEY_DELIVERED_NOTE",
    "KEY_HELD_UNTIL_RESTART",
    "KEY_HELD_UNTIL_RESTART_NOTE",
    "KEY_BOOT_UNRECORDED",
    "KEY_BOOT_UNRECORDED_NOTE",
    "KEY_NOT_ACKNOWLEDGED",
    "KEY_NOT_ACKNOWLEDGED_NOTE",
    "KEY_NOT_CARRIED",
    "KEY_NOT_CARRIED_NOTE",
    "KEY_PENDING",
    "KEY_PENDING_NOTE",
    "KEY_REMOVE_FAILED",
    "KEY_WAIT_TIMED_OUT",
    "KEY_WITHDRAWN_NOTE",
    "MODE_UNREADABLE_NOTE",
    "Marked",
    "after_sign_in_change",
    "awaits_pack",
    "carry",
    "delivering",
    "mark_for_removal",
    "may_hold_key",
    "pending_first",
    "pods_use_key",
    "remove_everywhere",
    "remove_marked",
    "remove_on",
    "removed_facts",
    "saved_key_mode",
    "start_delivery",
    "status_sign_in",
    "stop_deliveries",
    "unmark",
    "view",
]
