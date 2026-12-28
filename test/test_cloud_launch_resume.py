"""A launch a gateway restart stopped mid-setup is picked back up, not failed.

The restart takes the launch worker with it while the stack it started keeps being
created in AWS. The first cloud request after the restart resumes the job on an
engine that has ``resume_provision``; the built-in engine's one waits for the stack
the launch started and never creates a second, checked here against a scripted
``ec2``.
"""

from __future__ import annotations

import threading

import pytest
from test_cloud_handlers import FakeEngine, _body, _posix_host, _req, _state  # noqa: F401

from kiro_crew.cloud import launch_engine as le
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud.aws import AWSError
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.dashboard.handlers_cloud_signin_skip import api_cloud_launch_signin_skip


class ResumingEngine(FakeEngine):
    def __init__(self) -> None:
        self.resumed: list = []

    def provision(self, **_kw):
        raise AssertionError("a resumed launch must not create a stack")

    def resume_provision(self, *, tag, profile, region, on_progress=None):
        self.resumed.append(tag)
        return "i-0resumed00000000"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provision_state", "status", "instance_id", "resumed"),
    [
        (lj.STEP_ACTIVE, lj.RUNNING, "", ["kc-resume1"]),
        (lj.STEP_DONE, lj.AWAITING_SIGNIN, "i-0signin000000000", []),
    ],
    ids=["during-provision", "during-signin"],
)
async def test_the_first_request_after_a_restart_resumes_the_launch(
    tmp_path, provision_state, status, instance_id, resumed
):
    state = _state(tmp_path)
    state.cloud_launch_engine = ResumingEngine()
    job = state.cloud_launch_store.create(profile="dev", region="us-east-1", size_key="light")
    job.tag = "kc-resume1"
    job.status = status
    job.instance_id = instance_id
    if status == lj.AWAITING_SIGNIN:
        job.signin = lj.SigninPrompt(url="https://example.invalid/device", code="OLD-CODE")
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = provision_state
    state.cloud_launch_store.save(job)
    # A restart: a new store over the same directory owns no job.
    state.cloud_launch_store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")

    resp = await hc.api_cloud_launch_list(_req("GET", "/api/cloud/launch", state=state))

    assert resp.status == 200
    [listed] = _body(resp)["jobs"]
    assert listed["status"] == lj.DONE
    assert listed["instance_id"] == (instance_id or "i-0resumed00000000")
    assert listed["signin"] is None  # the box answered, so no code from before the restart
    assert state.cloud_launch_engine.resumed == resumed


@pytest.mark.asyncio
async def test_a_resumed_skip_keeps_its_unconfirmed_cleanup_warning(tmp_path):
    state = _state(tmp_path)
    state.cloud_launch_engine = ResumingEngine()
    job = state.cloud_launch_store.create(profile="dev", region="us-east-1", size_key="light")
    job.tag = "kc-resume1"
    job.status = lj.RUNNING
    job.instance_id = "i-0skipped00000000"
    job.signin_skipped = True
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = lj.STEP_DONE
    signin = job.step(lj.STEP_SIGNIN)
    signin.state = lj.STEP_SKIPPED
    signin.detail = lj.SIGNIN_SKIPPED_DETAIL + lj.SKIP_ABORT_UNCONFIRMED_DETAIL
    state.cloud_launch_store.save(job)
    state.cloud_launch_store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")

    resp = await hc.api_cloud_launch_list(_req("GET", "/api/cloud/launch", state=state))

    [listed] = _body(resp)["jobs"]
    assert listed["status"] == lj.DONE
    [step] = [s for s in listed["steps"] if s["key"] == lj.STEP_SIGNIN]
    assert step["state"] == lj.STEP_SKIPPED
    assert lj.SKIP_ABORT_UNCONFIRMED_DETAIL in step["detail"]


