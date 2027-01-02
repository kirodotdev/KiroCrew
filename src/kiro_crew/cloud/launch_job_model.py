"""The launch job's state model: what :mod:`cloud.launch_job` persists for each launch.

The status and step-state constants, :class:`SigninPrompt`, :class:`LaunchStep`,
:func:`default_steps` and :class:`LaunchJob` with its JSON form (``to_dict`` /
``from_dict``), the readers that keep a stored field to its shape, and :func:`new_tag`.
:mod:`cloud.launch_job` imports every name here, and callers keep using that path.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from kiro_crew.cloud import launch_api_key
from kiro_crew.cloud.login_target import KiroLoginTarget, LoginTargetError
from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

# ── Status + step-state constants ────────────────────────────────────────────
# Job status.
PENDING = "pending"
RUNNING = "running"
AWAITING_SIGNIN = "awaiting_signin"  # blocked on the human approving a device code
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
TERMINAL: frozenset = frozenset({DONE, FAILED, CANCELLED})

# Per-step state.
STEP_PENDING = "pending"
STEP_ACTIVE = "active"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"

# The ordered steps a launch moves through. Kept small and user-facing; the
# provision step blocks until the box is healthy (the CloudFormation
# WaitCondition gates on the on-box install), so "create + install" is one step.
STEP_PREFLIGHT = "preflight"
STEP_PROVISION = "provision"
STEP_SIGNIN = "signin"
STEP_CONNECT = "connect"
STEP_IMPORT = "memory_import"

_STEP_LABELS: tuple = (
    (STEP_PREFLIGHT, "Check your AWS setup"),
    (STEP_PROVISION, "Create the instance and install Kiro Crew"),
    (STEP_SIGNIN, "Sign in to Kiro"),
    (STEP_CONNECT, "Connect"),
)


def new_tag() -> str:
    """A fresh discovery tag for one launch: ``kc-`` and 16 hex digits.

    Two gateways in one account and Region that draw the same tag at the same moment would
    share one stack, and one launch's rollback would delete the other's host. 64 random bits
    keep that from happening, and every name built from the tag stays inside its limit.
    """
    return f"kc-{secrets.token_hex(8)}"


#: A commit id as ``app_pod_tips`` keeps it.
_COMMIT_ID_RE = re.compile(r"[0-9a-f]{40}\Z")


#: Prefix of ``job.error`` when the persisted identity target could not be read.
#:
#: The substituted target is the DEFAULT (Builder ID), so anything that resumes
#: such a job would sign the crew in as the wrong identity and overwrite the
#: original bytes on the next save. The route that could do that
#: (:func:`~kiro_crew.dashboard.handlers_cloud.api_cloud_launch_signin_restart`)
#: refuses on this marker rather than on the bare ``FAILED`` status, because
#: FAILED is an ordinary outcome the restart is allowed to act on.
UNREADABLE_TARGET_ERROR = "persisted Kiro identity target is unreadable"


# ── State model ──────────────────────────────────────────────────────────────
@dataclass
class SigninPrompt:
    """The device-code sign-in the user must approve, exposed as state (not stdout)."""

    url: str = ""
    code: str = ""
    ports: list = field(default_factory=list)
    # When the code was first shown, as a Unix time; 0 for a prompt saved before it existed.
    shown_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "code": self.code,
            "ports": list(self.ports),
            "shown_at": self.shown_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SigninPrompt":
        raw_ports = d.get("ports") or []
        ports = [int(p) for p in raw_ports if str(p).isdigit()]
        return cls(
            url=str(d.get("url", "")),
            code=str(d.get("code", "")),
            ports=ports,
            shown_at=_time_field(d.get("shown_at")),
        )


@dataclass
class LaunchStep:
    """One user-visible step in the launch."""

    key: str
    label: str
    state: str = STEP_PENDING
    detail: str = ""

    def to_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "state": self.state, "detail": self.detail}

    @classmethod
    def from_dict(cls, d: dict) -> "LaunchStep":
        return cls(
            key=str(d.get("key", "")),
            label=str(d.get("label", "")),
            state=str(d.get("state", STEP_PENDING)),
            detail=str(d.get("detail", "")),
        )


def default_steps(step_labels: Optional[Mapping[str, str]] = None) -> list:
    """The four fixed steps, with a provisioner's label overrides applied.

    The KEYS are the orchestration contract (``run_launch`` and the two rollback
    paths branch on them), so a provisioner may rename a step but not add or
    drop one. An override for an unknown key is ignored rather than raised: the
    descriptor is edition-supplied and a typo there must not make every launch
    fail before its first step.
    """
    labels = dict(step_labels or {})
    return [LaunchStep(key=k, label=labels.get(k) or lbl) for k, lbl in _STEP_LABELS]


@dataclass
class LaunchJob:
    """A single cloud-launch job. Persisted verbatim; the on-disk copy is truth."""

    id: str
    profile: str
    region: str
    size_key: str
    tag: str = ""
    status: str = PENDING
    steps: list = field(default_factory=default_steps)
    instance_id: str = ""
    signin: Optional[SigninPrompt] = None
    signin_detected: bool = False
    error: str = ""
    # The failure's raw provider text (AWS's own words, ARNs included), whole,
    # when ``error`` is its plain sentence; the dashboard folds it under that.
    error_detail: str = ""
    # The first denied action of a failed launch that attaching the launcher policy
    # grants (``iam.grantable_action`` on each of ``AWSError.denials``), which may not be
    # the one ``error`` names. Passed over: an action or resource that policy does not
    # cover, and a refusal by a Deny statement or a limit above the user or role (an
    # organization's policy, a boundary), which no grant lifts. "" when none is left.
    missing_action: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # Which remote-instance provisioner drives this job (the CPP
    # ``remote_provisioners`` seam). A job file written before the seam existed
    # carries no key and loads as the built-in, which is what it was.
    provider_id: str = BUILTIN_PROVISIONER_ID
    # The Kiro identity the crew must sign in as. Persisted with the job so a
    # gateway restart while the device code is pending resumes the SAME sign-in
    # rather than a Builder ID one; a job file written before the field existed
    # loads as the default target, which is what it was. Never a credential.
    login_target: KiroLoginTarget = field(default_factory=KiroLoginTarget)
    #: True when :meth:`from_dict` could NOT parse the stored identity and
    #: substituted the default. Parse state, so it is deliberately NOT persisted
    #: by :meth:`to_dict`: what is on disk is the identity bytes, and whether they
    #: read is answered by reading them. Kept off ``error`` because the retry
    #: worker clears that field as routine state, which would drop the guard.
    target_unreadable: bool = False
    # Explicit EC2 subnet (the VPC follows from it); empty = network auto-discovery.
    subnet_id: str = ""
    # The owner chose to launch without the Kiro sign-in (at create time, or with
    # Skip on the sign-in step). A crew on another harness works without one, so
    # this is a choice, not a failure: the step reads skipped, and the crew is not
    # badged "Needs sign-in". Persisted so the choice survives a restart.
    signin_skipped: bool = False
    # A custom EC2 instance type the built-in lane launches instead of the
    # ``size_key`` tier; empty = the tier.
    instance_type: str = ""
    # A failed provision's rollback found no resource for the tag and its delete
    # confirmed: the launch left no stack or task behind, so the dashboard offers
    # Launch itself as the retry with the same settings.
    never_created: bool = False
    # A failed provision's rollback confirmed its delete (the resource was removed,
    # or was never created): this launch left nothing running.
    rolled_back: bool = False
    # The last lines the machine printed before it was removed, scrubbed and cut
    # (``launch_failure_log``); shown on the failed launch card.
    failure_log: str = ""
    # A cancel or a sign-in skip a route accepted for this job's worker. Kept on the
    # file (LaunchJobStore.keep_request) so a restart before the worker acts on it
    # does not drop it: run_launch acts on it first.
    cancel_requested: bool = False
    skip_requested: bool = False
    # The app whose ``ctx.hosts`` started this launch (``apps/hosts_sdk.py``); "" for
    # the owner's own launch, and for a job file written before the field existed. The
    # app may list and remove only a job that names it.
    launched_by: str = ""
    # Which install of ``launched_by`` launched it (``hosts_attach.current_install``), so a
    # later install under the same name does not get the host; "" when that could not be
    # read, for the owner's own launch and for a job file written before the field existed.
    app_install: str = ""
    # The app's own name for the host (one line, ``hosts_sdk.MAX_LABEL_CHARS``); "" for none.
    label: str = ""
    # When an app's host is removed by the lifetime sweep, as a Unix time; 0 for none.
    expires_at: float = 0.0
    # The launch provably created nothing: its create call never ran (an earlier step
    # failed) or was itself refused. Such a record is not live and is removed without
    # asking the lane (``hosts_sdk.is_gone``). Set by ``run_launch`` only.
    created_nothing: bool = False
    # The engine checks a fresh name before creating anything (``on_tag_checked``).
    # Until then a restart resumes nothing by that name: it may be another launch's.
    # False on an older record and on lanes without a name check.
    tag_unchecked: bool = False
    # The id of the stack this launch created (the built-in EC2 lane), written to disk as
    # soon as the create call returns; "" before then, on other lanes, and when the
    # lookup failed. A delete by id never reaches a stack rebuilt under the same name.
    stack_id: str = ""
    # One sentence naming the uploaded source archive a cleanup could not delete; "" for
    # none. The owner's Remote Crew panel shows it once.
    source_left: str = ""
    # When the lane confirmed the app's host is gone, as a Unix time; 0 while it stands.
    removed_at: float = 0.0
    # When the app's host was first asked to go, as a Unix time; 0 when it was not. Set
    # before the lane confirms: the lifetime sweep retries such a host until it does.
    removal_requested_at: float = 0.0
    # How many removals of the app's host failed in a row, and the earliest time the sweep
    # tries the next one (a bounded backoff, ``hosts_sdk.removal_backoff_secs``).
    removal_failures: int = 0
    removal_retry_at: float = 0.0
    # The pods the app started on this host through ``ctx.hosts.pod`` (their names); the
    # app may act only on a pod named here (``apps/host_pods_sdk.py``).
    app_pods: list = field(default_factory=list)
    # How the sign-in step signs the host in (``launch_api_key.SIGNIN_MODES``): the device
    # code, or this computer's saved Kiro API key. A job file without it is device code.
    signin_mode: str = launch_api_key.SIGNIN_DEVICE_CODE
    # The host saved the pods' key the ``api_key`` sign-in carried and set its
    # ``pods.sign_in`` to ``api_key`` (``cloud/pod_key_seam.py``). It does not say a pod
    # is signed in: a pod built from older code than the host's can still boot signed
    # out. Never the key itself.
    pod_key_sent: bool = False
    # Why the last removal failed: one line, and the whole text, both redacted; "" once
    # the lane confirms the host gone (``hosts_sdk._mark_failed`` / ``_mark_removed``).
    removal_error: str = ""
    removal_error_detail: str = ""
    # How many confirmation checks a removal the lane accepted but has not yet confirmed
    # has had; 0 when none is waiting. While it is above 0, ``removal_retry_at`` is when
    # the next check is due (``hosts_sdk.confirm_check_delay``).
    removal_checks: int = 0
    # When the lane accepted the removal now being checked, as a Unix time; 0 when none is.
    removal_accepted_at: float = 0.0
    #: The commits the gateway shipped to this host for ``ctx.hosts.pod``, newest last
    #: (``apps/host_pods_sdk.py``). A hint only: each is checked on the host before an
    #: ``up`` leaves it out of a bundle.
    app_pod_tips: list = field(default_factory=list)
    #: An attached host's facts (``cloud/attach_engine.py``): its port, when and for which
    #: app the owner attached it, the remote user, and the last preflight. ``{}`` otherwise.
    attach: dict = field(default_factory=dict)
    #: What a lane writes down for itself while it provisions, so a launch interrupted by a
    #: gateway restart resumes from what is already done (``LaneState``). Plain scalars
    #: only; ``{}`` for a lane that keeps nothing.
    lane_state: dict = field(default_factory=dict)

    # This authorization and the engine's fresh-instance handle live only for this
    # creation worker. Persist the step, never account metadata or a replayable intent.
    memory_selection: tuple[str, str] | None = field(default=None, repr=False)

    @property
    def import_step(self) -> LaunchStep | None:
        return next((step for step in self.steps if step.key == STEP_IMPORT), None)

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def may_delete_unattended(self) -> bool:
        """Whether a delete nobody clicked (a rollback, a lifetime end, an app's remove) may
        run for this job. An app's host on the built-in EC2 lane needs the id of the stack
        its launch created: the only reference that never reaches a stack rebuilt under
        the same name. Without one it is left to the owner."""
        return (
            not self.launched_by
            or self.provider_id != BUILTIN_PROVISIONER_ID
            or bool(self.stack_id)
        )

    @property
    def left_nothing(self) -> bool:
        """A failed launch that left no machine and no crew, so its record can go.

        It never got an instance and never registered, and either provisioning
        never started or its rollback confirmed the delete. Any other failed
        record stays: it may name a machine that still bills, or a crew whose row
        reads as a cloud crew only because the record is there.
        """
        if self.status != FAILED or self.instance_id:
            return False
        try:
            connect = self.step(STEP_CONNECT).state
            provision = self.step(STEP_PROVISION).state
        except KeyError:
            # A record without these steps cannot show it left nothing: keep it.
            return False
        if connect == STEP_DONE:
            return False
        return self.rolled_back or self.created_nothing or provision in (STEP_PENDING, STEP_SKIPPED)

    def step(self, key: str) -> LaunchStep:
        for s in self.steps:
            if s.key == key:
                return s
        raise KeyError(f"no step {key!r}")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "provider_id": self.provider_id,
            "profile": self.profile,
            "region": self.region,
            "size_key": self.size_key,
            "tag": self.tag,
            "status": self.status,
            "steps": [s.to_dict() for s in self.steps],
            "instance_id": self.instance_id,
            "signin": self.signin.to_dict() if self.signin else None,
            "signin_detected": self.signin_detected,
            "error": self.error,
            "error_detail": self.error_detail,
            "missing_action": self.missing_action,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "login_target": self.login_target.to_dict(),
            "subnet_id": self.subnet_id,
            "signin_skipped": self.signin_skipped,
            "instance_type": self.instance_type,
            "never_created": self.never_created,
            "rolled_back": self.rolled_back,
            "failure_log": self.failure_log,
            "left_nothing": self.left_nothing,
            "cancel_requested": self.cancel_requested,
            "skip_requested": self.skip_requested,
            "launched_by": self.launched_by,
            "app_install": self.app_install,
            "created_nothing": self.created_nothing,
            "tag_unchecked": self.tag_unchecked,
            "stack_id": self.stack_id,
            "source_left": self.source_left,
            "label": self.label,
            "expires_at": self.expires_at,
            "removed_at": self.removed_at,
            "removal_requested_at": self.removal_requested_at,
            "removal_failures": self.removal_failures,
            "removal_retry_at": self.removal_retry_at,
            "app_pods": list(self.app_pods),
            "signin_mode": self.signin_mode,
            "pod_key_sent": self.pod_key_sent,
            "removal_error": self.removal_error,
            "removal_error_detail": self.removal_error_detail,
            "removal_checks": self.removal_checks,
            "removal_accepted_at": self.removal_accepted_at,
            "app_pod_tips": list(self.app_pod_tips),
            "attach": dict(self.attach),
            "lane_state": dict(self.lane_state),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "LaunchJob":
        steps_raw = d.get("steps")
        steps = (
            [LaunchStep.from_dict(s) for s in steps_raw]
            if isinstance(steps_raw, list) and steps_raw
            else default_steps()
        )
        target_unreadable = False
        signin_raw = d.get("signin")
        signin = SigninPrompt.from_dict(signin_raw) if isinstance(signin_raw, dict) else None
        status = str(d.get("status", PENDING))
        error = str(d.get("error", ""))
        try:
            login_target = KiroLoginTarget.from_dict(d.get("login_target"))
        except LoginTargetError as exc:
            # The job named an identity this release cannot read. Resuming
            # it would sign the crew in as the default identity instead -- the
            # silent downgrade the target exists to prevent -- so the job fails
            # here, visibly, and a terminal job is never resumed.
            login_target = KiroLoginTarget()
            status = FAILED
            error = f"{UNREADABLE_TARGET_ERROR}: {exc}"
            target_unreadable = True
        return cls(
            id=str(d.get("id", "")),
            profile=str(d.get("profile", "")),
            region=str(d.get("region", "")),
            size_key=str(d.get("size_key", "")),
            tag=str(d.get("tag", "")),
            status=status,
            steps=steps,
            instance_id=str(d.get("instance_id", "")),
            signin=signin,
            signin_detected=bool(d.get("signin_detected", False)),
            error=error,
            error_detail=str(d.get("error_detail") or ""),
            missing_action=str(d.get("missing_action") or ""),
            created_at=float(d.get("created_at", time.time())),
            updated_at=float(d.get("updated_at", time.time())),
            provider_id=str(d.get("provider_id") or BUILTIN_PROVISIONER_ID),
            login_target=login_target,
            target_unreadable=target_unreadable,
            subnet_id=str(d.get("subnet_id") or ""),
            signin_skipped=bool(d.get("signin_skipped", False)),
            instance_type=str(d.get("instance_type") or ""),
            never_created=bool(d.get("never_created", False)),
            rolled_back=bool(d.get("rolled_back", False)),
            failure_log=str(d.get("failure_log") or ""),
            cancel_requested=bool(d.get("cancel_requested", False)),
            skip_requested=bool(d.get("skip_requested", False)),
            launched_by=str(d.get("launched_by") or ""),
            app_install=str(d.get("app_install") or ""),
            created_nothing=d.get("created_nothing") is True,
            tag_unchecked=d.get("tag_unchecked") is True,
            stack_id=str(d.get("stack_id") or ""),
            source_left=str(d.get("source_left") or ""),
            label=str(d.get("label") or ""),
            expires_at=_time_field(d.get("expires_at")),
            removed_at=_time_field(d.get("removed_at")),
            removal_requested_at=_time_field(d.get("removal_requested_at")),
            removal_failures=_count_field(d.get("removal_failures")),
            removal_retry_at=_time_field(d.get("removal_retry_at")),
            app_pods=_names_field(d.get("app_pods")),
            signin_mode=_signin_mode(d.get("signin_mode")),
            pod_key_sent=d.get("pod_key_sent") is True,
            removal_error=str(d.get("removal_error") or ""),
            removal_error_detail=str(d.get("removal_error_detail") or ""),
            removal_checks=_count_field(d.get("removal_checks")),
            removal_accepted_at=_time_field(d.get("removal_accepted_at")),
            app_pod_tips=_commits_field(d.get("app_pod_tips")),
            attach=_attach_field(d),
            lane_state=_scalars_field(d.get("lane_state")),
        )


#: The lane state key whose sentence the provision step shows below the machine's id once
#: provisioning is done (``LaneState.note``).
LANE_NOTE = "note"


def _attach_field(d: Mapping[str, Any]) -> dict:
    """A stored ``attach``; an attached host's record without one is unreadable (ValueError):
    its ownership facts are gone, so it must not count as a host that has none."""
    value = d.get("attach")
    if isinstance(value, dict):
        return dict(value)
    from kiro_crew.cloud.attach_engine import ATTACH_PROVISIONER_ID

    if d.get("provider_id") == ATTACH_PROVISIONER_ID:
        raise ValueError("an attached host's record has no attach facts")
    return {}


def _scalars_field(value: object) -> dict:
    """A stored lane state: string keys with plain scalar values; ``{}`` for anything else."""
    if not isinstance(value, dict):
        return {}
    return {
        str(k): v
        for k, v in value.items()
        if isinstance(v, (str, int, float, bool)) and not isinstance(k, bool)
    }


class LaneState:
    """A lane's durable notes for one launch, handed to its engine by the launch job.

    ``provision`` and ``resume_provision`` take it as the optional keyword ``lane_state``.
    :meth:`put` writes the job to disk before it returns, so what a lane put down before a
    gateway restart is what its ``resume_provision`` reads after it: the lane can record
    "this machine is proven mine" before it destroys the means of proving it again.
    """

    def __init__(self, job: "LaunchJob", save: Callable[[], None]) -> None:
        self._job = job
        self._save = save

    def get(self, key: str, default: Any = None) -> Any:
        return self._job.lane_state.get(key, default)

    def put(self, **values: Any) -> None:
        """Record *values* (str, int, float or bool each) and save the job."""
        bad = [k for k, v in values.items() if not isinstance(v, (str, int, float, bool))]
        if bad:
            raise TypeError(f"lane state takes plain values only: {sorted(bad)}")
        self._job.lane_state.update(values)
        self._save()

    def note(self, text: str) -> None:
        """A sentence for the provision step once it is done (``LANE_NOTE``)."""
        self.put(**{LANE_NOTE: text})


def _commits_field(value: object) -> list:
    """A stored list of commit ids, keeping only 40 lowercase hex; ``[]`` for anything else."""
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and _COMMIT_ID_RE.match(v)]


def _names_field(value: object) -> list:
    """A stored list of pod names, keeping only strings; ``[]`` for anything else."""
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and v]


def _signin_mode(value: object) -> str:
    """A stored sign-in mode; an absent or unknown one is the device code."""
    if isinstance(value, str) and value in launch_api_key.SIGNIN_MODES:
        return value
    return launch_api_key.SIGNIN_DEVICE_CODE


def _time_field(value: object) -> float:
    """A stored Unix time, or 0 for an absent or unreadable one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if value > 0 else 0.0


def _count_field(value: object) -> int:
    """A stored count, or 0 for an absent or unreadable one."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0
