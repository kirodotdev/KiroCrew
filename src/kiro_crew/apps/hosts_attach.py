"""Attach a machine the owner already has for an app, check it, and detach it.

The owner's routes (``dashboard/handlers_hosts_attach.py``) are the only callers that
create an attached host; ``ctx.hosts.remove`` and the owner's detach remove one. The record
is a ``LaunchJob`` on the attach lane (``cloud/attach_engine.py``): ``launched_by`` is the
app it was attached for, ``profile`` the destination, and ``attach`` the port, the remote
user, the owner's acknowledgement, the app whose page asked, and the last preflight.

Detaching never deletes, stops or changes the machine. It closes every forward, takes the
pods' Kiro API key off the host when it may hold one (``host_pods_key.remove_on``), runs
``down`` for each pod this product started there, ends the shared ssh connection and
marks the record removed. It leaves ``~/kirocrew-host-pods`` on the host (the job, the
shared clone and any pod folder a failed ``down`` left) unless the owner also asks to
clean, which deletes that folder alone, only after every ``down`` succeeded, and never
through a symlink.
"""

from __future__ import annotations

import asyncio
import builtins
import hashlib
import logging
import os
import time
from types import SimpleNamespace
from typing import Any, Optional

from kiro_crew.cloud import attach_engine as ae
from kiro_crew.constants import (
    MIN_NODE_VERSION,
    format_node_version,
    node_version_meets_floor,
    parse_node_version,
)

logger = logging.getLogger(__name__)

#: Refused: no app of that name is installed (any more).
UNKNOWN_APP = "unknown_app"
#: Refused: the app is installed, and which install it is cannot be read.
INSTALL_UNREADABLE = "install_unreadable"
INSTALL_UNREADABLE_TEXT = (
    "the secret of this app cannot be read, so a machine cannot be kept for this install; "
    "install the app again, then attach the machine"
)
#: Refused: the app does not hold the owner's grant to use hosts (any more).
TARGET_NOT_GRANTED = "target_not_granted"
#: Refused: the app already has ``app_hosts.max_attached_per_app`` attached hosts.
ATTACH_LIMIT_REACHED = "attach_limit_reached"
#: Refused: this app already has that destination and port, or its SSH account, attached.
ALREADY_ATTACHED = "already_attached"
#: Refused: another app has that destination and port, or the SSH account it resolves
#: to, attached now.
ATTACHED_FOR_ANOTHER_APP = "attached_for_another_app"
#: Refused: an earlier attachment of that machine is not detached yet.
STILL_DETACHING = "still_detaching"
#: The longest an attached host's ``down`` of one pod may take: longer than the regular pod
#: ``down``'s wait, so a slow ``down`` is not taken for a lost host.
DOWN_WAIT_SECS = 600
#: The pods folder an attached host keeps until the owner cleans it.
PODS_FOLDER = "~/kirocrew-host-pods"
#: The sentence a detach adds when it took the pods' key off the host.
KEY_REMOVED = "The pods' Kiro API key was removed from it."
#: The sentence a detach adds when the pods' key could not be taken off the host.
KEY_LEFT = (
    "The pods' Kiro API key may still be on the host, in "
    + PODS_FOLDER
    + "/crew/.env: delete that file there."
)


class AttachRefused(Exception):
    """An attach the limits or the records refuse; nothing was created."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _hc() -> Any:
    from kiro_crew.dashboard import handlers_cloud

    return handlers_cloud


def default_label(destination: str, user: str, port: int) -> str:
    """The label an attached host gets when the owner gave none: ``user@host[:port]``.

    *user* is the remote user ``ssh -G`` resolved, else the destination's own.
    """
    named, _sep, host = destination.rpartition("@")
    from kiro_crew.apps.hosts_sdk import MAX_LABEL_CHARS

    who = user or named
    label = (f"{who}@{host}" if who else host) + (f":{port}" if port else "")
    return label[:MAX_LABEL_CHARS]


def attached_jobs(jobs: list, app: str = "") -> list:
    """The attached hosts of *jobs* that stand, for *app* when given."""
    return [
        j
        for j in jobs
        if ae.is_attached(j) and not j.removed_at and (not app or j.launched_by == app)
    ]


def address(destination: str, port: int) -> tuple[str, str, int]:
    """The address an attach names, as the owner typed it: ``(user, host, port)``.

    Whitespace is dropped and the host compared without case. Two different aliases of
    one machine are two addresses: their resolution is the owner's ssh configuration.
    """
    user, _, host = destination.strip().rpartition("@")
    return user, host.lower(), int(port or 0)


def _same_address(job: Any, destination: str, port: int) -> bool:
    return address(job.profile or "", ae.attach_port(job)) == address(destination, port)


def _same_account(job: Any, facts: dict, port: int) -> bool:
    """Whether *job* reaches the SSH account *facts* resolved (``ssh -G``): pods there share
    one host pods folder and their names, whatever alias each attach typed."""
    seen = job.attach or {}
    user, host = str(facts.get("user") or ""), str(facts.get("hostname") or "").lower()
    first = seen.get("resolved_port") or ae.attach_port(job)
    second = facts.get("resolved_port") or port
    # Behind a proxy or a jump host the hostname may be a private address another network
    # has too: the host's own pods folder tells those apart (``attach_engine.owner_check``).
    return (
        not (seen.get("via_proxy") or facts.get("via_proxy"))
        and bool(user and host)
        and seen.get("user") == user
        and str(seen.get("hostname") or "").lower() == host
        and first == second
    )


def current_install(app: str) -> str:
    """Which install of *app* this is, or ``""`` when that cannot be read. Blocking.

    From the app's gateway secret (``crew_api_grant.install_of``): an update keeps it, a new
    install under the same name has another, and no sandbox can write it. Hashed once more,
    so the value in a launch record is no other record's identity of the app.
    """
    from kiro_crew.apps.crew_api_grant import install_of

    install = install_of(app)
    return hashlib.sha256(f"attached-host:{install}".encode()).hexdigest()[:32] if install else ""


def _install_on_record(job: Any) -> str:
    """The install a launched (``app_install``) or attached host's record names, or ``""``."""
    attached_for = (getattr(job, "attach", None) or {}).get("install")
    return getattr(job, "app_install", "") or attached_for or ""


