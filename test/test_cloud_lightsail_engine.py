"""The ``aws_lightsail`` engine (``cloud/lightsail_engine.py``) against a strict fake AWS.

The fake (``lightsail_fake_aws``) authorizes every call against the launcher policy the
product prints and refuses what the service refused on a real machine. Pinned: a launch
runs its phases in order; the ports are closed as soon as Lightsail allows it and the
window is written down; the online wait sends only the activation filter; the host must
prove it is this launch's; a gateway restart after any sub-phase ends in ``done`` or in a
named failure, never in a deleted healthy host; a checkout gateway ships its own source and
the host reads only its own object; removal deletes the instance, its nodes and its
activation; and the activation code reaches no argv and no error text.
"""

from __future__ import annotations

import contextlib
import copy
import os
from types import SimpleNamespace
from typing import Any

import pytest
from lightsail_fake_aws import (
    ACCOUNT,
    MIXED_FILTERS,
    ROLE_ID,
    Crash,
    Host,
    World,
    _after,
    _parse_tags,
    _resource_ctx,
    allowed,
)
from lightsail_fake_aws import run_aws as fake_run_aws
from lightsail_fake_aws import (
    wildcard,
)

from kiro_crew.cloud import iam_lightsail, launch_job, lightsail_engine, ssm_hybrid
from kiro_crew.cloud.aws import AWSError
from kiro_crew.cloud.launch_job_model import LaneState

TAG = "kc-abc123"
REGION = "us-east-1"


@contextlib.contextmanager
def _staging(tmp_path):
    folder = tmp_path / "stage"
    folder.mkdir(exist_ok=True)
    (folder / "user-data.sh").unlink(missing_ok=True)
    yield str(folder)


@pytest.fixture()
def world(monkeypatch):
    def reach(profile, region, *, service_reads=True):
        assert service_reads is False, "the lane's policy grants no EC2 or CloudFormation read"
        return {"reachable": True, "account": ACCOUNT, "denied_reads": []}

    monkeypatch.setattr("kiro_crew.cloud.iam.reachability_check", reach)
    return World()


def _notes() -> LaneState:
    return LaneState(SimpleNamespace(lane_state={}), lambda: None)


def _engine(world: World, tmp_path, host: Host | None = None, *, ship: bool = False) -> Any:
    return lightsail_engine.LightsailLaunchEngine(
        call=world,
        run=host or Host(world),
        sleep=world.sleep,
        clock=world.clock,
        wall_clock=world.clock,
        resolve_ref=lambda: "v1.2.3",
        staging=lambda: _staging(tmp_path),
        ship_source=lambda: ship,
        upload=world.upload,
        delete=world.delete,
        plugin_ready=lambda: True,
    )


def _recorded(notes) -> dict:
    """What the launch job hands the teardown from *notes* (``launch_job._lane_kw``)."""
    return {k: notes.get(k) for k in launch_job._LANE_KEYS if notes.get(k)}


def _launch(world: World, tmp_path, host: Host | None = None, notes=None, **kw) -> str:
    engine = _engine(world, tmp_path, host, ship=kw.pop("ship", False))
    engine.preflight("p", REGION, launched_by="dev-fleet")
    return engine.provision(
        tag=TAG, size_key="light", profile="p", region=REGION, lane_state=notes, **kw
    )


# ── the printed policy ──


def _without(sid: str) -> dict:
    doc = copy.deepcopy(iam_lightsail.launcher_policy_document())
    doc["Statement"] = [s for s in doc["Statement"] if s["Sid"] != sid]
    return doc


def test_a_tagged_create_needs_the_printed_tag_grant(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.cloud.iam.reachability_check",
        lambda p, r, service_reads=True: {"reachable": True, "account": ACCOUNT},
    )
    without = World(policy=_without("LightsailTagOnCreate"))
    with pytest.raises(AWSError, match="lightsail:TagResource") as got:
        _launch(without, tmp_path)
    assert got.value.created_nothing is True
    assert "lightsail create-instances" in without.ops() and not without.instances
    printed = World()
    assert _launch(printed, tmp_path) and TAG in printed.instances


def test_the_tag_grant_takes_only_the_lanes_two_keys() -> None:
    doc = iam_lightsail.launcher_policy_document()
    arn = "arn:aws:lightsail:us-east-1:000000000000:Instance/*"
    ours = {
        "aws:RequestTag/kirocrew:managed": "true",
        "aws:RequestTag/kirocrew:launch": TAG,
        "aws:TagKeys": ["kirocrew:managed", "kirocrew:launch"],
    }
    assert allowed(doc, "lightsail:TagResource", arn, ours)
    other = {**ours, "aws:RequestTag/owner": "x", "aws:TagKeys": [*ours["aws:TagKeys"], "owner"]}
    assert not allowed(doc, "lightsail:TagResource", arn, other)
    assert not allowed(doc, "lightsail:CreateInstances", "*", other)
    untagged = {"aws:TagKeys": ["owner"], "aws:RequestTag/owner": "x"}
    assert not allowed(doc, "lightsail:TagResource", arn, untagged)


def test_a_create_the_deny_refuses_names_the_deny_and_creates_nothing(
    tmp_path, monkeypatch
) -> None:
    """If the service ever names the new instance at create, the printed Deny refuses the
    launch; the owner reads that a Deny statement refused it, not "grant" what they hold."""
    from kiro_crew.cloud import aws

    monkeypatch.setattr(
        "kiro_crew.cloud.iam.reachability_check",
        lambda p, r, service_reads=True: {"reachable": True, "account": ACCOUNT},
    )
    world = World()
    world.create_names_instance = True
    monkeypatch.setattr(aws, "run_aws", fake_run_aws(world))
    engine = _engine(world, tmp_path)
    engine._call = None  # the real checked_json, which writes the owner's text
    engine.preflight("p", REGION, launched_by="dev-fleet")
    with pytest.raises(AWSError) as got:
        engine.provision(tag=TAG, size_key="light", profile="p", region=REGION, lane_state=None)
    text = got.value.summary
    assert "a Deny statement refused `lightsail:TagResource`" in text
    assert '"with an explicit deny in an identity-based policy"' in text
    assert "grant `lightsail:TagResource`" not in str(got.value)
    assert got.value.created_nothing is True and not world.instances


