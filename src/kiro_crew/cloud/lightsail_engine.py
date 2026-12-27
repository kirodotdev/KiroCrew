"""The ``aws_lightsail`` lane: one Amazon Lightsail Linux instance per app host.

Lightsail opens ports 22 and 80 on a new instance and refuses to change them while it is
``pending``; the engine closes every port as soon as it may (about 10 to 40 seconds after the
create on a real machine) and the user data's first lines stop and mask the ssh service, so
nothing listens on 22 meanwhile. From then on the instance has no open port. Its Systems
Manager agent registers through a one-time hybrid activation, and from then on it is a
managed node (``mi-...``) that core's pod transport reaches with Run Command and Session
Manager, the same code the EC2 lane uses (``cloud/ec2_pod_transport.py``). The lane makes pod
hosts for apps (``ctx.hosts``); it runs no gateway of its own, so an owner's own launch is
refused at preflight.

``provision`` runs these phases, each with its own deadline, reports each through
``on_progress`` and writes down what is done in the launch's ``lane_state``, so a gateway
restart resumes where it stopped:

1. ``activation``: one activation, registration limit 1, expiring in an hour;
2. ``create``: the instance, its user data handed over by file (``lightsail_userdata``);
3. ``close ports``: every firewall rule replaced with none, tried about every 2 seconds
   and read back until none is left; the instance's ARN is written down after the first
   try, so a rollback deletes only that instance;
4. ``running``, then ``online``: the node that registered through this activation;
5. ``identity``: the node's own row names this launch's activation, the activation
   registered exactly one node, and the node's EC2 instance id (read on the node from the
   metadata service) is the one the instance's support code names, which only a principal
   allowed to read the account's Lightsail inventory can see. The proven node is written
   down BEFORE the activation is deleted;
6. ``install``: one Run Command that starts the install once and waits for it. A gateway
   that runs from a checkout ships its own source, as the EC2 lane does.

A refused instance create counts as ``created_nothing`` only when the name is absent and
its activation was removed. A fresh launch checks that its name is free before creating
an activation; an occupied name is never passed to rollback.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager, suppress
from datetime import datetime
from typing import Any, Callable, Iterator, Optional, TypeVar

from kiro_crew.cloud import (
    iam_lightsail,
    lightsail,
    lightsail_install,
    lightsail_sizes,
    lightsail_userdata,
)
from kiro_crew.cloud import source as source_mod
from kiro_crew.cloud import (
    ssm,
    ssm_hybrid,
)
from kiro_crew.cloud.aws import AWSError, service_error_code
from kiro_crew.cloud.ec2_pod_transport import Ec2PodTransport

logger = logging.getLogger(__name__)


#: Refusal and failure codes; each leads the one-line error it belongs to.
OWNER_LAUNCH_REFUSED = "lightsail_apps_only"
NOT_OFFERED_HERE = "lightsail_not_offered"
NODE_ROLE_MISSING = "node_role_missing"
NODE_ROLE_MISMATCH = "node_role_mismatch"
SIZE_NOT_OFFERED = "size_not_offered"
HOST_IDENTITY_MISMATCH = "host_identity_mismatch"
INSTALL_FAILED = "host_install_failed"
PHASE_TIMED_OUT = "phase_timed_out"
NODE_GONE = "host_node_gone"
CLEANUP_FAILED = "host_cleanup_failed"
ACCOUNT_CHANGED = "host_account_changed"
ADD_ONS_KEPT = "host_add_ons_kept"
PLUGIN_MISSING = "session_manager_plugin_missing"

#: Phase deadlines, in seconds.
PORTS_SECS = 120
RUNNING_SECS = 300
ONLINE_SECS = 600
INSTALL_SECS = 1500
TEARDOWN_SECS = 180
#: Seconds slept between tries of the port close: the window it bounds is a security one.
#: Each refused call takes about a second, so a try lands about every 2 seconds.
PORTS_POLL_SECS = 1
#: What the provision step shows once the ports are closed.
PORTS_NOTE = (
    "Lightsail kept ports 22 and 80 open for {secs} s after creating the host, until it let "
    "them be closed."
)
#: Seconds between reads while waiting.
POLL_SECS = 5
ONLINE_POLL_SECS = 10
#: How long the activation stays usable.
ACTIVATION_MINUTES = 60
#: How far an instance's own ``createdAt`` may sit from the start of this launch's create
#: (the create call's timeout plus clock skew) and still be the instance that create made.
CREATE_SLACK_SECS = 300
#: How long after the start of a create whose answer was lost the instance is looked for.
CREATE_SETTLE_SECS = 120
#: The Lightsail service errors that mean the create call was refused, not accepted.
_CREATE_REFUSED = frozenset(
    {
        "AccessDeniedException",
        "InvalidInputException",
        "UnauthenticatedException",
        "AccountSetupInProgressException",
        "RegionSetupInProgressException",
    }
)

Call = Callable[..., Any]
_E = TypeVar("_E", bound=BaseException)


def _created_nothing(exc: _E) -> _E:
    """Mark *exc*: this launch created nothing in the cloud (``LaunchJob.created_nothing``)."""
    try:
        setattr(exc, "created_nothing", True)
    except (AttributeError, TypeError):  # pragma: no cover - an exception without a dict
        pass
    return exc


def _created_at(instance: dict[str, Any]) -> Optional[float]:
    """The instance's ``createdAt`` in epoch seconds (the CLI prints a number or ISO 8601)."""
    value = instance.get("createdAt")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _made_by_create(instance: dict[str, Any], started: Any) -> bool:
    """Whether *instance* was created by the create that started at *started* (wall clock)."""
    created = _created_at(instance)
    if not isinstance(started, (int, float)) or not started or created is None:
        return False
    return started - CREATE_SLACK_SECS <= created <= started + CREATE_SLACK_SECS


