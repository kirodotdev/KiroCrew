"""``ctx.hosts``: an app lists, launches and removes its own remote hosts (App Kit level 105).

A host is a machine that runs Kiro Crew. Core's cloud launcher makes one in the owner's
own AWS account (``cloud/``, ``POST /api/cloud/launch``), and those routes are the owner's
alone. An app whose agent tools do real-machine verification (Dev Fleet) needs a chat to
add and remove such a machine by itself. This seam gives an app that, and only that:

* a declared capability: ``permissions.hosts`` as the literal ``true``, a staged grant
  family (``apps/hosts_grant.py``) shown at the trust prompt, approved by an install,
  held back on an update that adds it. ``ctx.hosts`` is ``None`` without it, and every
  call reads the declaration, the owner's approval and the owner's sealed enable again.
* the SAME engine, job store, launch lock and worker as the owner's route
  (``dashboard/cloud_launch_start.py``). No AWS logic lives here.
* the owner's limits, read from ``config.json`` (``app_hosts``, read-only inside an
  agent's sandbox) on every launch and applied inside the launch lock: at most
  ``max_live_per_app`` hosts at once, a size from ``sizes``, and a lifetime of at most
  ``lifetime_hours``, after which the gateway's sweep removes the host
  (``dashboard/cloud_app_hosts_sweep.py``) whether or not the app is still enabled.
* only the app's own hosts. A launch stamps the job with the app's name
  (``LaunchJob.launched_by``); :meth:`AppHostsSDK.list` shows only those, and
  :meth:`~AppHostsSDK.status` and :meth:`~AppHostsSDK.remove` answer an unknown id and
  another's (the owner's own included) with the same refusal. The tag, profile and
  region a removal acts on come from the job, never from the caller.
* ``profile`` is an AWS profile in the owner's deploy profile registry
  (``deploy/profiles.py``; ``""`` is its default), and its name never reaches the app.
* removed only when the lane confirms it: a teardown that fails keeps the host live and
  counting, raises :class:`AppHostFailed`, and the sweep retries it with a bounded
  backoff (:func:`removal_backoff_secs`).
* no credential. The device-code sign-in prompt, AWS's raw error text and the failure
  log never cross; the error line passes the app credential pass. A launch skips the
  Kiro sign-in unless the app asks for it. With ``skip_signin=False`` the owner
  finishes it on the Remote Crew card; with ``sign_in="api_key"`` (App Kit level 111)
  the gateway hands the host this computer's saved Kiro API key
  (``cloud/launch_api_key.py``). The app names the mode only: the key never reaches it.

A lane whose row asks the operator to confirm a credential recipient
(``confirm_before_launch``) is not offered: that confirmation is the owner's judgement.
Nor is a lane whose crews core does not delete (``handlers_cloud._HOST_OWNER_ONLY_LANES``):
the lifetime limit could not be kept there.

Every call, allowed, refused or failed, writes one Security Event Log row with the app as
the caller (``app:<name>``) and source ``app_context``: operation ``hosts.providers``,
``hosts.limits``, ``hosts.list``, ``hosts.launch``, ``hosts.status`` or ``hosts.remove``,
naming the job id, lane and size, never a profile, key or token. The sweep writes
``hosts.expire`` with source ``app_hosts_sweep``.

Level 109 adds pods on those hosts: :meth:`AppHostsSDK.pod`, :meth:`~AppHostsSDK.pod_api`,
:meth:`~AppHostsSDK.pod_open` and :meth:`~AppHostsSDK.pod_close`, whose work is in
``apps/host_pods_sdk.py``.

It is gateway-only: an app's agent tools reach it through the app's own route in the
gateway. It adds no route and no MCP tool, and nothing here names an app.
"""

from __future__ import annotations

import asyncio
import builtins
import dataclasses
import logging
import math
import re
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Optional

from kiro_crew.apps import flag_grant
from kiro_crew.cloud import launch_api_key, pod_key_seam

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "hosts"

#: Refused: the live manifest does not declare ``permissions.hosts``.
NOT_DECLARED = flag_grant.NOT_DECLARED
#: Refused: the owner has not approved it (an update that added it waits).
NOT_APPROVED = flag_grant.NOT_APPROVED
#: Refused: the owner's enable marker is absent or unreadable.
NOT_ENABLED = flag_grant.NOT_ENABLED
#: Refused: an argument that is not one (a wrong type, an over-long label, a bad id).
INVALID_ARGUMENT = "invalid_argument"
#: Refused: the gateway has no cloud launcher here (no dashboard state wired in).
HOSTS_UNAVAILABLE = "hosts_unavailable"
#: Refused: no lane with that id is offered to apps on this gateway.
UNKNOWN_PROVIDER = "unknown_provider"
#: Refused: the profile is not in the owner's deploy profile registry.
UNKNOWN_PROFILE = "unknown_profile"
#: Refused: the size key is not in ``app_hosts.sizes``.
SIZE_NOT_ALLOWED = "size_not_allowed"
#: Refused: the lane declares its own sizes (``size_shapes``) and the size key is not one
#: of them, so its engine could not launch it.
SIZE_NOT_ON_LANE = "size_not_on_lane"
#: Refused: the lifetime asked for is longer than ``app_hosts.lifetime_hours``.
LIFETIME_TOO_LONG = "lifetime_too_long"
#: Refused: the app already has ``app_hosts.max_live_per_app`` hosts.
HOST_LIMIT_REACHED = "host_limit_reached"
#: Refused: another launch (this app's, another app's or the owner's) is running.
LAUNCH_ALREADY_RUNNING = "launch_already_running"
#: Refused: a launch record cannot be read, so a launch may be running.
LAUNCH_RECORD_UNREADABLE = "launch_record_unreadable"
#: Refused: a config layer could not be read, so the owner's limits are not known.
LIMITS_UNREADABLE = "limits_unreadable"
_LIMITS_UNREADABLE_TEXT = (
    "the owner's config could not be read, so no new host starts until it is fixed; "
    "removing a host still works"
)
#: Refused: no host of this app has that id (another's, the owner's, or none).
UNKNOWN_HOST = "unknown_host"
#: Refused: ``sign_in="api_key"`` and this computer has no Kiro API key saved.
NO_SAVED_KEY = launch_api_key.NO_SAVED_KEY
#: Refused: ``sign_in="api_key"`` on a lane that cannot hand a key to its host.
API_KEY_SIGN_IN_UNSUPPORTED = launch_api_key.UNSUPPORTED
#: Refused: the lane's hosts are attached by the owner, not launched.
ATTACH_ONLY = "attach_only"
#: Failed: the launcher or the cloud call did not complete.
HOST_FAILED = "host_failed"
#: The audit row's error when a lane's teardown answered that it did not remove the host.
TEARDOWN_UNCONFIRMED = "teardown_unconfirmed"
#: The removal failure text when the lane accepted the delete but never confirmed it.
TEARDOWN_UNCONFIRMED_TEXT = "the lane's teardown did not confirm the host is gone"
#: The audit row's error when a host's record names no stack id, so nothing deletes it.
NO_STACK_ID = "stack_id_missing"
NO_STACK_ID_TEXT = (
    "Kiro Crew kept no stack id for this host, so it does not delete the host by itself. "
    "The owner checks the stack and removes it from Remote Crew."
)
#: The longest one-line error a host's record keeps; the whole text is in its detail.
ERROR_LINE_CHARS = 400
#: What ``host_view``'s ``error_source`` says ``error`` and ``error_detail`` carry.
ERROR_FROM_REMOVAL = "removal"
ERROR_FROM_LAUNCH = "launch"

#: What an app is told when a launch is already running, by whose launch it is. The
#: owner's own words (``cloud_launch_start.ALREADY_RUNNING``) name a crew setup and a
#: card an app has no access to.
_RUNNING_OWN = (
    "this app's host {job_id} is still being launched, and one launch runs at a time: "
    "wait for it to finish, or remove that host from this app"
)
_RUNNING_OTHER_APP = (
    "a host another app started is being launched, and one launch runs at a time: wait "
    "for it to finish, or cancel it from the app that started it"
)
_RUNNING_OWNER = (
    "the owner's own crew setup is running, and one launch runs at a time: wait for it "
    "to finish (the owner can cancel it on its Remote Crew card)"
)
#: What an app is told when a launch record cannot be read. The owner's words
#: (``cloud_launch_start.UNREADABLE_RECORD``) name the record's file, which may be a launch
#: of the owner's or another app's.
_RECORD_UNREADABLE_TEXT = (
    "a launch record cannot be read, so a launch may still be running: no new host "
    "starts until the owner fixes it"
)

#: The first wait after a failed removal before the sweep tries again, and the longest.
REMOVAL_BACKOFF_SECS = 300.0
REMOVAL_BACKOFF_MAX_SECS = 3600.0
#: How long a launch that failed and left nothing stays in an app's ``list()`` before
#: the sweep retires it (the app may remove it sooner): one day after it ended.
FAILED_HOST_RETENTION_SECS = 24 * 3600.0
#: How long an EC2 delete that was accepted may stay unconfirmed before a retry that still
#: finds the stack counts as a failed removal.
REMOVAL_CONFIRM_GRACE_SECS = 600.0
#: When a removal the lane accepted is checked again, as waits from the last check: at
#: about 30, 60 and 120 seconds after the request, then every
#: :data:`CONFIRM_CHECK_LATER_SECS` like the sweep.
CONFIRM_CHECK_DELAYS_SECS: tuple[float, ...] = (30.0, 30.0, 60.0)
CONFIRM_CHECK_LATER_SECS = 300.0

#: The longest label a host may carry.
MAX_LABEL_CHARS = 80
#: The longest profile or region name accepted before the registry is read.
MAX_NAME_CHARS = 128

_OP_PROVIDERS = "hosts.providers"
_OP_LIMITS = "hosts.limits"
_OP_LIST = "hosts.list"
_OP_LAUNCH = "hosts.launch"
_OP_STATUS = "hosts.status"
_OP_REMOVE = "hosts.remove"
_OP_EXPIRE = "hosts.expire"
_OP_OVERVIEW = "hosts.overview"
_OP_CONFIRM = "hosts.confirm"