def test_the_deny_names_an_instance_by_its_id_and_never_the_create_time_literal() -> None:
    """The pattern itself: two or more characters after the slash."""
    pattern = wildcard(iam_lightsail.LIGHTSAIL_NAMED_INSTANCE_ARN)
    base = "arn:aws:lightsail:us-east-1:000000000000:Instance/"
    assert not pattern.match(base + "*"), "the create-time check names the literal Instance/*"
    # No real instance id is one character long; the pattern leaves that case to the Allow.
    assert not pattern.match(base + "x")
    assert pattern.match(base + "5f0c2a7e-0001-4000-8000-000000000000")


def _tag_call(world: World, name: str, *pairs: str) -> Any:
    tags = [f"key={k},value={v}" for k, v in (p.split("=", 1) for p in pairs)]
    return world(
        ["lightsail", "tag-resource", "--resource-name", name, "--tags", *tags], "p", REGION
    )


def test_a_later_tag_of_an_instance_the_lane_did_not_make_is_denied(world) -> None:
    world.add_instance("by-hand", {"Project": "x"})
    with pytest.raises(AWSError, match="with an explicit deny") as got:
        _tag_call(world, "by-hand", "kirocrew:managed=true")
    assert "lightsail:TagResource" in got.value.stderr
    assert "kirocrew:managed" not in world.instances["by-hand"].tags


def test_a_later_tag_of_an_untagged_instance_is_denied(world) -> None:
    world.add_instance("bare")
    with pytest.raises(AWSError, match="with an explicit deny"):
        _tag_call(world, "bare", "kirocrew:managed=true")


def test_a_later_tag_of_an_instance_the_lane_made_is_denied_too(world, tmp_path) -> None:
    _launch(world, tmp_path)
    with pytest.raises(AWSError, match="with an explicit deny"):
        _tag_call(world, TAG, "kirocrew:managed=true", f"kirocrew:launch={TAG}")


def test_after_a_denied_tag_the_instance_cannot_be_deleted_or_opened(world) -> None:
    world.add_instance("by-hand", {"Project": "x"})
    with pytest.raises(AWSError):
        _tag_call(world, "by-hand", "kirocrew:managed=true")
    world.now += 60  # well past the tens of seconds the service took to honour a tag
    for args in (
        ["lightsail", "delete-instance", "--instance-name", "by-hand"],
        [
            "lightsail",
            "put-instance-public-ports",
            "--instance-name",
            "by-hand",
            "--port-infos",
            "[]",
        ],
    ):
        with pytest.raises(AWSError, match="no identity-based policy allows"):
            world(args, "p", REGION)
    assert "by-hand" in world.instances


def test_every_call_of_a_launch_and_a_removal_passes_the_printed_policy(world, tmp_path) -> None:
    host = Host(world)
    notes = _notes()
    _launch(world, tmp_path, host, notes=notes, ship=True)
    engine = _engine(world, tmp_path, host)
    engine.register(instance_id=world.nodes[0]["InstanceId"], tag=TAG, profile="p", region=REGION)
    assert engine.teardown(tag=TAG, profile="p", region=REGION, **_recorded(notes)) is True
    assert world.instances == {} and world.nodes == [] and world.activations == {}


# ── the phases ──


def test_a_launch_runs_its_phases_in_order_and_answers_the_node(world, tmp_path) -> None:
    seen: list[str] = []
    host = Host(world)
    notes = _notes()
    node = _launch(world, tmp_path, host, notes=notes, on_progress=seen.append)
    assert node == world.nodes[0]["InstanceId"]
    ops = world.ops()
    order = [
        "ssm create-activation",
        "lightsail create-instances",
        "lightsail put-instance-public-ports",
        "lightsail get-instance-state",
        "ssm describe-instance-information",
        "ssm describe-activations",
        "ssm delete-activation",
    ]
    assert [ops.index(o) for o in order] == sorted(ops.index(o) for o in order)
    assert world.instances[TAG].ports == [] and world.activations == {}
    assert len(host.scripts) == 2 and host.install_starts == 1
    assert seen[0] == "Creating the activation" and seen[-1].startswith("Installing")
    assert notes.get("node") == node and notes.get("installed") is True


def test_the_activation_code_reaches_no_argv(world, tmp_path) -> None:
    _launch(world, tmp_path)
    code = "Zk9vQmFyQmF6UXV4MTIzNDU2Nzg5MA=="
    assert all(code not in " ".join(a) for a in world.argv)
    create = next(a for a in world.argv if a[:2] == ["lightsail", "create-instances"])
    assert create[create.index("--user-data") + 1].startswith("file://")
    if os.name == "posix":
        assert (tmp_path / "stage" / "user-data.sh").stat().st_mode & 0o777 == 0o600


def test_the_online_wait_sends_the_activation_filter_alone(world, tmp_path) -> None:
    _launch(world, tmp_path)
    reads = [a for a in world.argv if a[:2] == ["ssm", "describe-instance-information"]]
    filters = reads[0][reads[0].index("--filters") + 1 :]
    assert filters == [f"Key=ActivationIds,Values={next(iter(_acts(world)))}"]


def _acts(world: World) -> list[str]:
    return [
        a[a.index("--activation-id") + 1]
        for a in world.argv
        if a[:2] == ["ssm", "delete-activation"]
    ]


def test_the_fake_refuses_a_tag_filter_next_to_another(world) -> None:
    with pytest.raises(AWSError) as got:
        world(
            [
                "ssm",
                "describe-instance-information",
                "--filters",
                "Key=ActivationIds,Values=a",
                "Key=tag:kirocrew:launch,Values=kc-x",
            ],
            "p",
            REGION,
            action="ssm:DescribeInstanceInformation",
        )
    assert got.value.stderr == MIXED_FILTERS


# ── ports ──


