"""An app's host is deleted only by the id of the stack its launch created.

A stack deleted outside Kiro Crew and rebuilt under the same name gets a new id, so the
lifetime removal, the app's own remove, a launch's rollback and the retry in another zone
never reach it. A record that kept no id is never deleted by itself. The real ``ec2``
calls run against a fake ``aws`` CLI that answers as CloudFormation does.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from test_app_hosts_sdk import (  # noqa: F401 - fixtures
    APP,
    INSTANCE,
    PROFILE,
    REGION,
    _home,
    _launch,
    _run,
    _sdk,
    engine,
    granted,
    limits,
    rows,
    stack_id_for,
    state,
)

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import aws, ec2
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud.launch_engine import RealLaunchEngine
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.dashboard.cloud_launch_start import destroy_crew
from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

#: The account the test ids name, and another one a profile may be repointed to.
OUR_ACCOUNT = stack_id_for("kc-x").split(":")[4]
OTHER_ACCOUNT = "9" * 12


class _Cloud:
    """CloudFormation as the ``aws`` CLI answers it: by name the live stack, by id that one."""

    def __init__(self) -> None:
        self.stacks: dict[str, dict[str, Any]] = {}
        self.deleted: list[str] = []
        self.account = OUR_ACCOUNT

    def add(self, tag: str, n: int = 1) -> str:
        sid = stack_id_for(tag, REGION, n)
        self.stacks[sid] = {"name": ec2.stack_name(tag), "tag": tag, "status": "CREATE_COMPLETE"}
        return sid

    def _find(self, ref: str) -> tuple[str, Any]:
        if ref.startswith("arn:"):
            return ref, self.stacks.get(ref)
        if self.account != OUR_ACCOUNT:  # another account holds no stack of ours
            return ref, None
        live = [
            (sid, s)
            for sid, s in self.stacks.items()
            if s["name"] == ref and s["status"] != "DELETE_COMPLETE"
        ]
        return live[-1] if live else (ref, None)

    def run(self, args: list[str], profile: str = "", region: str = "", **_k: Any) -> Any:
        if args[:2] == ["ec2", "describe-instances"]:
            return 0, "running\n", ""
        ref = args[args.index("--stack-name") + 1]
        if ref.startswith("arn:") and f":{self.account}:" not in ref:
            account = ref.split(":")[4]
            return (
                254,
                "",
                (
                    "An error occurred (ValidationError) when calling the DescribeStacks operation: "
                    f"Resource account ({self.account}) doesn't match account ({account}) parsed "
                    f"from ARN: {ref}"
                ),
            )
        sid, stack = self._find(ref)
        if args[1] == "describe-stacks":
            if stack is None:
                return (
                    254,
                    "",
                    (
                        "An error occurred (ValidationError) when calling the DescribeStacks "
                        f"operation: Stack with id {ref} does not exist"
                    ),
                )
            tags = [
                {"Key": ec2.MANAGED_TAG_KEY, "Value": "true"},
                {"Key": ec2.INSTANCE_TAG_KEY, "Value": stack["tag"]},
            ]
            body = {
                "StackName": stack["name"],
                "StackId": sid,
                "StackStatus": stack["status"],
                "Tags": tags,
                "Outputs": [{"OutputKey": "InstanceId", "OutputValue": INSTANCE}],
            }
            return 0, json.dumps({"Stacks": [body]}), ""
        if args[1] == "delete-stack":
            if stack is not None and stack["status"] != "DELETE_COMPLETE":
                stack["status"] = "DELETE_COMPLETE"
                self.deleted.append(sid)
            return 0, "", ""
        if args[1] == "wait":
            return 0, "", ""
        raise AssertionError(f"unexpected aws call {args}")


@pytest.fixture()
def cloud(monkeypatch: pytest.MonkeyPatch) -> _Cloud:
    fake = _Cloud()
    fake.unregistered: list[str] = []  # type: ignore[misc]
    fake.sources_deleted: list[str] = []  # type: ignore[misc]
    monkeypatch.setattr(aws, "run_aws", fake.run)
    monkeypatch.setattr(aws, "assert_human_action", lambda _action: None)
    monkeypatch.setattr(hc.connect_mod, "unregister_instance", fake.unregistered.append)
    monkeypatch.setattr(
        hc.source_mod, "delete_source", lambda tag, *a: fake.sources_deleted.append(tag)
    )
    return fake


def _host(state: Any, cloud: _Cloud) -> lj.LaunchJob:  # noqa: F811
    """One app host whose launch created stack number 1 for its tag."""
    view = _run(_launch(state))
    job = state.cloud_launch_store.get(view["job_id"])
    assert job.stack_id == cloud.add(job.tag), "the launch keeps its stack's id"
    return job


def _rebuild_by_hand(cloud: _Cloud, job: lj.LaunchJob) -> str:
    """Someone deletes the host's stack outside Kiro Crew and builds one under its name."""
    cloud.stacks[job.stack_id]["status"] = "DELETE_COMPLETE"
    return cloud.add(job.tag, 2)