_SOURCE = "app_context"
SWEEP_SOURCE = "app_hosts_sweep"


class AppHostRefused(PermissionError):
    """``ctx.hosts`` refused the call before anything was started; :attr:`code` says why."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class AppHostFailed(RuntimeError):
    """The call was made but did not complete (:data:`HOST_FAILED`); never a credential."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"{HOST_FAILED}: {detail}")
        self.code = HOST_FAILED
        self.detail = detail


class _Row:
    """The one Security Event Log row a call writes, filled in as the call decides."""

    def __init__(self, operation: str, resources: str = "") -> None:
        self.operation = operation
        self.resources = resources
        self.outcome = "denied"
        self.error = ""
        #: Set when the caller was cancelled while the work ran on: the work's own end
        #: then fills in and writes the row, so it says what happened.
        self.deferred = False
        #: The owner's profile name a failure on this row must not show the app (a pod
        #: call sets it once it reads the host's profile; ``host_pods_sdk._hidden``).
        self.hide: str = ""
        #: ``(state, host id)`` of a call ``host_pods_sdk._host`` counts until it ends.
        self.host_call: Any = None


def _audit(app_name: str, row: _Row, source: str = _SOURCE) -> None:
    """Write *row* with the app as the caller. Best effort, as the pod rows are."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=row.operation,
            outcome=row.outcome,
            source=source,
            resources=row.resources,
            error=row.error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("app hosts audit failed", exc_info=True)


def _refuse(row: _Row, code: str, detail: str = "") -> AppHostRefused:
    row.outcome, row.error = "denied", code
    return AppHostRefused(code, detail)


def _failed(row: _Row, exc: BaseException, hide: str = "") -> AppHostFailed:
    """A failure: its type name on the row, its text through the app pass for the app, with
    *hide* (a name from the owner's profile registry) replaced."""
    row.outcome, row.error = "failure", type(exc).__name__
    return AppHostFailed(_hide_name(_redacted(str(exc)), hide) or type(exc).__name__)


def _hide_name(text: str, name: str) -> str:
    """*text* with each whole occurrence of *name* replaced by ``<profile>``."""
    if not name or not text:
        return text
    return re.sub(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", "<profile>", text)


def _redacted(text: str) -> str:
    """*text* through the app credential pass and the account mask; empty when the pass cannot run.

    Every text this seam hands an app goes through here: an error, its whole AWS text
    (``error_detail``) and a failure's message. The mask
    (``launch_failure_log.masked_for_app``) takes out the account id and a role session
    name that AWS's own words carry.
    """
    from kiro_crew.apps.app_redaction import redacted_for_app
    from kiro_crew.cloud.launch_failure_log import masked_for_app

    try:
        return masked_for_app(redacted_for_app(text))
    except Exception:  # noqa: BLE001 - never hand on text that was not redacted
        return ""


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the seam now, or ``""``. Blocking; fails closed."""
    from kiro_crew.apps.hosts_grant import HOSTS

    return HOSTS.refusal(app_name)


def _limits() -> Optional[Any]:
    """The owner's ``app_hosts`` section, read fresh; ``None`` when the owner's limits are
    not known. Blocking.

    One load answers both, so a launch never acts on limits from a read other than the
    one it checked. The limits are unknown when this read found a config file it could
    not parse, a file name that read as absent (``_config_layer_unread``), or a discarded
    ``app_hosts`` section or whole document: each may hold a tighter limit than the
    defaults the load fell back to.
    """
    from kiro_crew.config.loader_config import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    cfg = KiroCrewConfig.load()
    degraded = cfg._read_degraded_sections
    if degraded is None:
        degraded = cfg.degraded_sections
    if (
        cfg._base_unreadable
        or cfg._overlay_unreadable
        or cfg._config_layer_unread is True
        or "app_hosts" in degraded
        or DEGRADED_WHOLE_CONFIG in degraded
    ):
        return None
    return cfg.app_hosts


def _hc() -> Any:
    from kiro_crew.dashboard import handlers_cloud

    return handlers_cloud


def runs_here(lane: Any) -> bool:
    """Whether this gateway can run *lane*: not a lane that needs a POSIX host, on Windows."""
    return not (bool(getattr(lane, "posix_only", True)) and sys.platform.startswith("win"))


def offered_lanes() -> list[Any]:
    """The provisioner rows an app may launch on. Blocking (the seam read).

    Every row the deployment offers, plus core's own attach lane
    (``cloud/attach_engine.py``), less a lane that asks the operator to confirm a
    credential recipient, a lane whose crews core does not delete, and, on Windows, a
    lane that needs a POSIX host.
    """
    from kiro_crew.cloud.attach_engine import ATTACH_REMOTE_PROVISIONER
    from kiro_crew.platform.provisioner_listing import offered_provisioners

    owner_only = _hc()._HOST_OWNER_ONLY_LANES
    rows = []
    offered = list(offered_provisioners())
    if all(r.id != ATTACH_REMOTE_PROVISIONER.id for r in offered):
        offered.append(ATTACH_REMOTE_PROVISIONER)
    for row in offered:
        if row.id in owner_only or str(getattr(row, "confirm_before_launch", "") or ""):
            continue
        if not runs_here(row):
            continue
        rows.append(row)
    return rows


def lane_row(lane: Any, allowed_sizes: list[str]) -> dict[str, Any]:
    """What an app reads of one lane to draw a launch dialog for it, knowing nothing else.

    Plain descriptor data (``RemoteProvisioner``), no behaviour: ``id``, ``kind``,
    ``label``; ``short_label`` (``label`` when the lane gives none); ``pods`` (``False``, or
    ``{"send", "open"}``: ``host_pods_sdk.pods_offered``) and ``carries_pods``, whether it is
    not ``False``; ``bills``, whether a machine of the lane is billed to the owner
    (``billed_to_owner``, ``False`` for a lane that does not say); ``sizes``, the owner's
    ``app_hosts.sizes`` in the owner's order, and ``default_size``, the first of them (``""``
    for none). ``attach`` is ``False`` for a lane that launches, else ``{"notice",
    "key_notice", "notice_id", "key_notice_id"}``: the one line the page shows before the
    owner confirms, with ``{user}`` the ``remote_user`` the attach route answers, and that
    line while pods sign in with the key saved for them (the route answers which applies,
    with its ``notice_id``), and their ids, under which a page translates them; such a lane
    has no sizes. ``removal`` names what removing one of
    its hosts does: ``"detach"`` (the machine stays) or ``"delete"``. A lane that declares
    them adds ``billing`` (what its machines are billed for: ``"instance"``,
    ``"run_command"``, ``"session"``) and ``shapes`` (each offered size's ``machine``,
    ``vcpu`` and ``memory_gb``); such a lane offers each machine once, under the first of
    its size keys the owner allows. A lane whose hosts' pod status is reused for a while
    adds ``status_cache_secs``, those seconds capped at the cache's own bound
    (``host_pods_status_cache.MAX_KEEP_SECS``). Every key is one the lanes in this
    repository fill.
    """
    from kiro_crew.apps.host_pods_sdk import pods_offered
    from kiro_crew.cloud.attach_engine import (
        ATTACH_KEY_NOTICE,
        ATTACH_KEY_NOTICE_ID,
        ATTACH_NOTICE,
        ATTACH_NOTICE_ID,
    )
    from kiro_crew.platform.interfaces_pods import pod_parts

    pods = pods_offered(pod_parts(getattr(lane, "pod_transport", ())))
    attaches = getattr(lane, "attaches", False) is True
    sizes = lane_sizes(lane, allowed_sizes)
    shapes = _size_shapes(lane)
    if shapes is not None:
        machines: set = set()
        offered = []
        for key in sizes:
            if key in shapes and shapes[key]["machine"] not in machines:
                machines.add(shapes[key]["machine"])
                offered.append(key)
        sizes = offered
    label = str(getattr(lane, "label", "") or lane.id)
    facts: dict[str, Any] = {}
    billing = tuple(getattr(lane, "billing", ()) or ())
    if billing:
        facts["billing"] = [str(b) for b in billing]
    if shapes is not None:
        facts["shapes"] = {key: dict(shapes[key]) for key in sizes}
    cache_secs = float(getattr(lane, "status_cache_secs", 0) or 0)
    if cache_secs > 0:
        from kiro_crew.apps.host_pods_status_cache import MAX_KEEP_SECS

        facts["status_cache_secs"] = min(cache_secs, MAX_KEEP_SECS)
    return {
        "id": lane.id,
        "kind": lane.kind,
        "label": label,
        "short_label": str(getattr(lane, "short_label", "") or "") or label,
        "pods": pods,
        "carries_pods": pods is not False,
        "bills": getattr(lane, "billed_to_owner", False) is True,
        "sizes": sizes,
        "default_size": sizes[0] if sizes else "",
        "attach": (
            {
                "notice": ATTACH_NOTICE,
                "key_notice": ATTACH_KEY_NOTICE,
                "notice_id": ATTACH_NOTICE_ID,
                "key_notice_id": ATTACH_KEY_NOTICE_ID,
            }
            if attaches
            else False
        ),
        "removal": "detach" if attaches else "delete",
        **facts,
    }


def lane_sizes(lane: Any, allowed_sizes: Sequence[str]) -> list[str]:
    """The size keys an app may launch *lane* with, in the owner's order.

    The owner's ``app_hosts.sizes`` that the lane knows: on a lane that declares
    ``size_shapes``, only its own keys; on one that declares none, every key of the list.
    None on a lane that attaches. ``lane_row`` offers these and ``launch`` admits only
    these, so a key the lane does not know is refused before anything is created.
    """
    if getattr(lane, "attaches", False) is True:
        return []
    shapes = _size_shapes(lane)
    return [key for key in allowed_sizes if shapes is None or key in shapes]


def _size_on_lane(row: _Row, lane: Any, size: str, allowed_sizes: Sequence[str]) -> None:
    """Refuse ``size_not_on_lane`` (through ``row``) when *lane* cannot take *size*."""
    if size in lane_sizes(lane, allowed_sizes):
        return
    own = list(_size_shapes(lane) or {})
    raise _refuse(
        row,
        SIZE_NOT_ON_LANE,
        f"lane {lane.id!r} launches the sizes {own}; the owner allows "
        f"{list(allowed_sizes)}, so this lane may use {lane_sizes(lane, allowed_sizes)}",
    )


def _size_shapes(lane: Any) -> Optional[dict[str, dict[str, Any]]]:
    """The lane's ``size_shapes`` by size key, or ``None`` when it declares none."""
    rows = tuple(getattr(lane, "size_shapes", ()) or ())
    if not rows:
        return None
    return {
        str(key): {"machine": str(machine), "vcpu": int(vcpu), "memory_gb": int(memory)}
        for key, machine, vcpu, memory in rows
    }


def is_gone(job: Any) -> bool:
    """Whether *job* ended leaving no machine: it counts against no limit."""
    from kiro_crew.cloud import launch_job as lj

    if job.removed_at:
        return True
    if not job.terminal or job.status == lj.DONE:
        return False
    if job.created_nothing:
        return True
    if job.rolled_back or job.never_created:
        return True
    try:
        provision = job.step(lj.STEP_PROVISION).state
    except KeyError:
        return False
    return not job.instance_id and provision in (lj.STEP_PENDING, lj.STEP_SKIPPED)


def is_live(job: Any, app_name: str) -> bool:
    """Whether *job* is a host *app_name* launched that may still be running.

    An attached host is not one: it costs nothing here and counts against its own limit
    (``app_hosts.max_attached_per_app``).
    """
    from kiro_crew.cloud.attach_engine import is_attached

    return (
        bool(app_name) and job.launched_by == app_name and not is_gone(job) and not is_attached(job)
    )


def in_preflight(job: Any) -> bool:
    """Whether *job* is still before its provision step, so it cannot have created anything.

    A launch the gateway is still checking (preflight, or not yet started) has made no
    create call. A lane with no provision step is never read as in preflight.
    """
    from kiro_crew.cloud import launch_job as lj

    if job.terminal or job.instance_id:
        return False
    try:
        return bool(job.step(lj.STEP_PROVISION).state == lj.STEP_PENDING)
    except KeyError:
        return False


def counts_against_limit(job: Any, app_name: str) -> bool:
    """Whether *job* counts against *app_name*'s ``max_live_per_app``.

    A host counts from the moment its provision step starts, when a create call can be
    made, until the lane confirms it gone or the launch provably created nothing. A launch
    still in preflight does not count: it cannot have created anything, a preflight that
    refuses leaves ``created_nothing``, and a second launch is refused meanwhile by the
    one-launch-at-a-time rule (``launch_already_running``), not by the limit.
    """
    return is_live(job, app_name) and not in_preflight(job)


def _error_fields(job: Any) -> tuple[str, str, str]:
    """``(error, error_detail, error_source)`` an app reads: a removal failure wins.

    While a removal failure is recorded it is the host's current problem, so ``error``
    and ``error_detail`` carry it and ``error_source`` is :data:`ERROR_FROM_REMOVAL`; else
    the launch's own (:data:`ERROR_FROM_LAUNCH`), or ``""`` when there is neither.
    """
    if job.removal_error and not job.removed_at:
        line, detail, source = job.removal_error, job.removal_error_detail, ERROR_FROM_REMOVAL
    elif job.error or job.error_detail:
        line, detail, source = job.error, job.error_detail, ERROR_FROM_LAUNCH
    else:
        return "", "", ""
    hidden = _owner_profile(job)
    return (
        _hide_name(_redacted(line), hidden) if line else "",
        _hide_name(_redacted(detail), hidden) if detail else "",
        source,
    )


def deletes_by_id(job: Any) -> bool:
    """Whether a removal nobody clicks may delete *job*'s host: by the id it kept.

    The built-in EC2 lane deletes a stack only by the id recorded when this launch
    created it, so a stack rebuilt under the same name is never reached; a record with
    no id is left to the owner. A lane with its own teardown removes what it made.
    """
    return bool(job.may_delete_unattended)


def _owner_profile(job: Any) -> str:
    """*job*'s profile, a name from the owner's registry the app never sees."""
    return str(job.profile or "")


def host_view(job: Any) -> dict[str, Any]:
    """What an app sees of one of its hosts: ids, states and times, never a credential.

    ``removal`` is ``"detach"`` for an attached host and ``"delete"`` for a launch, and
    ``attach`` is ``False`` for a launch, else :func:`_attach_view`.
    """
    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.cloud.attach_engine import is_attached

    attached = is_attached(job)
    error, error_detail, error_source = _error_fields(job)
    hidden = _owner_profile(job)
    return {
        "job_id": job.id,
        "provider_id": job.provider_id,
        # The profile is a name from the owner's registry: the app is shown none.
        "profile": "",
        "region": job.region,
        "size_key": job.size_key,
        "label": job.label,
        "status": job.status,
        "steps": [] if attached else [_step_view(s, hidden) for s in job.steps],
        "tag": job.tag,
        "instance_id": job.instance_id,
        "signin_skipped": job.signin_skipped,
        "sign_in": "skip" if job.signin_skipped else job.signin_mode,
        # Whether the host is signed in to Kiro, whichever way; never a credential.
        "signed_in": bool(job.signin_detected),
        # The launch waits for the owner to approve a device code on their own session.
        "awaiting_owner_signin": job.status == lj.AWAITING_SIGNIN,
        "signin_waiting_since": _waiting_since(job),
        # The host saved the pods' key that went along and set ``pods.sign_in: api_key``.
        # Not that a pod is signed in: one built from older code can still boot signed out.
        "pod_key_sent": bool(job.pod_key_sent),
        "created_at": job.created_at,
        "expires_at": job.expires_at,
        "removed_at": job.removed_at,
        "removing": bool(job.removal_requested_at) and not job.removed_at,
        "removal_requested_at": job.removal_requested_at,
        "removal_failures": job.removal_failures,
        "created_nothing": job.created_nothing,
        "live": not is_gone(job),
        "counts_against_limit": counts_against_limit(job, job.launched_by),
        "error": error,
        "error_detail": error_detail,
        "error_source": error_source,
        "forget_allowed_at": forget_allowed_at(job),
        "may_remain": may_remain(job) if job.removal_failures and not job.removed_at else {},
        "pods": builtins.list(job.app_pods),
        "pods_offered": _pods_offered(job.provider_id),
        "can_run_pods": _can_run_pods(job),
        "removal": "detach" if attached else "delete",
        "attach": _attach_view(job) if attached else False,
    }


def _step_view(step: Any, hidden: str) -> dict[str, Any]:
    """One launch step as an app sees it; ``detail`` is the lane's current sub-phase while
    the step runs (``Closing the host's public ports``, ``Installing ...``), redacted."""
    return {
        "key": step.key,
        "label": step.label,
        "state": step.state,
        "detail": _hide_name(_redacted(str(step.detail or "")), hidden),
    }


def _waiting_since(job: Any) -> float:
    """When the device code now waiting for the owner was shown; 0 when none waits."""
    from kiro_crew.cloud import launch_job as lj

    if job.status != lj.AWAITING_SIGNIN or job.signin is None:
        return 0.0
    return float(job.signin.shown_at or 0.0)


def _attach_view(job: Any) -> dict[str, Any]:
    """An attached host's own facts: ``destination`` (as the owner typed it), ``port``
    (``0``: the owner's ssh configuration's),
    ``remote_user`` and ``hostname`` as ``ssh -G`` resolved them, ``host_key_checked``,
    ``via_proxy``, ``attached_at`` and the last ``preflight`` (with ``driver`` and
    ``driver_reason``), ``{}`` before the first; and the pods' key there
    (``host_pods_key.view``): ``key_acknowledged``, ``key_delivered``,
    ``key_remove_pending`` and ``key_remove_error``."""
    from kiro_crew.apps.host_pods_key import view as key_view
    from kiro_crew.cloud.attach_engine import attach_port

    facts = getattr(job, "attach", None) or {}
    preflight = facts.get("preflight")
    return {
        "destination": str(job.profile),
        "port": attach_port(job),
        "remote_user": str(facts.get("user") or ""),
        "hostname": str(facts.get("hostname") or ""),
        "host_key_checked": facts.get("host_key_checked") is True,
        "via_proxy": facts.get("via_proxy") is True,
        "attached_at": facts.get("attached_at") or 0,
        "preflight": dict(preflight) if isinstance(preflight, dict) else {},
        **key_view(job),
    }


def _can_run_pods(job: Any) -> bool:
    """Whether an ``up`` may be tried (``host_pods_sdk.can_run_pods``). Blocking."""
    from kiro_crew.apps.host_pods_sdk import can_run_pods

    return can_run_pods(job)


def _pods_offered(provider_id: str) -> Any:
    """What lane *provider_id* offers pods (``host_pods_sdk.pods_offered``). Blocking."""
    from kiro_crew.apps.host_pods_sdk import lane_pod_parts, pods_offered

    return pods_offered(lane_pod_parts(provider_id))


def _job_id(value: Any, row: _Row) -> str:
    from kiro_crew.cloud import launch_job as lj

    if not isinstance(value, str) or len(value) != lj._JOB_ID_LEN:
        raise _refuse(row, INVALID_ARGUMENT, "the host id is not one")
    if any(c not in lj._JOB_ID_OK for c in value):
        raise _refuse(row, INVALID_ARGUMENT, "the host id is not one")
    return value


def _label(value: Any, row: _Row) -> str:
    if not isinstance(value, str) or len(value) > MAX_LABEL_CHARS:
        raise _refuse(row, INVALID_ARGUMENT, f"label is not a string of at most {MAX_LABEL_CHARS}")
    if any(not ch.isprintable() for ch in value):
        raise _refuse(row, INVALID_ARGUMENT, "label holds a control character")
    return value.strip()


def _ttl_hours(value: Any, ceiling: int, row: _Row) -> float:
    if value is None:
        return float(ceiling)
    try:
        finite = (
            not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
        )
    except OverflowError:  # an int too large for a float is past every ceiling
        raise _refuse(row, LIFETIME_TOO_LONG, f"the owner allows at most {ceiling} hours") from None
    if not finite:
        raise _refuse(row, INVALID_ARGUMENT, "ttl_hours is not a number")
    if value <= 0:
        raise _refuse(row, INVALID_ARGUMENT, "ttl_hours is not positive")
    if value > ceiling:
        raise _refuse(row, LIFETIME_TOO_LONG, f"the owner allows at most {ceiling} hours")
    return float(value)


def _name(value: Any, field: str, row: _Row) -> str:
    if not isinstance(value, str) or len(value) > MAX_NAME_CHARS:
        raise _refuse(row, INVALID_ARGUMENT, f"{field} is not a string")
    return value.strip()


def _resolve_profile(profile: str, region: str, row: _Row) -> tuple[str, str]:
    """``(profile, region)`` from the owner's registry, or a refusal. Blocking."""
    from kiro_crew.cloud import ec2
    from kiro_crew.deploy import profiles
    from kiro_crew.validation import ValidationError

    try:
        # The checked values go on, never the strings as given.
        if profile:
            profile = ec2.validate_profile(profile)
        if region:
            region = ec2.validate_region(region)
    except ValidationError as exc:
        raise _refuse(row, INVALID_ARGUMENT, str(exc)) from None
    resolved = profiles.resolve_profile(profile)
    if resolved is None:
        raise _refuse(row, UNKNOWN_PROFILE, "the profile is not in the owner's profile registry")
    name, registered_region = resolved
    try:
        # What the registry holds is checked too: a name or region EC2 refuses later would
        # leave a failed launch that counts and that no removal can clear.
        ec2.validate_profile(name)
        if not region and registered_region:
            ec2.validate_region(registered_region)
    except ValidationError:
        raise _refuse(row, UNKNOWN_PROFILE, "the owner's profile cannot be used here") from None
    return name, region or registered_region


def provider_view(row: Any) -> dict[str, Any]:
    """What an app sees of one lane: its id, kind, label, and that ``profile`` there is an
    AWS profile in the owner's registry (``{"kind": "aws_profile"}``)."""
    return {
        "id": row.id,
        "kind": row.kind,
        "label": getattr(row, "label", "") or row.id,
        "profile": {"kind": "aws_profile"},
    }


def _lanes_taking_api_key(http_app: Any, rows: Sequence[Any]) -> set[str]:
    """The ids of *rows* whose launch takes ``sign_in="api_key"``. Blocking.

    No gateway state means no launcher, so no lane takes it.
    """
    from kiro_crew.dashboard.cloud_launch_start import lane_takes_api_key

    getter = getattr(http_app, "get", None)
    state = getter("state") if callable(getter) else None
    if state is None:
        return set()
    return {r.id for r in rows if lane_takes_api_key(state, r.id)}


class AppHostsSDK:
    """``ctx.hosts`` for one app: its own remote hosts, inside the owner's limits."""

    #: The classes this seam raises, reachable from the context an app already holds.
    Refused = AppHostRefused
    Failed = AppHostFailed

    def __init__(self, app_name: str, *, http_app: Any = None) -> None:
        self._app_name = app_name
        self._http_app = http_app

    @property
    def app_name(self) -> str:
        return self._app_name

    def _state(self, row: _Row) -> Any:
        getter = getattr(self._http_app, "get", None)
        state = getter("state") if callable(getter) else None
        if state is None:
            raise _refuse(row, HOSTS_UNAVAILABLE, "this gateway has no cloud launcher")
        return state

    async def _granted(self, row: _Row) -> None:
        refusal = await asyncio.to_thread(grant_refusal, self._app_name)
        if refusal:
            raise _refuse(row, refusal)

    async def _finish(self, row: _Row) -> None:
        if not row.deferred:
            await asyncio.to_thread(_audit, self._app_name, row)

    async def _to_the_end(
        self, work: Awaitable[Any], row: _Row, done: Callable[[Any], None]
    ) -> Any:
        """Await *work* as a task the caller's cancellation does not stop.

        A caller cancelled meanwhile leaves *row* to the task's own end: *done* fills it in
        from the result (a refusal or failure has already filled it), then it is written.
        """
        task = asyncio.ensure_future(work)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            row.deferred = True

            def _late(t: "asyncio.Future[Any]") -> None:
                if t.cancelled():
                    row.outcome, row.error = "failure", HOST_FAILED
                elif t.exception() is None:
                    done(t.result())
                elif not isinstance(t.exception(), (AppHostRefused, AppHostFailed)):
                    row.outcome, row.error = "failure", HOST_FAILED
                row.deferred = False
                asyncio.ensure_future(self._finish(row))

            task.add_done_callback(_late)
            raise

    # ── reads ──

    async def _providers(self) -> builtins.list[dict[str, Any]]:
        rows = await asyncio.to_thread(offered_lanes)
        cfg = await asyncio.to_thread(_limits)
        takes_key = await asyncio.to_thread(_lanes_taking_api_key, self._http_app, rows)
        # Limits that cannot be read offer no size, as ``limits()`` says.
        sizes = builtins.list(cfg.sizes) if cfg is not None else []
        views = [{**lane_row(r, sizes), "profile": provider_view(r)["profile"]} for r in rows]
        for view in views:
            # Whether launch(..., sign_in="api_key") passes the lane's own check
            # (``cloud_launch_start.lane_takes_api_key``).
            view["api_key_sign_in"] = view["id"] in takes_key
        return views

    async def _limits(self, jobs: Sequence[Any]) -> dict[str, Any]:
        from kiro_crew.apps.host_pods_sdk import MAX_POD_PHASE_SECS, MAX_PODS_PER_HOST
        from kiro_crew.apps.hosts_attach import attached_jobs
        from kiro_crew.cloud.host_pod_bundle import MAX_BUNDLE_BYTES

        cfg = await asyncio.to_thread(_limits)
        attached = await asyncio.to_thread(
            lambda: [j for j in attached_jobs(builtins.list(jobs)) if self._mine(j)]
        )
        # Limits that cannot be read allow no launch (``limits_unreadable``): say so.
        return {
            "max_live_per_app": cfg.max_live_per_app if cfg is not None else 0,
            "lifetime_hours": cfg.lifetime_hours if cfg is not None else 0,
            "sizes": builtins.list(cfg.sizes) if cfg is not None else [],
            "live": sum(1 for j in jobs if counts_against_limit(j, self._app_name)),
            "max_attached_per_app": cfg.max_attached_per_app if cfg is not None else 0,
            "attached": len(attached),
            "max_pods_per_host": MAX_PODS_PER_HOST,
            "max_bundle_bytes": MAX_BUNDLE_BYTES,
            "max_pod_phase_secs": MAX_POD_PHASE_SECS,
            # Presence only, by the launch's own check: never the key, its path or length.
            "has_saved_key": await asyncio.to_thread(launch_api_key.has_saved_key),
            # The api_key hand-over also carries the key saved for pods (presence only).
            "has_saved_pod_key": await asyncio.to_thread(pod_key_seam.has_pod_key_to_send),
        }

    def _mine(self, job: Any) -> bool:
        """Whether *job* is this app's: a machine attached for an earlier install under the
        same name is not. Blocking."""
        from kiro_crew.apps.hosts_attach import is_of_current_install

        return job.launched_by == self._app_name and is_of_current_install(job)

    async def _hosts(self, jobs: Sequence[Any]) -> builtins.list[dict[str, Any]]:
        mine = await asyncio.to_thread(
            lambda: [j for j in jobs if self._mine(j) and not j.removed_at]
        )
        return [await asyncio.to_thread(host_view, j) for j in mine]

    async def providers(self) -> builtins.list[dict[str, Any]]:
        """The lanes this app may launch on, each as :func:`lane_row` shows it, with its
        ``profile`` (:func:`provider_view`) and ``api_key_sign_in``: whether
        ``launch(..., sign_in="api_key")`` passes that lane's check."""
        row = _Row(_OP_PROVIDERS)
        try:
            await self._granted(row)
            answer = await self._providers()
            row.outcome, row.resources = "allowed", f"count={len(answer)}"
            return answer
        except AppHostRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            raise _failed(row, exc) from None
        finally:
            await self._finish(row)

    async def limits(self) -> dict[str, Any]:
        """The owner's limits in force, and how many hosts this app has now."""
        row = _Row(_OP_LIMITS)
        try:
            await self._granted(row)
            state = self._state(row)
            answer = await self._limits(await self._jobs(state))
            row.outcome = "allowed"
            return answer
        except AppHostRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _failed(row, exc) from None
        finally:
            await self._finish(row)

    async def _jobs(self, state: Any) -> builtins.list[Any]:
        """This gateway's launch jobs, after any of this app's due confirmation checks.

        A removal the lane accepted is checked here when its next check is due
        (:func:`confirm_due`), so a caller that is watching sees the host go as soon as the
        lane says so, and not only at the sweep's next pass.
        """
        hc = _hc()
        store = await hc._astore(state)
        jobs = builtins.list(await asyncio.to_thread(store.list))
        if await confirm_due(state, jobs, app_name=self._app_name):
            jobs = builtins.list(await asyncio.to_thread(store.list))
        return jobs

    async def list(self) -> builtins.list[dict[str, Any]]:
        """The hosts this app launched and has not removed, newest first.

        A launch that failed stays here, ``status: "failed"`` and ``live: false``, with its
        one-line error, until the app removes it or :data:`FAILED_HOST_RETENTION_SECS`
        after it ended; it counts against no limit.
        """
        row = _Row(_OP_LIST)
        try:
            await self._granted(row)
            state = self._state(row)
            answer = await self._hosts(await self._jobs(state))
            row.outcome, row.resources = "allowed", f"count={len(answer)}"
            return answer
        except AppHostRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _failed(row, exc) from None
        finally:
            await self._finish(row)

    async def overview(self) -> dict[str, Any]:
        """``{"providers", "limits", "hosts"}`` in one read and one audit row.

        The same three answers as :meth:`providers`, :meth:`limits` and :meth:`list`, from
        one read of the job store. A caller that polls (a list view) uses this.
        """
        row = _Row(_OP_OVERVIEW)
        try:
            await self._granted(row)
            state = self._state(row)
            jobs = await self._jobs(state)
            answer = {
                "providers": await self._providers(),
                "limits": await self._limits(jobs),
                "hosts": await self._hosts(jobs),
            }
            row.outcome = "allowed"
            row.resources = f"providers={len(answer['providers'])} hosts={len(answer['hosts'])}"
            return answer
        except AppHostRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _failed(row, exc) from None
        finally:
            await self._finish(row)

    async def status(self, job_id: str) -> dict[str, Any]:
        """One host of this app, as :meth:`list` shows it."""
        row = _Row(_OP_STATUS, "job=<invalid>")
        try:
            jid = _job_id(job_id, row)
            row.resources = f"job={jid}"
            await self._granted(row)
            state = self._state(row)
            job = await self._own_job(state, jid, row)
            row.outcome = "allowed"
            return await asyncio.to_thread(host_view, job)
        except AppHostRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _failed(row, exc) from None
        finally:
            await self._finish(row)

    async def _own_job(self, state: Any, job_id: str, row: _Row) -> Any:
        return (await self._own_job_checked(state, job_id, row))[0]

    async def _own_job_checked(self, state: Any, job_id: str, row: _Row) -> tuple[Any, bool]:
        """The app's job *job_id* after its due confirmation check, and whether one ran."""
        hc = _hc()
        store = await hc._astore(state)
        job = await asyncio.to_thread(store.get, job_id)
        checked = False
        if job is not None and job.launched_by == self._app_name:
            if await confirm_due(state, [job], app_name=self._app_name):
                checked = True
                job = await asyncio.to_thread(store.get, job_id) or job
        if job is None or not await asyncio.to_thread(self._mine, job):
            # One answer for none, another app's and the owner's own: an app learns
            # nothing about a host it did not launch, not even that one exists.
            raise _refuse(row, UNKNOWN_HOST)
        return job, checked

    # ── launch ──

    async def launch(
        self,
        provider_id: str,
        profile: str = "",
        region: str = "",
        size_key: str = "",
        *,
        label: str = "",
        ttl_hours: Optional[float] = None,
        skip_signin: bool = True,
        sign_in: Optional[str] = None,
    ) -> dict[str, Any]:
        """Start a host on *provider_id* and return it as :meth:`status` shows it.

        On a lane whose ``profile`` is an AWS profile (the built-in EC2 lane), *profile*
        is a profile in the owner's registry (``""`` for its default) and *region*
        overrides the profile's region.
        *size_key* is one of ``app_hosts.sizes``.
        *ttl_hours* is the host's lifetime, at most ``app_hosts.lifetime_hours`` (the
        default). The launch runs in the background: poll :meth:`status`. With
        *skip_signin* False the host waits for the owner to sign it in on the Remote Crew
        card, and the code is never shown here. ``sign_in="api_key"`` (level 111) signs
        the host in with this computer's saved Kiro API key (refused ``no_saved_key``
        without one), whatever *skip_signin* says.
        Raises :class:`AppHostRefused` with nothing started.
        """
        row = _Row(_OP_LAUNCH, "provider=<invalid>")
        hidden = ""
        try:
            lane = _name(provider_id, "provider_id", row)
            size = _name(size_key, "size_key", row)
            row.resources = f"provider={lane} size={size}"
            wanted_profile = _name(profile, "profile", row)
            wanted_region = _name(region, "region", row)
            text = _label(label, row)
            if not isinstance(skip_signin, bool):
                raise _refuse(row, INVALID_ARGUMENT, "skip_signin is not true or false")
            try:
                skip, mode = launch_api_key.sign_in_choice(sign_in, skip_signin)
            except ValueError as exc:
                raise _refuse(row, INVALID_ARGUMENT, str(exc)) from None
            await self._granted(row)
            state = self._state(row)
            # A removal the lane already finished frees its slot before the count.
            await self._jobs(state)
            cfg = await asyncio.to_thread(_limits)
            if cfg is None:
                raise _refuse(row, LIMITS_UNREADABLE, _LIMITS_UNREADABLE_TEXT)
            lanes = await asyncio.to_thread(offered_lanes)
            provisioner = next((r for r in lanes if r.id == lane), None)
            if provisioner is None:
                raise _refuse(row, UNKNOWN_PROVIDER, f"no lane {lane!r} is offered to apps")
            if getattr(provisioner, "attaches", False):
                raise _refuse(row, ATTACH_ONLY, "the owner attaches this lane's hosts")
            hours = _ttl_hours(ttl_hours, cfg.lifetime_hours, row)
            if size not in cfg.sizes:
                raise _refuse(row, SIZE_NOT_ALLOWED, f"the owner allows {builtins.list(cfg.sizes)}")
            if cfg.max_live_per_app <= 0:
                raise _refuse(row, HOST_LIMIT_REACHED, "the owner allows no app hosts")
            _size_on_lane(row, provisioner, size, cfg.sizes)
            name, resolved_region = await asyncio.to_thread(
                _resolve_profile, wanted_profile, wanted_region, row
            )
            if not wanted_profile:
                hidden = name
            chosen = launch_api_key.SIGN_IN_SKIP if skip else mode

            def _allowed(started: Any) -> None:
                row.resources = f"job={started.id} provider={lane} size={size} sign_in={chosen}"
                row.outcome = "allowed"

            job = await self._to_the_end(
                self._start(
                    state, row, provisioner, name, resolved_region, size, text, hours, skip, mode
                ),
                row,
                _allowed,
            )
            _allowed(job)
            # The record as saved: the worker thread is already changing ``job`` itself.
            store = await _hc()._astore(state)
            saved = await asyncio.to_thread(store.get, job.id)
            return await asyncio.to_thread(host_view, saved or job)
        except AppHostRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _failed(row, exc, hidden) from None
        finally:
            await self._finish(row)

    async def _start(
        self,
        state: Any,
        row: _Row,
        provisioner: Any,
        profile: str,
        region: str,
        size: str,
        label: str,
        hours: float,
        skip_signin: bool,
        signin_mode: str,
    ) -> Any:
        from kiro_crew.dashboard.cloud_launch_start import LaunchRefused, start_launch

        app = self._app_name

        async def admit(existing: Sequence[Any]) -> None:
            # Inside the launch lock: no other launch lands between this count and the
            # create. The grant and the limit are read again here, so a launch queued
            # behind another acts only on what holds now.
            refusal = await asyncio.to_thread(grant_refusal, app)
            if refusal:
                raise LaunchRefused(refusal, refusal)
            cfg = await asyncio.to_thread(_limits)
            if cfg is None:
                raise LaunchRefused(LIMITS_UNREADABLE, _LIMITS_UNREADABLE_TEXT)
            if size not in cfg.sizes:
                raise LaunchRefused(
                    SIZE_NOT_ALLOWED, f"the owner allows {builtins.list(cfg.sizes)}"
                )
            if size not in lane_sizes(provisioner, cfg.sizes):
                raise LaunchRefused(
                    SIZE_NOT_ON_LANE, f"lane {provisioner.id!r} has no size {size!r}"
                )
            if hours > cfg.lifetime_hours:
                raise LaunchRefused(
                    LIFETIME_TOO_LONG, f"the owner allows at most {cfg.lifetime_hours} hours"
                )
            mine = [j for j in existing if counts_against_limit(j, app)]
            if len(mine) >= cfg.max_live_per_app:
                raise LaunchRefused(
                    HOST_LIMIT_REACHED,
                    f"this app has {len(mine)} hosts and the owner allows "
                    f"{cfg.max_live_per_app}" + _removing_note(mine),
                )

        try:
            return await start_launch(
                state,
                provider_id=provisioner.id,
                step_labels=getattr(provisioner, "step_labels", ()),
                profile=profile,
                region=region,
                size_key=size,
                skip_signin=skip_signin,
                signin_mode=signin_mode,
                launched_by=app,
                expires_at=time.time() + hours * 3600.0,
                label=label,
                admit=admit,
            )
        except LaunchRefused as refused:
            message = refused.message
            if refused.code == LAUNCH_ALREADY_RUNNING:
                message = _already_running(refused.active, app)
            elif refused.code == LAUNCH_RECORD_UNREADABLE:
                message = _RECORD_UNREADABLE_TEXT
            raise _refuse(row, refused.code, message) from None

    # ── remove ──

    async def remove(self, job_id: str) -> dict[str, Any]:
        """Remove one of this app's hosts and return it as :meth:`status` shows it.

        A launch still running is cancelled (its rollback deletes what it made); a host
        that runs is deleted. The answer's ``removing`` is true while the lane has not yet
        confirmed it gone (an EC2 delete takes minutes): the lifetime sweep finishes it.
        Removing a host already removed answers it again. Removing an attached host
        detaches it: the answer's ``removal`` is ``"detach"`` and it also carries the detach's
        ``left_behind`` (core's sentence on what stays on the host), ``pods_stopped``,
        ``pods_left``, ``cleaned`` and ``key_left`` (the pods' Kiro API key may still be
        there). Raises :class:`AppHostRefused`
        for a host this app did not launch, and :class:`AppHostFailed` when the lane's
        teardown did not remove it; the host then stays live and the sweep retries it.
        """
        row = _Row(_OP_REMOVE, "job=<invalid>")
        try:
            jid = _job_id(job_id, row)
            row.resources = f"job={jid}"
            await self._granted(row)
            state = self._state(row)
            job, checked = await self._own_job_checked(state, jid, row)
            row.resources = f"job={jid} provider={job.provider_id}"
            if checked and not job.removed_at and not awaiting_confirmation(job):
                # The due check this call just ran failed: that was this call's attempt,
                # and the next one waits for its backoff.
                row.outcome, row.error = "failure", HOST_FAILED
                view = await asyncio.to_thread(host_view, job)
                raise AppHostFailed(view["error"] or TEARDOWN_UNCONFIRMED_TEXT)
            if awaiting_confirmation(job):
                # The lane accepted the delete and ``_own_job`` ran any due check: another
                # call before the next one would start a second delete and count a check
                # that waited for nothing.
                row.outcome, row.resources = "allowed", row.resources + " state=removing"
                return await asyncio.to_thread(host_view, job)

            def _allowed(_removed: Any) -> None:
                row.outcome = "allowed"

            updated, detached = await self._to_the_end(
                remove_host_facts(state, job, row), row, _allowed
            )
            _allowed(updated)
            view = await asyncio.to_thread(host_view, updated)
            # A detach's own facts, so the tool can say what stayed on the host.
            view.update({k: detached[k] for k in DETACH_FACTS if k in detached})
            return view
        except AppHostRefused:
            raise
        except AppHostFailed:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _failed(row, exc) from None
        finally:
            await self._finish(row)

    # ── pods on the app's hosts (level 109, ``apps/host_pods_sdk.py``) ──

    async def pod(
        self,
        job_id: str,
        verb: str,
        name: str,
        *,
        checkout: str = "",
        commit: str = "",
        lines: int = 50,
        fetch_bases: bool = False,
    ) -> dict[str, Any]:
        """Run *verb* (``up``, ``status``, ``restart``, ``down``, ``logs``) for pod *name*.

        ``up`` takes *checkout* (an absolute path to a checkout of the public repository)
        and *commit* (its ``HEAD``, 40 hex), sends the commits public ``main`` lacks to host
        *job_id*, and starts ``kirocrew pod up`` there; poll ``status`` for its phase.
        *fetch_bases* (off by default, for the owner to agree to) lets a partial-clone
        checkout fetch the earlier file versions a small bundle needs from the public
        repository first.
        """
        from kiro_crew.apps import host_pods_sdk

        return await host_pods_sdk.pod(
            self,
            job_id,
            verb,
            name,
            checkout=checkout,
            commit=commit,
            lines=lines,
            fetch_bases=fetch_bases,
        )

    async def pod_api(
        self, job_id: str, name: str, method: str, path: str, body: Optional[str] = None
    ) -> dict[str, Any]:
        """One GET or HEAD to pod *name*'s API on host *job_id*: ``{"status", "body"}``."""
        from kiro_crew.apps import host_pods_sdk

        return await host_pods_sdk.pod_api(self, job_id, name, method, path, body)

    async def pod_open(self, job_id: str, name: str, *, request: Any) -> dict[str, Any]:
        """Open pod *name* for the machine owner's own dashboard *request*.

        Returns ``{"url", "local_port", "expires_at"}``: a ``127.0.0.1`` URL with the pod's
        sign-in token, for that one response only.
        """
        from kiro_crew.apps import host_pods_sdk

        return await host_pods_sdk.pod_open(self, job_id, name, request=request)

    async def pod_close(self, job_id: str, name: str) -> dict[str, Any]:
        """Close the forward :meth:`pod_open` opened: ``{"closed": bool}``."""
        from kiro_crew.apps import host_pods_sdk

        return await host_pods_sdk.pod_close(self, job_id, name)


def _already_running(active: Any, app_name: str) -> str:
    """Why *app_name* must wait, in words for an app: whose launch runs and what to do."""
    owner = getattr(active, "launched_by", "") if active is not None else ""
    if owner == app_name:
        return _RUNNING_OWN.format(job_id=active.id)
    return _RUNNING_OTHER_APP if owner else _RUNNING_OWNER


def _removing_note(jobs: Sequence[Any]) -> str:
    """``"; N of them ... being removed ..."`` for a limit refusal, or ``""``.

    A host being removed still counts: it exists, and bills, until the lane confirms it
    gone.
    """
    asked = [j.removal_requested_at for j in jobs if j.removal_requested_at and not j.removed_at]
    if not asked:
        return ""
    waited = int(max(time.time() - min(asked), 0))
    verb = "is" if len(asked) == 1 else "are"
    return (
        f"; {len(asked)} of them {verb} being removed (asked {waited} s ago) and "
        "still count until the cloud confirms they are gone"
    )


def confirm_check_delay(checks: int) -> float:
    """The wait before confirmation check number *checks* + 1 of an accepted removal."""
    if 0 <= checks < len(CONFIRM_CHECK_DELAYS_SECS):
        return CONFIRM_CHECK_DELAYS_SECS[checks]
    return CONFIRM_CHECK_LATER_SECS


def awaiting_confirmation(job: Any) -> bool:
    """Whether *job*'s removal was accepted by its lane and is not yet confirmed."""
    return bool(job.removal_checks) and not job.removed_at


def forget_allowed_at(job: Any) -> float:
    """When the owner may forget *job*'s record although its host may still exist; 0 never.

    Only an app's host whose removal has failed at least once, and only once the
    give-up window (:data:`REMOVAL_CONFIRM_GRACE_SECS`) has passed since the removal
    was asked for. Until then the host keeps counting against the app's limit.
    """
    if not job.launched_by or job.removed_at or not job.removal_requested_at:
        return 0.0
    if job.removal_failures < 1:
        return 0.0
    return job.removal_requested_at + REMOVAL_CONFIRM_GRACE_SECS


def may_remain(job: Any) -> dict[str, str]:
    """The names of what *job*'s launch may have left in the cloud, for a check by hand.

    On the host view of a host whose removal failed (``may_remain``), so the owner's
    Forget confirm can name what may still cost money; and in the forget route's answer.
    """
    from kiro_crew.platform.defaults import LIGHTSAIL_PROVISIONER_ID
    from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

    # The profile is a name from the owner's registry, which no app page is shown.
    names = {
        "provider_id": job.provider_id,
        "region": job.region,
        "tag": job.tag,
        "instance_id": job.instance_id,
    }
    if job.provider_id == BUILTIN_PROVISIONER_ID and job.tag:
        from kiro_crew.cloud import ec2

        names["stack"] = ec2.stack_name(job.tag)
        names["role"] = f"kirocrew-ec2-{job.tag}"
        names["instance_profile"] = f"kirocrew-ec2-{job.tag}"
    if job.provider_id == LIGHTSAIL_PROVISIONER_ID and job.tag:
        lane = getattr(job, "lane_state", None) or {}
        names["lightsail_instance"] = job.tag
        names["managed_node"] = job.instance_id or str(lane.get("node") or "")
        node = names["managed_node"] or f"named {job.tag}"
        arn = str(lane.get("instance_arn") or "")
        recorded = ", ".join(
            r
            for r in (
                f"Lightsail resource id {arn.rsplit('/', 1)[-1]}" if arn else "",
                f"EC2 instance id {lane.get('ec2_id')}" if lane.get("ec2_id") else "",
                f"managed node {lane.get('node')}" if lane.get("node") else "",
                f"activation {lane.get('activation_id')}" if lane.get("activation_id") else "",
                f"source object {lane.get('source_key')}" if lane.get("source_key") else "",
            )
            if r
        )
        match = (
            "Before deleting or deregistering anything, match it against what this launch "
            f"recorded: {recorded or 'nothing was recorded'}."
        )
        if str(job.removal_error or "").startswith("host_identity_mismatch"):
            # The name belongs to another instance, which removal kept on purpose.
            names["delete_by_hand"] = (
                f"The instance now named {job.tag} in the Lightsail console, Region "
                f"{job.region}, is not the one this launch created: keep it. {match}"
            )
            return names
        names["delete_by_hand"] = (
            f"In the Lightsail console, Region {job.region}, delete the instance {job.tag}. "
            f"In the Systems Manager console, Fleet Manager, same Region, deregister the "
            f"managed node {node}, and delete any activation or source object left. {match}"
        )
    return names


def removal_backoff_secs(failures: int) -> float:
    """The wait before the next try after *failures* failed removals in a row."""
    steps = max(failures - 1, 0)
    return min(REMOVAL_BACKOFF_SECS * (2 ** min(steps, 16)), REMOVAL_BACKOFF_MAX_SECS)


async def _update_job(state: Any, job: Any, change: Any) -> Any:
    """Apply *change* to the job file under the launch lock, and return the job.

    A lane's teardown may delete the job's record itself; then *change* is applied to a
    copy of the last known *job*, which is returned and not saved.
    """
    hc = _hc()
    store = await hc._astore(state)
    async with hc._launch_lock(state):
        # The store's own lock covers the read and the save, which the launch worker's
        # saves take too, so this never writes back a copy older than the worker's.
        fresh = await asyncio.to_thread(store.update, job.id, change)
        if fresh is None:
            ghost = dataclasses.replace(job)
            change(ghost)
            return ghost
        return fresh


async def _mark_removed(state: Any, job: Any, attach: Optional[dict] = None) -> Any:
    """Record that the lane confirmed *job*'s host gone, and forget its pods with it; merge
    *attach* into an attached host's facts in the same write (its detach's answer)."""

    def change(j: Any) -> None:
        j.attach = {**j.attach, **attach} if attach and j.attach else j.attach
        if not j.removed_at:
            j.removed_at = time.time()
        j.removal_requested_at = j.removal_requested_at or j.removed_at
        j.removal_retry_at = 0.0
        j.app_pods = []
        j.removal_checks = 0
        j.removal_error = j.removal_error_detail = ""

    return await _update_job(state, job, change)


async def _mark_requested(state: Any, job: Any) -> Optional[Any]:
    """Record that *job*'s host was asked to go, so the sweep keeps after it; ``None``
    when the record is gone (the owner forgot it), so nothing more is asked of the lane.

    The store writes the ask again on each later save of a launch still running, whose
    worker saves its own copy without it (``LaunchJobStore.keep_removal_request``).
    """
    hc = _hc()
    store = await hc._astore(state)
    async with hc._launch_lock(state):
        return await asyncio.to_thread(store.keep_removal_request, job.id, time.time())


def removal_failure_texts(failure: Any) -> tuple[str, str]:
    """``(line, whole)`` for a failed removal: the record keeps both, redacted.

    *failure* is the exception the lane raised, or the text of an unconfirmed teardown.
    The line is the plain cause when the cloud call names one (``AWSError.summary``),
    else the message, cut by ``clip_words``; the whole text adds AWS's own words.
    """
    from kiro_crew.cloud.launch_failure_log import clip_words, kept_text

    message = str(failure)
    summary = str(getattr(failure, "summary", "") or "")
    detail = str(getattr(failure, "detail", "") or getattr(failure, "stderr", "") or "")
    if summary and detail:
        whole = f"{summary}\n{detail}"
    elif detail and detail not in message:
        whole = f"{message}\n{detail}"
    else:
        whole = message
    line = summary or (message.splitlines()[0] if message.strip() else type(failure).__name__)
    whole = whole or line
    return clip_words(kept_text(line), ERROR_LINE_CHARS), kept_text(whole)


async def _mark_failed(state: Any, job: Any, failure: Any) -> Any:
    """Count a failed removal of *job*'s host, keep why, and set when the sweep tries next."""
    line, whole = removal_failure_texts(failure)

    def change(j: Any) -> None:
        now = time.time()
        j.removal_requested_at = j.removal_requested_at or now
        j.removal_failures += 1
        j.removal_retry_at = now + removal_backoff_secs(j.removal_failures)
        j.removal_checks = 0
        j.removal_error, j.removal_error_detail = line, whole

    updated = await _update_job(state, job, change)
    logger.warning(
        "Removing app host %s on lane %r failed (%d in a row); the sweep tries again in %d s",
        updated.id,
        updated.provider_id,
        updated.removal_failures,
        int(removal_backoff_secs(updated.removal_failures)),
    )
    return updated


async def _mark_pending(state: Any, job: Any) -> Any:
    """Record that the lane accepted *job*'s removal, and when to check it next."""

    def change(j: Any) -> None:
        j.removal_retry_at = time.time() + confirm_check_delay(j.removal_checks)
        j.removal_checks += 1

    updated = await _update_job(state, job, change)
    # A sweep asleep for its interval wakes to schedule this check.
    wake = getattr(state, "app_hosts_sweep_wake", None)
    if wake is not None:
        wake.set()
    return updated


def tearing_down(state: Any, job_id: str) -> bool:
    """Whether a teardown of *job_id*'s host is asking its lane right now."""
    return job_id in (getattr(state, "app_hosts_tearing_down", None) or ())


def note_owner_removal(
    store: Any, jobs: Sequence[Any], tag: str, profile: str, region: str
) -> None:
    """Record that the owner deleted *tag* from Remote Crew, on the app host it names in
    the same *profile* and *region*: a delete aimed elsewhere asks nothing of the app's.

    The lifetime sweep then removes each through the app's own removal path, which
    confirms it gone and frees the app's slot; its delete finds the stack absent or
    already being deleted. Blocking.
    """
    now = time.time()
    for job in jobs:
        same_place = job.profile == profile and job.region == region
        if job.tag == tag and same_place and job.launched_by and not job.removed_at:
            store.keep_removal_request(job.id, now)


def accepted_for_at_least(checks: int) -> float:
    """How long ago, at least, the lane accepted a removal now on check *checks* + 1.

    Each check runs no sooner than :func:`confirm_check_delay` after the one before, so
    the waits so far add up to a time the removal has certainly had.
    """
    return sum(confirm_check_delay(n) for n in range(max(checks, 0)))


def _teardown_confirmed(lane: str, out: Any, checks: int) -> Optional[bool]:
    """Whether the lane says the host is gone: True, False (it failed) or None (pending).

    A lane with its own teardown answers ``ok``. The built-in EC2 delete is accepted at
    once and confirmed only once the stack is absent; a check *checks* + 1 that still
    finds the stack :data:`REMOVAL_CONFIRM_GRACE_SECS` after the delete was accepted is a
    failure, so a stack stuck in ``DELETE_FAILED`` backs off and logs like any other
    failed removal. The grace counts from that acceptance, not from the first ask: a
    removal refused for hours (a denied delete) still gets the whole grace once the
    delete goes through.
    """
    from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

    answer = out if isinstance(out, dict) else {}
    if lane != BUILTIN_PROVISIONER_ID:
        return bool(answer.get("ok"))
    if answer.get("already_absent") or (answer.get("waited") and answer.get("destroyed")):
        return True
    if checks and accepted_for_at_least(checks) >= REMOVAL_CONFIRM_GRACE_SECS:
        return False
    return None


#: What a detach adds to :meth:`AppHostsSDK.remove`'s answer for an attached host.
DETACH_FACTS = ("left_behind", "pods_stopped", "pods_left", "cleaned", "key_left")


async def remove_host_facts(
    state: Any, job: Any, row: _Row, *, tell: bool = False
) -> tuple[Any, dict[str, Any]]:
    """:func:`remove_host`, plus a detach's facts (``left_behind`` and the rest) for an
    attached host that was still attached, or the one it kept for one detached already;
    ``{}`` for every other host. *tell* is :func:`~kiro_crew.apps.hosts_attach.detach`'s."""
    from kiro_crew.cloud.attach_engine import is_attached

    if not job.removed_at and is_attached(job):
        from kiro_crew.apps.hosts_attach import detach

        try:
            return await detach(state, job, clean=False, tell=tell)
        except AppHostRefused as exc:
            raise _refuse(row, exc.code, exc.detail) from None
    return await remove_host(state, job, row), dict((job.attach or {}).get("detached") or {})


async def remove_host(state: Any, job: Any, row: _Row) -> Any:
    """Remove *job*'s host through the owner's own cancel and destroy work.

    The caller has checked that *job* is the app's. Shared by :meth:`AppHostsSDK.remove`
    and the lifetime sweep. The host is recorded removed only once the lane confirms it;
    a failed teardown leaves it live, counts a failure with a bounded backoff and raises
    :class:`AppHostFailed`. Raises :class:`AppHostRefused` too.
    """
    from kiro_crew.apps.host_pods_sdk import close_job_forwards
    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.cloud.attach_engine import is_attached
    from kiro_crew.dashboard.cloud_launch_start import cancel_launch

    hc = _hc()
    if job.removed_at:
        return job
    if is_attached(job):
        # Removing an attached host detaches it: the machine is never deleted or changed.
        updated, _info = await remove_host_facts(state, job, row)
        return updated
    if not is_gone(job):
        # Before any branch below returns: a sign-in restart of a host that runs pods
        # reads as a launch still running, and its forwards must close too.
        await close_job_forwards(state, job.id)
    if not job.terminal:
        # A launch still running: cancel it. Its rollback deletes the stack by its id, and
        # the job then reads as gone; one whose rollback does not confirm stays live, and
        # the sweep removes it on a later pass (by the id, or not at all).
        asked = await _mark_requested(state, job)
        if asked is None:
            return job
        job = asked
        after = await cancel_launch(state, job)
        if after.status != lj.DONE:
            return after
        # The launch finished before the cancel reached it: remove the host it made.
        job = after
    from kiro_crew.dashboard.cloud_launch_controls import _cancels

    if job.id in _cancels(state):
        # Its launch worker is still running (a cancel's rollback waiting on the delete):
        # that rollback decides. The ask is kept, so a rollback that does not confirm is
        # removed by a later pass.
        return await _mark_requested(state, job) or job
    if is_gone(job):
        # A launch that ended leaving nothing (a failed one the app still reads): no
        # machine to delete and no pod, so neither a forward nor a teardown is tried.
        return await _mark_removed(state, job)
    if not job.tag:
        return await _mark_removed(state, job)
    if not deletes_by_id(job):
        # Nothing is deleted, or read, by name: a name proves nothing about this host (it
        # may hold a rebuilt stack, or the profile may now point at another account).
        # Kept, counting and visible, for the owner to remove and then forget.
        await _mark_failed(state, job, NO_STACK_ID_TEXT)
        row.outcome, row.error = "failure", NO_STACK_ID
        raise AppHostFailed(NO_STACK_ID_TEXT)
    store = await hc._astore(state)
    # The lane, tag, profile and region come from this job, so a record of another job
    # that cannot be read does not stop this host's removal.
    jobs, _unreadable = await asyncio.to_thread(store.snapshot)
    lane = job.provider_id
    if lane in hc._HOST_OWNER_ONLY_LANES:
        raise _refuse(row, UNKNOWN_PROVIDER, f"core does not delete crews of lane {lane!r}")
    tearing = getattr(state, "app_hosts_tearing_down", None)
    if tearing is None:
        tearing = {}
        state.app_hosts_tearing_down = tearing
    running = tearing.get(job.id)
    if running is not None:
        # Another caller (the app, the sweep or a check) is asking the lane now: one
        # teardown at a time per host. This one answers with that one's outcome: its
        # failure too, so no caller is told a removal it did not get.
        done, outcome = running
        await done.wait()
        failure = outcome.get("failure")
        if isinstance(failure, AppHostRefused):
            row.outcome, row.error = "denied", failure.code
            raise AppHostRefused(failure.code, failure.detail)
        if isinstance(failure, AppHostFailed):
            row.outcome, row.error = "failure", HOST_FAILED
            raise AppHostFailed(failure.detail)
        if isinstance(failure, Exception):
            # Any other failure of that teardown (a record that could not be written):
            # this caller's removal did not happen either.
            raise _failed(row, failure)
        # That teardown's own answer: a lane that deletes the record on success leaves
        # nothing to read back, and every caller is told the same removal.
        if "result" in outcome:
            return outcome["result"]
        return await asyncio.to_thread(store.get, job.id) or job
    done, outcome = asyncio.Event(), {}
    tearing[job.id] = (done, outcome)
    # One teardown per host, run to its end: a caller cancelled while its cloud call runs
    # in a thread must not release the host to a second teardown, or wake a waiter with
    # no answer.
    task = asyncio.ensure_future(_tear_down(state, job, row, lane, jobs))

    def _settle(t: "asyncio.Future[Any]") -> None:
        if t.cancelled():
            outcome["failure"] = AppHostFailed(TEARDOWN_UNCONFIRMED_TEXT)
        elif t.exception() is not None:
            outcome["failure"] = t.exception()
        else:
            outcome["result"] = t.result()
        if tearing.get(job.id) == (done, outcome):
            tearing.pop(job.id, None)
        done.set()

    task.add_done_callback(_settle)
    return await asyncio.shield(task)


async def _tear_down(state: Any, job: Any, row: _Row, lane: str, jobs: Any) -> Any:
    """:func:`remove_host`'s cloud half, for one caller at a time per host."""
    from kiro_crew.dashboard.cloud_launch_start import destroy_crew
    from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

    hc = _hc()
    stale_checks, stale_failures = job.removal_checks, job.removal_failures
    asked = await _mark_requested(state, job)
    if asked is None:
        # Forgotten since this pass read it: the owner took the machine over.
        return job
    job = asked
    if not job.terminal:
        # A sign-in restart claimed it since this pass read it (the claim and the ask
        # share the launch lock). The ask is kept, no later restart is admitted, and the
        # next pass cancels the sign-in before the host goes.
        row.resources += " state=removing"
        return job
    moved_on = job.removal_checks > stale_checks or job.removal_failures > stale_failures
    if job.removed_at or (moved_on and job.removal_retry_at > time.time()):
        # Another caller's teardown landed since this one read the job: it is recorded,
        # and a failure's backoff holds for this caller too, as that failure.
        if job.removal_failures > stale_failures and not job.removed_at:
            row.outcome, row.error = "failure", HOST_FAILED
            view = await asyncio.to_thread(host_view, job)
            raise AppHostFailed(view["error"] or TEARDOWN_UNCONFIRMED_TEXT)
        return job
    checks = job.removal_checks
    sync = bool(getattr(state, "cloud_launch_sync", False))
    try:
        if (
            checks
            and lane == BUILTIN_PROVISIONER_ID
            and await asyncio.to_thread(
                hc.ec2.find_stack, job.tag, job.profile, job.region, **hc.ec2.by_id(job.stack_id)
            )
        ):
            # A check of a delete the lane accepted that finds the stack still there: the
            # delete is not sent again and no second teardown watcher starts. Once the
            # stack is gone the destroy below finds it absent and runs its cleanup.
            out: Any = {"destroyed": True, "waited": False}
        else:
            out = await asyncio.to_thread(
                destroy_crew,
                state,
                jobs,
                job.tag,
                job.profile,
                job.region,
                lane,
                sync_teardown=sync,
                **hc.ec2.by_id(job.stack_id),
            )
    except Exception as exc:  # noqa: BLE001 - every failed teardown is kept and backs off
        await _mark_failed(state, job, exc)
        hide = await asyncio.to_thread(_owner_profile, job)
        raise _failed(row, exc, hide) from None
    confirmed = _teardown_confirmed(lane, out, checks)
    if confirmed is None:
        row.resources += " state=removing"
        return await _mark_pending(state, job)
    if not confirmed:
        await _mark_failed(state, job, TEARDOWN_UNCONFIRMED_TEXT)
        row.outcome, row.error = "failure", TEARDOWN_UNCONFIRMED
        raise AppHostFailed(TEARDOWN_UNCONFIRMED_TEXT)
    return await _mark_removed(state, job)


async def confirm_due(
    state: Any,
    jobs: Sequence[Any],
    *,
    app_name: str = "",
    now: Optional[float] = None,
    source: str = _SOURCE,
) -> bool:
    """Check each accepted removal in *jobs* whose next check is due; True if any ran.

    Only *app_name*'s jobs when it is given. A check that finds the host still there
    writes no audit row and schedules the next one; a check that confirms it gone, or
    that fails, writes one ``hosts.confirm`` row. Two callers never check one job at once.
    A failure here never fails the caller's read.
    """
    moment = time.time() if now is None else now
    due = [
        j
        for j in jobs
        if awaiting_confirmation(j)
        and j.removal_retry_at <= moment
        and (not app_name or j.launched_by == app_name)
    ]
    if not due:
        return False
    busy = getattr(state, "app_hosts_confirming", None)
    if busy is None:
        busy = set()
        state.app_hosts_confirming = busy
    ran = False
    for job in due:
        if job.id in busy:
            continue
        busy.add(job.id)
        row = _Row(_OP_CONFIRM, f"job={job.id} provider={job.provider_id}")
        try:
            updated = await remove_host(state, job, row)
            ran = True
            if awaiting_confirmation(updated):
                continue
            row.outcome = "allowed"
            await asyncio.to_thread(_audit, job.launched_by, row, source)
        except (AppHostRefused, AppHostFailed):
            ran = True
            await asyncio.to_thread(_audit, job.launched_by, row, source)
        except Exception as exc:  # noqa: BLE001 - a check never fails the caller's read
            ran = True
            row.outcome, row.error = "failure", type(exc).__name__
            await asyncio.to_thread(_audit, job.launched_by, row, source)
        finally:
            busy.discard(job.id)
    return ran


async def next_check_at(state: Any) -> float:
    """The earliest time an accepted removal is due a check, or 0 when none waits."""
    hc = _hc()
    store = await hc._astore(state)
    jobs = await asyncio.to_thread(store.list)
    due = [j.removal_retry_at for j in jobs if j.launched_by and awaiting_confirmation(j)]
    return min(due) if due else 0.0


def _sweep_due(job: Any, moment: float) -> bool:
    """Whether the sweep removes *job* now: an app's host past its lifetime, or one asked
    to go that the lane has not confirmed, and not inside a failure's backoff. A launch
    that ended leaving nothing is retired only :data:`FAILED_HOST_RETENTION_SECS` after it
    ended, so the app can still read why it failed."""
    if not job.launched_by or job.removed_at:
        return False
    if job.terminal and is_gone(job) and not job.removal_requested_at:
        return job.updated_at + FAILED_HOST_RETENTION_SECS <= moment
    expired = bool(job.expires_at) and job.expires_at <= moment
    # Only an ask to remove the host: the owner's cancel (``cancel_requested``, a
    # ``cancelled`` launch) may stop only a sign-in retry while the host stays, so a host
    # it leaves goes at the end of its lifetime.
    if not (expired or job.removal_requested_at):
        return False
    return job.removal_retry_at <= moment


async def expire_hosts(state: Any, *, now: Optional[float] = None) -> list[str]:
    """Remove every app host that is due (:func:`_sweep_due`); return those now gone.

    The lifetime holds whether or not the app is still installed, enabled or granted, so
    nothing here reads the grant. A failed removal is retried on a later pass after its
    backoff. Each attempt writes one ``hosts.expire`` row.
    """
    from kiro_crew.apps.hosts_attach import ask_for_gone_apps, detaching, work_runs
    from kiro_crew.cloud.attach_engine import is_attached

    moment = time.time() if now is None else now
    try:
        await ask_for_gone_apps(state, moment)
    except Exception:  # noqa: BLE001 - tried again on the next pass; the rest is swept
        logger.warning("Could not ask for the machines of removed apps", exc_info=True)
    hc = _hc()
    store = await hc._astore(state)
    jobs = await asyncio.to_thread(store.list)
    done: list[str] = []
    pending = [j for j in jobs if awaiting_confirmation(j)]
    if await confirm_due(state, pending, now=moment, source=SWEEP_SOURCE):
        done = [j.id for j in await asyncio.to_thread(store.list) if j.removed_at]
        done = [jid for jid in done if jid in {j.id for j in pending}]
    for job in jobs:
        if job.launched_by and job.removed_at:
            # Confirmed gone: the record stays readable for a day, then goes, so the
            # store does not grow with every host an app ever had.
            if job.removed_at + FAILED_HOST_RETENTION_SECS <= moment:
                try:
                    await asyncio.to_thread(store.delete, job.id)
                except OSError as exc:
                    # Tried again on the next pass; the hosts after it are still swept.
                    logger.warning("Could not retire app host record %s: %s", job.id, exc)
            continue
        if awaiting_confirmation(job) or not _sweep_due(job, moment):
            continue
        if job.id in detaching(state):
            # The owner's own detach of this host runs now.
            continue
        if is_attached(job) and work_runs(state, job.id):
            # Its detach would wait for that, and the hosts after it with it.
            continue
        row = _Row(_OP_EXPIRE, f"job={job.id} provider={job.provider_id}")
        try:
            updated, _facts = await remove_host_facts(state, job, row, tell=True)
            row.outcome = "allowed"
            if updated.removed_at:
                done.append(job.id)
        except (AppHostRefused, AppHostFailed):
            pass
        except Exception as exc:  # noqa: BLE001 - one host's failure must not stop the rest
            row.outcome, row.error = "failure", type(exc).__name__
        finally:
            await asyncio.to_thread(_audit, job.launched_by, row, SWEEP_SOURCE)
    return done


__all__ = [
    "ATTACH_ONLY",
    "HOSTS_UNAVAILABLE",
    "HOST_FAILED",
    "HOST_LIMIT_REACHED",
    "forget_allowed_at",
    "may_remain",
    "CONFIRM_CHECK_DELAYS_SECS",
    "CONFIRM_CHECK_LATER_SECS",
    "awaiting_confirmation",
    "confirm_check_delay",
    "confirm_due",
    "next_check_at",
    "FAILED_HOST_RETENTION_SECS",
    "provider_view",
    "REMOVAL_BACKOFF_MAX_SECS",
    "REMOVAL_BACKOFF_SECS",
    "REMOVAL_CONFIRM_GRACE_SECS",
    "TEARDOWN_UNCONFIRMED",
    "NO_STACK_ID",
    "deletes_by_id",
    "removal_backoff_secs",
    "INVALID_ARGUMENT",
    "LAUNCH_ALREADY_RUNNING",
    "LAUNCH_RECORD_UNREADABLE",
    "LIMITS_UNREADABLE",
    "LIFETIME_TOO_LONG",
    "MAX_LABEL_CHARS",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "PERMISSION",
    "SIZE_NOT_ALLOWED",
    "SIZE_NOT_ON_LANE",
    "SWEEP_SOURCE",
    "UNKNOWN_HOST",
    "UNKNOWN_PROFILE",
    "UNKNOWN_PROVIDER",
    "AppHostFailed",
    "AppHostRefused",
    "AppHostsSDK",
    "expire_hosts",
    "grant_refusal",
    "note_owner_removal",
    "tearing_down",
    "host_view",
    "lane_row",
    "lane_sizes",
    "is_gone",
    "is_live",
    "offered_lanes",
    "runs_here",
    "remove_host",
]