def is_of_current_install(job: Any, current: str = "") -> bool:
    """Whether the app that has *job*'s app name now is the install it was launched or
    attached for. ``True`` for a host with no install on its record. *current* is the
    install the caller already read. Blocking."""
    was = _install_on_record(job)
    return not was or was == (current or current_install(job.launched_by))


def of_an_earlier_install(job: Any) -> bool:
    """Whether *job* is known to be of another install than its app's name has now, so its
    machine may be detached: not while the current install cannot be read. Blocking."""
    was = _install_on_record(job)
    return bool(was) and current_install(job.launched_by) not in ("", was)


def _of_earlier_installs(jobs: list) -> set[str]:
    """The job ids of *jobs* that :func:`of_an_earlier_install` holds for. Blocking."""
    return {j.id for j in jobs if of_an_earlier_install(j)}


async def create(
    state: Any,
    *,
    app: str,
    destination: str,
    port: int,
    label: str,
    facts: dict,
) -> Any:
    """Record *destination* as a host attached for *app*, inside the owner's limit.

    Counted and created under the launch lock, so two attaches cannot both pass the limit.
    *facts* lands in ``LaunchJob.attach`` beside the port and the time; its
    ``install`` is the one of *app* that the caller admitted. Raises
    :class:`AttachRefused`.
    """
    from kiro_crew.apps import hosts_sdk
    from kiro_crew.apps.hosts_sdk import (
        _LIMITS_UNREADABLE_TEXT,
        LAUNCH_RECORD_UNREADABLE,
        LIMITS_UNREADABLE,
    )

    hc = _hc()
    store = await hc._astore(state)
    async with hc._launch_lock(state):
        # Read inside the lock, as a launch's admission does: an attach that waited acts
        # only on the grant and the limits that hold now.
        refusal = await asyncio.to_thread(hosts_sdk.grant_refusal, app)
        if refusal:
            raise AttachRefused(TARGET_NOT_GRANTED, f"the app may not use hosts ({refusal})")
        cfg = await asyncio.to_thread(hosts_sdk._limits)
        if cfg is None:
            # The owner's limits are not known: attach nothing, as a launch starts nothing.
            raise AttachRefused(LIMITS_UNREADABLE, _LIMITS_UNREADABLE_TEXT)
        now = await asyncio.to_thread(current_install, app)
        gone = await asyncio.to_thread(app_is_gone, app)
        if not now and not gone:
            raise AttachRefused(INSTALL_UNREADABLE, INSTALL_UNREADABLE_TEXT)
        if gone or now != facts.get("install"):
            # Uninstalled, or installed anew, since the caller looked it up. Its uninstall
            # takes this lock to look for the app's machines, so one that is made here is
            # found by it. The command line can do both with no lock of this process.
            raise AttachRefused(UNKNOWN_APP, "no app of that name is installed")
        jobs, unreadable = await asyncio.to_thread(store.snapshot)
        if unreadable:
            # An unreadable record may be an attachment: the address and limit checks
            # cannot be completed without it.
            raise AttachRefused(LAUNCH_RECORD_UNREADABLE, UNREADABLE_TEXT)
        every = attached_jobs(jobs)
        earlier = await asyncio.to_thread(_of_earlier_installs, every)
        left = earlier | {j.id for j in every if j.removal_requested_at}
        standing = [j for j in every if j.launched_by == app and j.id not in earlier]
        taken = [
            j for j in every if _same_address(j, destination, port) or _same_account(j, facts, port)
        ]
        if any(j.id in left for j in taken):
            raise AttachRefused(
                STILL_DETACHING,
                f"{destination} is still being detached; try again in a few minutes",
            )
        if any(j.launched_by == app for j in taken):
            raise AttachRefused(ALREADY_ATTACHED, "this machine is already attached for the app")
        others = sorted({j.launched_by for j in taken})
        if others:
            if await asyncio.to_thread(_all_gone, others):
                raise AttachRefused(
                    STILL_DETACHING,
                    f"{destination} was attached for an app that is uninstalled; try again in "
                    "about 10 minutes",
                )
            raise AttachRefused(
                ATTACHED_FOR_ANOTHER_APP,
                f"{destination} is already attached for {', '.join(others)}; detach it there "
                "first",
            )
        if len(standing) >= cfg.max_attached_per_app:
            raise AttachRefused(
                ATTACH_LIMIT_REACHED,
                f"the app has {len(standing)} attached and the owner allows "
                f"{cfg.max_attached_per_app}",
            )
        # One write: a stop after a first write with no ``install`` would leave a record that
        # reads as one from before the field, which any install of the name may use.
        return await asyncio.to_thread(
            lambda: store.create(
                profile=destination,
                region="",
                size_key="",
                provider_id=ae.ATTACH_PROVISIONER_ID,
                launched_by=app,
                label=label or default_label(destination, str(facts.get("user") or ""), port),
                attach={**facts, "port": port, "attached_at": time.time()},
            )
        )


