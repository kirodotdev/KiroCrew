"""A cloud launch whose new instance never reports back: the wait says what it waits for and
warns early, the failure names the likely cause, and the instance's setup can be read.

Every AWS and SSM seam is a stand-in and the clock is scripted, so nothing waits or runs ``aws``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest import mock

import pytest

from kiro_crew.cloud import ec2, ec2_failure
from kiro_crew.cloud import launch_engine as le
from kiro_crew.cloud import sizes, ssm, ui, wizard
from kiro_crew.cloud.aws import AWSError, CloudActionDenied

ARGS = ("i-0abc", "dev", "us-east-1")
SILENT = {
    "resource": "WaitCondition",
    "status": "CREATE_FAILED",
    "reason": "WaitCondition timed out. Received 0 conditions when expecting 1",
}


def _event(resource: str, status: str, physical_id: str = "") -> dict[str, str]:
    return {
        "id": f"{resource}-{status}",
        "resource": resource,
        "status": status,
        "reason": "",
        "physical_id": physical_id,
    }


CREATED = _event("Instance", "CREATE_COMPLETE", "i-0abc")
WAITING = _event("WaitCondition", "CREATE_IN_PROGRESS")
OVERDUE = "AWS still has no completion signal from the instance after 6 minutes"


def _stream(monkeypatch, capsys, *, events, log, clock) -> str:
    """Run the progress loop once per *clock* reading after the first; return what it printed."""
    monkeypatch.setattr(ui, "_ASCII_ONLY", False)
    monkeypatch.setattr(wizard, "_sleep", lambda _s: None)
    monkeypatch.setattr(wizard, "_now", mock.Mock(side_effect=clock))
    monkeypatch.setattr(ec2, "list_stack_events", lambda *_a: events)
    monkeypatch.setattr(wizard, "_fetch_bootstrap_log", lambda *_a: log)
    monkeypatch.setattr(wizard, "setup_report", lambda iid, *_a: [f"report of {iid}"])
    worker = mock.Mock(**{"is_alive.side_effect": [True] * (len(clock) - 1) + [False]})
    wizard._stream_progress(worker, "kc-1", "dev", "us-east-1", set(), set(), "")
    return capsys.readouterr().out


def test_the_wait_says_what_it_waits_for_and_warns_once_when_the_instance_is_silent(
    monkeypatch, capsys
):
    out = _stream(
        monkeypatch, capsys, events=[CREATED, WAITING], log=[], clock=[0, 10, 45, 369, 370, 380]
    )
    assert out.count("Waiting for the instance to install Kiro Crew and report back") == 1
    assert "usually about 6 minutes. AWS gives up 25 minutes after this step starts." in out
    assert "still working… 0:45 elapsed; no completion signal from the instance yet" in out
    # 6 minutes after the wait began (10), not after the launch did.
    before, _, after = out.partition(OVERDUE)
    assert "6:09 elapsed" in before
    assert out.count(OVERDUE) == 1
    assert "report of i-0abc" in after


@pytest.mark.parametrize(
    ("timestamp", "overdue"),
    [
        ("2026-01-01T00:00:00.123000+00:00", True),  # 22 minutes old
        ("2026-01-01T00:00:00Z", True),
        ("2026-01-01T00:21:00Z", False),  # one minute old
        ("2026-01-01T01:00:00Z", False),  # this computer's clock is behind
        ("not a time", False),
    ],
)
def test_a_late_rerun_counts_from_the_waits_start(monkeypatch, capsys, timestamp, overdue):
    joined = datetime(2026, 1, 1, 0, 22, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(wizard, "_wall_now", lambda: joined)
    events = [CREATED, {**WAITING, "timestamp": timestamp}]
    out = _stream(monkeypatch, capsys, events=events, log=[], clock=[0, 10])
    assert (OVERDUE in out) is overdue


@pytest.mark.parametrize(
    ("events", "log"),
    [
        ([CREATED, WAITING], ["--- installing system packages ---"]),  # it reports
        ([CREATED], []),  # not at the wait yet
        ([CREATED, WAITING, _event("WaitCondition", "CREATE_FAILED")], []),  # the wait is over
    ],
)
def test_no_silence_warning_when_the_stack_is_not_waiting_on_a_silent_instance(
    monkeypatch, capsys, events, log
):
    out = _stream(monkeypatch, capsys, events=events, log=log, clock=[0, 10, 500, 900])
    assert "no completion signal" not in out
    assert "still working… 8:20 elapsed" in out


def test_the_stated_wait_is_the_templates_timeout():
    assert f'Timeout: "{ec2_failure.SETUP_WAIT_SECS}"' in ec2.load_template()


def test_a_silent_instance_failure_leads_with_the_likely_cause():
    exc = ec2_failure.deploy_error(
        rc=124,
        err="aws call timed out after 1800s: cloudformation deploy",
        failures=[SILENT],
        tier=sizes.default_tier(),
        extra_managed_policy_arns=(),
        capacity_zones=[],
        explicit_subnet=False,
    )
    assert exc.summary.startswith(
        "cloudformation deploy failed: the new instance did not report back within 25 minutes."
    )
    assert "no route from its subnet to the internet" in exc.summary
    assert str(exc).startswith(exc.summary)
    assert "Received 0 conditions" in exc.detail


def test_an_instance_that_reported_a_failure_is_not_called_silent():
    reported = {**SILENT, "reason": "WaitCondition received failed message: install.sh failed"}
    assert ec2_failure.silent_instance([reported]) == ""


def test_a_launch_resumed_after_a_restart_names_the_same_cause(monkeypatch):
    stack = {"stack_status": "ROLLBACK_COMPLETE", "instance_id": ""}
    monkeypatch.setattr(ec2, "describe", lambda *_a: stack)
    monkeypatch.setattr(ec2, "get_stack_failures", lambda *_a: [SILENT])
    with pytest.raises(AWSError, match="did not report back within 25 minutes") as caught:
        le.RealLaunchEngine().resume_provision(tag="kc-1", profile="dev", region="us-east-1")
    assert "did not finish creating (ROLLBACK_COMPLETE): the new" in caught.value.summary


@pytest.mark.parametrize(
    ("state", "ping", "log", "expected"),
    [
        ("terminated", None, [], "is terminated, so its setup log cannot be read"),
        ("", None, [], "is gone, so its setup log cannot be read"),
        ("running", None, [], "Could not read from AWS whether"),
        ("running", ssm.NODE_NOT_REGISTERED, [], "first 6 minutes that can be normal; after"),
        ("running", "Online", [], "online, but no setup steps were returned from its setup log."),
        ("running", "Online", CloudActionDenied("no"), "cannot be read from an agent session"),
    ],
)
def test_the_setup_report_says_why_there_is_no_log(monkeypatch, state, ping, log, expected):
    monkeypatch.setattr(ec2, "_instance_state", lambda *_a: state)
    monkeypatch.setattr(ssm, "managed_node_ping_status", lambda *_a: ping)
    monkeypatch.setattr(wizard, "_fetch_bootstrap_log", mock.Mock(side_effect=[log]))
    [line] = wizard.setup_report(*ARGS)
    assert "i-0abc" in line and expected in line


@pytest.mark.parametrize("status", ["CREATE_COMPLETE", "DELETE_IN_PROGRESS"])
def test_an_unfinished_stacks_report_shows_the_last_steps_of_its_instance(monkeypatch, status):
    monkeypatch.setattr(ec2, "list_stack_events", lambda *_a: [{**CREATED, "status": status}])
    monkeypatch.setattr(ec2, "_instance_state", lambda *_a: "running")
    monkeypatch.setattr(ssm, "managed_node_ping_status", lambda *_a: "Online")
    log = [f"--- step {n} ---" for n in range(12)] + ["BOOTSTRAP FAILED: no node"]
    monkeypatch.setattr(ssm, "run_command", lambda *_, **__: mock.Mock(stdout="\x1bc\n".join(log)))
    lines = wizard.unfinished_setup_report("kc-1", "dev", "us-east-1")
    assert ("is removing instance i-0abc" in lines[0]) is (status == "DELETE_IN_PROGRESS")
    assert lines[-11].startswith("Setup log of instance i-0abc")
    assert [ln.strip() for ln in lines[-10:]] == log[-10:]


def test_a_rolled_back_instance_is_reported_removed_without_asking_ec2(monkeypatch):
    events = [CREATED, WAITING, _event("Instance", "DELETE_COMPLETE", "i-0abc")]
    monkeypatch.setattr(ec2, "list_stack_events", lambda *_a: events)
    monkeypatch.setattr(wizard, "setup_report", lambda *_a: pytest.fail("the instance is gone"))
    [line] = wizard.unfinished_setup_report("kc-1", "dev", "us-east-1")
    assert line == "CloudFormation removed instance i-0abc; its log cannot be read."


def test_a_stack_with_no_instance_yet_has_no_report(monkeypatch):
    monkeypatch.setattr(ec2, "list_stack_events", lambda *_a: [_event("Role", "CREATE_COMPLETE")])
    assert wizard.unfinished_setup_report("kc-1", "dev", "us-east-1") == []
