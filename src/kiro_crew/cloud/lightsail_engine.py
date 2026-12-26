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
3. ``close ports``: every firewall rule replaced with none, tried about every 2 seconds;
   the instance's ARN is written down first, so a rollback deletes only that instance;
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
from contextlib import contextmanager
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

    # ── seams ──

    def _aws(self) -> Call:
        if self._call is not None:
            return self._call
        from kiro_crew.cloud import aws

        return aws.checked_json

    def _command(self, node: str, script: str, profile: str, region: str, wait: int) -> Any:
        runner = self._run or ssm.run_command
        return runner(node, script, profile, region, total_wait=wait, poll_secs=max(1.0, POLL_SECS))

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
        fix = (
            f"create the role {name} from `kirocrew cloud iam-policy --lane aws_lightsail "
            "--part node-trust` and its inline policy from `kirocrew cloud iam-policy --lane "
            "aws_lightsail --part node-policy`, then retry"
        )
        try:
            role = call(
                ["iam", "get-role", "--role-name", name], profile, region, action="iam:GetRole"
            )
        except AWSError as exc:
            if service_error_code(exc.stderr or "") == "NoSuchEntity":
                raise _failure(NODE_ROLE_MISSING, f"there is no role {name}: {fix}", nothing=True)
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
        try:
            self._create(name, zones[0], bundle.bundle_id, activation, tag, profile, region)
        except AWSError as exc:
            if self._refused(exc) and not self._exists(name, profile, region):
                self._delete_activation(activation.activation_id, profile, region)
                raise _created_nothing(_scrubbed(exc, activation)) from None
            raise _scrubbed(exc, activation) from None
        notes.put(created_wall_at=self._wall_clock())
        self._record_instance(name, notes, profile, region)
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
        if not notes.get("activation_id") or not self._exists(name, profile, region):
            raise never
        if not notes.get("instance_arn"):
            # A restart between the create and its record: write the ARN down now, so a
            # rollback after this point can still delete the instance this launch made.
            self._record_instance(name, notes, profile, region)
        if notes.get("node"):
            for activation_id in self._live_activations(name, profile, region):
                self._delete_activation(activation_id, profile, region)
        if not (notes.get("ports_open_secs") or notes.get("ports_closed")):
            self._close_ports(name, notes, profile, region, say)
        return self._finish(name, tag, notes, profile, region, say, None)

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
            try:
                lightsail.close_public_ports(name, profile=profile, region=region, call=call)
                break
            except AWSError as exc:
                if not _in_transition(exc):
                    raise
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
            window = max(1, int(round(elapsed + self._clock() - started)))
            text = PORTS_NOTE.format(secs=window)
            notes.put(ports_open_secs=window)
        notes.note(text)
        say(text)

    def _record_instance(self, name: str, notes: Any, profile: str, region: str) -> None:
        """Write down the ARN of the instance this launch created, right after the create:
        the record that lets a rollback before the identity phase delete the instance."""
        try:
            instance = lightsail.get_instance(
                name, profile=profile, region=region, call=self._aws()
            )
        except AWSError:
            return
        arn = str((instance or {}).get("arn") or "")
        if arn:
            notes.put(instance_arn=arn)

    def _refused(self, exc: AWSError) -> bool:
        return service_error_code(exc.stderr or "") in _CREATE_REFUSED

    def _exists(self, name: str, profile: str, region: str) -> bool:
        return (
            lightsail.get_instance(name, profile=profile, region=region, call=self._aws())
            is not None
        )

    def _delete_activation(self, activation_id: str, profile: str, region: str) -> None:
        if not ssm_hybrid.delete_activation(
            activation_id, profile=profile, region=region, call=self._aws()
        ):
            raise _failure(CLEANUP_FAILED, f"could not delete activation {activation_id}")

    def _live_activations(self, name: str, profile: str, region: str) -> list[str]:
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
        return [str(row["ActivationId"]) for row in rows if row.get("DefaultInstanceName") == name]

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
        self._install(tag, node, notes, profile, region, say)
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
            )
        finally:
            key = notes.get("source_key")
            if key:
                self._delete_source(tag, key, profile, region)
                notes.put(source_key="")
        state = lightsail_install.parse_state(getattr(got, "stdout", "") or "")
        if state != lightsail_install.STATE_DONE:
            raise _failure(
                INSTALL_FAILED,
                f"the host's install ended {state or 'without reporting how it went'}",
            )
        notes.put(installed=True)

    def _delete_source(self, tag: str, key: str, profile: str, region: str) -> None:
        result = self._delete(tag, profile, region, key=key)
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
    ) -> bool:
        """Remove only this launch's resources, including any source object left after install.

        An instance is deleted only when the record proves it is this launch's: its EC2 id
        (*ec2_id*, once the identity phase proved it) or else its ARN (*instance_arn*,
        read right after the create). With neither, an instance under the name is kept and
        the removal raises.
        """
        call = self._aws()
        name = lightsail.instance_name(tag)
        instance = lightsail.get_instance(name, profile=profile, region=region, call=call)
        if instance is not None:
            if not ec2_id and not instance_arn:
                raise _failure(
                    CLEANUP_FAILED,
                    f"Nothing this launch wrote down identifies {name}, so it was kept; "
                    "delete it in the Lightsail console if it is this launch's host.",
                )
            if not ec2_id and str(instance.get("arn") or "") != instance_arn:
                raise _failure(
                    HOST_IDENTITY_MISMATCH,
                    f"The name {name} now belongs to another instance; nothing was removed.",
                )
            if ec2_id:
                current_id = lightsail.ec2_instance_id(instance)
                if not current_id:
                    raise _failure(
                        CLEANUP_FAILED,
                        f"Could not verify the identity of {name}; nothing was removed.",
                    )
                if current_id != ec2_id:
                    raise _failure(
                        HOST_IDENTITY_MISMATCH,
                        f"The name {name} now belongs to another instance; nothing was removed.",
                    )
            lightsail.delete_instance(name, profile=profile, region=region, call=call)
        # Revoke enrollment before listing nodes so no new registration can race cleanup.
        for activation_id in self._live_activations(name, profile, region):
            self._delete_activation(activation_id, profile, region)
        for node in self._nodes(tag, profile, region):
            ssm_hybrid.deregister_node(node, profile=profile, region=region, call=call)
        if source_key:
            self._delete_source(tag, source_key, profile, region)
        try:
            self._wait(
                "the host going away",
                TEARDOWN_SECS,
                POLL_SECS,
                lambda: not self._exists(name, profile, region),
            )
        except AWSError:
            return False
        return not self._nodes(tag, profile, region) and not self._live_activations(
            name, profile, region
        )

    def _nodes(self, tag: str, profile: str, region: str) -> list[str]:
        """Every managed node carrying this launch's tag, online or not."""
        data = self._aws()(
            [
                "ssm",
                "describe-instance-information",
                "--filters",
                f"Key=tag:{iam_lightsail.LAUNCH_TAG_KEY},Values={tag}",
            ],
            profile,
            region,
            action="ssm:DescribeInstanceInformation",
        )
        rows = (data.get("InstanceInformationList") or []) if isinstance(data, dict) else []
        return [str(r["InstanceId"]) for r in rows if isinstance(r, dict) and r.get("InstanceId")]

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