class RecordingEngine(ResumingEngine):
    def __init__(self) -> None:
        super().__init__()
        self.signins = 0
        self.torn_down: list = []

    def begin_signin(self, *, instance_id, profile, region):
        self.signins += 1
        return super().begin_signin(instance_id=instance_id, profile=profile, region=region)

    def teardown(self, *, tag, profile, region):
        self.torn_down.append(tag)
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "stage"),
    [
        ("cancel", "provisioning"),
        ("signin/skip", "provisioning"),
        ("signin/skip", "code-showing"),
        ("signin/skip", "signed-in"),
    ],
    ids=["cancel", "skip", "skip-with-code-showing", "skip-after-sign-in-ended"],
)
async def test_a_request_accepted_before_a_restart_survives_it(tmp_path, route, stage):
    state = _state(tmp_path)
    engine = RecordingEngine()
    store = state.cloud_launch_store
    job = store.create(profile="dev", region="us-east-1", size_key="light")
    job.tag = "kc-resume1"
    job.status = lj.AWAITING_SIGNIN if stage == "code-showing" else lj.RUNNING
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    if stage == "provisioning":
        job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    else:
        job.instance_id = "i-0signin000000000"
        job.step(lj.STEP_PROVISION).state = lj.STEP_DONE
    if stage == "code-showing":
        job.signin = lj.SigninPrompt(url="https://example.invalid/device", code="OLD-CODE")
        job.step(lj.STEP_SIGNIN).state = lj.STEP_ACTIVE
    if stage == "signed-in":
        # The sign-in confirmed as the skip was accepted; the restart came during Connect.
        lj.mark_signed_in(job)
        job.step(lj.STEP_CONNECT).state = lj.STEP_ACTIVE
    store.save(job)
    # The worker driving the job: its events, and its own copy of the job, which it
    # saves again (without the request) on its next progress line.
    hc._register_cancel(state, job.id, threading.Event())
    hc._register_skip(state, job.id, lj.SigninSkip())
    route_handler = (
        hc.api_cloud_launch_cancel if route == "cancel" else api_cloud_launch_signin_skip
    )
    path = f"/api/cloud/launch/{job.id}/{route}"
    resp = await route_handler(_req("POST", path, state=state, match_info={"id": job.id}))
    assert resp.status in (200, 202)
    store.save(job)

    # The restart, before that worker read its event.
    restarted = _state(tmp_path)
    restarted.cloud_launch_engine = engine
    resp = await hc.api_cloud_launch_list(_req("GET", "/api/cloud/launch", state=restarted))

    [listed] = _body(resp)["jobs"]
    [signin] = [s for s in listed["steps"] if s["key"] == lj.STEP_SIGNIN]
    if route == "cancel":
        assert listed["status"] == lj.CANCELLED
        assert engine.torn_down == ["kc-resume1"]
        assert engine.resumed == []
    elif stage == "signed-in":
        assert listed["status"] == lj.DONE
        assert listed["signin_skipped"] is False
        assert listed["signin_detected"] is True
    else:
        assert listed["status"] == lj.DONE
        assert listed["signin_skipped"] is True
        assert engine.signins == 0
        assert (lj.SKIP_ABORT_UNCONFIRMED_DETAIL in signin["detail"]) is (stage == "code-showing")


@pytest.mark.asyncio
async def test_a_lane_that_cannot_be_resolved_is_still_reaped(tmp_path, monkeypatch):
    state = _state(tmp_path)
    job = state.cloud_launch_store.create(profile="dev", region="us-east-1", size_key="light")
    job.status = lj.RUNNING
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    job.tag_unchecked = False  # past its tag check, so its create may have run
    state.cloud_launch_store.save(job)
    state.cloud_launch_store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")

    def broken(*_a):
        raise RuntimeError("the seam failed")

    monkeypatch.setattr(hc, "_engine", broken)

    resp = await hc.api_cloud_launch_list(_req("GET", "/api/cloud/launch", state=state))

    [listed] = _body(resp)["jobs"]
    assert listed["status"] == lj.FAILED
    assert "restarted" in listed["error"]


def _describe_answers(monkeypatch, *answers) -> None:
    calls = iter(answers)
    monkeypatch.setattr(le.ec2, "describe", lambda tag, profile="", region="": next(calls))


def test_resume_waits_for_a_stack_still_creating_and_never_deploys(monkeypatch):
    waited = []
    _describe_answers(
        monkeypatch,
        {"exists": True, "stack_status": "CREATE_IN_PROGRESS", "instance_id": ""},
        {"exists": True, "stack_status": "CREATE_COMPLETE", "instance_id": "i-0abc"},
    )
    monkeypatch.setattr(
        le.ec2, "wait_for_create", lambda tag, profile="", region="": waited.append(tag) or True
    )
    monkeypatch.setattr(le.ec2, "deploy", lambda **_kw: pytest.fail("resume created a stack"))

    iid = le.RealLaunchEngine().resume_provision(tag="kc-abc123", profile="dev", region="eu-west-1")

    assert iid == "i-0abc"
    assert waited == ["kc-abc123"]