#: What an uninstall puts behind the app's name on its attached hosts. No app can have such
#: a name, so an app installed later under the old one does not get them.
UNINSTALLED = "#uninstalled"
#: What the owner is told of a machine that an uninstall could not ask for.
RETRIES = "Kiro Crew tries again within about 10 minutes while it is running."
#: When the sweep detaches a machine that was asked for, and one that it has to find itself.
LOOKS = (
    "Kiro Crew looks every 5 minutes while it is running, and detaches it unless a pod is "
    "being started or stopped there."
)
LOOKS_TWICE = LOOKS + " It looks twice before it does."
#: How long an app has to be gone before the sweep asks for its hosts: one pass to the next.
GONE_SECS = 240.0


def app_is_gone(app: str) -> bool:
    """Whether *app* is known not to be installed. Blocking.

    Not when that cannot be told: the apps folder or the record cannot be read, or an
    update of the app, one that a crash ended too, may have its files moved aside. A
    built-in that waits for its registry copy has a record.
    """
    from kiro_crew.apps.manager import (
        INSTALLED_META_FILENAME,
        _record_absent,
        _update_in_progress,
        app_dir,
        apps_dir,
    )

    try:
        os.listdir(apps_dir())
    except OSError:
        return False
    # A link that leads nowhere, at the record or at the app's folder, is not a missing one.
    return _record_absent(app_dir(app) / INSTALLED_META_FILENAME) and not _update_in_progress(app)


def _all_gone(names: list[str]) -> bool:
    """Whether every app of *names* is gone. Blocking."""
    return all(app_is_gone(name) for name in names)


async def ask_for_gone_apps(state: Any, now: float) -> None:
    """Ask for the hosts of every app that is gone to be detached.

    For an uninstall that reached no gateway, and for what one could not write or did not
    see: a full disk, or a record it could not read. It stops pods on the owner's machine,
    so an app has to be gone on two passes that are :data:`GONE_SECS` apart. A host of an
    earlier install needs no second look: the record of the later one says it. An app that is
    installed, updated or removed right now is left for a later pass, so the hosts after
    it do not wait for a build.
    """
    from kiro_crew.apps.manager import app_lifecycle_lock

    hc = _hc()
    store = await hc._astore(state)
    jobs = await asyncio.to_thread(store.list)
    before = getattr(state, "hosts_apps_gone_since", {})
    since: dict[str, float] = {}
    names = {j.launched_by for j in attached_jobs(jobs)}
    # One that was asked to go already, and could not, is named as the uninstalled app's too.
    for app in sorted(name for name in names if not name.endswith(UNINSTALLED)):
        lock = app_lifecycle_lock(app)
        if lock.locked():
            continue
        async with lock:
            old = await asyncio.to_thread(_of_earlier_installs, attached_jobs(jobs, app))
            if old:
                async with hc._launch_lock(state):
                    await asyncio.to_thread(ask_to_detach, store, app, only=old)
            if not await asyncio.to_thread(app_is_gone, app):
                continue
            since[app] = before.get(app, now)
            if now - since[app] >= GONE_SECS:
                async with hc._launch_lock(state):
                    await asyncio.to_thread(ask_to_detach, store, app)
    state.hosts_apps_gone_since = since


def _shown(job: Any) -> str:
    """How a notice names attached host *job*: its label, and its address when that differs."""
    port = ae.attach_port(job)
    where = f"{job.profile}:{port}" if port else str(job.profile)
    return f"{job.label} ({where})" if job.label and job.label != where else where


def ask_to_detach(
    store: Any, app: str, *, write: bool = True, only: Optional[set[str]] = None
) -> list[str]:
    """Ask for every host attached for *app* to be detached, as its uninstall does, and
    return what the owner should know. Blocking.

    Reaches no machine: the sweep (``hosts_sdk.expire_hosts``) detaches them, and asks
    again for what failed here (:func:`ask_for_gone_apps`). A disable or an update never
    calls this. *write* False only tells, for a process that is not the gateway: the two
    would write over each other's copy of a record, and a pod's name with it. *only* names
    the job ids to ask for, for the hosts of an earlier install.
    """
    told = []
    pods = False

    def change(job: Any) -> None:
        job.removal_requested_at = job.removal_requested_at or time.time()
        job.launched_by = app + UNINSTALLED

    jobs, unreadable = store.snapshot()
    for job in attached_jobs(jobs, app):
        if only is not None and job.id not in only:
            continue
        text = f"{_shown(job)} was attached for {app}. {LOOKS if write else LOOKS_TWICE}"
        try:
            if write:
                store.update(job.id, change)
        except OSError as exc:
            text = f"{_shown(job)} was attached for {app} and is not detached yet: {exc}. {RETRIES}"
        if job.app_pods:
            text += f" It then stops these pods there: {', '.join(job.app_pods)}."
            pods = True
        if folder_made(job):
            text += f" {PODS_FOLDER} stays on the machine."
        told.append(text)
    if unreadable:
        told.append(
            f"{len(unreadable)} saved host record(s) could not be read, so a machine attached "
            f"for {app} may be missing here. {RETRIES}"
        )
    if pods:
        told.append(
            "Pods on a machine that cannot be reached then keep running. To stop one, run this "
            f"there: {recover_down()} <name>"
        )
    return told


async def update_facts(state: Any, job_id: str, facts: dict) -> Any:
    """Merge *facts* into a standing attached host's record, under the launch lock.

    Synced to disk before it returns: a key is sent only after the record names its
    possible holder, which a power loss must not take back."""
    hc = _hc()
    store = await hc._astore(state)
    async with hc._launch_lock(state):
        fresh = await asyncio.to_thread(store.get, job_id)
        if fresh is None or not ae.is_attached(fresh) or fresh.removed_at:
            return fresh
        fresh.attach = {**fresh.attach, **facts}
        await asyncio.to_thread(lambda: store.save(fresh, durable=True))
        return fresh