def _launch_made(instance: dict[str, Any], name: str) -> bool:
    """Whether *instance* carries the tag this launch's create set: its own random tag,
    which is also the instance's name. One made by anyone else under the name lacks it."""
    return lightsail.carries_tag(instance, iam_lightsail.LAUNCH_TAG_KEY, name)


def _arn_account(arn: str) -> str:
    """The account id an ARN names (``arn:aws:lightsail:<region>:<account>:...``)."""
    parts = str(arn or "").split(":")
    return parts[4] if len(parts) > 5 else ""


def _in_transition(exc: AWSError) -> bool:
    """Whether Lightsail refused a port change because the instance is still changing state."""
    return "in transition" in (exc.stderr or str(exc))


class _Notes:
    """An in-memory ``LaneState`` for an engine called without one (the CLI, a test)."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def put(self, **values: Any) -> None:
        self.values.update(values)

    def note(self, text: str) -> None:
        self.values["note"] = text


def _failure(code: str, text: str, *, nothing: bool = False) -> AWSError:
    exc = AWSError(f"{code}: {text}", action=code, summary=f"{code}: {text}")
    return _created_nothing(exc) if nothing else exc


@contextmanager
def _staging() -> Iterator[str]:
    """A directory every agent sandbox masks, for the user data file; removed on exit."""
    from kiro_crew.deploy.transfer_staging import pinned_staging

    with pinned_staging("kirocrew-lightsail-") as (path, _fd):
        yield str(path)


class LightsailPodTransport(Ec2PodTransport):
    """Run Command and Session Manager to a Lightsail host's managed node.

    The EC2 lane's transport, unchanged, plus how long a pod's ``status`` answer may be
    reused (``apps/host_pods_status_cache.py``): every Run Command on a hybrid node is
    billed, so an app page polling a pod costs one call per period instead of one per poll.
    """

    #: While the host's job runs (building, fetching), so progress still moves.
    BUSY_KEEP_SECS = 30.0
    #: Once the pod is up, or its job ended.
    STEADY_KEEP_SECS = 600.0

    def status_cache_secs(self, answer: dict[str, Any]) -> float:
        phase = str(answer.get("phase") or "")
        if answer.get("job_running") is True or phase not in ("", "up", "failed"):
            return self.BUSY_KEEP_SECS
        return self.STEADY_KEEP_SECS


class LightsailLaunchEngine:
    """The five-method ``LaunchEngine`` for Lightsail hosts, plus the pod transport."""

    def __init__(
        self,
        *,
        call: Optional[Call] = None,
        run: Optional[Callable[..., Any]] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        resolve_ref: Optional[Callable[[], str]] = None,
        staging: Callable[[], Any] = _staging,
        ship_source: Optional[Callable[[], bool]] = None,
        upload: Optional[Callable[..., tuple[str, str]]] = None,
        delete: Optional[Callable[..., Any]] = None,
        plugin_ready: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._call = call
        self._run = run
        self._sleep = sleep
        self._clock = clock
        self._wall_clock = wall_clock
        self._resolve_ref = resolve_ref
        self._staging = staging
        self._ship_source = ship_source or (lambda: source_mod.find_repo_root() is not None)
        self._upload = upload or source_mod.upload_source
        self._delete = delete or source_mod.delete_source
        self._plugin_ready = plugin_ready or ssm.session_manager_plugin_installed

    # ── seams ──

    def _aws(self) -> Call:
        if self._call is not None:
            return self._call
        from kiro_crew.cloud import aws

        return aws.checked_json

    def _command(
        self, node: str, script: str, profile: str, region: str, wait: int, **kw: Any
    ) -> Any:
        runner = self._run or ssm.run_command
        return runner(
            node, script, profile, region, total_wait=wait, poll_secs=max(1.0, POLL_SECS), **kw
        )

    def _wait(self, what: str, secs: int, poll: int, probe: Callable[[], Any]) -> Any:
        deadline = self._clock() + secs
        while True:
            got = probe()
            if got:
                return got
            if self._clock() >= deadline:
                raise _failure(PHASE_TIMED_OUT, f"{what} did not happen within {secs} seconds")
            self._sleep(poll)

    # ── preflight ──

    def preflight(self, profile: str, region: str, *, launched_by: str = "") -> None:
        if not launched_by:
            raise _failure(
                OWNER_LAUNCH_REFUSED,
                "this lane makes pod hosts for apps; launch it from an app",
                nothing=True,
            )
        if not self._plugin_ready():
            # Every pod forward to the host needs it: a host this gateway cannot open bills.
            text = ssm.session_manager_plugin_unavailable_message("then launch the host again")
            raise _failure(PLUGIN_MISSING, text, nothing=True)
        from kiro_crew.cloud import iam

        reach = iam.reachability_check(profile, region, service_reads=False)
        if not reach.get("reachable"):
            plain = reach.get("note") if reach.get("cause") else ""
            raise _created_nothing(
                AWSError(str(plain or reach.get("detail") or "AWS credentials did not resolve"))
            )
        call = self._aws()
        if not lightsail.available_zones(region, profile=profile, call=call):
            raise _failure(
                NOT_OFFERED_HERE,
                f"Lightsail offers no available zone in {region}; pick another Region",
                nothing=True,
            )
        if not lightsail.blueprint_active(profile=profile, region=region, call=call):
            raise _failure(
                NOT_OFFERED_HERE,
                f"the {lightsail.BLUEPRINT_ID} blueprint is not active in {region}",
                nothing=True,
            )
        self._check_node_role(str(reach.get("account") or ""), profile, region, call)

    def _check_node_role(self, account: str, profile: str, region: str, call: Call) -> None:
        name = iam_lightsail.NODE_ROLE_NAME
        print_cmd = iam_lightsail.print_command(profile, region)
        # The documents name an account: the command reads it through the launch's profile.
        whose = f" (both name account {account})" if account else ""
        fix = (
            f"create the role {name} at the root path (no --path) from `{print_cmd} --part "
            f"node-trust` and its inline policy from `{print_cmd} --part node-policy`{whose}, "
            "then retry"
        )
        try:
            role = call(
                ["iam", "get-role", "--role-name", name], profile, region, action="iam:GetRole"
            )
        except AWSError as exc:
            code = service_error_code(exc.stderr or "")
            if code == "NoSuchEntity":
                raise _failure(NODE_ROLE_MISSING, f"there is no role {name}: {fix}", nothing=True)
            if code == "AccessDenied":
                # The printed policy reads the role at the root path only.
                text = (
                    f"the role {name} could not be read ({exc}); the printed launcher policy "
                    f"reads it at the root path only: {fix}"
                )
                raise _failure(NODE_ROLE_MISMATCH, text, nothing=True)
            raise _created_nothing(exc)
        try:
            names = call(
                ["iam", "list-role-policies", "--role-name", name],
                profile,
                region,
                action="iam:ListRolePolicies",
            )
            attached = call(
                ["iam", "list-attached-role-policies", "--role-name", name],
                profile,
                region,
                action="iam:ListAttachedRolePolicies",
            )
            inline_names = (names or {}).get("PolicyNames") if isinstance(names, dict) else None
            document: Any = None
            if inline_names == [iam_lightsail.NODE_POLICY_NAME]:
                got = call(
                    [
                        "iam",
                        "get-role-policy",
                        "--role-name",
                        name,
                        "--policy-name",
                        iam_lightsail.NODE_POLICY_NAME,
                    ],
                    profile,
                    region,
                    action="iam:GetRolePolicy",
                )
                document = got.get("PolicyDocument") if isinstance(got, dict) else None
        except AWSError as exc:
            raise _created_nothing(exc)
        problems = iam_lightsail.node_role_problems(
            account=account,
            role=(role or {}).get("Role") if isinstance(role, dict) else None,
            inline_names=inline_names,
            inline_document=document,
            attached=(
                (attached or {}).get("AttachedPolicies") if isinstance(attached, dict) else None
            ),
        )
        if problems:
            raise _failure(
                NODE_ROLE_MISMATCH,
                f"the role {name} grants more or other than the printed one ("
                + "; ".join(problems)
                + f"): {fix}",
                nothing=True,
            )

    # ── provision ──

    def provision(
        self,
        *,
        tag: str,
        size_key: str,
        profile: str,
        region: str,
        on_progress: Optional[Callable[[str], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
        lane_state: Any = None,
        on_tag_checked: Optional[Callable[[], None]] = None,
    ) -> str:
        say = on_progress or (lambda _text: None)
        notes = lane_state if lane_state is not None else _Notes()
        call = self._aws()
        name = lightsail.instance_name(tag)
        try:
            bundle = lightsail_sizes.bundle_for(size_key)
        except KeyError:
            raise _failure(
                SIZE_NOT_OFFERED, f"this lane has no bundle for size {size_key!r}", nothing=True
            ) from None
        try:
            if not lightsail.bundle_active(
                bundle.bundle_id, profile=profile, region=region, call=call
            ):
                raise _failure(
                    SIZE_NOT_OFFERED, f"bundle {bundle.bundle_id} is not offered in {region}"
                )
            zones = lightsail.available_zones(region, profile=profile, call=call)
            if not zones:
                raise _failure(NOT_OFFERED_HERE, f"Lightsail offers no available zone in {region}")
            # The account a removal must still reach: a profile re-pointed elsewhere would
            # otherwise read this launch's instance as gone.
            notes.put(account=self._account(profile, region))
        except AWSError as exc:
            raise _created_nothing(exc)
        try:
            if self._exists(name, profile, region):
                raise AWSError(
                    f"The Lightsail instance name {name} is already in use; launch again."
                )
            if on_tag_checked is not None:
                on_tag_checked()
        except Exception as exc:
            setattr(exc, "tag_unverified", True)
            raise _created_nothing(exc)
        if not self._ship_source():
            # A release tag that cannot be confirmed stops the launch before anything exists.
            try:
                notes.put(release_ref=self._ref())
            except Exception as exc:
                raise _created_nothing(exc)
        say("Creating the activation")
        try:
            activation = ssm_hybrid.create_activation(
                role=iam_lightsail.NODE_ROLE_NAME,
                instance_name=name,
                tag=tag,
                expiry_minutes=ACTIVATION_MINUTES,
                profile=profile,
                region=region,
                call=call,
                extra_tags=(iam_lightsail.LANE_TAG,),
            )
        except AWSError as exc:
            # An explicit refusal created nothing; a timeout or a server error may have
            # created the activation, so the rollback still looks for it.
            if self._refused(exc):
                raise _created_nothing(exc) from None
            raise
        notes.put(activation_id=activation.activation_id)
        self._check_cancel(cancelled)
        say(f"Creating the Lightsail host ({bundle.bundle_id})")
        # Written before the create: an instance whose createdAt matches it is this launch's
        # even when the create's answer, and so its ARN, never arrives.
        notes.put(create_started_at=self._wall_clock())
        try:
            self._create(name, zones[0], bundle.bundle_id, activation, tag, profile, region)
        except AWSError as exc:
            # A refused create made nothing unless the instance carries this launch's tag
            # (the CLI's own retry of an accepted create is refused the taken name).
            if self._refused(exc) and not self._holds(name, profile, region):
                self._delete_activation(activation.activation_id, profile, region)
                raise _created_nothing(_scrubbed(exc, activation)) from None
            # The answer may be lost on an accepted create: look for the instance a while,
            # so the rollback deletes it by its ARN.
            with suppress(AWSError):
                self._record_instance(name, notes, profile, region, settle=CREATE_SETTLE_SECS)
            raise _scrubbed(exc, activation) from None
        notes.put(created_wall_at=self._wall_clock())
        self._close_ports(name, notes, profile, region, say)
        return self._finish(name, tag, notes, profile, region, say, cancelled)

    def resume_provision(
        self,
        *,
        tag: str,
        profile: str,
        region: str,
        on_progress: Optional[Callable[[str], None]] = None,
        lane_state: Any = None,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> str:
        """The node of the instance a launch stopped by a gateway restart had created.

        Never creates: the restart may have come before, during or after the create, and a
        second instance for one launch bills twice. No instance means the launch failed and
        its rollback runs. No recorded activation means the launch stopped before its create,
        so an instance under the name is not this launch's: it is refused the same way,
        before its ports are touched or its ARN is written down. A node the launch already
        proved (``lane_state``'s ``node``) is read by its id, never proved again: its
        activation is gone by then.
        """
        say = on_progress or (lambda _text: None)
        notes = lane_state if lane_state is not None else _Notes()
        name = lightsail.instance_name(tag)
        never = AWSError(
            f"Kiro Crew restarted during this setup, and the Lightsail host {name} was "
            "never created."
        )
        instance = self._instance(name, profile, region) if notes.get("activation_id") else None
        if instance is None:
            raise never
        if not notes.get("instance_arn"):
            # A restart between the create and its record: write the ARN down now, so a
            # rollback after this point can still delete the instance this launch made.
            self._record_instance(name, notes, profile, region)
        elif str(instance.get("arn") or "") != notes.get("instance_arn"):
            # Replaced while the gateway was down: neither its ports nor its ARN are ours.
            raise _failure(
                HOST_IDENTITY_MISMATCH, f"The name {name} now belongs to another instance."
            )
        if notes.get("node"):
            acts = self._launch_activations(name, tag, notes.get("activation_id"), profile, region)
            for activation_id in acts:
                self._delete_activation(activation_id, profile, region)
        if not (notes.get("ports_open_secs") or notes.get("ports_closed")):
            self._close_ports(name, notes, profile, region, say)
        return self._finish(name, tag, notes, profile, region, say, cancelled)

    def _create(
        self,
        name: str,
        zone: str,
        bundle_id: str,
        activation: ssm_hybrid.Activation,
        tag: str,
        profile: str,
        region: str,
    ) -> None:
        text = lightsail_userdata.render(
            activation_id=activation.activation_id,
            activation_code=activation.activation_code,
            region=region,
        )
        with self._staging() as folder:
            path = os.path.join(folder, "user-data.sh")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            lightsail.create_instance(
                name=name,
                zone=zone,
                bundle_id=bundle_id,
                user_data_path=path,
                tag=tag,
                profile=profile,
                region=region,
                call=self._aws(),
            )

    def _close_ports(
        self, name: str, notes: Any, profile: str, region: str, say: Callable[[str], None]
    ) -> None:
        """Replace every firewall rule with none as soon as Lightsail lets the call through.

        Lightsail opens ports 22 and 80 on a new instance and refuses to change them while
        it is ``pending``, so the close is tried about every 2 seconds from the accepted
        create (a 1 s sleep after each refused call, which itself takes about a second);
        the seconds the ports stayed open are written down and shown on the step.
        """
        call = self._aws()
        say("Closing the host's public ports")
        started = self._clock()
        created = notes.get("created_wall_at")
        elapsed = 0.0 if created is None else max(0.0, self._wall_clock() - created)
        deadline = started + max(0.0, PORTS_SECS - elapsed)
        while True:
            # The close goes first: the inventory read that records the ARN and checks the
            # rules may take up to the CLI's timeout, and only the accepted close ends the
            # window.
            closed_at: Optional[float] = None
            try:
                lightsail.close_public_ports(name, profile=profile, region=region, call=call)
                closed_at = self._clock()
            except AWSError as exc:
                if not _in_transition(exc):
                    self._record_instance(name, notes, profile, region)
                    raise
            if closed_at is not None or not notes.get("instance_arn"):
                # Lightsail answers once it accepted the change: the rules read back say
                # whether it took effect.
                got = self._record_instance(name, notes, profile, region)
                if closed_at is not None and got is not None and not lightsail.port_infos(got):
                    break
            if self._clock() >= deadline:
                raise _failure(
                    PHASE_TIMED_OUT,
                    "Lightsail did not let the host's public ports be closed in time",
                )
            self._sleep(PORTS_POLL_SECS)
        if created is None:
            # The create may have succeeded just before a crash, or only an old monotonic
            # reading survived. Neither tells how long the ports were open across boots.
            text = "The host's public ports are closed. The time they were open is unknown."
            notes.put(ports_closed=True)
        else:
            ended = self._clock() if closed_at is None else closed_at
            window = max(1, int(round(elapsed + ended - started)))
            text = PORTS_NOTE.format(secs=window)
            notes.put(ports_open_secs=window)
        notes.note(text)
        say(text)

    def _holds(self, name: str, profile: str, region: str) -> bool:
        instance = self._instance(name, profile, region)
        return instance is not None and _launch_made(instance, name)

    def _record_instance(
        self, name: str, notes: Any, profile: str, region: str, *, settle: float = 0
    ) -> Optional[dict[str, Any]]:
        """Read the instance and write down its ARN once: the record that lets a rollback
        before the identity phase delete the instance this launch created.

        Read again for *settle* seconds until it has one. ``None`` when the read failed or
        found none. An instance without this launch's tag, or whose createdAt is not this
        launch's create (``create_started_at``), is another one and raises.
        """
        deadline = self._clock() + settle
        while True:
            instance = None
            with suppress(AWSError):
                instance = self._instance(name, profile, region)
            arn = str((instance or {}).get("arn") or "")
            if arn:
                break
            if self._clock() >= deadline:
                return instance
            self._sleep(POLL_SECS)
        if notes.get("instance_arn"):
            return instance
        started = notes.get("create_started_at")
        seen = instance or {}
        if not _launch_made(seen, name) or (
            started is not None and not _made_by_create(seen, started)
        ):
            raise _failure(
                HOST_IDENTITY_MISMATCH,
                f"The instance now named {name} was not created by this launch.",
            )
        notes.put(instance_arn=arn)
        return instance

    def _instance(self, name: str, profile: str, region: str) -> Optional[dict[str, Any]]:
        return lightsail.get_instance(name, profile=profile, region=region, call=self._aws())

    def _account(self, profile: str, region: str) -> str:
        data = self._aws()(
            ["sts", "get-caller-identity"], profile, region, action="sts:GetCallerIdentity"
        )
        return str(data.get("Account") or "") if isinstance(data, dict) else ""

    def _refused(self, exc: AWSError) -> bool:
        return service_error_code(exc.stderr or "") in _CREATE_REFUSED

    def _exists(self, name: str, profile: str, region: str) -> bool:
        return self._instance(name, profile, region) is not None

    def _delete_activation(self, activation_id: str, profile: str, region: str) -> None:
        if not ssm_hybrid.delete_activation(
            activation_id, profile=profile, region=region, call=self._aws()
        ):
            raise _failure(CLEANUP_FAILED, f"could not delete activation {activation_id}")

    def _launch_activations(
        self, name: str, tag: str, activation_id: Any, profile: str, region: str
    ) -> list[str]:
        """This launch's activation while it still exists: by its recorded id, or (when the
        create's answer was lost) the one under the name that carries the launch's tag."""
        if activation_id:
            entry = ssm_hybrid.describe_activation(
                str(activation_id), profile=profile, region=region, call=self._aws()
            )
            return [str(activation_id)] if entry else []
        data = self._aws()(
            [
                "ssm",
                "describe-activations",
                "--filters",
                f"FilterKey=DefaultInstanceName,FilterValues={name}",
            ],
            profile,
            region,
            action="ssm:DescribeActivations",
        )
        rows = data.get("ActivationList") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise _failure(CLEANUP_FAILED, "could not read the list of activations")
        mine = {"Key": iam_lightsail.LAUNCH_TAG_KEY, "Value": tag}
        return [
            str(row["ActivationId"])
            for row in rows
            if row.get("DefaultInstanceName") == name and mine in (row.get("Tags") or [])
        ]

    @staticmethod
    def _check_cancel(cancelled: Optional[Callable[[], bool]]) -> None:
        if cancelled is not None and cancelled():
            raise RuntimeError("the launch was cancelled")

    def _finish(
        self,
        name: str,
        tag: str,
        notes: Any,
        profile: str,
        region: str,
        say: Callable[[str], None],
        cancelled: Optional[Callable[[], bool]],
    ) -> str:
        call = self._aws()
        say("Waiting for the host to run")
        self._wait(
            "the host running",
            RUNNING_SECS,
            POLL_SECS,
            lambda: lightsail.instance_state(name, profile=profile, region=region, call=call)
            == "running",
        )
        self._check_cancel(cancelled)
        node = str(notes.get("node") or "")
        if node:
            say("Waiting for the host's agent")
            self._wait(
                "the host's agent coming online",
                ONLINE_SECS,
                ONLINE_POLL_SECS,
                lambda: self._node_online(node, profile, region),
            )
        else:
            node = self._prove_new_node(name, notes, profile, region, say)
        self._check_cancel(cancelled)
        if not notes.get("installed"):
            # A restart after the install was written down goes on to the health check.
            self._install(tag, node, notes, profile, region, say, cancelled)
        return node

    def _node_online(self, node: str, profile: str, region: str) -> bool:
        """Whether the proven node *node* reports ``Online``; raises when it is gone."""
        data = self._aws()(
            ["ssm", "describe-instance-information", "--filters", f"Key=InstanceIds,Values={node}"],
            profile,
            region,
            action="ssm:DescribeInstanceInformation",
        )
        rows = (data.get("InstanceInformationList") or []) if isinstance(data, dict) else []
        if not rows:
            raise _failure(NODE_GONE, "the host this launch proved is no longer registered")
        return any(isinstance(r, dict) and r.get("PingStatus") == "Online" for r in rows)

    def _prove_new_node(
        self, name: str, notes: Any, profile: str, region: str, say: Callable[[str], None]
    ) -> str:
        """Wait for the node of this launch's activation, prove it, record it, then delete
        the activation: in that order, so a restart after any step can resume."""
        call = self._aws()
        activation_id = str(notes.get("activation_id") or "")
        if not activation_id:
            raise _failure(HOST_IDENTITY_MISMATCH, "this launch's activation is gone")
        say("Waiting for the host's agent to register")
        rows = self._wait(
            "the host's agent coming online",
            ONLINE_SECS,
            ONLINE_POLL_SECS,
            lambda: ssm_hybrid.online_nodes(
                activation_id, profile=profile, region=region, call=call
            ),
        )
        say("Checking the host is this launch's")
        try:
            node, ec2_id = self._prove(name, rows, activation_id, profile, region)
        except AWSError:
            self._delete_activation(activation_id, profile, region)
            raise
        notes.put(node=node, ec2_id=ec2_id)
        self._delete_activation(activation_id, profile, region)
        return node

    def _prove(
        self, name: str, rows: list, activation_id: str, profile: str, region: str
    ) -> tuple[str, str]:
        """``(node, ec2 id)`` of this launch's own host; raises otherwise.

        Three checks: the node's own row names this launch's activation, the activation
        registered exactly one node, and the EC2 instance id the node reads from its
        metadata service equals the one in the instance's support code.
        """
        call = self._aws()
        ours = [r for r in rows if isinstance(r, dict) and r.get("ActivationId") == activation_id]
        entry = ssm_hybrid.describe_activation(
            activation_id, profile=profile, region=region, call=call
        )
        used = entry.get("RegistrationsCount") if isinstance(entry, dict) else None
        if len(ours) != 1 or len(rows) != 1 or used != 1:
            raise _failure(
                HOST_IDENTITY_MISMATCH,
                f"the activation registered {used} node(s), {len(ours)} online; one was expected",
            )
        node = str(ours[0].get("InstanceId", ""))
        instance = lightsail.get_instance(name, profile=profile, region=region, call=call) or {}
        expected = lightsail.ec2_instance_id(instance)
        got = self._command(node, _IMDS_INSTANCE_ID, profile, region, 90)
        seen = _last_word(getattr(got, "stdout", "") or "")
        if not node or not expected or seen != expected:
            raise _failure(
                HOST_IDENTITY_MISMATCH,
                "the registered node is not the Lightsail host this launch created",
            )
        return node, expected

    def _source(
        self, tag: str, node: str, notes: Any, profile: str, region: str
    ) -> lightsail_install.Source:
        """What the host installs: this checkout's own source when the gateway runs from one
        (shipped as the EC2 lane ships it), else this build's release tag."""
        if not self._ship_source():
            return lightsail_install.Source(ref=notes.get("release_ref") or self._ref())
        role = self._aws()(
            ["iam", "get-role", "--role-name", iam_lightsail.NODE_ROLE_NAME],
            profile,
            region,
            action="iam:GetRole",
        )
        role_id = str(((role or {}).get("Role") or {}).get("RoleId") or "")
        if not role_id:
            raise _failure(INSTALL_FAILED, f"the role {iam_lightsail.NODE_ROLE_NAME} has no id")
        key = iam_lightsail.source_key(role_id, node, tag)
        previous_key = notes.get("source_key")
        if previous_key and previous_key != key:
            self._delete_source(tag, previous_key, profile, region)
        notes.put(source_key=key)
        bucket, key = self._upload(tag, profile, region, key=key)
        account = source_mod._account_from_bucket(bucket)
        return lightsail_install.Source(bucket=bucket, key=key, account=account, region=region)

    def _install(
        self,
        tag: str,
        node: str,
        notes: Any,
        profile: str,
        region: str,
        say: Callable[[str], None],
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> None:
        source = self._source(tag, node, notes, profile, region)
        say("Installing Kiro Crew on the host (about 10 minutes)")
        try:
            got = self._command(
                node,
                lightsail_install.run_script(source, INSTALL_SECS),
                profile,
                region,
                INSTALL_SECS + 120,
                cancelled=cancelled,
            )
        finally:
            key = notes.get("source_key")
            if key:
                self._delete_source(tag, key, profile, region)
                notes.put(source_key="")
        self._check_cancel(cancelled)
        state = lightsail_install.parse_state(getattr(got, "stdout", "") or "")
        if state != lightsail_install.STATE_DONE:
            raise _failure(
                INSTALL_FAILED,
                f"the host's install ended {state or 'without reporting how it went'}",
            )
        notes.put(installed=True)

    def _delete_source(self, tag: str, key: str, profile: str, region: str) -> None:
        result = self._delete(tag, profile, region, key=key, all_versions=True)
        if result.get("removed") is not True:
            raise _failure(
                CLEANUP_FAILED, f"could not delete source object {key}: {result.get('error', '')}"
            )

    def _ref(self) -> str:
        if self._resolve_ref is not None:
            return lightsail_install.checked_ref(self._resolve_ref())
        from kiro_crew.cloud.ec2 import resolve_public_ref

        return lightsail_install.checked_ref(resolve_public_ref())

    # ── sign-in, connect, removal ──

    def begin_signin(
        self, *, instance_id: str, profile: str, region: str, login_target: Any = None
    ) -> Any:
        from kiro_crew.cloud.launch_engine import _RealSigninHandle

        return _RealSigninHandle(instance_id, profile, region, login_target)

    def sign_in_with_api_key(
        self,
        *,
        instance_id: str,
        profile: str,
        region: str,
        api_key: str,
        pod_key: str = "",
        pod_mode: str = "",
    ) -> Any:
        """Save *api_key* (and *pod_key*) on the host, sealed over Run Command."""
        from kiro_crew.cloud import api_key_handoff

        return api_key_handoff.hand_over(instance_id, profile, region, api_key, pod_key, pod_mode)

    def register(
        self, *, instance_id: str, tag: str, profile: str, region: str, launched_by: str = ""
    ) -> None:
        """Check the host answers and is installed; it joins no crew list (no gateway runs)."""
        del tag, launched_by
        got = self._command(instance_id, _HEALTH_PROBE, profile, region, 90)
        if "KCLS-OK" not in (getattr(got, "stdout", "") or ""):
            raise RuntimeError(
                f"{INSTALL_FAILED}: the Lightsail host {instance_id} did not answer its "
                "check; remove it from the app that launched it"
            )

    def resource_exists(self, *, tag: str, profile: str, region: str) -> bool:
        return self._exists(lightsail.instance_name(tag), profile, region)

    def teardown(
        self,
        *,
        tag: str,
        profile: str,
        region: str,
        source_key: str = "",
        ec2_id: str = "",
        instance_arn: str = "",
        activation_id: str = "",
        node: str = "",
        account: str = "",
        create_started_at: float = 0.0,
    ) -> bool:
        """Remove only this launch's resources, including any source object left after install.

        An instance is deleted only when the record proves it is this launch's: its EC2 id
        (*ec2_id*, once the identity phase proved it), else its ARN (*instance_arn*, read
        right after the create), else a ``createdAt`` that matches the create's start
        (*create_started_at*). With none, an instance under the name is kept and the removal
        raises; one with an add-on turned on is kept too, so the add-on's data is not
        deleted with it. The activation and nodes go by their recorded ids (*activation_id*,
        *node*), and every step runs even when an earlier one raised. Nothing is removed
        when the profile now reaches another account than the launch's (*account*).
        """
        call = self._aws()
        name = lightsail.instance_name(tag)
        recorded = account or _arn_account(instance_arn)
        if recorded and self._account(profile, region) != recorded:
            raise _failure(
                ACCOUNT_CHANGED,
                f"The profile now reaches another AWS account than the one {name} was made "
                "in; nothing was removed. Point the profile back at that account and retry.",
            )
        errors: list[AWSError] = []
        try:
            instance = self._instance(name, profile, region)
            if instance is None and not (ec2_id or instance_arn) and create_started_at:
                instance = self._late_instance(name, create_started_at, profile, region)
            if instance is not None:
                self._check_ours(name, instance, ec2_id, instance_arn, create_started_at)
                lightsail.delete_instance(name, profile=profile, region=region, call=call)
        except AWSError as exc:
            errors.append(exc)
        # Revoke enrollment before listing nodes so no new registration can race cleanup.
        try:
            for act in self._launch_activations(name, tag, activation_id, profile, region):
                self._delete_activation(act, profile, region)
        except AWSError as exc:
            errors.append(exc)
        try:
            for mi in self._launch_nodes(activation_id, node, profile, region):
                ssm_hybrid.deregister_node(mi, profile=profile, region=region, call=call)
        except AWSError as exc:
            errors.append(exc)
        try:
            if source_key:
                self._delete_source(tag, source_key, profile, region)
        except AWSError as exc:
            errors.append(exc)
        if errors:
            raise errors[0]
        try:
            self._wait(
                "the host going away",
                TEARDOWN_SECS,
                POLL_SECS,
                lambda: not self._exists(name, profile, region),
            )
        except AWSError:
            return False
        return not self._launch_nodes(
            activation_id, node, profile, region
        ) and not self._launch_activations(name, tag, activation_id, profile, region)

    def _late_instance(
        self, name: str, started: float, profile: str, region: str
    ) -> Optional[dict[str, Any]]:
        """The instance a create that started at *started* may still be making: looked for
        until :data:`CREATE_SETTLE_SECS` after it, so a pending create is not read as gone."""
        while self._wall_clock() < started + CREATE_SETTLE_SECS:
            self._sleep(POLL_SECS)
            instance = self._instance(name, profile, region)
            if instance is not None:
                return instance
        return None

    @staticmethod
    def _check_ours(
        name: str, instance: dict[str, Any], ec2_id: str, instance_arn: str, started: float
    ) -> None:
        """Raise unless *instance* is the one this launch recorded, and may be deleted."""
        other = f"The name {name} now belongs to another instance; nothing was removed."
        if ec2_id:
            current_id = lightsail.ec2_instance_id(instance)
            if not current_id:
                raise _failure(
                    CLEANUP_FAILED, f"Could not verify the identity of {name}; nothing was removed."
                )
            if current_id != ec2_id:
                raise _failure(HOST_IDENTITY_MISMATCH, other)
        elif instance_arn:
            if str(instance.get("arn") or "") != instance_arn:
                raise _failure(HOST_IDENTITY_MISMATCH, other)
        elif not started:
            raise _failure(
                CLEANUP_FAILED,
                f"Nothing this launch wrote down identifies {name}, so it was kept; "
                "delete it in the Lightsail console if it is this launch's host.",
            )
        elif not (_launch_made(instance, name) and _made_by_create(instance, started)):
            raise _failure(HOST_IDENTITY_MISMATCH, other)
        on = [
            str(a.get("name") or "an add-on")
            for a in instance.get("addOns") or []
            if isinstance(a, dict) and a.get("status") == "Enabled"
        ]
        if on:
            raise _failure(
                ADD_ONS_KEPT,
                f"{name} has {', '.join(on)} turned on, which this launch never did, so it was "
                "kept: deleting it would delete that add-on's snapshots too. Keep what you need "
                "(copy a snapshot to a manual one), then delete it in the Lightsail console.",
            )

    def _launch_nodes(self, activation_id: Any, node: Any, profile: str, region: str) -> list[str]:
        """This launch's managed nodes still listed, online or not: the one it proved
        (*node*) and any that registered through its activation. Never by tag, which an
        owner can edit."""
        found: set[str] = set()
        for key, value in (("InstanceIds", node), ("ActivationIds", activation_id)):
            if not value:
                continue
            data = self._aws()(
                ["ssm", "describe-instance-information", "--filters", f"Key={key},Values={value}"],
                profile,
                region,
                action="ssm:DescribeInstanceInformation",
            )
            rows = (data.get("InstanceInformationList") or []) if isinstance(data, dict) else []
            found |= {
                str(r["InstanceId"]) for r in rows if isinstance(r, dict) and r.get("InstanceId")
            }
        return sorted(found)

    def pod_transport(self, *, instance_id: str, tag: str, profile: str, region: str) -> Any:
        """Run Command and Session Manager forwards to the host's node (*instance_id*)."""
        del tag
        return LightsailPodTransport(instance_id, profile, region)


#: Reads the host's own EC2 instance id from the metadata service (IMDSv2).
_IMDS_INSTANCE_ID = (
    "t=$(curl -s -m 5 -X PUT http://169.254.169.254/latest/api/token "
    "-H 'X-aws-ec2-metadata-token-ttl-seconds: 60') && "
    'curl -s -m 5 -H "X-aws-ec2-metadata-token: $t" '
    "http://169.254.169.254/latest/meta-data/instance-id; echo"
)
#: The host is installed and its tools resolve for the run user.
_HEALTH_PROBE = (
    f'[ "$(cat {lightsail_install.STATE_FILE} 2>/dev/null)" = {lightsail_install.STATE_DONE} ] '
    "&& command -v git >/dev/null && command -v node >/dev/null && echo KCLS-OK"
)


def _last_word(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _scrubbed(exc: AWSError, activation: ssm_hybrid.Activation) -> AWSError:
    """*exc* with the activation code taken out of every text it carries."""
    code = activation.activation_code
    if not code:
        return exc
    stderr, summary, detail = (
        (text or "").replace(code, "<activation-code>")
        for text in (exc.stderr, exc.summary, exc.detail)
    )
    clean = AWSError(
        str(exc).replace(code, "<activation-code>"),
        action=exc.action,
        missing_action=exc.missing_action,
        returncode=exc.returncode,
        stderr=stderr,
        summary=summary,
        detail=detail,
    )
    return clean


__all__ = [
    "HOST_IDENTITY_MISMATCH",
    "INSTALL_FAILED",
    "LightsailLaunchEngine",
    "LightsailPodTransport",
    "NODE_GONE",
    "NODE_ROLE_MISMATCH",
    "NODE_ROLE_MISSING",
    "NOT_OFFERED_HERE",
    "OWNER_LAUNCH_REFUSED",
    "PHASE_TIMED_OUT",
    "SIZE_NOT_OFFERED",
]
