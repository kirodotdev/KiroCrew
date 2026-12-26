"""A denied cloud launch shows one plain sentence and keeps AWS's own text whole
beside it (``AWSError.summary`` / ``.detail``, ``LaunchJob.error_detail``).

AWS's denial names the caller's assumed-role ARN (account id, role and session
name); the sentence must not carry it, and the folded text must not be cut.
"""

from __future__ import annotations

import pytest

from kiro_crew.cloud import aws, ec2, ec2_failure
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import sizes, source
from kiro_crew.cloud.launch_failure_log import CLIP_MARK

_ACCT = "123456789012"
_DENIAL = (
    "aws: [ERROR]: An error occurred (AccessDenied) when calling the CreateChangeSet "
    f"operation: User: arn:aws:sts::{_ACCT}:assumed-role/read-only/session-name is not "
    "authorized to perform: cloudformation:CreateChangeSet on resource: "
    f"arn:aws:cloudformation:us-east-1:{_ACCT}:stack/kirocrew-kc-22d3b9/*" + " padding" * 60
)


def _deploy_error(err: str, failures=None, host_policies=()) -> aws.AWSError:
    return ec2_failure.deploy_error(
        rc=255,
        err=err,
        failures=failures or [],
        tier=sizes.default_tier(),
        extra_managed_policy_arns=host_policies,
        capacity_zones=[],
        explicit_subnet=False,
    )


_ACTION = "cloudformation:CreateChangeSet"


def _denied(action: str, resource: str) -> str:
    return f"AccessDenied: User: u is not authorized to perform: {action} on resource: {resource}"


def _event(reason: str) -> dict[str, str]:
    return {"resource": "R", "reason": reason}


_ROLE_EVENT = _event(_denied("iam:CreateRole", "role kirocrew-x"))