def _expire(state: Any, job: lj.LaunchJob) -> list[str]:  # noqa: F811
    job = state.cloud_launch_store.get(job.id)
    job.expires_at = time.time() - 1
    state.cloud_launch_store.save(job)
    return _run(hosts.expire_hosts(state))


# ── the lifetime removal and the app's own remove ────────────────────────────


def test_the_lifetime_removal_deletes_the_hosts_own_stack_by_its_id(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    _expire(state, job)
    assert cloud.deleted == [job.stack_id]
    # The next check finds that stack gone by its id and records the host removed.
    after = state.cloud_launch_store.get(job.id)
    after.removal_retry_at = 0.0
    state.cloud_launch_store.save(after)
    assert _run(hosts.expire_hosts(state)) == [job.id]


def test_a_crew_rebuilt_while_the_removal_waits_keeps_its_source(
    granted, rows, limits, state, cloud, monkeypatch  # noqa: F811
) -> None:
    job = _host(state, cloud)
    order: list[str] = []
    monkeypatch.setattr(hc.source_mod, "delete_source", lambda *a: order.append("source"))

    def rebuilt_before_the_wait_sees_it(*a: Any, **k: Any) -> bool:
        order.append("gone")
        cloud.add(job.tag, 2)
        return True

    monkeypatch.setattr(ec2, "wait_for_delete", rebuilt_before_the_wait_sees_it)
    state.cloud_launch_sync = True
    _expire(state, job)
    # Once, while the host's own stack held the name; the new crew's archive stays.
    assert cloud.deleted == [job.stack_id] and order == ["source", "gone"]


def test_a_removal_asked_again_while_the_stack_is_going_leaves_the_source(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    cloud.stacks[job.stack_id]["status"] = "DELETE_IN_PROGRESS"
    _expire(state, job)
    assert cloud.sources_deleted == []


def test_the_lifetime_removal_leaves_a_stack_rebuilt_under_the_same_name(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    rebuilt = _rebuild_by_hand(cloud, job)
    assert _expire(state, job) == [job.id]
    assert cloud.deleted == []
    assert cloud.stacks[rebuilt]["status"] == "CREATE_COMPLETE"
    assert state.cloud_launch_store.get(job.id).removed_at > 0
    # Nothing was deleted here, so the source under the tag may be the new stack's: kept.
    # The registry row goes by this job's own instance id.
    assert cloud.sources_deleted == [] and cloud.unregistered == [INSTANCE]


def test_the_apps_remove_leaves_a_stack_rebuilt_under_the_same_name(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    rebuilt = _rebuild_by_hand(cloud, job)
    removed = _run(_sdk(state).remove(job.id))
    assert removed["removed_at"] > 0 and removed["live"] is False
    assert cloud.deleted == [] and cloud.stacks[rebuilt]["status"] == "CREATE_COMPLETE"


def test_the_apps_remove_deletes_its_own_stack_by_its_id(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    other = cloud.add("kc-other0")
    asked = _run(_sdk(state).remove(job.id))
    assert asked["removing"] is True
    assert cloud.deleted == [job.stack_id] and cloud.stacks[other]["status"] == "CREATE_COMPLETE"


@pytest.mark.parametrize("path", ["sweep", "remove"])
def test_a_host_with_no_stack_id_is_never_deleted_by_itself(
    granted, rows, limits, state, cloud, path: str  # noqa: F811
) -> None:
    job = _host(state, cloud)
    sid = job.stack_id
    job.stack_id = ""
    state.cloud_launch_store.save(job)
    if path == "sweep":
        assert _expire(state, job) == []
    else:
        with pytest.raises(hosts.AppHostFailed):
            _run(_sdk(state).remove(job.id))
    # Only a read by name, never a delete.
    assert cloud.deleted == [] and cloud.stacks[sid]["status"] == "CREATE_COMPLETE"
    kept = state.cloud_launch_store.get(job.id)
    view = hosts.host_view(kept)
    # Visible, counting and never closed as removed: the owner removes it.
    assert kept.removed_at == 0 and view["live"] is True and view["counts_against_limit"] is True
    assert kept.removal_error == hosts.NO_STACK_ID_TEXT and kept.removal_failures == 1
    assert hosts.forget_allowed_at(kept) > 0
    assert rows[-1]["error"] == hosts.NO_STACK_ID


def test_a_host_with_no_stack_id_is_not_retired_by_a_name_that_reads_empty(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    # The name reads empty (the owner deleted it, or the profile now points at another
    # account): that proves nothing about this host, which stays for the owner.
    job = _host(state, cloud)
    cloud.stacks[job.stack_id]["status"] = "DELETE_COMPLETE"
    job.stack_id = ""
    state.cloud_launch_store.save(job)
    assert _expire(state, job) == []
    kept = state.cloud_launch_store.get(job.id)
    assert cloud.deleted == [] and kept.removed_at == 0
    assert kept.removal_error == hosts.NO_STACK_ID_TEXT


def test_a_clear_of_the_deleted_stacks_id_that_cannot_be_written_ends_the_retry(
    monkeypatch: pytest.MonkeyPatch, state  # noqa: F811
) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    lj._note_stack_id(job, state.cloud_launch_store, stack_id_for("kc-abc123"))

    def _refuse(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(state.cloud_launch_store, "save", _refuse)
    # A failed write of an id is kept in memory for the next save; a failed clear raises.
    lj._note_stack_id(job, state.cloud_launch_store, stack_id_for("kc-abc123", n=2))
    with pytest.raises(OSError):
        lj._note_stack_id(job, state.cloud_launch_store, "")


def test_a_removal_through_a_profile_now_in_another_account_is_not_gone(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    cloud.account = OTHER_ACCOUNT
    assert _expire(state, job) == []
    kept = state.cloud_launch_store.get(job.id)
    assert kept.removed_at == 0 and kept.removal_failures == 1
    assert cloud.stacks[job.stack_id]["status"] == "CREATE_COMPLETE"


# ── the ec2 calls by id ───────────────────────────────────────────────────────


def test_find_stack_by_id_reads_a_deleted_stack_as_absent_not_the_rebuilt_one(cloud) -> None:
    first = cloud.add("kc-abc123")
    cloud.stacks[first]["status"] = "DELETE_COMPLETE"
    rebuilt = cloud.add("kc-abc123", 2)
    assert ec2.find_stack("kc-abc123", PROFILE, REGION, stack_id=first) is None
    assert ec2.find_stack("kc-abc123", PROFILE, REGION)["StackId"] == rebuilt
    out = ec2.destroy("kc-abc123", PROFILE, REGION, stack_id=first)
    assert out["already_absent"] is True and cloud.deleted == []


@pytest.mark.parametrize(
    "stack_id",
    [
        stack_id_for("kc-other1"),
        stack_id_for("kc-abc123", "us-east-1"),
        "kirocrew-kc-abc123",
        f"{stack_id_for('kc-abc123')}x",
    ],
)
def test_a_stored_id_of_another_stack_or_region_is_refused(cloud, stack_id: str) -> None:
    with pytest.raises(ec2.ValidationError):
        ec2.destroy("kc-abc123", PROFILE, REGION, stack_id=stack_id)
    assert cloud.deleted == []


def test_the_rollback_deletes_the_launchs_stack_by_its_id(cloud) -> None:
    first = cloud.add("kc-abc123")
    cloud.stacks[first]["status"] = "DELETE_COMPLETE"
    rebuilt = cloud.add("kc-abc123", 2)
    assert RealLaunchEngine().teardown(
        tag="kc-abc123", profile=PROFILE, region=REGION, stack_id=first
    )
    assert cloud.deleted == [] and cloud.stacks[rebuilt]["status"] == "CREATE_COMPLETE"


def test_a_restart_resumes_by_the_kept_id_not_a_stack_rebuilt_under_the_name(cloud) -> None:
    sid = cloud.add("kc-abc123")
    cloud.stacks[sid]["status"] = "DELETE_COMPLETE"
    cloud.add("kc-abc123", 2)
    with pytest.raises(aws.AWSError):
        RealLaunchEngine().resume_provision(
            tag="kc-abc123", profile=PROFILE, region=REGION, stack_id=sid
        )


def test_a_resume_waits_for_the_kept_stack_by_its_id(
    cloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = cloud.add("kc-abc123")
    cloud.stacks[sid]["status"] = "CREATE_IN_PROGRESS"
    waited: list[str] = []

    def _wait(tag: str, profile: str, region: str, *, stack_id: str = "") -> bool:
        waited.append(stack_id)
        cloud.stacks[sid]["status"] = "CREATE_COMPLETE"
        return True

    monkeypatch.setattr(ec2, "wait_for_create", _wait)
    assert (
        RealLaunchEngine().resume_provision(
            tag="kc-abc123", profile=PROFILE, region=REGION, stack_id=sid
        )
        == INSTANCE
    )
    assert waited == [sid]


def test_the_retry_in_another_zone_deletes_the_refused_stack_by_its_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def _destroy(tag: str, profile: str, region: str, **kw: Any) -> dict:
        seen.append(kw.get("stack_id", ""))
        return {"destroyed": True}

    monkeypatch.setattr(ec2, "destroy", _destroy)
    monkeypatch.setattr(ec2, "discover_network", lambda *a, **k: ("vpc-1", "subnet-1", "nat"))
    sid = stack_id_for("kc-abc123")
    tier = ec2.sizes.get_tier("light")
    assert ec2._network_in_another_zone(
        "kc-abc123", tier, PROFILE, REGION, ["us-west-2a"], None, sid
    ) == ("vpc-1", "subnet-1", "nat")
    assert seen == [sid]


def _capacity_fake(monkeypatch: pytest.MonkeyPatch) -> Any:
    from test_cloud_ec2_capacity_retry import _FakeAws

    fake = _FakeAws(
        monkeypatch,
        ec2.sizes.TIERS_BY_KEY["power"],
        zones=["us-east-1c"],
        subnets={"us-east-1c": "subnet-0c", "us-east-1a": "subnet-0a"},
    )
    fake.destroyed_ids = []

    def _destroy(tag: str, profile: str = "", region: str = "", **k: Any) -> dict:
        fake.destroyed_ids.append(k.get("stack_id", ""))
        return {"destroyed": True}

    monkeypatch.setattr(ec2, "destroy", _destroy)
    return fake


def _deploy_with_ids(fake: Any, reported: list[str]) -> Any:
    return ec2.deploy(
        tag="kc-22d3b9",
        tier=fake.tier,
        profile="dev",
        region="us-east-1",
        ship_source=True,
        create_only=True,
        on_stack_id=reported.append,
    )


def test_a_retry_in_another_zone_drops_the_deleted_stacks_id_before_the_next_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _capacity_fake(monkeypatch)
    reported: list[str] = []
    _deploy_with_ids(fake, reported)
    first, second = fake.stack_id(1), fake.stack_id(2)
    assert fake.destroyed_ids == [first]
    assert reported == [first, "", second]


class _IdEngine:
    """Provision creates a stack, reports its id (unless *sid* is ""), then fails."""

    def __init__(self, sid: Any = None, created_nothing: bool = False) -> None:
        self.teardowns: list[str] = []
        self.sid = sid
        self.created_nothing = created_nothing

    def preflight(self, profile: str, region: str) -> None:
        pass

    def provision(
        self, *, tag: str, size_key: str, profile: str, region: str, on_stack_id: Any
    ) -> str:
        sid = stack_id_for(tag, region) if self.sid is None else self.sid
        if sid:
            on_stack_id(sid)
        exc = RuntimeError("the instance never became healthy")
        if self.created_nothing:
            exc.created_nothing = True  # type: ignore[attr-defined]
        raise exc

    def teardown(self, *, tag: str, profile: str, region: str, stack_id: str = "") -> bool:
        self.teardowns.append(stack_id)
        return True


def test_run_launch_keeps_the_id_on_disk_and_rolls_back_by_it(state) -> None:  # noqa: F811
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    eng = _IdEngine()
    ended = lj.run_launch(job, state.cloud_launch_store, eng)
    sid = stack_id_for(ended.tag)
    assert ended.status == lj.FAILED and ended.rolled_back is True
    assert state.cloud_launch_store.get(job.id).stack_id == sid
    assert eng.teardowns == [sid]


@pytest.mark.parametrize("created_nothing", [False, True])
def test_an_app_launch_with_no_stack_id_is_not_rolled_back_by_name(
    state, created_nothing: bool  # noqa: F811
) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    eng = _IdEngine(sid="", created_nothing=created_nothing)
    ended = lj.run_launch(job, state.cloud_launch_store, eng)
    assert eng.teardowns == [], "no delete by name"
    if created_nothing:
        # Nothing of this launch's to delete: gone, counting for nothing.
        assert hosts.is_gone(ended)
    else:
        assert ended.rolled_back is False and lj.NO_STACK_ID_ROLLBACK in ended.error
        assert hosts.counts_against_limit(ended, APP)


class _ResumeEngine(_IdEngine):
    """The name a restart left behind now holds a machine someone else built."""

    def __init__(self) -> None:
        super().__init__()
        self.resumed: list[str] = []
        self.registered: list[str] = []

    def provision(self, **_kw: Any) -> str:
        raise AssertionError("a resumed launch must not create a stack")

    def resume_provision(
        self, *, tag: str, profile: str, region: str, on_progress: Any = None, stack_id: str = ""
    ) -> str:
        self.resumed.append(stack_id)
        return INSTANCE

    def register(self, *, instance_id: str, tag: str, profile: str, region: str) -> None:
        self.registered.append(instance_id)


@pytest.mark.parametrize(
    ("app", "kept", "resumed"),
    [(APP, False, False), (APP, True, True), ("", False, True)],
    ids=["app-no-id", "app-with-id", "owner-no-id"],
)
def test_a_restart_resumes_an_apps_launch_only_by_its_stack_id(
    state, app: str, kept: bool, resumed: bool  # noqa: F811
) -> None:
    store = state.cloud_launch_store
    job = store.create(profile=PROFILE, region=REGION, size_key="light", launched_by=app)
    job.tag, job.signin_skipped = "kc-abc123", True
    job.tag_unchecked = False  # the stop came after the name was checked free
    job.stack_id = stack_id_for(job.tag) if kept else ""
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    store.save(job)
    eng = _ResumeEngine()
    ended = lj.run_launch(job, store, eng)
    if resumed:
        assert eng.resumed == [job.stack_id] and eng.registered == [INSTANCE]
        assert ended.status == lj.DONE and ended.instance_id == INSTANCE
        return
    assert eng.resumed == [] and eng.registered == [] and eng.teardowns == []
    assert ended.status == lj.FAILED and ended.instance_id == ""
    assert lj.NO_STACK_ID_RESUME in ended.error
    assert hosts.counts_against_limit(ended, APP)


def test_the_owners_launch_with_no_stack_id_still_rolls_back_by_name(state) -> None:  # noqa: F811
    job = state.cloud_launch_store.create(profile=PROFILE, region=REGION, size_key="light")
    eng = _IdEngine(sid="")
    ended = lj.run_launch(job, state.cloud_launch_store, eng)
    assert eng.teardowns == [""] and ended.rolled_back is True


# ── the owner's own delete (Remote Crew) ─────────────────────────────────────


def _owners_crew(
    state: Any, cloud: _Cloud, *, tag: str = "kc-owner1", **over: Any  # noqa: F811
) -> lj.LaunchJob:
    """A finished crew the owner launched, with stack number 1 for its tag."""
    store = state.cloud_launch_store = state.cloud_launch_store or lj.LaunchJobStore()
    fields = {"profile": PROFILE, "region": REGION, **over}
    job = store.create(size_key="light", **fields)
    job.tag, job.status, job.instance_id = tag, lj.DONE, INSTANCE
    job.stack_id = cloud.add(tag)
    store.save(job)
    return job


def _owner_delete(state: Any, job: lj.LaunchJob) -> dict:  # noqa: F811
    return destroy_crew(
        state,
        state.cloud_launch_store.list(),
        job.tag,
        PROFILE,
        REGION,
        BUILTIN_PROVISIONER_ID,
        sync_teardown=True,
    )


def test_the_owners_delete_reaches_a_crew_rebuilt_under_the_same_name(
    state, cloud  # noqa: F811
) -> None:
    """A crew deleted and launched again by the CLI writes no job: the older job's id
    must not decide which stack the owner's Delete names."""
    job = _owners_crew(state, cloud)
    rebuilt = _rebuild_by_hand(cloud, job)
    out = _owner_delete(state, job)
    assert not out.get("already_absent") and cloud.deleted == [rebuilt]


def test_the_owners_delete_sends_nothing_when_the_name_cannot_be_looked_up(
    state, cloud, monkeypatch  # noqa: F811
) -> None:
    job = _owners_crew(state, cloud)
    _rebuild_by_hand(cloud, job)

    def throttled(*_args: Any, **_kwargs: Any) -> None:
        raise aws.AWSError("Rate exceeded")

    monkeypatch.setattr(ec2, "find_stack", throttled)
    with pytest.raises(aws.AWSError):
        _owner_delete(state, job)
    assert cloud.deleted == [] and cloud.unregistered == []


def test_the_owners_delete_of_its_live_stack_goes_by_id_and_drops_the_source(
    state, cloud  # noqa: F811
) -> None:
    job = _owners_crew(state, cloud)
    _owner_delete(state, job)
    assert cloud.deleted == [job.stack_id]
    assert cloud.sources_deleted == [job.tag] and cloud.unregistered == [INSTANCE]


def test_the_owners_delete_of_a_stack_removed_outside_drops_its_source(
    state, cloud  # noqa: F811
) -> None:
    job = _owners_crew(state, cloud)
    cloud.stacks[job.stack_id]["status"] = "DELETE_COMPLETE"
    _owner_delete(state, job)
    assert cloud.sources_deleted == [job.tag] and cloud.unregistered == [INSTANCE]


def test_the_owners_delete_through_a_profile_now_in_another_account_keeps_the_row(
    state, cloud  # noqa: F811
) -> None:
    job = _owners_crew(state, cloud)
    cloud.account = OTHER_ACCOUNT
    with pytest.raises(aws.AWSError):
        _owner_delete(state, job)
    assert cloud.unregistered == [] and cloud.sources_deleted == []
    assert cloud.stacks[job.stack_id]["status"] == "CREATE_COMPLETE"


def test_the_owners_delete_of_a_gone_stack_unregisters_only_its_own_job(
    state, cloud  # noqa: F811
) -> None:
    job = _owners_crew(state, cloud)
    other = _owners_crew(state, cloud, region="eu-west-1")
    other.instance_id = "i-0000000000000other"
    other.stack_id = stack_id_for(job.tag, "eu-west-1")  # another Region, another stack
    state.cloud_launch_store.save(other)
    cloud.stacks[job.stack_id]["status"] = "DELETE_COMPLETE"
    jobs = sorted(state.cloud_launch_store.list(), key=lambda j: j.region != "eu-west-1")
    destroy_crew(state, jobs, job.tag, PROFILE, REGION, BUILTIN_PROVISIONER_ID, sync_teardown=True)
    assert cloud.unregistered == [INSTANCE]


def test_an_archive_the_owners_delete_cannot_remove_is_kept_on_the_job(
    state, cloud, monkeypatch  # noqa: F811
) -> None:
    job = _owners_crew(state, cloud)
    uri = f"s3://bucket/{job.tag}/kirocrew-src.tar.gz"
    monkeypatch.setattr(
        hc.source_mod,
        "delete_source",
        lambda *a: {"removed": False, "uri": uri, "error": "AccessDenied"},
    )
    _owner_delete(state, job)
    assert uri in state.cloud_launch_store.get(job.id).source_left


def test_an_archive_left_by_a_crew_with_no_launch_job_is_told_in_the_bell(
    state, cloud, monkeypatch  # noqa: F811
) -> None:
    """`kirocrew cloud launch` writes no job, so there is no record to keep it on."""
    job = _owners_crew(state, cloud)
    uri = f"s3://bucket/{job.tag}/kirocrew-src.tar.gz"
    monkeypatch.setattr(
        hc.source_mod,
        "delete_source",
        lambda *a: {"removed": False, "uri": uri, "error": "AccessDenied"},
    )
    told: list[str] = []
    state.notify = lambda kind, title, body, **kw: told.append(body)
    destroy_crew(state, [], job.tag, PROFILE, REGION, BUILTIN_PROVISIONER_ID, sync_teardown=True)
    assert len(told) == 1 and f"aws s3 rm {uri}" in told[0]


def test_the_owners_delete_of_an_app_host_is_checked_and_never_sent_again(
    granted, rows, limits, state, cloud  # noqa: F811
) -> None:
    job = _host(state, cloud)
    sent: list[str] = []
    real_run = cloud.run

    def _run_and_keep_deleting(args: list[str], *a: Any, **k: Any) -> Any:
        if args[:2] == ["cloudformation", "delete-stack"]:  # accepted, still going
            sent.append(args[args.index("--stack-name") + 1])
            cloud.stacks[job.stack_id]["status"] = "DELETE_IN_PROGRESS"
            return 0, "", ""
        return real_run(args, *a, **k)

    state.cloud_launch_sync = True
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(aws, "run_aws", _run_and_keep_deleting)
        out = _owner_delete(state, job)
        hosts.note_owner_removal(
            state.cloud_launch_store, state.cloud_launch_store.list(), job.tag, PROFILE, REGION, out
        )
        kept = state.cloud_launch_store.get(job.id)
        assert kept.removal_checks == 1 and kept.removal_accepted_at > 0
        kept.removal_retry_at = 0.0
        state.cloud_launch_store.save(kept)
        _run(hosts.expire_hosts(state))
        assert sent == [job.stack_id]
        cloud.stacks[job.stack_id]["status"] = "DELETE_COMPLETE"
        kept = state.cloud_launch_store.get(job.id)
        kept.removal_retry_at = 0.0
        state.cloud_launch_store.save(kept)
        assert _run(hosts.expire_hosts(state)) == [job.id]
        assert sent == [job.stack_id]