#: Why an attach waits while a launch record cannot be read.
UNREADABLE_TEXT = (
    "a launch record cannot be read, so another attachment of this account may be among "
    "them; fix or remove that file, then try again."
)

#: The sentence for a host nothing was ever made on.
NOTHING_MADE = "Nothing was made on the host: this product never reached it."


def folder_made(job: Any) -> bool:
    """Whether anything may have made ``~/kirocrew-host-pods`` on *job*'s host.

    A preflight the host job answered wrote it (``folder_made``, kept once set), and so may
    one that was sent and never ended (``probe_pending``: a gateway stopped inside it) and
    any ``up`` (a pod or a sent commit on the record).
    """
    facts = getattr(job, "attach", None) or {}
    made = facts.get("folder_made") or facts.get(PROBE_PENDING)
    return bool(made or job.app_pods or job.app_pod_tips)


#: Set on the record before a preflight is sent, and cleared by its outcome.
PROBE_PENDING = "probe_pending"
#: Preflight codes that may come after the script was sent: the job may have written its
#: files. An ssh exit of 255 that names no cause before the connection (``ssh_failed``),
#: or a shared connection that stopped answering, can end a script that already runs.
_AFTER_DISPATCH = ("transport_timed_out", "no_answer", "ssh_failed", "control_wedged")
#: Preflight codes the script answers before it writes the job, after the folder's check
#: claimed it (``attach_engine.owner_check``).
_ANSWERED_UNREACHED = ("no_tools", "no_python")


def preflight_facts(preflight: dict) -> dict:
    """What a preflight adds to the record: itself, ``folder_made`` once the job answered
    or may have (an answer lost after the script was sent), and ``key_found`` once the
    folder holds a key, whichever attachment left it, so a withdrawal and the detach take
    it off (``host_pods_key.may_hold_key``)."""
    found = preflight.get("key_found") is True
    facts: dict = {
        "preflight": {k: v for k, v in preflight.items() if k != "key_found"},
        PROBE_PENDING: False,
    }
    if preflight.get("reached") is True or preflight.get("code") in _AFTER_DISPATCH:
        facts["folder_made"] = True
    if preflight.get("reached") is True or preflight.get("code") in _ANSWERED_UNREACHED:
        # The folder's check ran first and passed: the folder is this attachment's now.
        facts["claimed"] = facts["folder_made"] = True
    if found:
        facts["key_found"] = True
    return facts


def recover_down() -> str:
    """What the owner runs on the host to stop an attached pod a detach could not stop.

    The host job's own ``down``, which uses the pod's driver and the attach lane's confined
    folders; a bare ``kirocrew pod down`` reaches the machine user's ordinary pods instead.
    The job is the newest ``job-*`` folder the host has that holds the job (a write cut
    short leaves one without it), not this gateway's own version: a host the detach could
    not reach may never have received that one. The Python is the one the job first ran
    with (``host_pod_job_probe.PYTHON_FILE``), else ``python3``.
    """
    job = f'J="$(ls -t {PODS_FOLDER}/job-*/host_pod_job.py | head -n 1)"'
    python = '"$(cat "${J%/*}/python" 2>/dev/null || echo python3)"'
    return f'{job}; KCHP_CONFINE=1 KCHP_SUDO=no {python} "$J" down'


#: What a detach that stopped every pod and does not clean runs: the folder names no
#: attachment then, so the next one may claim it (``attach_engine.owner_check``).
RELEASE_SCRIPT = f'rm -f -- "$HOME/kirocrew-host-pods/{ae.OWNER_FILE}"\n'


def _release(transport: Any) -> None:
    """Run :data:`RELEASE_SCRIPT` on *transport*. Blocking; never raises: a folder that
    still names the attachment refuses the next one, and its sentence says what to do."""
    from kiro_crew.cloud import host_pod_transport as tr

    try:
        tr.bounded(
            lambda: transport.run(RELEASE_SCRIPT, timeout_secs=60),
            60 + tr.RUN_GRACE_SECS,
            "release the host pods folder",
        )
    except Exception:  # noqa: BLE001 - the detach stands
        logger.info("could not release the host pods folder", exc_info=True)


#: The host job's ``down`` outcome for a pod it found nothing of (``host_pod_job.NOTHING_FOUND``).
NOTHING_FOUND = "nothing_found"


def _left_behind(
    cleaned: bool,
    left: list[str],
    made: bool = True,
    missing: tuple[str, ...] = (),
    key_left: bool = False,
    key_removed: bool = False,
    unsure: bool = False,
    units: bool = False,
) -> str:
    said = UNSURE_TEXT if unsure and not left else _left_behind_pods(cleaned, left, made)
    if units and made and not cleaned and not unsure:
        said = f"{said} {UNITS_TEXT}"
    if missing:
        said = (
            f"Nothing of the pods {', '.join(missing)} was found on the host, so none was "
            f"stopped. {said}"
        )
    if key_left and not cleaned:
        return f"{said} {KEY_LEFT}"
    return f"{said} {KEY_REMOVED}" if key_removed and not cleaned else said


#: For a clean that got no answer: the folder may be gone or not.
UNSURE_TEXT = f"The clean got no answer, so {PODS_FOLDER} may or may not still be on the host."
#: For a host whose pods run as systemd user units, when the folder is not cleaned.
UNITS_TEXT = "Pod unit files named kchp-pod@ stay in ~/.config/systemd/user there."