class TestAWSErrorSplit:
    def test_a_denied_deploy_has_a_plain_summary_and_the_whole_raw_text(self):
        exc = _deploy_error(_DENIAL)
        assert exc.summary == (
            "cloudformation deploy failed: grant `cloudformation:CreateChangeSet` "
            "(see `kirocrew cloud iam-policy`) and retry"
        )
        assert _ACCT not in exc.summary
        assert exc.detail == _DENIAL.strip()
        # The message the CLI prints is unchanged: the remedy, then the raw text.
        assert str(exc).startswith(exc.summary + " — aws: [ERROR]:")

    def test_a_deploy_with_no_plain_cause_has_no_summary(self):
        exc = _deploy_error("aws: [ERROR]: Failed to create/update the stack.")
        assert exc.summary == ""
        assert exc.detail == ""

    def test_a_deploy_keeps_the_stack_events_in_the_detail(self):
        reason = f"User: arn:aws:sts::{_ACCT}:assumed-role/r/s is not authorized to perform: iam:PassRole"
        exc = _deploy_error(
            "aws: [ERROR]: Failed",
            [{"resource": "Instance", "status": "CREATE_FAILED", "reason": reason}],
        )
        assert "iam:PassRole" in exc.summary and _ACCT not in exc.summary
        assert exc.detail.endswith(f"root cause: Instance: {reason}")

    def test_a_deploy_an_event_deny_refused_names_the_deny(self):
        reason = (
            f"User: arn:aws:sts::{_ACCT}:assumed-role/r/s is not authorized to perform: "
            "iam:PassRole on resource: x with an explicit deny in an identity-based policy"
        )
        exc = _deploy_error(
            "aws: [ERROR]: Failed",
            [{"resource": "Instance", "status": "CREATE_FAILED", "reason": reason}],
        )
        assert "a Deny statement refused `iam:PassRole`" in exc.summary
        assert "grant `" not in exc.summary and _ACCT not in exc.summary

    def test_checked_splits_a_denial(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (255, "", _DENIAL))
        with pytest.raises(aws.AWSError) as caught:
            aws.checked(["cloudformation", "deploy"], action="cloudformation:CreateStack")
        exc = caught.value
        assert exc.summary == (
            "cloudformation:CreateStack failed: grant `cloudformation:CreateChangeSet` "
            "(see `kirocrew cloud iam-policy`) and retry"
        )
        assert exc.detail == _DENIAL.strip()
        assert str(exc) == f"{exc.summary} — {_DENIAL.strip()[:400]}"

    def test_checked_leaves_an_unexplained_failure_unsplit(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (1, "", "Throttling"))
        with pytest.raises(aws.AWSError) as caught:
            aws.checked(["ec2", "describe-vpcs"], action="ec2:DescribeVpcs")
        assert caught.value.summary == "" and caught.value.detail == ""
        assert str(caught.value) == "ec2:DescribeVpcs failed: Throttling"

    def test_a_denied_boundary_create_splits_too(self, monkeypatch):
        denial = (
            "aws: [ERROR]: An error occurred (AccessDenied) when calling the CreatePolicy "
            f"operation: User: arn:aws:sts::{_ACCT}:assumed-role/r/s is not authorized to "
            "perform: iam:CreatePolicy on resource: policy kirocrew-ec2-boundary"
        )

        def fake_run(args, *a, **k):
            if args[:2] == ["iam", "get-policy"]:
                return (255, "", "NoSuchEntity")
            return (255, "", denial)

        monkeypatch.setattr(source, "_account_id", lambda *a: _ACCT)
        monkeypatch.setattr(aws, "run_aws", fake_run)
        with pytest.raises(aws.AWSError) as caught:
            source.ensure_instance_boundary("dev", "us-east-1")
        exc = caught.value
        assert exc.summary.startswith("could not create the permissions boundary")
        assert "`kirocrew cloud iam-boundary`" in exc.summary
        assert exc.summary.endswith("grant `iam:CreatePolicy` and retry")
        assert _ACCT not in exc.summary
        assert exc.detail == denial

    def test_a_denied_boundary_read_splits_too(self, monkeypatch):
        denial = (
            "aws: [ERROR]: An error occurred (AccessDenied) when calling the GetPolicy "
            f"operation: User: arn:aws:sts::{_ACCT}:assumed-role/r/s is not authorized to "
            f"perform: iam:GetPolicy on resource: policy arn:aws:iam::{_ACCT}:policy/x"
        )
        monkeypatch.setattr(source, "_account_id", lambda *a: _ACCT)
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (255, "", denial))
        with pytest.raises(aws.AWSError) as caught:
            source.ensure_instance_boundary("dev", "us-east-1")
        exc = caught.value
        assert exc.summary.startswith("could not read the permissions boundary ")
        assert exc.summary.endswith(
            "grant `iam:GetPolicy` (see `kirocrew cloud iam-policy`) and retry"
        )
        assert _ACCT not in exc.summary
        assert exc.detail == denial

    def test_an_absent_admin_only_boundary_splits_too(self, monkeypatch):
        absent = (
            "aws: [ERROR]: An error occurred (NoSuchEntity) when calling the GetPolicy "
            f"operation: Policy arn:aws:iam::{_ACCT}:policy/kirocrew-ec2-kms-boundary was not found."
        )
        monkeypatch.setattr(source, "_require_account", lambda *a: _ACCT)
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (254, "", absent))
        with pytest.raises(aws.AWSError) as caught:
            source.ensure_instance_kms_boundary("dev", "us-east-1")
        exc = caught.value
        assert exc.summary.startswith("could not find the permissions boundary ")
        assert exc.summary.endswith("`kirocrew cloud iam-boundary --ssm-kms`)")
        assert _ACCT not in exc.summary
        assert exc.detail == absent

    def test_a_boundary_failure_with_no_known_cause_stays_unsplit(self, monkeypatch):
        throttled = (
            "aws: [ERROR]: An error occurred (Throttling) when calling the GetPolicy operation"
        )

        def fake_run(args, *a, **k):
            if args[:2] == ["iam", "get-policy"]:
                return (254, "", "NoSuchEntity")
            return (254, "", throttled)

        monkeypatch.setattr(source, "_account_id", lambda *a: _ACCT)
        monkeypatch.setattr(source, "_require_account", lambda *a: _ACCT)
        monkeypatch.setattr(aws, "run_aws", fake_run)
        with pytest.raises(aws.AWSError) as create:
            source.ensure_instance_boundary("dev", "us-east-1")
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (254, "", throttled))
        with pytest.raises(aws.AWSError) as read:
            source.ensure_instance_kms_boundary("dev", "us-east-1")
        for exc in (create.value, read.value):
            assert exc.summary == "" and exc.detail == ""
            assert throttled in str(exc)

    def test_a_denied_stack_read_splits_too(self, monkeypatch):
        denial = (
            "aws: [ERROR]: An error occurred (AccessDenied) when calling the DescribeStacks "
            f"operation: User: arn:aws:sts::{_ACCT}:assumed-role/r/s is not authorized to "
            "perform: cloudformation:DescribeStacks"
        )
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (255, "", denial))
        with pytest.raises(aws.AWSError) as caught:
            ec2.find_stack("kc-1", "dev", "us-east-1")
        exc = caught.value
        assert exc.summary.startswith("could not query stack ")
        assert exc.summary.endswith(
            "grant `cloudformation:DescribeStacks` (see `kirocrew cloud iam-policy`) and retry"
        )
        assert _ACCT not in exc.summary
        assert exc.detail == denial