def test_the_ports_are_closed_the_second_lightsail_allows_it(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    tries = world.ops().count("lightsail put-instance-public-ports")
    assert tries >= 12, "the close is tried every second while the instance is pending"
    secs = notes.get("ports_open_secs")
    assert secs == 12, secs
    assert "open for 12 s" in notes.get("note")


@pytest.mark.parametrize("still_pending", [False, True])
def test_port_window_and_deadline_survive_a_reboot(
    world, tmp_path, monkeypatch, still_pending
) -> None:
    notes = _notes()
    engine = _engine(world, tmp_path)

    def interrupt(args, *rest, **kw):
        if args[:2] == ["lightsail", "put-instance-public-ports"]:
            raise Crash("reboot before port close")
        return world(args, *rest, **kw)

    engine._call = interrupt
    with pytest.raises(Crash):
        engine.provision(tag=TAG, size_key="light", profile="p", region=REGION, lane_state=notes)
    elapsed = lightsail_engine.PORTS_SECS + 1
    world.sleep(elapsed)
    boot = world.now
    resumed = _engine(world, tmp_path)
    resumed._clock = lambda: world.now - boot
    if still_pending:
        monkeypatch.setattr("lightsail_fake_aws.PENDING_SECS", 10_000)
        with pytest.raises(AWSError, match="phase_timed_out"):
            resumed.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
        assert world.now == boot, "the old uptime cannot extend the port-close deadline"
    else:
        resumed.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
        assert notes.get("ports_open_secs") == elapsed


def test_ports_that_cannot_be_closed_in_time_fail_the_launch(world, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("lightsail_fake_aws.PENDING_SECS", 10_000.0)
    notes = _notes()
    with pytest.raises(AWSError, match="phase_timed_out: .*public ports"):
        _launch(world, tmp_path, notes=notes)
    assert TAG in world.instances, "left for the launch's rollback, which deletes it"
    arn = notes.get("instance_arn")
    assert arn, "the close's wait wrote down the instance it waits on"
    assert (
        _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION, instance_arn=arn)
        is True
    )
    assert world.instances == {}


def test_an_accepted_close_that_did_not_take_is_tried_again(world, tmp_path) -> None:
    world.dropped_closes = 1
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    assert world.instances[TAG].ports == [], "the rules read back as none before the step ends"
    assert notes.get("ports_open_secs") is not None


def test_a_slow_inventory_read_neither_delays_the_close_nor_counts_as_open(
    world, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("lightsail_fake_aws.PENDING_SECS", 0.0)
    real = world._lightsail_get_instance
    reads: list[float] = []

    def slow(args):
        reads.append(world.now)
        answer = real(args)
        if TAG in world.instances:
            world.sleep(50)  # a read that takes most of the CLI's timeout
        return answer

    world._lightsail_get_instance = slow
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    created = world.ops().index("lightsail create-instances")
    assert world.ops()[created + 1] == "lightsail put-instance-public-ports"
    assert notes.get("ports_open_secs") == 1, "the window ends at the accepted close"
    assert notes.get("instance_arn") == world._instance_arn(TAG)


# ── nothing created ──


def test_the_launch_worker_preflights_and_provisions_an_app_host(world, tmp_path) -> None:
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    job = store.create(
        provider_id="aws_lightsail",
        profile="p",
        region=REGION,
        size_key="light",
        launched_by="sample-app",
        skip_signin=True,
    )
    result = launch_job.run_launch(job, store, _engine(world, tmp_path))
    assert result.status == launch_job.DONE, result.error
    assert result.instance_id == world.nodes[0]["InstanceId"]


def test_an_owner_launch_is_refused_before_anything(world, tmp_path) -> None:
    with pytest.raises(AWSError, match="lightsail_apps_only") as got:
        _engine(world, tmp_path).preflight("p", REGION)
    assert getattr(got.value, "created_nothing", False) is True
    assert world.argv == []


def test_a_missing_or_widened_node_role_fails_preflight(world, tmp_path) -> None:
    world.role_present = False
    with pytest.raises(AWSError, match="node_role_missing") as got:
        _engine(world, tmp_path).preflight("p", REGION, launched_by="app")
    assert got.value.created_nothing is True
    world.role_present = True
    world.attached = [{"PolicyName": "AdministratorAccess"}]
    with pytest.raises(AWSError, match="node_role_mismatch"):
        _engine(world, tmp_path).preflight("p", REGION, launched_by="app")


def test_a_gateway_without_the_session_manager_plugin_launches_nothing(world, tmp_path) -> None:
    engine = _engine(world, tmp_path)
    engine._plugin_ready = lambda: False
    with pytest.raises(AWSError, match="session_manager_plugin_missing") as got:
        engine.preflight("p", REGION, launched_by="app")
    assert got.value.created_nothing is True
    assert world.argv == []


def test_a_role_the_policy_cannot_read_names_the_root_path_and_the_launch_profile(
    world, tmp_path
) -> None:
    denied = AWSError(
        "denied",
        stderr="An error occurred (AccessDenied) when calling the GetRole operation: denied",
    )
    world.fail[("iam", "get-role")] = denied
    with pytest.raises(AWSError, match="node_role_mismatch") as got:
        _engine(world, tmp_path).preflight("p", REGION, launched_by="app")
    text = str(got.value)
    assert got.value.created_nothing is True
    assert "at the root path" in text
    assert f"--lane aws_lightsail --profile p --region {REGION} --part node-trust" in text
    assert f"account {ACCOUNT}" in text


def test_a_size_this_lane_does_not_offer_creates_nothing(world, tmp_path) -> None:
    with pytest.raises(AWSError, match="size_not_offered") as got:
        _engine(world, tmp_path).provision(tag=TAG, size_key="t4g.nano", profile="p", region=REGION)
    assert got.value.created_nothing is True


def test_a_create_that_timed_out_is_not_proof_of_nothing(world, tmp_path) -> None:
    world.fail[("lightsail", "create-instances")] = AWSError("timed out", stderr="")
    with pytest.raises(AWSError) as got:
        _launch(world, tmp_path)
    assert getattr(got.value, "created_nothing", False) is False


def test_a_denied_port_close_leaves_a_record_the_rollback_deletes_by(world, tmp_path) -> None:
    world.fail[("lightsail", "put-instance-public-ports")] = AWSError(
        "denied",
        stderr="An error occurred (AccessDeniedException) when calling the "
        "PutInstancePublicPorts operation: denied",
    )
    notes = _notes()
    with pytest.raises(AWSError, match="denied"):
        _launch(world, tmp_path, notes=notes)
    arn = notes.get("instance_arn")
    assert arn and arn == world._instance_arn(TAG)
    assert (
        _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION, instance_arn=arn)
        is True
    )
    assert "lightsail delete-instance" in world.ops() and world.instances == {}


# ── identity ──


def test_a_second_registration_fails_the_identity_check(world, tmp_path) -> None:
    world.foreign_node = True
    with pytest.raises(AWSError, match="host_identity_mismatch"):
        _launch(world, tmp_path)
    assert world.activations == {}, "the activation is deleted even when the check fails"


def test_a_row_of_another_activation_is_not_this_launchs(world, tmp_path, monkeypatch) -> None:
    real = world._ssm_describe_instance_information

    def other(args):
        answer = real(args)
        for row in answer["InstanceInformationList"]:
            row["ActivationId"] = "ffffffff-0000-0000-0000-000000000000"
        return answer

    monkeypatch.setattr(world, "_ssm_describe_instance_information", other)
    with pytest.raises(AWSError, match="host_identity_mismatch"):
        _launch(world, tmp_path)


def test_a_node_that_is_not_this_instance_fails_the_identity_check(world, tmp_path) -> None:
    host = Host(world)
    host_call = host.__call__

    def lying(node, script, profile, region, **kw):
        if "meta-data/instance-id" in script:
            return SimpleNamespace(stdout="i-0fffffffffffffff0\n", stderr="", exit_code=0)
        return host_call(node, script, profile, region, **kw)

    with pytest.raises(AWSError, match="host_identity_mismatch"):
        _launch(world, tmp_path, lying)


def test_a_failed_install_fails_the_launch(world, tmp_path) -> None:
    host = Host(world)
    host.fail_install = "failed: Node.js checksum"
    with pytest.raises(AWSError, match="host_install_failed: .*failed: Node.js checksum"):
        _launch(world, tmp_path, host)


# ── a gateway restart after each sub-phase ──


class _CrashingNotes(LaneState):
    """Lane state whose ``put`` of *key* is the last thing the old gateway did."""

    def __init__(self, job, key: str) -> None:
        super().__init__(job, lambda: None)
        self.key = key

    def put(self, **values: Any) -> None:
        super().put(**values)
        if self.key in values:
            self.key = ""
            raise Crash("after " + ",".join(values))


def _restart_after(world: World, tmp_path, point: str) -> tuple[Any, Host, Any]:
    job = SimpleNamespace(lane_state={})
    host = Host(world)
    crash_on_call = {
        "create accepted": ("lightsail create-instances", 1),
        "ports closed": None,
        "node online": None,
        "activation deleted": ("ssm delete-activation", 1),
    }
    notes: Any = LaneState(job, lambda: None)
    if point == "ports closed":
        notes = _CrashingNotes(job, "ports_open_secs")
    elif point == "node proven":
        notes = _CrashingNotes(job, "node")
    elif point == "install done":
        notes = _CrashingNotes(job, "installed")
    elif point == "install running":
        host.crash_in_install = True
    elif point == "node online":
        real = world._ssm_describe_instance_information

        def once(args):
            answer = real(args)
            if answer["InstanceInformationList"]:
                world._ssm_describe_instance_information = real
                raise Crash("node online")
            return answer

        world._ssm_describe_instance_information = once
    elif crash_on_call.get(point):
        world.crash_after = crash_on_call[point]
    with pytest.raises(Crash):
        _launch(world, tmp_path, host, notes=notes)
    resumed = _engine(world, tmp_path, host)
    return resumed, host, LaneState(job, lambda: None)


POINTS = [
    "create accepted",
    "ports closed",
    "node online",
    "node proven",
    "activation deleted",
    "install running",
    "install done",
]


@pytest.mark.parametrize("point", POINTS)
def test_a_restart_after_each_sub_phase_ends_done(world, tmp_path, point: str) -> None:
    engine, host, notes = _restart_after(world, tmp_path, point)
    node = engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
    assert node and node == notes.get("node")
    assert TAG in world.instances, "a healthy host is never deleted"
    assert host.install_starts == 1, "the install runs once"
    assert world.activations == {}
    assert len(world.nodes) == 1


def test_a_restart_after_the_install_was_written_down_does_not_install_again(
    world, tmp_path
) -> None:
    job = SimpleNamespace(lane_state={})
    host = Host(world)
    with pytest.raises(Crash):
        _launch(world, tmp_path, host, notes=_CrashingNotes(job, "installed"), ship=True)
    resumed = _engine(world, tmp_path, host, ship=True)

    def refused(*_a: Any, **_k: Any) -> Any:
        raise AWSError("the source upload was refused")

    resumed._upload = refused
    sent = len(host.scripts)
    notes = LaneState(job, lambda: None)
    node = resumed.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
    assert node == notes.get("node")
    assert host.scripts[sent:] == [], "no second install Run Command"
    assert TAG in world.instances


def test_a_resumed_launch_the_owner_cancelled_starts_no_install(world, tmp_path) -> None:
    engine, host, notes = _restart_after(world, tmp_path, "node proven")
    with pytest.raises(RuntimeError, match="cancelled"):
        engine.resume_provision(
            tag=TAG, profile="p", region=REGION, lane_state=notes, cancelled=lambda: True
        )
    assert host.install_starts == 0


def test_a_cancel_during_the_install_wait_stops_the_launch(world, tmp_path) -> None:
    flag = {"on": False}
    waits: list = []

    class _Cancelled(Host):
        def __call__(self, node, script, profile, region, **kw):
            if "KCLS-STATE" in script:
                waits.append(kw.get("cancelled"))
                flag["on"] = True  # the owner cancels while the install runs
            return super().__call__(node, script, profile, region, **kw)

    with pytest.raises(RuntimeError, match="cancelled"):
        _launch(world, tmp_path, _Cancelled(world), ship=True, cancelled=lambda: flag["on"])
    assert waits and waits[0] is not None, "the install's wait reads the cancel"
    assert world.objects == {}, "the shipped source is still deleted"


def test_a_restart_before_the_arn_was_written_writes_it_down(world, tmp_path) -> None:
    engine, _host, notes = _restart_after(world, tmp_path, "create accepted")
    notes.put(instance_arn="")
    engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
    assert notes.get("instance_arn"), "a rollback after the resume can name the instance"


def test_a_failed_proof_checkpoint_keeps_the_activation(world, tmp_path) -> None:
    job = SimpleNamespace(lane_state={})
    persisted = {}

    def save():
        if "node" in job.lane_state:
            raise OSError("cannot save proof")
        persisted.update(job.lane_state)

    with pytest.raises(OSError, match="cannot save proof"):
        _launch(world, tmp_path, notes=LaneState(job, save))
    assert "node" not in persisted and persisted["activation_id"] in world.activations
    notes = LaneState(SimpleNamespace(lane_state=persisted), lambda: None)
    assert _engine(world, tmp_path).resume_provision(
        tag=TAG, profile="p", region=REGION, lane_state=notes
    ) == notes.get("node")


def test_a_restart_after_the_activation_is_deleted_needs_the_written_node(world, tmp_path) -> None:
    engine, _host, notes = _restart_after(world, tmp_path, "activation deleted")
    assert notes.get("node"), "the proven node was written before the activation went"
    blank = LaneState(SimpleNamespace(lane_state={}), lambda: None)
    with pytest.raises(AWSError, match="never created"):
        engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=blank)
    assert blank.get("instance_arn") is None