def runs_units(job: Any) -> bool:
    """Whether *job*'s pods may run as systemd user units, as its last preflight read."""
    seen = ((getattr(job, "attach", None) or {}).get("preflight")) or {}
    return seen.get("pod_runner") == "systemd"


def _left_behind_pods(cleaned: bool, left: list[str], made: bool) -> str:
    if not made and not left:
        return NOTHING_MADE
    if left:
        names = ", ".join(left)
        return (
            f"Pods {names} could not be stopped and may still run on the host; there, run "
            f"{recover_down()} <name> for each. {PODS_FOLDER} stays on the host."
        )
    if cleaned:
        return "Nothing this product made is left on the host."
    return f"{PODS_FOLDER} stays on the host: the job, its shared clone and the pods' history."


def detaching(state: Any) -> dict[str, Any]:
    """The detach that runs now, by host id: its ``task``, and whether to ``clean``."""
    running = getattr(state, "app_hosts_detaching", None)
    if running is None:
        running = state.app_hosts_detaching = {}
    return running


async def detach(
    state: Any, job: Any, *, clean: bool = False, tell: bool = False
) -> tuple[Any, dict]:
    """Detach attached host *job*: ``(updated record, {detached, pods_stopped, ...})``.

    Never deletes, stops or changes the machine itself. A host that cannot be reached is
    still forgotten; the answer says what may still run there. One detach runs per host, to
    its end: a caller that comes while it runs gets its answer, and its wish to clean counts
    until the clean's turn comes; after that it is refused. Raises ``AppHostRefused``
    (``pod_busy``) when an up of the host does not end in time; the host then stays
    attached, takes no new up, and the sweep detaches it once that up has ended.
    *tell* rings the bell for what stays on the machine, for the sweep, whose answer
    nobody reads.
    """
    from kiro_crew.apps.host_pods_sdk import HOST_NOT_READY
    from kiro_crew.apps.hosts_sdk import AppHostRefused

    running = detaching(state)
    now = running.get(job.id)
    if clean and not (now and (now.clean or now.decided)):
        # Kept on the record, so the detach the sweep resumes after a restart cleans too.
        await update_facts(state, job.id, {CLEAN_ASKED: True})
        now = running.get(job.id)
    if now is None:
        now = running[job.id] = SimpleNamespace(clean=clean, tell=tell, decided=False)
        now.task = asyncio.ensure_future(_detach(state, job, now))
        now.task.add_done_callback(lambda _done: running.pop(job.id, None))
    if clean and now.decided and not now.clean:
        raise AppHostRefused(HOST_NOT_READY, TOO_LATE_TO_CLEAN_TEXT)
    now.clean = now.clean or clean
    return await asyncio.shield(now.task)


async def _detach(state: Any, job: Any, wish: Any) -> tuple[Any, dict]:
    from kiro_crew.apps import host_pods_key as hpk
    from kiro_crew.apps.host_pods_sdk import close_job_forwards
    from kiro_crew.apps.hosts_sdk import _mark_removed, _mark_requested
    from kiro_crew.cloud import host_pod_scripts as hps
    from kiro_crew.cloud import host_pod_transport as tr

    await close_job_forwards(state, job.id)
    hpk.stop_deliveries(state, job.id)
    if job.removed_at:
        # What the detach that removed it answered, kept on the record.
        kept = (job.attach or {}).get(DETACHED)
        return job, ({"detached": True, **kept} if kept else _already_detached())
    # Marked under the launch lock before the pods are read, so no new up starts a pod
    # this detach does not see; an up already let through ends before the read.
    marked = await _mark_requested(state, job)
    if marked is None or marked.removed_at:
        # Another detach (the sweep's) ended just before this one began: its answer, not
        # this record, says what stays, and nothing is left for this one to do.
        return marked or job, _already_detached()
    job = await _after_running_ups(state, marked, wish)
    asked = job.attach or {}
    wish.clean = wish.clean or bool(asked.get(CLEAN_ASKED))
    # A clean that began stopped every pod first; a down now would make the folder again.
    resumed = bool(asked.get(CLEAN_STARTED))
    made = folder_made(job)
    transport = tr.owned_by(
        ae.engine_for_job(job).pod_transport(
            instance_id="", tag="", profile=job.profile, region=""
        ),
        job.id,
    )
    # Every detach takes the key off first, whatever else fails after.
    held = hpk.may_hold_key(job)
    key_error = await hpk.remove_on(state, job, detaching=True) if made or held else ""
    key_left = bool(key_error)
    said: dict[str, str] = {}
    for name in builtins.list(job.app_pods):
        if resumed:
            said[name] = _STOPPED
            continue
        said[name] = await _down(transport, name) if _LOST not in said.values() else _LOST
    # Once more at the end for a pod the host refused: a ``down`` that ran out of its time
    # waiting for the shared clone's lock, which another pod's fetch can hold for minutes,
    # has stopped the pod and only its folder is left.
    for name in [name for name, outcome in said.items() if outcome == _REFUSED]:
        if _LOST not in said.values():
            said[name] = await _down(transport, name)
    stopped = [name for name, outcome in said.items() if outcome == _STOPPED]
    missing = [name for name, outcome in said.items() if outcome == NOTHING_FOUND]
    left = [name for name, outcome in said.items() if outcome in (_REFUSED, _LOST)]
    reachable = _LOST not in said.values()
    if key_left and reachable and (stopped or missing):
        # A build that ran holds the key's lock, and its ``down`` above ended it.
        key_left = bool(await hpk.remove_on(state, job, detaching=True))
    cleaned, unsure, wish.decided = False, False, True
    if wish.clean and made and not left and reachable:
        # Outside the launch lock: a slow host holds up no other launch or reservation.
        await update_facts(state, job.id, {CLEAN_STARTED: True})
        try:
            result = await asyncio.to_thread(
                tr.bounded,
                lambda: transport.run(hps.CLEAN_SCRIPT, timeout_secs=120),
                120 + tr.RUN_GRACE_SECS,
                "clean the host pods folder",
            )
            reply = tr.parse_result(result.stdout)
            cleaned, unsure = (reply or {}).get("ok") is True, reply is None
        except Exception:  # noqa: BLE001 - the detach stands; the answer says not cleaned
            unsure = True
    if not cleaned and made and not left and reachable:
        # Every pod stopped and the folder stays, a clean that failed or gave no answer
        # included: it names this attachment no more, for the next one.
        await asyncio.to_thread(_release, transport)
    await asyncio.to_thread(transport.close_shared)
    if cleaned and key_left:
        # The clean took the key's folder: the record says so, as a removal would.
        await update_facts(state, job.id, hpk.removed_facts())
    key_left = key_left and not cleaned
    told = {
        "pods_stopped": stopped,
        "pods_left": left,
        "cleaned": cleaned,
        "key_left": key_left,
        "left_behind": _left_behind(
            cleaned,
            left,
            made,
            tuple(missing),
            key_left,
            held and not key_left,
            unsure,
            runs_units(job),
        ),
    }
    updated = await _mark_removed(state, job, {DETACHED: told})
    # Read from the record as it is now: the app can be uninstalled while this waits.
    if wish.tell or (updated or job).launched_by.endswith(UNINSTALLED):
        _tell_of_what_stays(state, updated or job, left, key_left and held)
    return updated, {"detached": True, **told}


