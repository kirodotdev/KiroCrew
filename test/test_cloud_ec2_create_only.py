"""A launch that drew a fresh tag never updates, or deletes by name, a stack it did not create.

``ec2.deploy(create_only=True)``, which the EC2 engine's ``provision`` asks for, raises
``ec2.TagInUse`` before it uploads or deploys anything. Until ``deploy``'s lookup has
found no stack with the name, the engine marks any failure ``tag_unverified`` and
``created_nothing`` (cloud.md, "A fresh tag that names a stack already there"). A name
taken after the lookup is refused by the create (test_cloud_ec2_create_stack.py).
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.cloud import aws, ec2
from kiro_crew.cloud import launch_engine as le
from kiro_crew.cloud import sizes
from kiro_crew.validation import ValidationError


def _deploy(**kw: Any) -> ec2.DeployResult:
    return ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1", **kw)


def _provision(**kw: Any) -> str:
    args = {"tag": "t1", "size_key": sizes.default_tier().key, "profile": "dev"}
    args.update({"region": "us-east-1"}, **kw)
    return le.RealLaunchEngine().provision(**args)


class TestACreateOnlyDeployLeavesAnExistingStack:
    def test_a_fresh_tag_that_names_a_stack_changes_nothing(self, monkeypatch):
        import kiro_crew.cloud.source as source_mod

        monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: {"StackStatus": "CREATE_COMPLETE"})
        monkeypatch.setattr(
            source_mod, "upload_source", lambda *a, **k: pytest.fail("must not upload")
        )
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: pytest.fail("must not deploy"))
        with pytest.raises(ec2.TagInUse) as raised:
            _deploy(create_only=True)
        assert raised.value.created_nothing is True

    def test_the_ec2_engine_asks_for_a_create_only_deploy(self, monkeypatch):
        seen: dict = {}

        def _fake(**kw):
            seen.update(kw)
            return ec2.DeployResult(tag=kw["tag"], stack_name="s", region="r", instance_id="i-1")

        monkeypatch.setattr(le.ec2, "deploy", _fake)
        assert _provision() == "i-1"
        assert seen["create_only"] is True

    def test_a_failure_up_to_the_lookup_created_nothing(self, monkeypatch):
        def _throttled(*_a, **_k):
            raise aws.AWSError("Rate exceeded", action="cloudformation:DescribeStacks")

        monkeypatch.setattr(ec2, "find_stack", _throttled)
        with pytest.raises(aws.AWSError) as raised:
            _deploy()
        assert raised.value.created_nothing is True
        monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: pytest.fail("looked up"))
        with pytest.raises(ValidationError) as bad:
            ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="no region")
        assert bad.value.created_nothing is True

    def test_the_instance_policy_check_runs_before_the_lookup(self, monkeypatch):
        from kiro_crew.cloud import host_policy

        def _bad_descriptor() -> None:
            raise ValueError("bad descriptor")

        monkeypatch.setattr(host_policy, "instance_policy", _bad_descriptor)
        monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: pytest.fail("looked up"))
        with pytest.raises(ValueError) as raised:
            _deploy(create_only=True)
        assert raised.value.created_nothing is True


class TestAFreshTagIsUnverifiedUntilTheLookupSaysAbsent:
    @pytest.mark.parametrize(
        "where",
        ["setup", "lookup", "in_use"],
    )
    def test_a_failure_before_the_name_is_checked_is_marked(self, monkeypatch, where):
        if where == "setup":

            def _no_thread(*_a, **_k):
                raise RuntimeError("can't start new thread")

            monkeypatch.setattr(le, "_start_progress_poller", _no_thread)
            monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: pytest.fail("looked up"))
        elif where == "lookup":

            def _throttled(*_a, **_k):
                raise aws.AWSError("Rate exceeded", action="cloudformation:DescribeStacks")

            monkeypatch.setattr(ec2, "find_stack", _throttled)
        else:
            monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: {"StackStatus": "X"})
        with pytest.raises(Exception) as raised:
            _provision(on_progress=lambda _line: None)
        assert raised.value.tag_unverified is True and raised.value.created_nothing is True

    def test_a_failure_after_the_name_is_checked_keeps_the_tag(self, monkeypatch):
        import kiro_crew.cloud.source as source_mod

        monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: None)

        def _after_the_lookup(*_a, **_k):
            raise RuntimeError("after the lookup")

        monkeypatch.setattr(source_mod, "find_repo_root", _after_the_lookup)
        with pytest.raises(RuntimeError, match="after the lookup") as raised:
            _provision()
        assert getattr(raised.value, "tag_unverified", False) is False

    def test_a_failed_release_lookup_after_the_check_created_nothing(self, monkeypatch):
        import kiro_crew.cloud.source as source_mod

        monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: None)
        monkeypatch.setattr(source_mod, "find_repo_root", lambda: None)

        def _offline(*_a, **_k):
            raise OSError("network unreachable")

        monkeypatch.setattr(ec2, "resolve_public_ref", _offline)
        with pytest.raises(OSError) as raised:
            _provision()
        assert raised.value.created_nothing is True
        assert getattr(raised.value, "tag_unverified", False) is False