def test_a_proven_node_that_is_gone_fails_by_name_and_the_host_is_removed(world, tmp_path) -> None:
    engine, _host, notes = _restart_after(world, tmp_path, "install running")
    world.nodes.clear()
    with pytest.raises(AWSError, match="host_node_gone"):
        engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
    ec2_id = notes.get("ec2_id")
    assert engine.teardown(tag=TAG, profile="p", region=REGION, ec2_id=ec2_id) is True
    assert world.instances == {}


def test_a_resume_with_no_recorded_activation_adopts_nothing_under_the_name(
    world, tmp_path
) -> None:
    world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    world.activations["0000000f-4b5a-6978-8796-a5b4c3d2e1f0"] = {
        "ActivationId": "0000000f-4b5a-6978-8796-a5b4c3d2e1f0",
        "DefaultInstanceName": TAG,
        "RegistrationsCount": 0,
        "Tags": {},
    }
    notes = _notes()
    with pytest.raises(AWSError, match="never created"):
        _engine(world, tmp_path).resume_provision(
            tag=TAG, profile="p", region=REGION, lane_state=notes
        )
    assert "lightsail put-instance-public-ports" not in world.ops()
    assert notes.get("instance_arn") is None and notes.get("activation_id") is None
    assert TAG in world.instances