#: What one ``down`` of a detach came to, beside :data:`NOTHING_FOUND`.
_STOPPED, _REFUSED, _LOST = "stopped", "refused", "lost"


async def _down(transport: Any, name: str) -> str:
    """Stop pod *name* on the host: ``stopped``, :data:`NOTHING_FOUND`, ``refused`` by the
    host, or ``lost`` when the host could not be reached."""
    from kiro_crew.cloud import host_pod_transport as tr

    try:
        answer = await asyncio.to_thread(
            tr.run_verb, transport, "down", name, total_wait=DOWN_WAIT_SECS
        )
    except tr.HostPodError:
        return _REFUSED
    except Exception:  # noqa: BLE001 - an unreachable host is still forgotten
        return _LOST
    return NOTHING_FOUND if answer.get("outcome") == NOTHING_FOUND else _STOPPED


#: What a detach says of a host that another detach has ended already.
ALREADY_DETACHED = "This machine was already detached; nothing more was done on it."


def _already_detached() -> dict:
    return {
        "detached": True,
        "pods_stopped": [],
        "pods_left": [],
        "cleaned": False,
        "key_left": False,
        "left_behind": ALREADY_DETACHED,
    }


def _tell_of_what_stays(state: Any, job: Any, left: list[str], key_left: bool) -> None:
    """Ring the bell for the pods and the pods' key that may still be on a machine that was
    detached: no page lists it any more. Never raises."""
    if not left and not key_left:
        return
    app = job.launched_by.removesuffix(UNINSTALLED)
    text = f"The machine was attached for {app} and is detached now."
    if job.launched_by != app:
        text = f"{app} is uninstalled and the machine is detached."
    if left:
        text += (
            f" These pods could not be stopped there: {', '.join(left)}. To stop one, run this "
            f"on the machine: {recover_down()} <name>"
        )
    if key_left:
        text += f" {KEY_LEFT}"
    what = f"Pods of {app}" if left else "The pods' Kiro API key"
    try:
        state.notify(
            "update",
            f"{what} may still {'run' if left else 'be'} on {_shown(job)}",
            text,
            meta={"app": app},
            channel="system.apps",
            waits_on_person=True,  # only they can end it, by hand on that machine
        )
    except Exception:  # noqa: BLE001 - the detach stands
        logger.warning("could not tell of what stays on %s", job.id, exc_info=True)


async def _after_running_ups(state: Any, job: Any, wish: Any) -> Any:
    """*job* read again once no up of it runs; refused after :data:`UP_SETTLE_SECS`."""
    from kiro_crew.apps.host_pods_sdk import POD_BUSY, host_calls_run
    from kiro_crew.apps.hosts_sdk import AppHostRefused, _hc

    deadline = time.monotonic() + UP_SETTLE_SECS
    # A read or an open let through before the mark writes the job folder too: a clean
    # after it would leave one behind.
    while work_runs(state, job.id) or host_calls_run(state, job.id):
        if time.monotonic() >= deadline:
            raise AppHostRefused(
                POD_BUSY, STILL_BUSY_TEXT + (NOT_CLEANED_TEXT if wish.clean else "")
            )
        await asyncio.sleep(UP_SETTLE_POLL_SECS)
    store = await _hc()._astore(state)
    return await asyncio.to_thread(store.get, job.id) or job


def _checks(state: Any) -> dict[str, int]:
    """How many checks (:func:`check_and_record`) of each host id run now."""
    running = getattr(state, "app_hosts_checking", None)
    if running is None:
        running = state.app_hosts_checking = {}
    return running


def work_runs(state: Any, job_id: str) -> bool:
    """Whether an up or down of a pod on host *job_id*, or a check of it, runs now: a
    detach waits for each, since each may make the pods folder there."""
    from kiro_crew.apps.host_pods_sdk import pod_work_runs

    return pod_work_runs(state, job_id) or bool(_checks(state).get(job_id))


