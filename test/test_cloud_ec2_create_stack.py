"""A fresh launch creates its stack with a call that refuses an existing name.

``ec2.deploy(create_only=True)`` runs ``create-stack``, keeps the id in its answer, and
waits by that id. ``cloudformation deploy`` would update a stack that took the name after
the lookup, and a read by name would keep, and later delete, the other launch's stack.
No real AWS call: ``aws.run_aws`` is faked.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_cloud_ec2_capacity_retry import _FakeAws

import kiro_crew.cloud.source as source_mod
from kiro_crew import platform_compat
from kiro_crew.cloud import aws, ec2
from kiro_crew.cloud import launch_engine as le
from kiro_crew.cloud import sizes

TAG = "kc-22d3b9"
IN_USE = (
    "\nAn error occurred (AlreadyExistsException) when calling the CreateStack operation: "
    f"Stack [kirocrew-{TAG}] already exists\n"
)
POLICIES = ("arn:aws:iam::123456789012:policy/A", "arn:aws:iam::123456789012:policy/B")


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> _FakeAws:
    return _FakeAws(
        monkeypatch,
        sizes.TIERS_BY_KEY["power"],
        zones=[],
        subnets={"us-east-1c": "subnet-0c", "us-east-1a": "subnet-0a"},
    )


def _create(fake: _FakeAws, reported: list[str], **kw: Any) -> ec2.DeployResult:
    return ec2.deploy(
        tag=TAG,
        tier=fake.tier,
        profile="dev",
        region="us-east-1",
        ship_source=True,
        create_only=True,
        on_stack_id=reported.append,
        **kw,
    )


def _argv(**kw: Any) -> list[str]:
    return ec2.build_deploy_argv(
        tag=TAG,
        tier=sizes.get_tier("light"),
        vpc_id="vpc-1",
        subnet_id="subnet-1",
        permissions_boundary_arn="arn:aws:iam::123456789012:policy/kirocrew-ec2-boundary",
        extra_packages="git tmux",
        extra_managed_policy_arns=POLICIES,
        **kw,
    )


def test_the_create_argv_carries_the_parameters_and_tags_of_the_deploy_argv() -> None:
    deploy, create = _argv(), _argv(create=True)
    assert deploy[:2] == ["cloudformation", "deploy"]
    assert create[:2] == ["cloudformation", "create-stack"]
    sent = {
        p["ParameterKey"]: p["ParameterValue"]
        for p in json.loads(create[create.index("--parameters") + 1])
    }
    start = deploy.index("--parameter-overrides") + 1
    assert sent == dict(a.split("=", 1) for a in deploy[start:])
    # A value with commas or spaces stays one value.
    assert sent["ExtraManagedPolicyArns"] == ",".join(POLICIES)
    assert sent["ExtraPackages"] == "git tmux"
    tags = create[create.index("--tags") + 1 : create.index("--parameters")]
    assert tags == ["Key=kirocrew:managed,Value=true", f"Key=kirocrew:instance,Value={TAG}"]


def test_the_template_fits_the_body_create_stack_takes() -> None:
    # CloudFormation takes at most 51,200 bytes in ``--template-body``.
    assert ec2._template_path().stat().st_size <= 51_200


def test_the_id_is_reported_before_the_wait_which_goes_by_it(fake: _FakeAws) -> None:
    reported: list[str] = []
    seen_at_wait: list[list[str]] = []
    fake.on_wait = lambda: seen_at_wait.append(list(reported))
    result = _create(fake, reported)
    sid = fake.stack_id(1)
    assert reported == [sid] and seen_at_wait == [[sid]] and fake.waited == [sid]
    assert result.instance_id == "i-1"
    assert fake.own_groups["wait"] is False, "no cancel watch: it keeps the terminal"


def test_a_name_taken_after_the_lookup_is_refused_and_nothing_is_touched(
    fake: _FakeAws, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.create_answer = (254, "", IN_USE)
    reported: list[str] = []
    with pytest.raises(ec2.TagInUse) as raised:
        _create(fake, reported)
    assert raised.value.created_nothing is True
    assert reported == [] and fake.waited == [] and fake.deleted == 0
    assert fake.cleaned == 0, "the other launch reads the archive under the shared key"
    # The engine then tells run_launch to drop the tag, so no rollback goes by the name.
    monkeypatch.setattr(source_mod, "find_repo_root", lambda: object())
    checked: list[bool] = []
    with pytest.raises(ec2.TagInUse) as marked:
        le.RealLaunchEngine().provision(
            tag=TAG,
            size_key=fake.tier.key,
            profile="dev",
            region="us-east-1",
            on_tag_checked=lambda: checked.append(True),
        )
    assert checked == [True] and marked.value.tag_unverified is True


@pytest.mark.parametrize(
    "answer",
    [(124, "", "aws call timed out after 60s"), (0, "", ""), (0, '{"StackId": "other"}', "")],
    ids=["timed-out", "empty", "not-an-id"],
)
def test_a_lost_answer_keeps_no_id_and_deletes_or_reads_nothing_by_name(
    fake: _FakeAws, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, str, str]
) -> None:
    fake.create_answer = answer
    monkeypatch.setattr(
        ec2, "get_stack_failures", lambda *a, **k: pytest.fail("read the stack by name")
    )
    reported: list[str] = []
    with pytest.raises(aws.AWSError) as raised:
        _create(fake, reported)
    # The stack may exist, so the launch is not marked as having created nothing.
    assert getattr(raised.value, "created_nothing", False) is False
    assert reported == [] and fake.deleted == 0 and fake.deployed == ["subnet-0c"]
    assert fake.cleaned == 1, "a stack that did start fails without it, and rolls back"


def test_another_launchs_source_archive_is_never_replaced(
    fake: _FakeAws, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    def _taken(*_a: Any, new_only: bool = False) -> tuple[str, str]:
        asked.append(new_only)
        raise source_mod.SourceKeyTaken("taken", action="s3:PutObject")

    monkeypatch.setattr(source_mod, "upload_source", _taken)
    with pytest.raises(ec2.TagInUse) as raised:
        _create(fake, [])
    assert asked == [True] and raised.value.created_nothing is True
    assert fake.deployed == [] and fake.cleaned == 0


def _refusal(code: str) -> tuple[int, str, str]:
    return 254, "", f"An error occurred ({code}) when calling the CreateStack operation: no"


@pytest.mark.parametrize(
    ("code", "proof"),
    [
        ("AccessDenied", True),
        ("LimitExceededException", True),  # the account's stack quota is full
        ("ExpiredToken", True),
        ("ValidationError", True),
        # The CLI sent these more than once: an earlier send may have been accepted.
        ("Throttling", False),
        ("InternalFailure", False),
    ],
)
def test_only_a_definite_refusal_of_the_create_call_created_nothing(
    fake: _FakeAws, code: str, proof: bool
) -> None:
    fake.create_answer = _refusal(code)
    with pytest.raises(aws.AWSError) as raised:
        _create(fake, [])
    assert (getattr(raised.value, "created_nothing", False) is True) is proof
    assert fake.cleaned == 1, "the uploaded source goes"


def test_a_quota_refusal_in_the_next_zone_created_nothing_either(fake: _FakeAws) -> None:
    fake.zones = ["us-east-1c"]
    fake.on_wait = lambda: setattr(fake, "create_answer", _refusal("LimitExceededException"))
    reported: list[str] = []
    with pytest.raises(aws.AWSError) as raised:
        _create(fake, reported)
    assert fake.deleted == 1 and fake.deployed == ["subnet-0c", "subnet-0a"]
    assert reported == [fake.stack_id(1), ""] and raised.value.created_nothing is True


def test_an_error_of_the_wait_is_no_proof(fake: _FakeAws) -> None:
    fake.wait_answer = (255, "", "An error occurred (ExpiredToken) when calling the DescribeStacks")
    with pytest.raises(aws.AWSError) as raised:
        _create(fake, [])
    assert getattr(raised.value, "created_nothing", False) is False


def test_a_cancel_can_end_the_wait_but_never_the_create_call(fake: _FakeAws) -> None:
    sink = object()
    fake.wait_answer = (-9, "", "")  # the cancel watch killed the wait
    reported: list[str] = []
    with pytest.raises(aws.AWSError):
        _create(fake, reported, proc_sink=sink, cancelled=lambda: True)
    assert fake.sinks == {"create-stack": None, "wait": sink}
    assert fake.own_groups == {"create-stack": False, "wait": not platform_compat.IS_MACOS}
    assert reported == [fake.stack_id(1)], "the cancel's rollback deletes by this id"
    assert fake.deleted == 0 and fake.deployed == ["subnet-0c"]


def test_the_wizards_deploy_stays_in_the_terminals_group(fake: _FakeAws) -> None:
    # It hands a sink too, for its Ctrl+C, but never ``create_only``.
    ec2.deploy(tag=TAG, tier=fake.tier, region="us-east-1", ship_source=True, proc_sink=object())
    assert fake.own_groups == {"deploy": False}


def test_each_create_carries_its_own_request_token(fake: _FakeAws) -> None:
    fake.zones = ["us-east-1c"]
    _create(fake, [])
    assert len(fake.tokens) == 2 and len(set(fake.tokens)) == 2


def test_the_failed_events_and_the_wait_go_by_the_id(monkeypatch: pytest.MonkeyPatch) -> None:
    refs: list[str] = []

    def _run(argv: list[str], *a: Any, **k: Any) -> tuple[int, str, str]:
        refs.append(argv[argv.index("--stack-name") + 1])
        return 0, "{}", ""

    sid = _FakeAws.stack_id(None, 1)
    monkeypatch.setattr(aws, "run_aws", _run)
    ec2.get_stack_failures(TAG, "dev", "us-east-1", stack_id=sid)
    ec2.wait_for_create(TAG, "dev", "us-east-1", stack_id=sid)
    ec2.get_stack_failures(TAG, "dev", "us-east-1")
    assert refs == [sid, sid, f"kirocrew-{TAG}"]