def test_a_resume_never_creates(world, tmp_path) -> None:
    engine = _engine(world, tmp_path)
    with pytest.raises(AWSError, match="never created"):
        engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=_notes())
    assert "lightsail create-instances" not in world.ops()


# ── the product's source ──


def test_a_checkout_gateway_ships_its_source_and_only_this_node_reads_it(world, tmp_path) -> None:
    host = Host(world)
    node = _launch(world, tmp_path, host, ship=True)
    key = iam_lightsail.source_key(ROLE_ID, node, TAG)
    assert host.fetched == key and host.fetch_ok
    assert world.objects == {}, "the shipped source is deleted once the install ends"
    world.objects[key] = b"x"
    assert world.node_reads(node, key)
    assert not world.node_reads("mi-0another0000000", key), "another host cannot read it"
    assert not world.node_reads(node, f"{TAG}/kirocrew-src.tar.gz")


def test_a_versioned_bucket_keeps_no_copy_of_the_shipped_source(world, tmp_path) -> None:
    class _Versioned(Host):
        def __call__(self, node, script, profile, region, **kw):
            answer = super().__call__(node, script, profile, region, **kw)
            if "KCLS-STATE" in script and self.fetched:
                world.versions[self.fetched] = ["3HL4kqtJlcpXroDTDmJ", "null"]
            return answer

    _launch(world, tmp_path, _Versioned(world), ship=True)
    assert world.objects == {} and world.versions == {}
    assert sum("--version-id" in a for a in world.argv) == 2


def test_a_released_gateway_installs_its_release_tag(world, tmp_path) -> None:
    host = Host(world)
    _launch(world, tmp_path, host, ship=False)
    assert host.fetched == "clone"
    assert "--branch v1.2.3" in host.scripts[1]
    assert not any(a[:2] == ["s3api", "put-object"] for a in world.argv)


def test_a_release_tag_that_cannot_be_confirmed_creates_nothing(world, tmp_path) -> None:
    engine = _engine(world, tmp_path, ship=False)
    engine.preflight("p", REGION, launched_by="dev-fleet")

    def unconfirmed() -> str:
        raise AWSError("The launch stopped before creating anything: no release tag confirmed")

    engine._resolve_ref = unconfirmed
    with pytest.raises(AWSError) as got:
        engine.provision(tag=TAG, size_key="light", profile="p", region=REGION)
    assert got.value.created_nothing is True
    assert "ssm create-activation" not in world.ops() and not world.instances


def test_the_launch_costs_three_run_commands_and_no_session(world, tmp_path) -> None:
    host = Host(world)
    node = _launch(world, tmp_path, host, ship=True)
    _engine(world, tmp_path, host).register(instance_id=node, tag=TAG, profile="p", region=REGION)
    assert len(host.scripts) == 3


# ── register, removal, transport ──


def test_register_checks_the_host_and_joins_no_crew_list(world, tmp_path, monkeypatch) -> None:
    called: list = []
    monkeypatch.setattr(
        "kiro_crew.cloud.connect.register_instance", lambda *a, **k: called.append(a)
    )
    node = _launch(world, tmp_path)
    _engine(world, tmp_path, Host(world, state="done")).register(
        instance_id=node, tag=TAG, profile="p", region="r", launched_by="app"
    )
    assert called == []
    with pytest.raises(RuntimeError, match="host_install_failed"):
        _engine(world, tmp_path, Host(world, state="installing")).register(
            instance_id=node, tag=TAG, profile="p", region="r"
        )


