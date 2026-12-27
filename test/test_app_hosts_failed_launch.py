"""An app host whose launch failed: proof it created nothing, forgetting it, preflight.

What is pinned: a launch whose create call never ran, or was itself refused, is
recorded ``created_nothing`` and is not live, counts for nothing, still runs the rollback
delete, and is removed without asking the lane again; an accepted create that failed later is no such proof; without proof a
host whose removal keeps failing can be forgotten only on the owner's own
``POST /api/cloud/launch/{id}/forget``, only after the give-up window, with the names of
what may remain, while ``DELETE`` never forgets and an app token is refused; a refused
diagnostic read in preflight leaves the call to the launch; a launch's one-line error
is cut at a word and marked, and keeps its whole text in Details; and the rollback text
of an app's host says how to remove a host, not to delete a crew.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_app_hosts_sdk import (  # noqa: F401 - fixtures
    APP,
    PROFILE,
    REGION,
    _Engine,
    _home,
    _jobs,
    _launch,
    _refused,
    _run,
    _sdk,
    deletes,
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
from kiro_crew.cloud import sizes
from kiro_crew.cloud.launch_engine import RealLaunchEngine
from kiro_crew.cloud.launch_failure_log import CLIP_MARK, clip_words
from kiro_crew.config.sections_app_hosts import AppHostsConfig
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.dashboard import handlers_cloud_launch_close as close_route
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

DENIED = (
    "An error occurred (AccessDenied) when calling the {op} operation: User: arn:x is "
    "not authorized to perform: {action} on resource: stack/x"
)


class _RefusedCreate(_Engine):
    """Provision fails; ``created_nothing`` says whether its create call was refused."""

    def __init__(self, *, proof: bool, teardown_raises: bool = True) -> None:
        super().__init__()
        self.proof = proof
        self.teardown_raises = teardown_raises
        self.teardowns = 0

    def provision(
        self, *, tag: str, size_key: str, profile: str, region: str, on_stack_id: Any = None
    ) -> str:
        exc = aws.AWSError("aws: [ERROR]: An error occurred (AccessDenied) when calling it")
        if self.proof:
            exc.created_nothing = True  # type: ignore[attr-defined]
        elif on_stack_id is not None:
            # The create was accepted: its stack's id is read as the deploy call returns.
            on_stack_id(stack_id_for(tag, region))
        raise exc

    def teardown(self, *, tag: str, profile: str, region: str) -> bool:
        self.teardowns += 1
        if self.teardown_raises:
            raise aws.AWSError("aws: [ERROR]: An error occurred (AccessDenied) reading it")
        return True


# ── proof that nothing was created ──────────────────────────────────────────


def test_a_refused_create_is_not_live_and_is_removed_without_the_lane(
    granted, rows, limits, state, deletes  # noqa: F811
) -> None:
    limits["cfg"] = AppHostsConfig(max_live_per_app=1)
    state.cloud_launch_engine = engine_ = _RefusedCreate(proof=True)
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.status == lj.FAILED and job.created_nothing is True
    # The card names what it left, as the recorded decision "a failed cloud launch says
    # what it left in AWS" asks; with no stack id nothing is deleted by name.
    assert engine_.teardowns == 0 and "created no stack, so nothing was deleted" in job.error
    assert "Nothing was created" not in job.error
    view = _run(_sdk(state).status(host["job_id"]))
    assert view["live"] is False and view["created_nothing"] is True
    assert _run(_sdk(state).limits())["live"] == 0
    # The limit of 1 does not block the next launch.
    state.cloud_launch_engine = _Engine()
    assert _run(_launch(state))["status"] == lj.DONE
    removed = _run(_sdk(state).remove(host["job_id"]))
    assert removed["removed_at"] > 0 and deletes == [] and engine_.teardowns == 0


def test_a_preflight_failure_is_proof_too(granted, rows, limits, state) -> None:  # noqa: F811
    class _NoPreflight(_Engine):
        def preflight(self, profile: str, region: str) -> None:
            raise aws.AWSError("no")

    state.cloud_launch_engine = _NoPreflight()
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.created_nothing is True and not hosts.is_live(job, APP)


def test_failed_preflight_hides_the_owner_profile_in_step_detail(
    granted, rows, limits, state  # noqa: F811
) -> None:
    class _MissingProfile(_Engine):
        def preflight(self, profile: str, region: str) -> None:
            raise aws.AWSError(f"The config profile ({profile}) could not be found")

    state.cloud_launch_engine = _MissingProfile()
    host = _run(_launch(state, profile=""))
    view = _run(_sdk(state).status(host["job_id"]))
    step = next(s for s in view["steps"] if s["key"] == lj.STEP_PREFLIGHT)
    assert step["state"] == lj.STEP_FAILED
    assert step["detail"] == view["error"] == "The config profile (<profile>) could not be found"


def test_an_accepted_create_that_failed_later_is_no_proof_and_keeps_counting(
    granted, rows, limits, state  # noqa: F811
) -> None:
    limits["cfg"] = AppHostsConfig(max_live_per_app=1)
    state.cloud_launch_engine = engine_ = _RefusedCreate(proof=False)
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.created_nothing is False and engine_.teardowns == 1
    assert hosts.is_live(job, APP)
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(_launch(state))
    assert caught.value.code == hosts.HOST_LIMIT_REACHED


def _stub_deploy(monkeypatch: pytest.MonkeyPatch, deploy_err: str) -> list[list[str]]:
    import kiro_crew.cloud.source as source_mod

    calls: list[list[str]] = []
    monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: None)
    monkeypatch.setattr(
        source_mod,
        "ensure_instance_boundary",
        lambda *a, **k: "arn:aws:iam::123456789012:policy/kirocrew-ec2-boundary",
    )
    monkeypatch.setattr(source_mod, "upload_source", lambda *a, **k: ("b", "t1/k.tar.gz"))
    monkeypatch.setattr(source_mod, "delete_source", lambda *a, **k: None)
    monkeypatch.setattr(ec2, "discover_network", lambda *a, **k: ("vpc-1", "subnet-1", "nat"))
    monkeypatch.setattr(ec2, "assert_download_hosts_resolvable", lambda *a, **k: None)

    def fake_run(argv, profile="", region="", *, timeout=0, proc_sink=None):
        calls.append(list(argv))
        if argv[:2] == ["cloudformation", "deploy"]:
            return (254, "", deploy_err)
        return (254, "", "not this call")

    monkeypatch.setattr(aws, "run_aws", fake_run)
    return calls


@pytest.mark.parametrize(
    ("op", "action", "proof"),
    [
        # The CLI's own stack read can also come after the change set ran.
        ("DescribeStacks", "cloudformation:DescribeStacks", False),
        ("CreateChangeSet", "cloudformation:CreateChangeSet", True),
        ("ExecuteChangeSet", "cloudformation:ExecuteChangeSet", False),
        ("CreateRole", "iam:CreateRole", False),
    ],
)
def test_ec2_deploy_marks_only_a_refused_create_call(monkeypatch, op, action, proof) -> None:
    _stub_deploy(monkeypatch, DENIED.format(op=op, action=action))
    with pytest.raises(aws.AWSError) as caught:
        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")
    assert (getattr(caught.value, "created_nothing", False) is True) is proof


def test_ec2_deploy_marks_a_refused_stack_lookup_before_the_deploy(monkeypatch) -> None:
    calls = _stub_deploy(monkeypatch, "")

    def denied_lookup(*a: Any, **k: Any) -> Any:
        err = DENIED.format(op="DescribeStacks", action="cloudformation:DescribeStacks")
        raise aws.AWSError("could not query stack", stderr=err)

    monkeypatch.setattr(ec2, "find_stack", denied_lookup)
    with pytest.raises(aws.AWSError) as caught:
        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")
    assert getattr(caught.value, "created_nothing", False) is True
    assert not [c for c in calls if c[:2] == ["cloudformation", "deploy"]]


def test_ec2_deploy_marks_a_lookup_that_failed_for_another_reason_too(monkeypatch) -> None:
    """``deploy`` runs only for a launch's first provision (a later one resumes), so a
    lookup that fails before the deploy call, throttled or signed out, created nothing."""
    calls = _stub_deploy(monkeypatch, "")

    def throttled(*a: Any, **k: Any) -> Any:
        raise aws.AWSError("could not query stack", stderr="Rate exceeded")

    monkeypatch.setattr(ec2, "find_stack", throttled)
    with pytest.raises(aws.AWSError) as caught:
        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")
    assert getattr(caught.value, "created_nothing", False) is True
    assert not [c for c in calls if c[:2] == ["cloudformation", "deploy"]]


def test_ec2_deploy_marks_a_failure_before_the_deploy_call(monkeypatch) -> None:
    calls = _stub_deploy(monkeypatch, "")

    def no_network(*a: Any, **k: Any) -> Any:
        raise aws.AWSError("no subnet")

    monkeypatch.setattr(ec2, "discover_network", no_network)
    with pytest.raises(aws.AWSError) as caught:
        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")
    assert getattr(caught.value, "created_nothing", False) is True
    assert not any(c[:2] == ["cloudformation", "deploy"] for c in calls)


# ── the owner forgets a host whose removal keeps failing ────────────────────


def _owner_call(state: Any, job_id: str, path: str, *, app: str = "") -> Any:  # noqa: F811
    """``DELETE`` the record or ``POST`` its ``/forget``; *path* is what follows the id."""
    application = web.Application()
    application["state"] = state
    forget = path.startswith("/forget")
    request = make_mocked_request(
        "POST" if forget else "DELETE",
        f"/api/cloud/launch/{job_id}{path}",
        app=application,
        match_info={"id": job_id},
    )
    request["user"] = "owner-1"
    request["app"] = app
    handler = close_route.api_cloud_launch_forget if forget else close_route.api_cloud_launch_delete
    return _run(handler(request))


def _failing_removal(state: Any, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: F811
    def denied(*a: Any, **k: Any) -> Any:
        raise aws.AWSError(DENIED.format(op="DeleteStack", action="cloudformation:DeleteStack"))

    monkeypatch.setattr(hc.ec2, "describe", denied)
    monkeypatch.setattr(hc.ec2, "destroy", denied)
    state.cloud_launch_engine = _RefusedCreate(proof=False)
    host = _run(_launch(state))
    with pytest.raises(hosts.AppHostFailed):
        _run(_sdk(state).remove(host["job_id"]))
    return str(host["job_id"])


def test_the_owner_may_forget_only_after_the_give_up_window(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(hc.sys, "platform", "linux")
    audited: list[Any] = []
    monkeypatch.setattr(hc, "_audit", lambda *a, **k: audited.append((a, k)))
    monkeypatch.setattr(close_route, "_audit", lambda *a, **k: audited.append((a, k)))
    job_id = _failing_removal(state, monkeypatch)
    job = state.cloud_launch_store.get(job_id)
    assert job.removal_failures == 1 and hosts.is_live(job, APP)
    allowed_at = job.removal_requested_at + hosts.REMOVAL_CONFIRM_GRACE_SECS
    # The app reads the same time on its host, so its page can say when to offer it.
    assert hosts.host_view(job)["forget_allowed_at"] == pytest.approx(allowed_at)
    plain = _owner_call(state, job_id, "")
    assert plain.status == 409 and json.loads(plain.body)["code"] == "launch_job_kept"
    early = _owner_call(state, job_id, "/forget")
    body = json.loads(early.body)
    assert early.status == 409 and body["code"] == "launch_job_kept"
    assert body["forget_allowed_at"] == pytest.approx(allowed_at)
    job.removal_requested_at = time.time() - hosts.REMOVAL_CONFIRM_GRACE_SECS - 1
    state.cloud_launch_store.save(job)
    # One way to forget: DELETE, with or without the old query, keeps the record.
    for path in ("", "?forget=true"):
        kept = _owner_call(state, job_id, path)
        assert kept.status == 409 and json.loads(kept.body)["code"] == "launch_job_kept"
    app_try = _owner_call(state, job_id, "/forget", app=APP)
    assert app_try.status == 403 and json.loads(app_try.body)["code"] == "cloud_owner_only"
    assert state.cloud_launch_store.get(job_id) is not None
    # A teardown asking the lane right now decides first.
    state.app_hosts_tearing_down = {job_id: (None, {})}
    busy = _owner_call(state, job_id, "/forget")
    assert busy.status == 409 and json.loads(busy.body)["code"] == "launch_job_kept"
    state.app_hosts_tearing_down = {}
    done = _owner_call(state, job_id, "/forget")
    answer = json.loads(done.body)
    assert done.status == 200 and answer["forgotten"] is True
    remain = answer["may_remain"]
    assert remain["stack"] == ec2.stack_name(job.tag)
    assert remain["role"] == remain["instance_profile"] == f"kirocrew-ec2-{job.tag}"
    assert "profile" not in remain and remain["region"] == REGION
    assert state.cloud_launch_store.get(job_id) is None
    assert [a[0][:2] for a in audited][-1] == ("launch_forget", "success")


def test_closing_the_card_of_an_apps_failed_launch_keeps_the_record_the_app_reads(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    class _NoPreflight(_Engine):
        def preflight(self, profile: str, region: str) -> None:
            raise aws.AWSError("no")

    monkeypatch.setattr(hc.sys, "platform", "linux")
    state.cloud_launch_engine = _NoPreflight()
    job_id = _run(_launch(state))["job_id"]
    job = state.cloud_launch_store.get(job_id)
    assert job.left_nothing is True and job.launched_by == APP
    kept = _owner_call(state, job_id, "")
    assert kept.status == 409 and json.loads(kept.body)["code"] == "launch_job_kept"
    assert _run(_sdk(state).status(job_id))["error"]
    # The owner's own launch with the same outcome still goes with its card.
    job.launched_by = ""
    state.cloud_launch_store.save(job)
    assert _owner_call(state, job_id, "").status == 200
    assert state.cloud_launch_store.get(job_id) is None


def _unsigned_crew(state: Any) -> Any:  # noqa: F811
    """An app's finished, registered host whose Kiro sign-in never confirmed."""
    job = state.cloud_launch_store.get(_run(_launch(state))["job_id"])
    job.status, job.instance_id, job.signin_detected = lj.DONE, "i-0abc123456789def0", False
    job.step(lj.STEP_CONNECT).state = lj.STEP_DONE
    state.cloud_launch_store.save(job)
    return job