def test_resume_raises_when_no_stack_holds_an_instance(monkeypatch):
    _describe_answers(monkeypatch, {"tag": "kc-abc123", "exists": False})
    monkeypatch.setattr(le.ec2, "wait_for_create", lambda *_a, **_kw: pytest.fail("nothing waits"))

    with pytest.raises(AWSError, match=r"kirocrew-kc-abc123 did not finish creating \(not found\)"):
        le.RealLaunchEngine().resume_provision(tag="kc-abc123", profile="dev", region="eu-west-1")


class _CheckingEngine(ResumingEngine):
    """An engine whose ``provision`` checks a fresh tag, as the built-in EC2 one does."""

    def provision(self, *, tag, size_key, profile, region, on_tag_checked=None):
        raise AssertionError("a resumed launch must not create a stack")


@pytest.mark.parametrize("checked", [False, True])
def test_a_restart_before_the_tag_check_resumes_nothing_by_that_tag(tmp_path, checked):
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="dev", region="us-east-1", size_key="light")
    assert job.tag_unchecked is True
    job.tag, job.status = "kc-maybeth", lj.RUNNING
    job.tag_unchecked = not checked
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    store.save(job)
    engine = _CheckingEngine()
    out = lj.run_launch(store.get(job.id), store, engine)
    if checked:
        assert engine.resumed == ["kc-maybeth"]
    else:
        assert engine.resumed == []
        assert out.status == lj.FAILED and out.created_nothing is True and out.tag == ""


def test_the_ec2_engine_writes_the_check_before_its_create(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(le.ec2, "find_stack", lambda *a, **k: calls.append("lookup"))

    def _deploy_after_lookup(**kw):
        kw["on_tag_checked"]()
        calls.append("create")
        return le.ec2.DeployResult(tag=kw["tag"], stack_name="s", region="r", instance_id="i-1")

    monkeypatch.setattr(le.ec2, "deploy", _deploy_after_lookup)
    seen: list[bool] = []
    le.RealLaunchEngine().provision(
        tag="t1",
        size_key="light",
        profile="dev",
        region="us-east-1",
        on_tag_checked=lambda: seen.append(True),
    )
    assert seen == [True] and calls == ["create"]


def _stopped_before_the_check(tmp_path, *, cancelled: bool = False):
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="dev", region="us-east-1", size_key="light")
    job.tag, job.status = "kc-maybeth", lj.RUNNING
    job.cancel_requested = cancelled
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    store.save(job)
    return lj.LaunchJobStore(root=store.root), job.id


def test_a_cancel_recorded_before_the_check_rolls_back_nothing(tmp_path):
    store, jid = _stopped_before_the_check(tmp_path, cancelled=True)

    class _NoTeardown(_CheckingEngine):
        def teardown(self, **_kw):
            raise AssertionError("nothing may be deleted by an unchecked tag")

    out = lj.run_launch(store.get(jid), store, _NoTeardown())
    assert out.status == lj.CANCELLED and out.tag == "" and out.created_nothing is True


def test_the_orphan_reap_ends_a_job_stopped_before_the_check(tmp_path):
    store, jid = _stopped_before_the_check(tmp_path)
    assert store.reap_orphans() == [jid]
    out = store.get(jid)
    assert out.status == lj.FAILED and out.tag == "" and out.created_nothing is True


def test_a_failure_before_the_check_rolls_back_nothing_by_the_tag(tmp_path, monkeypatch):
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="dev", region="us-east-1", size_key="light")
    real_save, saves = store.save, []

    def _disk_fails_at_provision(j, **kw):
        if j.step(lj.STEP_PROVISION).state == lj.STEP_ACTIVE and not saves:
            saves.append(True)
            raise OSError("no space left on device")
        return real_save(j, **kw)

    monkeypatch.setattr(store, "save", _disk_fails_at_provision)

    class _NoTeardown(_CheckingEngine):
        def preflight(self, profile, region):
            pass

        def teardown(self, **_kw):
            raise AssertionError("nothing may be deleted by an unchecked tag")

    out = lj.run_launch(job, store, _NoTeardown())
    assert out.status == lj.FAILED and out.tag == "" and out.created_nothing is True


def test_the_tag_check_is_written_durably(tmp_path, monkeypatch):
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="dev", region="us-east-1", size_key="light")
    seen: list = []
    real = lj.atomic_write
    monkeypatch.setattr(lj, "atomic_write", lambda *a, **k: seen.append(k) or real(*a, **k))
    synced: list = []
    monkeypatch.setattr(lj, "fsync_dir", lambda path: synced.append(path))
    lj._note_tag_checked(job, store)
    assert seen[-1]["fsync"] is True and store.get(job.id).tag_unchecked is False
    assert synced == [store.root]