def test_removing_a_stale_job_leaves_the_replacement_instance_untouched(world, tmp_path) -> None:
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    job = launch_job.run_launch(_app_job(store, TAG), store, _engine(world, tmp_path))
    assert job.status == launch_job.DONE
    saved = store.get(job.id)
    original = world.instances[TAG]
    assert saved.lane_state["ec2_id"] == original.ec2_id
    replacement = world.add_instance(TAG, original.tags)
    assert replacement.ec2_id != original.ec2_id

    with pytest.raises(AWSError, match="now belongs to another instance"):
        launch_job._teardown_job(_engine(world, tmp_path), saved)
    assert world.instances[TAG] is replacement
    assert "lightsail delete-instance" not in world.ops()


def test_teardown_cannot_verify_the_recorded_id_without_a_support_code(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    world.instances[TAG].ec2_id = ""
    with pytest.raises(AWSError, match="Could not verify the identity"):
        _engine(world, tmp_path).teardown(
            tag=TAG, profile="p", region=REGION, ec2_id=notes.get("ec2_id")
        )
    assert "lightsail delete-instance" not in world.ops()


def test_teardown_of_a_host_already_gone_is_confirmed(world, tmp_path) -> None:
    assert _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION) is True


def test_teardown_that_cannot_see_the_host_go_answers_false(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    world.sticky_delete = True
    engine = _engine(world, tmp_path)
    assert engine.teardown(tag=TAG, profile="p", region=REGION, ec2_id=notes.get("ec2_id")) is False


def test_a_rollback_with_no_recorded_identity_keeps_the_instance(world, tmp_path) -> None:
    replacement = world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    with pytest.raises(AWSError, match="so it was kept"):
        _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION)
    assert world.instances[TAG] is replacement
    assert "lightsail delete-instance" not in world.ops()


def test_a_rollback_before_the_identity_phase_spares_a_replacement(world, tmp_path) -> None:
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    world.never_online = True
    job = launch_job.run_launch(_app_job(store, TAG), store, _engine(world, tmp_path))
    assert job.status == launch_job.FAILED and job.rolled_back and not world.instances
    saved = store.get(job.id)
    assert saved.lane_state["instance_arn"] and not saved.lane_state.get("ec2_id")
    replacement = world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    with pytest.raises(AWSError, match="now belongs to another instance"):
        launch_job._teardown_job(_engine(world, tmp_path), saved)
    assert world.instances[TAG] is replacement


def test_preflight_reads_no_activation_tier_and_the_policy_grants_none(world, tmp_path) -> None:
    node = _launch(world, tmp_path)
    assert node and TAG in world.instances
    assert "ssm get-service-setting" not in world.ops()
    actions = [
        a
        for st in iam_lightsail.launcher_policy_document()["Statement"]
        for a in ([st["Action"]] if isinstance(st.get("Action"), str) else st.get("Action") or [])
    ]
    assert "ssm:GetServiceSetting" not in actions


def _activation_tags(**kw: Any) -> dict:
    """The tags ``ssm_hybrid.create_activation`` puts on an activation (and its node)."""
    seen: list = []

    def record(args, *_a, **_k):
        seen.append(args)
        return {"ActivationId": "a", "ActivationCode": "c"}

    ssm_hybrid.create_activation(
        role="r",
        instance_name="n",
        tag="kc-x",
        expiry_minutes=5,
        profile="p",
        region=REGION,
        call=record,
        **kw,
    )
    return _parse_tags(_after(seen[0], "--tags"), lower=False)


def test_run_command_reaches_this_lanes_nodes_and_no_other_lanes(world, tmp_path) -> None:
    _launch(world, tmp_path)
    doc = iam_lightsail.launcher_policy_document()
    arn = f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/mi-0123456789abcdef0"
    ours = _resource_ctx(world.nodes[0]["Tags"], "ssm:resourceTag")
    # Another lane's activation (the MicroVM lane's) carries only the shared tags.
    other = _resource_ctx(_activation_tags(), "ssm:resourceTag")
    for action in ("ssm:SendCommand", "ssm:StartSession", "ssm:DeregisterManagedInstance"):
        assert allowed(doc, action, arn, ours), action
        assert not allowed(doc, action, arn, other), action


def test_the_transport_is_the_ec2_lanes_with_a_status_period(world, tmp_path) -> None:
    from kiro_crew.cloud.ec2_pod_transport import Ec2PodTransport

    transport = _engine(world, tmp_path).pod_transport(
        instance_id="mi-1", tag=TAG, profile="p", region="r"
    )
    assert isinstance(transport, Ec2PodTransport) and transport.instance_id == "mi-1"
    assert transport.status_cache_secs({"phase": "fetching", "job_running": True}) == 30.0
    assert transport.status_cache_secs({"phase": "up", "job_running": False}) == 600.0
    assert transport.status_cache_secs({"phase": "failed"}) == 600.0


def test_both_launched_lanes_run_a_pods_up_the_same_way(world, tmp_path, monkeypatch) -> None:
    """The same host-side ``up`` script reaches both lanes' hosts as the same call: one user,
    one login home, so one data home holds the saved sign-in a pod's ``pod up`` reads."""
    from kiro_crew.cloud import host_pod_scripts, ssm
    from kiro_crew.cloud.launch_engine import RealLaunchEngine

    sent: list[tuple] = []

    def run_command(instance_id, script, profile="", region="", **kw):
        sent.append((script, profile, region, kw.get("run_as", "ec2-user")))
        return SimpleNamespace(exit_code=0, stdout="", stderr="", status="Success")

    monkeypatch.setattr(ssm, "run_command", run_command)
    up = host_pod_scripts.script("status", "p2")
    lanes = (
        _engine(world, tmp_path).pod_transport(
            instance_id="mi-1", tag=TAG, profile="p", region="r"
        ),
        RealLaunchEngine.pod_transport(
            object.__new__(RealLaunchEngine), instance_id="i-1", tag=TAG, profile="p", region="r"
        ),
    )
    for transport in lanes:
        transport.run(
            up, timeout_secs=60
        )  # flake-ok: a value passed through to the fake, never waited on
    assert sent[0] == sent[1] == (up, "p", "r", "ec2-user")


def _app_job(store, tag=""):
    job = store.create(
        provider_id="aws_lightsail",
        profile="p",
        region=REGION,
        size_key="light",
        launched_by="example",
        skip_signin=True,
    )
    job.tag = tag
    store.save(job)
    return job