async def check_and_record(state: Any, job: Any, facts: Optional[dict] = None) -> tuple[dict, Any]:
    """Check attached host *job* (:func:`preflight`) and merge what it found, and *facts*,
    into its record: ``(preflight, record)``, the record ``None`` once it is gone.

    A detach waits for it (:func:`work_runs`). It is counted before the record is read, so a
    detach either sees it or has marked the host first, and then no check is run.
    """
    running = _checks(state)
    running[job.id] = running.get(job.id, 0) + 1
    try:
        store = await _hc()._astore(state)
        fresh = await asyncio.to_thread(store.get, job.id)
        if fresh is None or fresh.removed_at or fresh.removal_requested_at:
            return _refused_preflight("unknown_host", "The machine is being detached."), fresh
        # On the record until the outcome is: a stop inside the check may leave its files.
        await update_facts(state, job.id, {PROBE_PENDING: True})
        found = await preflight(job)
        return found, await update_facts(state, job.id, {**preflight_facts(found), **(facts or {})})
    finally:
        running[job.id] -= 1
        if not running[job.id]:
            running.pop(job.id)


#: What a detach says when an up of the host outlasts its wait.
STILL_BUSY_TEXT = (
    "A pod is still being started or stopped on this machine, so it stays attached for now. "
    "It is detached by itself once that ends; you can also detach it again then."
)
#: Added when the owner asked to clean: the detach that ends it cleans too (``CLEAN_ASKED``).
NOT_CLEANED_TEXT = f" When it is detached by itself, it cleans {PODS_FOLDER} too, as asked."
#: Attach facts a detach keeps: the owner asked to clean; a clean began; its answer.
CLEAN_ASKED, CLEAN_STARTED, DETACHED = "clean_asked", "clean_started", "detached"
#: For a clean that is asked while a detach without one is about to end.
TOO_LATE_TO_CLEAN_TEXT = (
    f"This machine is already being detached without cleaning, so {PODS_FOLDER} stays on it."
)
#: The longest a detach waits for an up of the host that was let through before its mark.
UP_SETTLE_SECS = DOWN_WAIT_SECS
UP_SETTLE_POLL_SECS = 0.2
#: The longest the preflight's one run may take.
PREFLIGHT_SECS = 120
#: The least free disk a pod needs, in bytes.
MIN_FREE_BYTES = 5 * 1024**3
#: The oldest git the host job's partial clone and ``fetch --stdin`` work with.
MIN_GIT = (2, 25)
_WINDOWS_MARKS = ("is not recognized", "MINGW", "MSYS", "CYGWIN", "The system cannot find")
#: The tools the preflight says it found on which ``PATH`` (``host_pod_job_env``): the fixed
#: one a script exports (``non_login``), the user's login one alone (``login``), or neither.
TOOL_NAMES = ("git", "node", "npm", "kirocrew", "python")
_TOOL_ORIGINS = ("non_login", "login", "")


def _tool_paths(value: Any) -> dict:
    seen = value if isinstance(value, dict) else {}
    return {name: seen.get(name) if seen.get(name) in _TOOL_ORIGINS else "" for name in TOOL_NAMES}


def _git_ok(text: str) -> bool:
    import re

    found = re.search(r"(\d+)\.(\d+)", text or "")
    if not found:
        return False
    return (int(found.group(1)), int(found.group(2))) >= MIN_GIT


def read_preflight(facts: dict) -> dict:
    """The preflight answer from the host job's ``probe`` facts: what is missing, and why."""
    missing: list[str] = []
    warnings: list[str] = []
    platform = str(facts.get("platform") or "")
    if platform not in ("Linux", "Darwin"):
        missing.append(f"This host is {platform or 'unknown'}; pods run on Linux and macOS hosts.")
    if not _git_ok(str(facts.get("git") or "")):
        missing.append("Install git 2.25 or newer.")
    driver = str(facts.get("driver") or "none")
    if driver == "none" and facts.get("pod_runner") == "detached" and facts.get("systemd") is True:
        missing.append(
            "Turn on lingering for the SSH user (sudo loginctl enable-linger <user>): pods "
            "on this host run as systemd user units."
        )
    elif driver == "none" and facts.get("desktop_session") is False:
        # The Mac's own reason names the user who must be logged in to the desktop.
        missing.append(f"Log in to the desktop on this Mac: {facts.get('driver_reason')}.")
    elif driver == "none":
        missing.append(
            "Install Python 3.12 or newer, or a Kiro Crew with the pod verbs and the "
            f"{facts.get('pod_runner') or 'pod'} runner."
        )
    node = parse_node_version(str(facts.get("node") or ""))
    if node is None or not node_version_meets_floor(node) or not facts.get("npm"):
        found = f" (this host has {facts.get('node')})" if node and facts.get("npm") else ""
        missing.append(
            f"Install Node.js {format_node_version(MIN_NODE_VERSION)} or newer with npm"
            f"{found}: a pod builds its dashboard there."
        )
    free = facts.get("free_bytes")
    if isinstance(free, int) and not isinstance(free, bool) and free < MIN_FREE_BYTES:
        missing.append(f"This host has {free / 1024**3:.1f} GiB free; a pod needs about 5.")
    if facts.get("egress") is not True:
        warnings.append("This host could not reach the public repository; each up checks its own.")
    return {
        "ok": not missing,
        "reached": True,
        "code": "" if not missing else "host_not_ready",
        "platform": platform,
        "arch": str(facts.get("arch") or ""),
        "systemd": facts.get("systemd") is True,
        "linger": facts.get("linger") is True,
        "runner": str(facts.get("runner") or ""),
        "pod_runner": str(facts.get("pod_runner") or ""),
        "kirocrew": str(facts.get("kirocrew") or ""),
        "driver": driver,
        "driver_reason": str(facts.get("driver_reason") or ""),
        "python": str(facts.get("python") or ""),
        "git": str(facts.get("git") or ""),
        "node": str(facts.get("node") or ""),
        "free_gib": round(free / 1024**3, 1) if isinstance(free, int) else 0.0,
        "egress": facts.get("egress") is True,
        "key_found": facts.get("key_found") is True,
        "tool_paths": _tool_paths(facts.get("tool_paths")),
        "missing": missing,
        "warnings": warnings,
        "checked_at": time.time(),
    }


