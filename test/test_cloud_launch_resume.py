"""A launch a gateway restart stopped mid-setup is picked back up, not failed.

The restart takes the launch worker with it while the stack it started keeps being
created in AWS. The first cloud request after the restart resumes the job on an
engine that has ``resume_provision``; the built-in engine's one waits for the stack
the launch started and never creates a second, checked here against a scripted
``ec2``.
"""

from __future__ import annotations

import pytest
from test_cloud_handlers import FakeEngine, _body, _posix_host, _req, _state  # noqa: F401

from kiro_crew.cloud import launch_engine as le
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud.aws import AWSError
from kiro_crew.dashboard import handlers_cloud as hc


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


@pytest.mark.asyncio
async def test_a_lane_that_cannot_be_resolved_is_still_reaped(tmp_path, monkeypatch):
    state = _state(tmp_path)
    job = state.cloud_launch_store.create(profile="dev", region="us-east-1", size_key="light")
    job.status = lj.RUNNING
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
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