def test_occupied_name_is_rejected_before_creating_an_activation(world, tmp_path) -> None:
    previous = world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    world.fail[("lightsail", "create-instances")] = AWSError("instance name already exists")
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    result = launch_job.run_launch(_app_job(store, TAG), store, _engine(world, tmp_path))
    assert world.instances.get(TAG) is previous, "rollback removed the pre-existing instance"
    assert "ssm create-activation" not in world.ops()
    assert result.status == launch_job.FAILED and result.tag == "" and result.created_nothing


def test_source_delete_refusal_survives_rollback_and_a_new_removal(
    world, tmp_path, monkeypatch
) -> None:
    store = launch_job.LaunchJobStore()
    job = _app_job(store)
    engine = _engine(world, tmp_path, ship=True)
    monkeypatch.setattr(engine, "_delete", lambda *a, **kw: {"removed": False, "error": "refused"})
    result = launch_job.run_launch(job, store, engine)
    assert result.status == launch_job.FAILED and not result.rolled_back
    assert len(world.objects) == 1 and "source" in result.error.lower()
    from kiro_crew.dashboard.cloud_launch_start import destroy_crew

    key = next(iter(world.objects))
    assert store.get(job.id).lane_state["source_key"] == key
    state = SimpleNamespace(cloud_launch_engine=_engine(world, tmp_path))
    removed = destroy_crew(state, store.list(), result.tag, "p", REGION, result.provider_id)
    assert removed["ok"] and world.objects == {}


def test_activation_delete_refusal_never_confirms_cleanup(world, tmp_path) -> None:
    store = launch_job.LaunchJobStore()
    world.fail[("ssm", "delete-activation")] = AWSError("refused")
    result = launch_job.run_launch(_app_job(store), store, _engine(world, tmp_path))
    assert result.status == launch_job.FAILED and not result.rolled_back
    assert result.lane_state["activation_id"] in world.activations
    with pytest.raises(AWSError, match="could not delete activation"):
        _engine(world, tmp_path).teardown(tag=result.tag, profile="p", region=REGION)
    del world.fail[("ssm", "delete-activation")]
    assert _engine(world, tmp_path).teardown(tag=result.tag, profile="p", region=REGION)
    assert world.activations == {}


def test_a_refused_activation_creates_nothing_and_holds_no_slot(world, tmp_path) -> None:
    def refused(operation: str, action: str) -> AWSError:
        stderr = (
            f"An error occurred (AccessDeniedException) when calling the {operation} "
            f"operation: not authorized to perform: {action}"
        )
        return AWSError(stderr, stderr=stderr)

    # A profile without the Systems Manager grants: the rollback's reads are refused too.
    world.fail[("ssm", "create-activation")] = refused("CreateActivation", "ssm:CreateActivation")
    world.fail[("ssm", "describe-activations")] = refused(
        "DescribeActivations", "ssm:DescribeActivations"
    )
    with pytest.raises(AWSError) as raised:
        _launch(world, tmp_path, notes=_notes())
    assert getattr(raised.value, "created_nothing", False) is True
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    result = launch_job.run_launch(_app_job(store), store, _engine(world, tmp_path))
    assert result.status == launch_job.FAILED and result.created_nothing
    assert result.left_nothing, "a launch that created nothing still holds a host slot"
    assert "lightsail create-instances" not in world.ops()


def test_an_activation_that_timed_out_is_still_looked_for(world, tmp_path) -> None:
    world.fail[("ssm", "create-activation")] = AWSError("timed out", stderr="")
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    result = launch_job.run_launch(_app_job(store), store, _engine(world, tmp_path))
    assert result.status == launch_job.FAILED and not result.created_nothing
    assert "ssm describe-activations" in world.ops()


# ── what removal may touch: only what this launch recorded ──


def _other_account() -> World:
    """The same profile, re-pointed at another account: none of the launch's resources."""
    other = World()
    other._sts_get_caller_identity = lambda args: {"Account": "111111111111"}
    return other