#: How the owner frees a pods folder that names an attachment no Kiro Crew has any more.
_FREE_FOLDER = (
    f"stop the pods it keeps with {recover_down()} <name>, delete "
    f"{PODS_FOLDER}/{ae.OWNER_FILE}, then check again."
)
#: Why a check refuses a machine whose pods folder another attachment has.
FOLDER_CLAIMED_TEXT = (
    f"{PODS_FOLDER} on this machine belongs to another attachment: detach it there first. "
    "If nothing has it any more, " + _FREE_FOLDER
)
#: Why a check refuses a pods folder that is not this attachment's: removed with pods left,
#: or copied from another machine.
FOLDER_CHANGED_TEXT = (
    f"{PODS_FOLDER} on this machine is not the one this attachment used (removed, replaced "
    "or copied from another machine). To use it, " + _FREE_FOLDER
)


def _refused_preflight(code: str, sentence: str, missing_command: str = "") -> dict:
    return {
        "ok": False,
        "reached": False,
        "code": code,
        "missing_command": missing_command,
        "driver": "",
        "driver_reason": "",
        "missing": [sentence],
        "warnings": [],
        "checked_at": time.time(),
    }


async def preflight(job: Any) -> dict:
    """One run on attached host *job*: what it has for pods, and which pod driver it uses.

    Never raises: a host that cannot be reached, or that lacks a POSIX shell, reads
    ``ok: false`` with a code and one sentence.
    """
    from kiro_crew.cloud import ec2
    from kiro_crew.cloud import host_pod_scripts as hps
    from kiro_crew.cloud import host_pod_transport as tr
    from kiro_crew.cloud.host_python import NO_PYTHON
    from kiro_crew.cloud.ssh_pod_transport import SENTENCES
    from kiro_crew.platform.interfaces_pods import PodTransportError

    engine = ae.engine_for_job(job)
    # A check may claim again a pods folder the owner removed (``owner_check``).
    engine.checking = True
    transport = engine.pod_transport(instance_id="", tag="", profile=job.profile, region="")

    def run() -> Any:
        # Building the script reads and packs the job files: off the event loop.
        text = hps.script("probe", ec2.PUBLIC_REPO_URL, files=hps.ATTACHED_JOB_FILES)
        return tr.bounded(
            lambda: transport.run(text, timeout_secs=PREFLIGHT_SECS),
            PREFLIGHT_SECS + tr.RUN_GRACE_SECS,
            "run the preflight",
        )

    try:
        result = await asyncio.to_thread(run)
    except tr.TransportTimedOut:
        return _refused_preflight("transport_timed_out", "The host did not answer in time.")
    except PodTransportError as exc:
        code, _sep, said = str(exc).partition(": ")
        sentence = said.strip() or SENTENCES.get(code, str(exc))
        return _refused_preflight(code, sentence, str(getattr(exc, "missing_command", "")))
    answer = tr.parse_result((result.stdout or "")[: tr.OUTPUT_KEPT])
    if answer is None:
        seen = (result.stdout or "") + (result.stderr or "")
        if any(mark in seen for mark in _WINDOWS_MARKS):
            return _refused_preflight(
                "platform_unsupported",
                "Windows hosts are not supported: pods need a POSIX shell on the host.",
            )
        return _refused_preflight("no_answer", "The host gave no answer to the preflight.")
    if answer.get("ok") is not True:
        code = str(answer.get("code") or "host_failed")
        detail = str(answer.get("detail") or "")
        sentence = {
            "no_tools": f"Install what this host lacks ({detail.replace('missing:', '').strip()}).",
            "no_python": "Install Python 3.7 or newer.",
            ae.FOLDER_CLAIMED: FOLDER_CLAIMED_TEXT,
            ae.FOLDER_CHANGED: FOLDER_CHANGED_TEXT,
        }.get(code, detail or code)
        # The script makes the folder and writes the job before any answer but these.
        reached = code not in (hps.NO_TOOLS, NO_PYTHON, *ae.FOLDER_CODES)
        return {**_refused_preflight(code, sentence), "reached": reached}
    return read_preflight(answer)


def find(jobs: list, job_id: str) -> Optional[Any]:
    """The standing or removed attached host *job_id* among *jobs*."""
    return next((j for j in jobs if j.id == job_id and ae.is_attached(j)), None)


__all__ = [
    "ALREADY_ATTACHED",
    "ATTACHED_FOR_ANOTHER_APP",
    "ATTACH_LIMIT_REACHED",
    "KEY_LEFT",
    "KEY_REMOVED",
    "PODS_FOLDER",
    "AttachRefused",
    "attached_jobs",
    "check_and_record",
    "create",
    "default_label",
    "detach",
    "find",
    "folder_made",
    "preflight",
    "preflight_facts",
    "update_facts",
    "work_runs",
]