@pytest.mark.parametrize("mark", ["removal_requested_at", "removed_at"])
def test_a_host_that_is_going_is_offered_no_sign_in(
    granted, rows, limits, state, monkeypatch, mark  # noqa: F811
) -> None:
    monkeypatch.setattr(hc.sys, "platform", "linux")
    job = _unsigned_crew(state)
    assert hc._unsigned_crew_may_be_reprobed(job) is True
    setattr(job, mark, time.time())
    state.cloud_launch_store.save(job)
    assert hc._unsigned_crew_may_be_reprobed(job) is False
    application = web.Application()
    application["state"] = state
    request = make_mocked_request(
        "POST",
        f"/api/cloud/launch/{job.id}/signin/restart",
        app=application,
        match_info={"id": job.id},
    )
    request["user"], request["app"] = "owner-1", ""
    answer = _run(hc.api_cloud_launch_signin_restart(request))
    assert answer.status == 409 and json.loads(answer.body)["code"] == "launch_crew_removed"
    assert state.cloud_launch_store.get(job.id).status == lj.DONE


def test_an_older_copy_saved_after_the_removal_keeps_it_removed(
    granted, rows, limits, state  # noqa: F811
) -> None:
    store = state.cloud_launch_store
    older = _unsigned_crew(state)
    _run(hosts._mark_removed(state, older))
    gone_at = store.get(older.id).removed_at
    assert gone_at > 0 and not older.removed_at
    older.error = "the sign-in could not reach the instance"
    store.save(older)
    kept = store.get(older.id)
    assert kept.removed_at == gone_at and kept.removal_requested_at > 0
    assert hosts.is_gone(kept) and not hosts.is_live(kept, APP)