def test_a_profile_re_pointed_at_another_account_removes_nothing(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    assert notes.get("account") == ACCOUNT
    elsewhere = _other_account()
    with pytest.raises(AWSError, match="host_account_changed"):
        _engine(elsewhere, tmp_path).teardown(
            tag=TAG, profile="p", region=REGION, **_recorded(notes)
        )
    assert TAG in world.instances and "lightsail delete-instance" not in elsewhere.ops()


def test_a_create_whose_answer_was_lost_is_recorded_and_rolled_back(world, tmp_path) -> None:
    real = world._lightsail_create_instances

    def lost(args):
        real(args)
        raise AWSError("create-instances timed out", stderr="")

    world._lightsail_create_instances = lost
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    job = launch_job.run_launch(_app_job(store, TAG), store, _engine(world, tmp_path))
    assert job.status == launch_job.FAILED and job.rolled_back and world.instances == {}


def test_a_lost_create_answer_still_records_the_arn(world, tmp_path) -> None:
    real = world._lightsail_create_instances

    def lost(args):
        real(args)
        raise AWSError("create-instances timed out", stderr="")

    world._lightsail_create_instances = lost
    notes = _notes()
    with pytest.raises(AWSError, match="timed out"):
        _launch(world, tmp_path, notes=notes)
    assert notes.get("instance_arn") == world._instance_arn(TAG)


def test_a_name_someone_else_takes_first_is_never_recorded_or_deleted(world, tmp_path) -> None:
    """An instance made between the name check and the create carries no launch tag: the
    refused create made nothing, and neither the record nor a removal takes it."""
    real = world._lightsail_create_instances

    def taken(args):
        world.add_instance(TAG, {"kirocrew:managed": "true"})
        return real(args)

    world._lightsail_create_instances = taken
    notes = _notes()
    with pytest.raises(AWSError) as raised:
        _launch(world, tmp_path, notes=notes)
    assert getattr(raised.value, "created_nothing", False) is True
    assert not notes.get("instance_arn") and TAG in world.instances
    engine = _engine(world, tmp_path)
    started = world.now - 2
    with pytest.raises(AWSError, match="now belongs to another instance"):
        engine.teardown(tag=TAG, profile="p", region=REGION, create_started_at=started)
    assert TAG in world.instances


def test_a_retried_create_refused_the_name_it_just_took_is_still_rolled_back(
    world, tmp_path
) -> None:
    real = world._lightsail_create_instances

    def retried(args):
        real(args)
        return real(args)

    world._lightsail_create_instances = retried
    notes = _notes()
    with pytest.raises(AWSError) as raised:
        _launch(world, tmp_path, notes=notes)
    assert getattr(raised.value, "created_nothing", False) is False
    assert notes.get("instance_arn") == world._instance_arn(TAG)


def test_without_an_arn_the_create_time_tells_this_launchs_instance(world, tmp_path) -> None:
    world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    engine = _engine(world, tmp_path)
    started = world.now - 2
    assert engine.teardown(tag=TAG, profile="p", region=REGION, create_started_at=started)
    assert world.instances == {}
    world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    with pytest.raises(AWSError, match="now belongs to another instance"):
        engine.teardown(tag=TAG, profile="p", region=REGION, create_started_at=started - 3600)
    assert TAG in world.instances


def test_a_create_lightsail_does_not_list_yet_is_not_read_as_removed(world, tmp_path) -> None:
    world.add_instance(TAG, {"kirocrew:managed": "true", "kirocrew:launch": TAG})
    real = world._lightsail_get_instance
    hidden = {"reads": 3}

    def not_listed_yet(args):
        if hidden["reads"]:
            hidden["reads"] -= 1
            raise AWSError("not found", stderr="An error occurred (NotFoundException) x")
        return real(args)

    world._lightsail_get_instance = not_listed_yet
    engine = _engine(world, tmp_path)
    assert engine.teardown(tag=TAG, profile="p", region=REGION, create_started_at=world.now)
    assert world.instances == {} and "lightsail delete-instance" in world.ops()


def test_removal_goes_by_the_recorded_ids_never_by_name_or_tag(world, tmp_path) -> None:
    store = launch_job.LaunchJobStore(root=tmp_path / "jobs")
    job = launch_job.run_launch(_app_job(store, TAG), store, _engine(world, tmp_path))
    assert job.status == launch_job.DONE
    ours = world.nodes[0]
    ours["Tags"]["kirocrew:launch"] = "edited-by-hand"
    spare = "0000000e-4b5a-6978-8796-a5b4c3d2e1f0"
    world.activations[spare] = {
        "ActivationId": spare,
        "DefaultInstanceName": TAG,
        "RegistrationsCount": 0,
        "Tags": {"kirocrew:managed": "true", "kirocrew:launch": TAG},
    }
    stranger = dict(ours, InstanceId="mi-0eeeeeeeeeeeeeeee", ActivationId=spare)
    stranger["Tags"] = {"kirocrew:managed": "true", "kirocrew:launch": TAG}
    world.nodes.append(stranger)
    assert launch_job._teardown_job(_engine(world, tmp_path), store.get(job.id)) is True
    assert [n["InstanceId"] for n in world.nodes] == ["mi-0eeeeeeeeeeeeeeee"]
    assert list(world.activations) == [spare]


def test_a_kept_instance_does_not_stop_the_rest_of_the_removal(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    original = world.instances[TAG]
    replacement = world.add_instance(TAG, original.tags)
    key = iam_lightsail.source_key(ROLE_ID, notes.get("node"), TAG)
    notes.put(source_key=key)
    world.objects[key] = b"source"
    with pytest.raises(AWSError, match="now belongs to another instance"):
        _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION, **_recorded(notes))
    assert world.instances[TAG] is replacement
    assert world.nodes == [] and world.objects == {}


def test_a_refused_instance_delete_does_not_stop_the_rest_of_the_removal(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    world.fail[("lightsail", "delete-instance")] = AWSError("refused", stderr="refused")
    with pytest.raises(AWSError, match="refused"):
        _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION, **_recorded(notes))
    assert TAG in world.instances and world.nodes == []


def test_resume_leaves_a_replacement_s_ports_and_arn_alone(world, tmp_path) -> None:
    engine, _host, notes = _restart_after(world, tmp_path, "create accepted")
    notes.put(instance_arn=world._instance_arn(TAG))
    tags = world.instances[TAG].tags
    del world.instances[TAG]
    world.add_instance(TAG, tags)
    before = world.ops().count("lightsail put-instance-public-ports")
    with pytest.raises(AWSError, match="now belongs to another instance"):
        engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
    assert world.ops().count("lightsail put-instance-public-ports") == before


def test_resume_without_an_arn_refuses_an_instance_made_later(world, tmp_path) -> None:
    engine, _host, notes = _restart_after(world, tmp_path, "create accepted")
    assert not notes.get("instance_arn")
    tags = world.instances[TAG].tags
    del world.instances[TAG]
    world.now += 3600
    world.add_instance(TAG, tags)
    before = world.ops().count("lightsail put-instance-public-ports")
    with pytest.raises(AWSError, match="not created by this launch"):
        engine.resume_provision(tag=TAG, profile="p", region=REGION, lane_state=notes)
    assert world.ops().count("lightsail put-instance-public-ports") == before
    assert not notes.get("instance_arn")


def test_an_instance_with_an_add_on_turned_on_is_kept(world, tmp_path) -> None:
    notes = _notes()
    _launch(world, tmp_path, notes=notes)
    world.instances[TAG].add_ons = [{"name": "AutoSnapshot", "status": "Enabled"}]
    with pytest.raises(AWSError, match="host_add_ons_kept: .*AutoSnapshot"):
        _engine(world, tmp_path).teardown(tag=TAG, profile="p", region=REGION, **_recorded(notes))
    assert TAG in world.instances and "lightsail delete-instance" not in world.ops()
    world.instances[TAG].add_ons = [{"name": "AutoSnapshot", "status": "Disabled"}]
    assert _engine(world, tmp_path).teardown(
        tag=TAG, profile="p", region=REGION, **_recorded(notes)
    )


def test_the_create_time_reads_as_a_number_or_iso_8601() -> None:
    assert lightsail_engine._created_at({"createdAt": 1766772000.5}) == 1766772000.5
    iso = {"createdAt": "2025-12-26T18:00:00+00:00"}
    assert lightsail_engine._created_at(iso) == 1766772000.0
    assert lightsail_engine._created_at({"createdAt": "soon"}) is None