class _DeniedEngine:
    def __init__(self, exc: Exception):
        self.exc = exc

    def preflight(self, profile, region):
        return None

    def provision(self, *, tag, size_key, profile, region):
        raise self.exc

    def teardown(self, *, tag, profile, region):
        return True


class TestLaunchJobError:
    def test_a_denied_launch_shows_the_sentence_and_keeps_the_raw_text(self, tmp_path):
        store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
        job = store.create(profile="dev", region="us-east-1", size_key="balanced")
        exc = _deploy_error(_DENIAL)
        out = lj.run_launch(job, store, _DeniedEngine(exc))
        assert out.status == lj.FAILED
        # One sentence, ended, then the rollback's own note.
        assert out.error.startswith(f"{exc.summary}. The ")
        assert _ACCT not in out.error
        assert out.step(lj.STEP_PROVISION).detail == f"{exc.summary}."
        assert out.error_detail == _DENIAL.strip()
        back = lj.LaunchJobStore(root=store.root).get(job.id)
        assert back.error_detail == out.error_detail
        assert back.to_dict()["error_detail"] == out.error_detail

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            pytest.param(_deploy_error(_DENIAL), _ACTION, id="missing-grant"),
            pytest.param(
                _deploy_error(f"{_DENIAL} because no identity-based policy allows the call"),
                _ACTION,
                id="no-identity-policy",
            ),
            pytest.param(
                _deploy_error(f"{_DENIAL} because no service control policy allows it"),
                "",
                id="organization-policy",
            ),
            pytest.param(
                _deploy_error(f"{_DENIAL} because no permissions boundary allows it"),
                "",
                id="permissions-boundary",
            ),
            pytest.param(
                _deploy_error(f"{_DENIAL} with an explicit deny in a policy"),
                "",
                id="deny-statement",
            ),
            pytest.param(
                _deploy_error(_denied("kms:GenerateDataKey", "arn:aws:kms:us-east-1::key/k")),
                "",
                id="action-outside-the-policy",
            ),
            pytest.param(
                _deploy_error(_denied("s3:PutObject", '"arn:aws:s3:::other-bucket/a.tgz"')),
                "",
                id="resource-outside-the-policy",
            ),
            pytest.param(
                _deploy_error(_denied("s3:PutObject", '"arn:aws:s3:::kirocrew-src-x/a.tgz"')),
                "s3:PutObject",
                id="quoted-resource-in-the-policy",
            ),
            pytest.param(
                _deploy_error(_denied("iam:CreatePolicy", "policy kirocrew-ec2-boundary")),
                "iam:CreatePolicy",
                id="resource-without-an-arn",
            ),
            pytest.param(
                _deploy_error("Failed", [_ROLE_EVENT, _event(f"{_DENIAL} with an explicit deny")]),
                "iam:CreateRole",
                id="another-event-is-a-deny-statement",
            ),
            pytest.param(
                _deploy_error("Failed", [_event(f"{_DENIAL} with an explicit deny"), _ROLE_EVENT]),
                "iam:CreateRole",
                id="behind-a-deny-statement",
            ),
            pytest.param(
                _deploy_error(
                    "Failed",
                    [
                        _event(f"{_DENIAL} because no service control policy allows it"),
                        _event(_denied("kms:GenerateDataKey", "arn:aws:kms:us-east-1::key/k")),
                        {"resource": "WaitCondition", "reason": _denied("ec2:RunInstances", "i")},
                        _ROLE_EVENT,
                    ],
                ),
                "iam:CreateRole",
                id="behind-other-refusals-passed-over",
            ),
            pytest.param(
                _deploy_error(
                    "Failed",
                    [_event(_denied("iam:AttachRolePolicy", "role kirocrew-x"))],
                    host_policies=("arn:aws:iam::aws:policy/Host",),
                ),
                "",
                id="attach-of-a-host-policy",
            ),
            pytest.param(
                _deploy_error("Failed", [_event("creation cancelled")] * 4 + [_ROLE_EVENT]),
                "iam:CreateRole",
                id="event-past-the-ones-the-detail-keeps",
            ),
            pytest.param(
                aws.AWSError("x", missing_action="iam:GetPolicy", stderr="(AccessDenied) Denied"),
                "",
                id="action-aws-did-not-name",
            ),
            pytest.param(_deploy_error("aws: [ERROR]: Failed"), "", id="no-denial"),
            pytest.param(RuntimeError("boom"), "", id="not-an-aws-error"),
        ],
    )
    def test_only_a_missing_grant_keeps_its_action(self, tmp_path, exc, expected):
        store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
        job = store.create(profile="dev", region="us-east-1", size_key="balanced")
        assert lj.run_launch(job, store, _DeniedEngine(exc)).status == lj.FAILED
        back = lj.LaunchJobStore(root=store.root).get(job.id)
        assert back.missing_action == expected
        assert back.to_dict()["missing_action"] == expected

    def test_a_long_raw_text_survives_whole(self, tmp_path):
        store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
        job = store.create(profile="dev", region="us-east-1", size_key="balanced")
        reason = "y" * 9000 + " END-OF-ROOT-CAUSE"
        exc = _deploy_error(
            _DENIAL, [{"resource": "Instance", "status": "CREATE_FAILED", "reason": reason}]
        )
        out = lj.run_launch(job, store, _DeniedEngine(exc))
        back = lj.LaunchJobStore(root=store.root).get(job.id)
        assert back.error_detail == exc.detail
        assert back.error_detail.endswith(" END-OF-ROOT-CAUSE")
        assert out.error.startswith(exc.summary)

    def test_an_error_with_no_summary_keeps_a_marked_head_and_its_whole_text(self, tmp_path):
        store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
        job = store.create(profile="dev", region="us-east-1", size_key="balanced")
        out = lj.run_launch(job, store, _DeniedEngine(RuntimeError("x" * 500)))
        head = "x" * (400 - len(CLIP_MARK)) + CLIP_MARK
        assert out.error.startswith(head)
        assert "x" * 401 not in out.error
        assert out.error_detail == "x" * 500
        assert out.step(lj.STEP_PROVISION).detail == head