def test_a_sign_in_that_claimed_the_host_first_holds_its_teardown(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    def never(*a: Any, **k: Any) -> Any:
        raise AssertionError("the host was torn down beside its sign-in")

    monkeypatch.setattr(hc.ec2, "describe", never)
    monkeypatch.setattr(hc.ec2, "destroy", never)
    read_before = _unsigned_crew(state)
    claimed = state.cloud_launch_store.get(read_before.id)
    claimed.status = lj.RUNNING
    state.cloud_launch_store.save(claimed)
    row = hosts._Row("hosts.remove", "job=x")
    after = _run(hosts._tear_down(state, read_before, row, read_before.provider_id, []))
    assert after.removal_requested_at > 0 and not after.removed_at
    assert state.cloud_launch_store.get(read_before.id).status == lj.RUNNING


def test_a_record_with_no_failed_removal_cannot_be_forgotten(
    granted, rows, limits, state  # noqa: F811
):  # noqa: F811
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    assert hosts.forget_allowed_at(job) == 0.0
    owner = SimpleNamespace(**{**job.__dict__, "launched_by": ""})
    assert hosts.forget_allowed_at(owner) == 0.0
    assert hosts.host_view(job)["forget_allowed_at"] == 0.0


def test_the_view_carries_the_whole_error_with_credentials_masked(
    granted, rows, limits, state  # noqa: F811
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    job.error_detail = f"the deploy said no\nposted with {SAMPLE_SLACK_BOT_TOKEN}"
    state.cloud_launch_store.save(job)
    [listed] = _run(_sdk(state).list())
    assert listed["error_detail"].startswith("the deploy said no\nposted with ")
    assert SAMPLE_SLACK_BOT_TOKEN not in listed["error_detail"]
    assert (
        hosts.host_view(lj.LaunchJob(id="x", profile="", region="", size_key=""))["error_detail"]
        == ""
    )


# ── preflight reads the stacks and the network ──────────────────────────────


@pytest.mark.parametrize(
    ("denied_call", "action"),
    [
        (["ec2", "describe-vpcs"], "ec2:DescribeVpcs"),
        (["cloudformation", "list-stacks"], "cloudformation:ListStacks"),
    ],
)
def test_preflight_leaves_a_refused_diagnostic_read_to_the_launch(
    monkeypatch, denied_call, action
) -> None:
    # An explicit-subnet launch never describes the VPCs and a launch reads only its own
    # stack, so these reads are diagnostics; a launch that needs one fails before its
    # create call and is marked created_nothing.
    def fake_run(argv, profile="", region="", **k):
        if argv[:2] == ["sts", "get-caller-identity"]:
            return (0, json.dumps({"Account": "123456789012", "Arn": "arn:x"}), "")
        if argv[:2] == denied_call:
            return (254, "", DENIED.format(op="X", action=action))
        return (0, "{}", "")

    monkeypatch.setattr(aws, "run_aws", fake_run)
    RealLaunchEngine().preflight("dev", "us-east-1")


def test_preflight_passes_a_read_that_failed_for_another_reason(monkeypatch) -> None:
    def fake_run(argv, profile="", region="", **k):
        if argv[:2] == ["sts", "get-caller-identity"]:
            return (0, json.dumps({"Account": "123456789012"}), "")
        return (255, "", "Could not connect to the endpoint URL")

    monkeypatch.setattr(aws, "run_aws", fake_run)
    RealLaunchEngine().preflight("dev", "us-east-1")


# ── error text ──────────────────────────────────────────────────────────────


def test_the_cutter_ends_at_a_word_and_marks_the_cut() -> None:
    text = "aws: [ERROR]: An error occurred (AccessDenied) when calling the operation"
    cut = clip_words(text, 30)
    assert cut.endswith(CLIP_MARK) and len(cut) <= 30
    assert text.startswith(cut[: -len(CLIP_MARK)])
    assert cut[: -len(CLIP_MARK)].split()[-1] in text.split()
    assert clip_words("short", 30) == "short"
    assert clip_words("x" * 50, 20) == "x" * (20 - len(CLIP_MARK)) + CLIP_MARK


def test_an_app_hosts_rollback_says_how_to_remove_a_host_and_keeps_the_whole_error(
    granted, rows, limits, state  # noqa: F811
) -> None:
    state.cloud_launch_engine = _RefusedCreate(proof=False)
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    assert "your crews" not in job.error
    assert "Remove the host again from the app that launched it" in job.error
    assert "An error occurred (AccessDenied) reading it" in job.error_detail
    owner = lj.LaunchJobStore(root=state.cloud_launch_store.root).create(
        profile=PROFILE, region=REGION, size_key="light"
    )
    lj.run_launch(owner, state.cloud_launch_store, _RefusedCreate(proof=False))
    assert "Delete it from your crews" in state.cloud_launch_store.get(owner.id).error
    assert {j.id for j in _jobs(state)} >= {host["job_id"], owner.id}


# ── a launch in preflight counts against no limit ───────────────────────────


class _SlowPreflight(_Engine):
    """Preflight waits until the test lets it go, then refuses as a profile without reads."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def preflight(self, profile: str, region: str) -> None:
        self.entered.set()
        assert self.release.wait(FALLBACK_TIMEOUT_SECS)
        raise aws.AWSError("this profile cannot read what a launch needs: ec2:DescribeVpcs")


def test_a_launch_in_preflight_counts_against_no_limit(
    granted, rows, limits, state  # noqa: F811
) -> None:
    limits["cfg"] = AppHostsConfig(max_live_per_app=1)
    slow = _SlowPreflight()
    state.cloud_launch_engine = slow
    state.cloud_launch_sync = False

    async def scenario() -> tuple[Any, ...]:
        host = await _launch(state)
        await async_wait_until(slow.entered.is_set, describe=lambda: "preflight not entered")
        during = await _sdk(state).overview()
        second = None
        try:
            await _launch(state)
        except hosts.AppHostRefused as exc:
            second = exc
        slow.release.set()
        await async_wait_until(
            lambda: state.cloud_launch_store.get(host["job_id"]).terminal,
            off_loop=True,
            describe=lambda: "the refused launch is not terminal",
        )
        return host, during, second, await _sdk(state).overview()

    host, during, second, after = _run(scenario())
    assert during["limits"]["live"] == 0
    [checking] = during["hosts"]
    assert checking["live"] is True and checking["counts_against_limit"] is False
    # A second launch meanwhile waits for this one; the limit is not what refuses it.
    assert second is not None and second.code == hosts.LAUNCH_ALREADY_RUNNING
    assert host["job_id"] in second.detail and "crew setup" not in second.detail
    assert after["limits"]["live"] == 0
    [refused] = after["hosts"]
    assert refused["created_nothing"] is True and refused["counts_against_limit"] is False


def test_a_host_counts_from_its_provision_step() -> None:
    job = lj.LaunchJob(id="0a1b2c3d4e5f", profile=PROFILE, region=REGION, size_key="light")
    job.launched_by, job.status = APP, lj.RUNNING
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_ACTIVE
    assert hosts.in_preflight(job) and not hosts.counts_against_limit(job, APP)
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    assert not hosts.in_preflight(job) and hosts.counts_against_limit(job, APP)


@pytest.mark.parametrize(
    ("launched_by", "says", "never"),
    [
        (APP, "remove that host from this app", "ctx.hosts"),
        ("other-app", "cancel it from the app that started it", "other-app"),
        ("", "the owner's own crew setup", "cancel it before starting another"),
    ],
)
def test_a_launch_already_running_says_what_an_app_can_do(
    granted, rows, limits, state, launched_by, says, never  # noqa: F811
) -> None:
    running = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=launched_by
    )
    running.status = lj.RUNNING
    state.cloud_launch_store.save(running)
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(_launch(state))
    assert caught.value.code == hosts.LAUNCH_ALREADY_RUNNING
    assert says in caught.value.detail and never not in caught.value.detail
    assert (running.id in caught.value.detail) is (launched_by == APP)


# ── a removal that fails keeps why ──────────────────────────────────────────

DELETE_DENIED = DENIED.format(op="DeleteStack", action="cloudformation:DeleteStack").replace(
    "arn:x", "arn:aws:sts::123456789012:assumed-role/Launcher/pat-signin"
)
DELETE_SUMMARY = (
    "cloudformation:DeleteStack failed: grant `cloudformation:DeleteStack` (see "
    "`kirocrew cloud iam-policy`) and retry"
)


def test_a_failed_removal_keeps_its_reason_until_the_host_is_gone(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    calls = {"n": 0}

    def destroy(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise aws.AWSError(
                f"{DELETE_SUMMARY} — {DELETE_DENIED}",
                summary=DELETE_SUMMARY,
                detail=DELETE_DENIED,
            )
        return {"destroyed": True, "already_absent": True}

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": ""})
    monkeypatch.setattr(hc.ec2, "destroy", destroy)
    monkeypatch.setattr(hc.source_mod, "delete_source", lambda *a: None)
    monkeypatch.setattr(hc.ec2, "wait_for_delete", lambda *a, **k: True)
    monkeypatch.setattr(hc.connect_mod, "unregister_instance", lambda *a: True)
    state.cloud_launch_engine = _RefusedCreate(proof=False)
    host = _run(_launch(state))
    launch_error = state.cloud_launch_store.get(host["job_id"]).error
    assert launch_error and host["error_source"] == hosts.ERROR_FROM_LAUNCH
    for failures in (1, 2):
        with pytest.raises(hosts.AppHostFailed):
            _run(_sdk(state).remove(host["job_id"]))
        job = state.cloud_launch_store.get(host["job_id"])
        job.removal_retry_at = 0.0
        state.cloud_launch_store.save(job)
        [view] = _run(_sdk(state).list())
        assert view["removal_failures"] == failures
        # The removal failure is the host's problem now; the launch's stays on the record.
        assert view["error_source"] == hosts.ERROR_FROM_REMOVAL
        assert view["error"] == DELETE_SUMMARY
        assert "not authorized to perform: cloudformation:DeleteStack" in view["error_detail"]
        assert "123456789012" not in view["error_detail"] and "pat-signin" not in json.dumps(view)
        assert job.error == launch_error and job.removal_error == DELETE_SUMMARY
    gone = _run(_sdk(state).remove(host["job_id"]))
    assert gone["removed_at"] and gone["error_source"] == hosts.ERROR_FROM_LAUNCH
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.removal_error == job.removal_error_detail == ""


def test_a_long_removal_failure_is_cut_at_a_word_and_kept_whole() -> None:
    long = "the delete was refused because " + "the stack holds a resource " * 30
    line, whole = hosts.removal_failure_texts(RuntimeError(long))
    assert len(line) <= hosts.ERROR_LINE_CHARS and line.endswith(CLIP_MARK)
    assert whole == long.strip()
    line, whole = hosts.removal_failure_texts(hosts.TEARDOWN_UNCONFIRMED_TEXT)
    assert line == whole == hosts.TEARDOWN_UNCONFIRMED_TEXT


def test_a_waiting_caller_gets_the_removal_when_the_lane_deleted_the_record(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    gate = asyncio.Event()

    async def _lane_drops_the_record(_state, j, *_a: Any) -> Any:
        await gate.wait()
        state.cloud_launch_store.delete(j.id)
        return dataclasses.replace(j, removed_at=time.time())

    monkeypatch.setattr(hosts, "_tear_down", _lane_drops_the_record)

    async def _both() -> list[Any]:
        first = asyncio.ensure_future(hosts.remove_host(state, job, hosts._Row("hosts.expire")))
        while job.id not in getattr(state, "app_hosts_tearing_down", {}):
            await asyncio.sleep(0)  # flake-ok: a yield until the first caller holds the host
        done, _outcome = state.app_hosts_tearing_down[job.id]
        second = asyncio.ensure_future(hosts.remove_host(state, job, hosts._Row("hosts.remove")))
        while not done._waiters:
            await asyncio.sleep(0)  # flake-ok: a yield until the second caller waits on it
        gate.set()
        return [await asyncio.wait_for(first, FALLBACK_TIMEOUT_SECS), await second]

    first, second = _run(_both())
    assert state.cloud_launch_store.get(host["job_id"]) is None
    assert first.removed_at > 0 and second is first


class _NoThreads(threading.Thread):
    """A launch worker's ``start`` fails as it does when the process is out of threads.

    ``hc.threading`` is the ``threading`` module, so every other thread (the event loop's
    executor) still starts.
    """

    def start(self) -> None:
        if self.name.startswith("cloud-launch-"):
            raise RuntimeError("can't start new thread")
        super().start()


def test_a_launch_whose_worker_cannot_start_fails_and_blocks_no_later_launch(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    state.cloud_launch_sync = False
    monkeypatch.setattr(hc.threading, "Thread", _NoThreads)
    assert _refused(_launch(state)) == "launch_worker_unavailable"
    (job,) = _jobs(state)
    assert job.status == lj.FAILED and job.created_nothing is True
    assert job.id not in state.cloud_launch_store._owned
    from kiro_crew.dashboard.cloud_launch_controls import _cancels

    assert job.id not in _cancels(state)
    # Not ``launch_already_running``: the failed job ended, so the next launch is asked.
    assert _refused(_launch(state)) == "launch_worker_unavailable"


def test_a_worker_that_cannot_start_leaves_its_job_to_the_orphan_reap(
    state, monkeypatch  # noqa: F811
) -> None:
    store = state.cloud_launch_store
    job = store.create(profile=PROFILE, region="us-east-1", size_key="light")
    state.cloud_launch_sync = False
    monkeypatch.setattr(hc.threading, "Thread", _NoThreads)
    with pytest.raises(RuntimeError):
        hc._start_worker(state, job, state.cloud_launch_engine)
    assert job.id not in store._owned


def test_a_cancelled_remover_leaves_the_teardown_running_for_the_waiter(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    gate, calls = asyncio.Event(), []

    async def _slow_lane(_state, j, *_a: Any) -> Any:
        calls.append(j.id)
        await gate.wait()
        return dataclasses.replace(j, removed_at=time.time())

    monkeypatch.setattr(hosts, "_tear_down", _slow_lane)

    async def _cancel_the_first() -> Any:
        first = asyncio.ensure_future(hosts.remove_host(state, job, hosts._Row("hosts.remove")))
        while not calls:
            await asyncio.sleep(0)  # flake-ok: a yield until the first teardown runs
        done, _outcome = state.app_hosts_tearing_down[job.id]
        second = asyncio.ensure_future(hosts.remove_host(state, job, hosts._Row("hosts.expire")))
        while not done._waiters:
            await asyncio.sleep(0)  # flake-ok: a yield until the second caller waits on it
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        # The host is still held: a third caller waits too rather than asking again.
        assert job.id in state.app_hosts_tearing_down
        gate.set()
        return await asyncio.wait_for(second, FALLBACK_TIMEOUT_SECS)

    second = _run(_cancel_the_first())
    assert calls == [job.id] and second.removed_at > 0
    assert job.id not in state.app_hosts_tearing_down


def test_a_launch_cancelled_while_its_job_is_created_still_starts_its_worker(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    store = state.cloud_launch_store
    real_create, entered, release = store.create, threading.Event(), threading.Event()

    def _slow_create(**kw: Any) -> Any:
        entered.set()
        release.wait(FALLBACK_TIMEOUT_SECS)
        return real_create(**kw)

    monkeypatch.setattr(store, "create", _slow_create)

    async def _cancel_mid_create() -> None:
        call = asyncio.ensure_future(_launch(state))
        await async_wait_until(entered.is_set, timeout=FALLBACK_TIMEOUT_SECS)
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        release.set()
        await async_wait_until(
            lambda: any(j.terminal for j in _jobs(state)), timeout=FALLBACK_TIMEOUT_SECS
        )
        await async_wait_until(
            lambda: any(r["operation"] == "hosts.launch" for r in rows),
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    _run(_cancel_mid_create())
    (job,) = _jobs(state)
    # The worker ran: the job did not stay pending with nothing to move it.
    assert job.status == lj.DONE
    # The audit row says the launch went ahead, with its job, not that it was denied.
    (row,) = [r for r in rows if r["operation"] == "hosts.launch"]
    assert row["outcome"] == "allowed" and f"job={job.id}" in row["resources"]


def test_a_host_found_gone_leaves_the_crew_list_before_it_is_recorded_removed(
    granted, rows, limits, state, deletes, monkeypatch  # noqa: F811
) -> None:
    host = _run(_launch(state))
    order: list[str] = []
    real_mark = hosts._mark_removed

    async def _mark(st: Any, job: Any) -> Any:
        order.append("recorded removed")
        return await real_mark(st, job)

    monkeypatch.setattr(hosts, "_mark_removed", _mark)
    monkeypatch.setattr(
        hc.connect_mod, "unregister_instance", lambda _iid: order.append("unregistered") or True
    )
    real_watch = hc._start_teardown_watch

    def _watch(*a: Any, sync: bool = False, **k: Any) -> None:
        if sync:  # a thread that never ran stands for a restart right after the delete
            real_watch(*a, sync=True, **k)

    monkeypatch.setattr(hc, "_start_teardown_watch", _watch)
    state.cloud_launch_sync = False  # after the launch, so its worker ran inline
    _run(_sdk(state).remove(host["job_id"]))  # the delete is accepted
    job = state.cloud_launch_store.get(host["job_id"])
    job.removal_retry_at = 0.0
    state.cloud_launch_store.save(job)
    _run(_sdk(state).status(host["job_id"]))  # the check finds the stack gone
    assert order == ["unregistered", "recorded removed"]


def test_time_the_gateway_was_down_counts_toward_the_confirmation_grace(
    granted, rows, limits, state, deletes, monkeypatch  # noqa: F811
) -> None:
    now = {"t": time.time()}
    monkeypatch.setattr(hosts, "time", SimpleNamespace(time=lambda: now["t"]))
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))  # the delete is accepted
    monkeypatch.setattr(hc.ec2, "find_stack", lambda *a, **k: {"StackName": "stuck"})
    now["t"] += hosts.REMOVAL_CONFIRM_GRACE_SECS + 1  # the gateway was off
    with contextlib.suppress(hosts.AppHostFailed):
        _run(_sdk(state).status(host["job_id"]))  # the first check after the restart
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.removal_failures == 1 and job.removal_checks == 0


@pytest.mark.parametrize("expired, operation", [(False, "hosts.remove"), (True, "hosts.expire")])
def test_the_sweeps_row_names_why_the_host_goes(
    granted, rows, limits, state, deletes, expired: bool, operation: str  # noqa: F811
) -> None:
    host = _run(_launch(state))
    store = state.cloud_launch_store
    job = store.get(host["job_id"])
    hosts.note_owner_removal(store, _jobs(state), job.tag, job.profile, job.region)
    if expired:
        job = store.get(job.id)
        job.expires_at = time.time() - 1
        store.save(job)
    rows.clear()
    _run(hosts.expire_hosts(state))
    swept = [r for r in rows if r["source"] == hosts.SWEEP_SOURCE]
    assert [r["operation"] for r in swept] == [operation]


def test_an_open_panel_is_told_of_an_apps_removal(
    granted, rows, limits, state, deletes  # noqa: F811
) -> None:
    host = _run(_launch(state))
    pushed: list[tuple[str, ...]] = []
    state.push_refresh = lambda *kinds: pushed.append(kinds)
    _run(_sdk(state).remove(host["job_id"]))  # asked, and the delete accepted
    assert ("cloud_launches",) in pushed
    pushed.clear()
    job = state.cloud_launch_store.get(host["job_id"])
    job.removal_retry_at = 0.0
    state.cloud_launch_store.save(job)
    _run(_sdk(state).status(host["job_id"]))  # confirmed gone
    assert ("cloud_launches",) in pushed
