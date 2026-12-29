"""What an app's host view says about a Lightsail host while it launches and when its
removal fails: the step's sub-phase (``detail``) and what may still cost money
(``may_remain``), so a row never reads only "Provisioning" for ten minutes and the Forget
confirm can name what to delete by hand."""

from __future__ import annotations

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import launch_job as lj


def _job(tmp_path, **fields):
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="p", region="us-east-1", size_key="light", launched_by="app")
    job.provider_id, job.tag, job.instance_id = "aws_lightsail", "kc-abc123", "mi-0123456789abcdef0"
    for key, value in fields.items():
        setattr(job, key, value)
    return job


def test_the_running_steps_sub_phase_reaches_the_view(tmp_path) -> None:
    job = _job(tmp_path, status=lj.RUNNING)
    step = job.step(lj.STEP_PROVISION)
    step.state, step.detail = lj.STEP_ACTIVE, "Installing Kiro Crew on the host (about 10 minutes)"
    view = hosts.host_view(job)
    row = next(s for s in view["steps"] if s["key"] == lj.STEP_PROVISION)
    assert row == {
        "key": lj.STEP_PROVISION,
        "label": step.label,
        "state": lj.STEP_ACTIVE,
        "detail": "Installing Kiro Crew on the host (about 10 minutes)",
    }


def test_a_step_detail_is_redacted_for_the_app(tmp_path) -> None:
    job = _job(tmp_path)
    job.step(lj.STEP_PROVISION).detail = "role arn:aws:iam::000000000000:role/x"
    row = next(s for s in hosts.host_view(job)["steps"] if s["key"] == lj.STEP_PROVISION)
    assert "000000000000" not in row["detail"]


def test_a_failed_removal_names_what_may_remain_and_where_to_delete_it(tmp_path) -> None:
    job = _job(tmp_path, status=lj.DONE, removal_requested_at=1000.0, removal_failures=2)
    view = hosts.host_view(job)
    names = view["may_remain"]
    assert names["lightsail_instance"] == "kc-abc123"
    assert names["managed_node"] == "mi-0123456789abcdef0"
    assert names["region"] == "us-east-1"
    assert "Lightsail console, Region us-east-1, delete the instance kc-abc123" in (
        names["delete_by_hand"]
    )
    assert "deregister the managed node mi-0123456789abcdef0" in names["delete_by_hand"]


def test_a_host_whose_removal_has_not_failed_names_nothing(tmp_path) -> None:
    assert hosts.host_view(_job(tmp_path, status=lj.DONE))["may_remain"] == {}
    gone = _job(tmp_path, removal_failures=1, removed_at=2000.0)
    assert hosts.host_view(gone)["may_remain"] == {}


def test_after_an_identity_mismatch_the_owner_is_told_to_keep_the_instance(tmp_path) -> None:
    arn = "arn:aws:lightsail:us-east-1:000000000000:Instance/5f0c2a7e-0000-4000-8000-00000000abcd"
    job = _job(
        tmp_path,
        status=lj.DONE,
        instance_id="",
        removal_requested_at=1000.0,
        removal_failures=1,
        removal_error="host_identity_mismatch: The name kc-abc123 now belongs to another instance",
        lane_state={"ec2_id": "i-0a1b2c3d4e5f60718", "instance_arn": arn, "node": "mi-0aaaa"},
    )
    names = hosts.host_view(job)["may_remain"]
    text = names["delete_by_hand"]
    assert "delete the instance" not in text and "keep it" in text
    assert "5f0c2a7e-0000-4000-8000-00000000abcd" in text
    assert "i-0a1b2c3d4e5f60718" in text and "mi-0aaaa" in text
    assert "000000000000" not in text
    assert names["managed_node"] == "mi-0aaaa"


def test_a_failed_removal_names_the_recorded_activation_and_source_object(tmp_path) -> None:
    job = _job(
        tmp_path,
        status=lj.DONE,
        removal_requested_at=1000.0,
        removal_failures=1,
        removal_error="host_cleanup_failed: could not delete activation 0000000a-4b5a",
        lane_state={
            "activation_id": "0000000a-4b5a",
            "source_key": "src/kc-abc123.tar.gz",
            "account": "000000000000",
        },
    )
    text = hosts.host_view(job)["may_remain"]["delete_by_hand"]
    assert "delete the instance kc-abc123" in text and "000000000000" not in text
    assert "activation 0000000a-4b5a" in text and "source object src/kc-abc123.tar.gz" in text
