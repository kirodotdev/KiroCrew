"""``cli_cloud.py``: verbs and failure branches that ``test_cloud_cli.py`` leaves unpinned.

Every AWS, SSM and prompt seam is replaced. Profile ``dev``, region ``us-east-1`` and tag
``crew-a`` are pinned, and ``ec2.describe`` answers with a running instance by default.
"""

from __future__ import annotations

import argparse
import shutil
from typing import Any
from unittest import mock

import pytest

from kiro_crew import cli_cloud
from kiro_crew.cloud import aws
from kiro_crew.cloud import connect as connect_mod
from kiro_crew.cloud import ec2, iam
from kiro_crew.cloud import login as login_mod
from kiro_crew.cloud import source, ssm
from kiro_crew.cloud.aws import AWSError, CloudActionDenied
from kiro_crew.cloud.launch_state import LaunchState

INSTANCE = {"exists": True, "instance_id": "i-0abc"}
URL = "http://localhost:5599/"
# Read before the autouse fixture below replaces it, for the tests that need a real record.
_REAL_RESOLVE = cli_cloud._resolve


def _args(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _boom(message: str, **kw: Any) -> mock.Mock:
    """A stand-in that raises ``AWSError(message)`` when called."""
    return mock.Mock(side_effect=AWSError(message, **kw))


def _describe(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> None:
    monkeypatch.setattr(ec2, "describe", mock.Mock(return_value=state))


@pytest.fixture(autouse=True)
def _launch_record(_floor_monkeypatch):
    _floor_monkeypatch.setattr(cli_cloud, "_resolve", lambda _a: ("dev", "us-east-1"))
    _floor_monkeypatch.setattr(cli_cloud, "_resolve_tag", lambda _a: "crew-a")
    _describe(_floor_monkeypatch, INSTANCE)


def _sts_answers(monkeypatch: pytest.MonkeyPatch, by_region: dict[str, tuple[int, str, str]]):
    """Replace ``aws.run_aws``: STS answers per Region, every other call succeeds; give the mock."""

    def run(args: list[str], profile: str = "", region: str = "", **_kw: Any):
        return by_region[region] if args[:2] == ["sts", "get-caller-identity"] else (0, "{}", "")

    fake = mock.Mock(side_effect=run)
    monkeypatch.setattr(aws, "run_aws", fake)
    return fake


def test_list_reports_an_aws_failure_and_exits_one(monkeypatch, capsys):
    monkeypatch.setattr(ec2, "list_instances", _boom("the SSO session has expired"))
    assert cli_cloud._cloud_list(_args()) == 1
    assert "the SSO session has expired" in capsys.readouterr().out


_TOKEN_REJECTED = "The security token included in the request is invalid"
_STS_REJECTED = f"An error occurred (InvalidClientTokenId) {_TOKEN_REJECTED}"
# af-south-1 rejects the credentials that work in us-east-1.
_REGION_REJECTS = {
    "af-south-1": (255, "", _STS_REJECTED),
    "us-east-1": (0, '{"Account": "111122223333"}', ""),
}


@pytest.mark.parametrize(
    ("list_stderr", "sts", "plain"),
    [
        (
            f"aws: [ERROR]: An error occurred (UnrecognizedClientException) {_TOKEN_REJECTED}",
            _REGION_REJECTS,
            "Region af-south-1 rejected these credentials",
        ),
        (
            "aws: [ERROR]: [Errno 2] No such file or directory: 'aws-creds-helper'",
            {"af-south-1": (255, "", "[Errno 2] No such file or directory: 'aws-creds-helper'")},
            "set an absolute path for it",
        ),
    ],
    ids=["region-rejects-credentials", "helper-not-found"],
)
def test_list_names_a_cause_only_doctors_check_finds(monkeypatch, capsys, list_stderr, sts, plain):
    # Doctor's note would lead with this variable's hint; the cause the check names wins.
    monkeypatch.setenv("AWS_SESSION_TOKEN", "set-in-the-shell")
    monkeypatch.setattr(cli_cloud, "_resolve", lambda _a: ("dev", "af-south-1"))
    boom = _boom(f"tag:GetResources failed: {list_stderr}", returncode=255, stderr=list_stderr)
    monkeypatch.setattr(ec2, "list_instances", boom)
    _sts_answers(monkeypatch, sts)
    assert cli_cloud._cloud_list(_args()) == 1
    out = capsys.readouterr().out
    assert plain in out
    assert "GetResources" not in out and "[ERROR]" not in out


def _failed(stderr: str, **kw: Any) -> AWSError:
    return AWSError(f"tag:GetResources failed: {stderr}", returncode=255, stderr=stderr, **kw)


@pytest.mark.parametrize(
    ("error", "calls"),
    [
        # An error doctor names no cause for prints at once, with no extra AWS call.
        (_failed("An error occurred (ThrottlingException): Rate exceeded"), 0),
        (_failed("An error occurred (AccessDeniedException)", summary="grant x"), 0),
        (_failed("Read timeout on endpoint URL"), 0),
        (AWSError("tag:GetResources: could not parse aws JSON output"), 0),
        # Doctor's check runs, finds the token rejected in us-east-1 too, and names nothing.
        (_failed(f"An error occurred (UnrecognizedClientException) {_TOKEN_REJECTED}"), 1),
    ],
    ids=["throttled", "permission", "read-timeout", "no-cli-text", "token-rejected-everywhere"],
)
def test_list_keeps_the_aws_text_when_no_cause_is_named(monkeypatch, capsys, error, calls):
    monkeypatch.setattr(ec2, "list_instances", mock.Mock(side_effect=error))
    fake = _sts_answers(monkeypatch, {"us-east-1": (255, "", _STS_REJECTED)})
    assert cli_cloud._cloud_list(_args()) == 1
    assert str(error) in capsys.readouterr().out
    assert fake.call_count == calls


def test_a_ctrl_c_during_the_check_keeps_the_aws_text(monkeypatch, capsys):
    # Raised inside the dispatch safety net, it would skip that handler's own Ctrl-C branch.
    error = _failed(f"An error occurred (InvalidClientTokenId) {_TOKEN_REJECTED}")
    monkeypatch.setattr(ec2, "describe", mock.Mock(side_effect=error))
    monkeypatch.setattr(iam, "reachability_check", mock.Mock(side_effect=KeyboardInterrupt))
    try:
        assert cli_cloud.handle_cloud(_args(cloud_action="status")) == 1
    except KeyboardInterrupt:
        pytest.fail("Ctrl-C during doctor's check escaped the dispatch safety net")
    assert str(error) in capsys.readouterr().out


@pytest.mark.parametrize(
    ("verb", "seam"), [("stop", "stop"), ("start", "start"), ("status", "describe")]
)
def test_other_verbs_name_a_region_that_rejects_the_credentials(monkeypatch, capsys, verb, seam):
    # stop/start's own catch, and the dispatch safety net behind status's lookup, say what
    # list says.
    monkeypatch.setattr(cli_cloud, "_resolve", lambda _a: ("dev", "af-south-1"))
    stderr = f"aws: [ERROR]: An error occurred (InvalidClientTokenId) {_TOKEN_REJECTED}"
    lookup = f"could not query stack kirocrew-crew-a: {stderr}"
    monkeypatch.setattr(ec2, seam, _boom(lookup, returncode=255, stderr=stderr))
    _sts_answers(monkeypatch, _REGION_REJECTS)
    assert cli_cloud.handle_cloud(_args(cloud_action=verb)) == 1
    out = capsys.readouterr().out
    assert "Region af-south-1 rejected these credentials" in out
    assert "could not query stack" not in out


@pytest.mark.parametrize(
    ("rc", "stderr", "plain"),
    [
        (255, "sandbox: FATAL — cannot exec aws (No such file or directory)", "not installed"),
        (
            255,
            "aws: [ERROR]: The config profile (kirocrew-test) could not be found",
            "kirocrew-test",
        ),
    ],
    ids=["no-cli", "no-profile"],
)
def test_list_names_the_cause_not_the_raw_cli_text(monkeypatch, capsys, rc, stderr, plain):
    boom = _boom(f"tag:GetResources failed: {stderr}", returncode=rc, stderr=stderr)
    monkeypatch.setattr(ec2, "list_instances", boom)
    assert cli_cloud._cloud_list(_args()) == 1
    out = capsys.readouterr().out
    assert plain in out
    assert "GetResources" not in out and "FATAL" not in out and "[ERROR]" not in out


def test_status_prints_the_stack_the_instance_and_the_region(monkeypatch, capsys):
    stack = {"stack_name": "kirocrew-crew-a", "stack_status": "CREATE_COMPLETE"}
    _describe(monkeypatch, {**INSTANCE, **stack, "instance_state": "running", "region": "eu-1"})
    assert cli_cloud._cloud_status(_args()) == 0
    out = capsys.readouterr().out
    assert "stack:    kirocrew-crew-a (CREATE_COMPLETE)" in out
    assert "instance: i-0abc [running]" in out
    assert "region:   eu-1" in out


class TestConnect:
    @pytest.fixture(autouse=True)
    def _plugin(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(cli_cloud, "_ensure_session_manager_plugin", lambda: True)

    @pytest.fixture
    def serve(self, monkeypatch):
        """Make ``connect`` return a ready ``Connection`` built from ``fields``; give the mock."""

        def install(**fields: Any) -> mock.Mock:
            fields = {"ready": True, "url": URL, **fields}
            fake = mock.Mock(return_value=connect_mod.Connection("i-0abc", 5599, 5476, **fields))
            monkeypatch.setattr(connect_mod, "connect", fake)
            return fake

        return install

    @pytest.mark.parametrize("state", [{"exists": False}, {"exists": True, "instance_id": ""}])
    def test_a_fargate_crew_has_no_instance_to_tunnel_to(self, monkeypatch, capsys, state):
        _describe(monkeypatch, state)
        assert cli_cloud._cloud_connect(_args()) == 1
        out = capsys.readouterr().out
        assert "No running instance for tag 'crew-a'." in out
        assert "A Fargate crew is reached from Settings > Remote Crew" in out

    def test_a_tunnel_refused_by_aws_exits_one(self, monkeypatch, capsys):
        monkeypatch.setattr(connect_mod, "connect", _boom("StartSession was denied"))
        assert cli_cloud._cloud_connect(_args()) == 1
        assert "StartSession was denied" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("token", "opened", "shown", "hidden"),
        [
            ("", False, "Tunnel open, but could not mint a dashboard token.", "Dashboard tunnel"),
            ("minted", True, "Dashboard tunnel open.", "in your browser"),
            ("minted", False, "Open this URL in your browser:", "could not mint"),
        ],
    )
    def test_a_ready_tunnel_prints_its_url_and_waits_on_the_plugin(
        self, serve, capsys, token, opened, shown, hidden
    ):
        plugin = mock.Mock()
        connect = serve(token=token, browser_opened=opened, process=plugin)
        assert cli_cloud._cloud_connect(_args()) == 0
        port = connect_mod.DEFAULT_LOCAL_PORT
        connect.assert_called_once_with(
            "i-0abc", "dev", "us-east-1", local_port=port, open_browser=True
        )
        out = capsys.readouterr().out
        assert shown in out
        assert hidden not in out
        assert URL in out
        plugin.wait.assert_called_once_with()

    def test_ctrl_c_closes_the_tunnel_and_exits_cleanly(self, monkeypatch, serve, capsys):
        plugin = mock.Mock(**{"wait.side_effect": KeyboardInterrupt})
        kill = mock.Mock()
        monkeypatch.setattr(connect_mod, "_kill_process_tree", kill)
        serve(token="minted", process=plugin)
        assert cli_cloud._cloud_connect(_args()) == 0
        kill.assert_called_once_with(plugin)
        assert "Tunnel closed." in capsys.readouterr().out

    @pytest.mark.parametrize("fields", [{"ready": False}, {"url": ""}])
    def test_a_connection_with_no_url_and_no_error_exits_one(self, serve, capsys, fields):
        serve(**fields)
        assert cli_cloud._cloud_connect(_args()) == 1
        assert "Connected but could not mint a dashboard token." in capsys.readouterr().out


class TestLogin:
    @pytest.fixture
    def signed_out(self, monkeypatch):
        """A signed-out instance whose device sign-in returns ``prompt`` or raises ``error``."""

        def install(prompt: Any = None, error: Exception | None = None) -> None:
            monkeypatch.setattr(login_mod, "is_logged_in", lambda *_a, **_k: False)
            monkeypatch.setattr(login_mod, "remote_identity_state", lambda *_a, **_k: "absent")
            monkeypatch.setattr(login_mod, "wait_until_logged_in", mock.Mock())
            start = mock.Mock(return_value=prompt, side_effect=error)
            monkeypatch.setattr(login_mod, "start_device_login", start)

        return install

    def test_it_needs_a_running_instance(self, monkeypatch, capsys):
        _describe(monkeypatch, {"exists": False})
        assert cli_cloud._cloud_login(_args()) == 1
        assert "No running instance for tag 'crew-a'." in capsys.readouterr().out

    def test_a_rejected_identity_target_exits_two_early(self, monkeypatch, capsys):
        is_logged_in = mock.Mock()
        monkeypatch.setattr(login_mod, "is_logged_in", is_logged_in)
        assert cli_cloud._cloud_login(_args(idp_region="us-east-1")) == 2
        is_logged_in.assert_not_called()
        assert "region without a start URL is meaningless" in capsys.readouterr().out

    def test_a_failure_starting_the_device_sign_in_exits_one(self, signed_out, capsys):
        signed_out(error=AWSError("SendCommand was denied"))
        assert cli_cloud._cloud_login(_args()) == 1
        assert "SendCommand was denied" in capsys.readouterr().out

    def test_a_session_found_while_starting_counts_as_signed_in(self, signed_out, capsys):
        signed_out(login_mod.LoginPrompt(already_logged_in=True))
        assert cli_cloud._cloud_login(_args()) == 0
        login_mod.wait_until_logged_in.assert_not_called()
        assert "Signed in." in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("prompt", "shown"),
        [
            (login_mod.LoginPrompt(error="the device flow is unavailable"), "flow is unavailable"),
            (login_mod.LoginPrompt(ports=[8000, 8001]), "SSM port-forward for 8000, 8001"),
        ],
    )
    def test_no_device_url_says_why(self, signed_out, capsys, prompt, shown):
        signed_out(prompt)
        assert cli_cloud._cloud_login(_args()) == 1
        out = capsys.readouterr().out
        assert "Could not start device sign-in on the instance." in out
        assert shown in out


VERBS = [
    ("stop", "Stopped 'crew-a'. Compute billing paused", "Resume with: kirocrew cloud start"),
    ("start", "Starting 'crew-a'.", "Reopen the dashboard with: kirocrew cloud connect"),
]


@pytest.mark.parametrize(("verb", "done", "next_step"), VERBS)
def test_stop_and_start_act_on_the_resolved_tag(monkeypatch, capsys, verb, done, next_step):
    action = mock.Mock()
    monkeypatch.setattr(ec2, verb, action)
    assert getattr(cli_cloud, f"_cloud_{verb}")(_args()) == 0
    action.assert_called_once_with("crew-a", "dev", "us-east-1")
    out = capsys.readouterr().out
    assert done in out
    assert next_step in out


@pytest.mark.parametrize(("verb", "done", "next_step"), VERBS)
def test_a_refused_stop_or_start_exits_one_without_success_lines(
    monkeypatch, capsys, verb, done, next_step
):
    monkeypatch.setattr(ec2, verb, _boom("UnauthorizedOperation: the role may not do this"))
    assert getattr(cli_cloud, f"_cloud_{verb}")(_args()) == 1
    out = capsys.readouterr().out
    assert "UnauthorizedOperation: the role may not do this" in out
    assert done not in out
    assert next_step not in out


class TestDestroyFailures:
    def test_declining_the_prompt_deletes_nothing(self, monkeypatch, capsys):
        confirm, destroy = mock.Mock(return_value=False), mock.Mock()
        # A Windows capture gets ASCII; raising=False lets prove.py run this with ui.py reverted.
        monkeypatch.setattr(cli_cloud.ui, "_ASCII_ONLY", False, raising=False)
        monkeypatch.setattr(cli_cloud.ui, "confirm", confirm)
        monkeypatch.setattr(ec2, "destroy", destroy)
        assert cli_cloud._cloud_destroy(_args(yes=False)) == 0
        confirm.assert_called_once_with(
            "Remove KiroCrew instance 'crew-a' from AWS?", default=False  # brand-ok: exact prompt
        )
        destroy.assert_not_called()
        assert "Aborted — nothing was deleted." in capsys.readouterr().out

    def test_a_refused_delete_exits_one_and_keeps_the_local_state(self, monkeypatch, capsys):
        unregister, clear_tag = mock.Mock(), mock.Mock()
        monkeypatch.setattr(ec2, "destroy", _boom("DELETE_FAILED: the role is in use"))
        monkeypatch.setattr(connect_mod, "unregister_instance", unregister)
        monkeypatch.setattr(LaunchState, "clear_tag", clear_tag)
        assert cli_cloud._cloud_destroy(_args(yes=True)) == 1
        unregister.assert_not_called()
        clear_tag.assert_not_called()
        out = capsys.readouterr().out
        assert "DELETE_FAILED: the role is in use" in out
        assert "all AWS resources deleted" not in out


def test_destroy_says_how_long_and_what_closing_the_terminal_does_before_it_waits(
    monkeypatch, capsys
):
    before_the_wait: list[str] = []

    def _destroy(*_a: Any, **_k: Any) -> dict[str, Any]:
        before_the_wait.append(capsys.readouterr().out)
        return {"destroyed": True}

    monkeypatch.setattr(ec2, "destroy", _destroy)
    monkeypatch.setattr(connect_mod, "unregister_instance", mock.Mock())
    monkeypatch.setattr(source, "delete_source", mock.Mock(return_value={"removed": True}))
    monkeypatch.setattr(LaunchState, "clear_tag", mock.Mock())
    assert cli_cloud._cloud_destroy(_args(yes=True)) == 0
    assert (
        "Deleting usually takes a few minutes. AWS keeps going even if you close this terminal."
        in before_the_wait[0]
    )
    assert (
        "Wait here anyway: this command's own cleanup runs only after AWS confirms the delete."
        in before_the_wait[0]
    )


class TestDestroyNamesWhatStays:
    BUCKET = "kirocrew-src-123456789012-us-east-1"
    KEPT = "Not deleted, because the cloud crews in this AWS account share them:"
    POLICY_LINE = "IAM policy kirocrew-ec2-boundary (a permissions limit; never billed)"
    BUCKET_LINE = f"S3 bucket {BUCKET} (S3 storage and request charges may apply)"

    def _destroy(self, monkeypatch, capsys, s3_answer, source_bucket=BUCKET) -> tuple[str, str]:
        """Run a confirmed destroy; give what it printed before the delete and after it."""
        before: list[str] = []

        def _delete_stack(*_a: Any, **_k: Any) -> dict[str, Any]:
            before.append(capsys.readouterr().out)
            return {"destroyed": True}

        shared = {"boundary_policy": "kirocrew-ec2-boundary", "source_bucket": source_bucket}
        _describe(monkeypatch, INSTANCE | shared)
        monkeypatch.setattr(ec2, "destroy", _delete_stack)
        monkeypatch.setattr(connect_mod, "unregister_instance", mock.Mock())
        monkeypatch.setattr(LaunchState, "clear_tag", mock.Mock())
        monkeypatch.setattr(source, "bucket_name", lambda *_a: self.BUCKET)
        monkeypatch.setattr(aws, "run_aws", mock.Mock(return_value=s3_answer))
        assert cli_cloud._cloud_destroy(_args(yes=True)) == 0
        return before[0], capsys.readouterr().out

    def test_the_policy_and_the_bucket_before_and_after(self, monkeypatch, capsys):
        before, after = self._destroy(monkeypatch, capsys, (0, "", ""))
        for out in (before, after):
            assert self.KEPT in out
            assert self.POLICY_LINE in out
            assert self.BUCKET_LINE in out
        assert "Removed 'crew-a' and everything in its stack. You won't be billed" in after
        assert "all AWS resources deleted" not in after

    def test_no_bucket_when_the_launch_uploaded_no_source(self, monkeypatch, capsys):
        before, after = self._destroy(monkeypatch, capsys, (0, "", ""), source_bucket="")
        for out in (before, after):
            assert self.POLICY_LINE in out
            assert "S3 bucket" not in out

    def test_no_bucket_after_s3_says_it_is_gone(self, monkeypatch, capsys):
        gone = "An error occurred (NoSuchBucket) when calling the DeleteObject operation: gone"
        _before, after = self._destroy(monkeypatch, capsys, (254, "", gone))
        assert self.POLICY_LINE in after
        assert "S3 bucket" not in after

    def test_a_denial_that_quotes_a_tag_spelled_like_the_code_is_not_a_missing_bucket(
        self, monkeypatch, capsys
    ):
        denied = (
            "An error occurred (AccessDenied) when calling the DeleteObject operation: not "
            f"authorized on resource: arn:aws:s3:::{self.BUCKET}/NoSuchBucket/source.tar.gz"
        )
        _before, after = self._destroy(monkeypatch, capsys, (254, "", denied))
        assert "the uploaded source object could not be removed" in after
        assert self.BUCKET_LINE in after

    def test_a_source_object_left_behind_does_not_hide_the_policy(self, monkeypatch, capsys):
        _before, after = self._destroy(monkeypatch, capsys, (255, "", "AccessDenied"))
        assert "Removed the 'crew-a' stack. The source object above may remain." in after
        assert self.POLICY_LINE in after
        assert self.BUCKET_LINE in after


class TestBoundaryUpgradeFailures:
    def test_a_denied_upgrade_names_the_grant_and_tries_the_kms_boundary(self, monkeypatch, capsys):
        grant = "iam:CreatePolicyVersion"
        denied = AWSError("not allowed", action=grant, missing_action=grant)
        upgrade = mock.Mock(side_effect=[denied, source.UPGRADE_CURRENT])
        monkeypatch.setattr(source, "upgrade_instance_boundary", upgrade)
        assert cli_cloud._cloud_iam_boundary(_args(upgrade=True, ssm_kms=True)) == 1
        assert [c.kwargs["kms"] for c in upgrade.call_args_list] == [False, True]
        out = capsys.readouterr().out
        assert "Grant `iam:CreatePolicyVersion` and retry." in out
        assert "KMS-session instance boundary already holds this build's document" in out

    def test_an_unresolved_account_stops_after_the_first_boundary(self, monkeypatch, capsys):
        unresolved = AWSError(
            "could not resolve the AWS account id", action="sts:GetCallerIdentity"
        )
        upgrade = mock.Mock(side_effect=unresolved)
        monkeypatch.setattr(source, "upgrade_instance_boundary", upgrade)
        assert cli_cloud._cloud_iam_boundary(_args(upgrade=True, ssm_kms=True)) == 1
        assert upgrade.call_count == 1
        assert capsys.readouterr().out.count("could not resolve the AWS account id") == 1


class TestDoctor:
    @pytest.fixture(autouse=True)
    def _aws_cli_present(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(cli_cloud, "resolve_aws_bin", lambda: "aws")
        _floor_monkeypatch.setattr(shutil, "which", lambda *_a, **_k: "/usr/bin/aws")
        # `aws configure get region` with no Region set exits 1.
        _floor_monkeypatch.setattr(aws, "run_aws", lambda *_a, **_k: (1, "", ""))

    @pytest.fixture
    def shown(self, monkeypatch) -> list[tuple[str, str]]:
        """Every doctor line as ``(kind, text)``, with AWS and every service reachable."""
        lines: list[tuple[str, str]] = []
        for kind in ("ok", "warn", "fail", "detail"):
            monkeypatch.setattr(cli_cloud.ui, kind, lambda msg, k=kind: lines.append((k, msg)))
        reach = {"reachable": True, "account": "acct-demo", "ec2_reachable": True}
        reach |= {"cloudformation_reachable": True, "ssm_reachable": True}
        monkeypatch.setattr(iam, "reachability_check", lambda profile, region: reach)
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: None)
        return lines

    def test_a_missing_plugin_fails_and_shows_this_machines_install_command(
        self, monkeypatch, shown
    ):
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_install_command", lambda: "sudo dpkg -i p")
        assert cli_cloud._cloud_doctor(_args()) == 1
        assert (
            "fail",
            "session-manager-plugin not found — `kirocrew cloud launch` needs it",
        ) in shown
        assert ("detail", "Install it with: sudo dpkg -i p") in shown
        assert ("detail", "Then rerun `kirocrew cloud doctor`.") in shown
        assert not any("kirocrew cloud connect" in text for _kind, text in shown)

    def test_with_no_install_command_for_this_machine_the_hint_reruns_doctor(
        self, monkeypatch, shown
    ):
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_install_command", lambda: "")
        assert cli_cloud._cloud_doctor(_args()) == 1
        hint = ssm.session_manager_plugin_install_hint(retry="rerun `kirocrew cloud doctor`")
        assert ("detail", hint) in shown
        assert "then rerun `kirocrew cloud doctor`:" in hint

    @pytest.mark.parametrize(
        ("broken", "code"),
        [
            ("nothing", 0),
            ("aws_cli", 1),
            ("plugin_refused", 1),
            ("aws_unreachable", 1),
        ],
    )
    def test_the_exit_code_is_one_whenever_a_line_fails(self, monkeypatch, shown, broken, code):
        plugin_ok = broken != "plugin_refused"
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: plugin_ok)
        if broken == "aws_cli":
            monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
            monkeypatch.setattr(ssm, "aws_cli_refusal", lambda: None)
        if broken == "plugin_refused":
            refusal = ssm.PluginRefusal(path="/opt/p", reason="owned by bob", remedy_command="")
            monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)
        if broken == "aws_unreachable":
            monkeypatch.setattr(iam, "reachability_check", lambda p, r: {"reachable": False})
        assert cli_cloud._cloud_doctor(_args()) == code
        assert any(kind == "fail" for kind, _text in shown) is bool(code)

    def test_a_missing_cli_is_named_once_and_not_sent_to_aws_configure(self, monkeypatch, shown):
        monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
        monkeypatch.setattr(ssm, "aws_cli_refusal", lambda: None)
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
        reach = {"reachable": False, "cause": "cli_missing", "note": "install the CLI note"}
        monkeypatch.setattr(iam, "reachability_check", lambda p, r: reach)
        assert cli_cloud._cloud_doctor(_args()) == 1
        assert ("fail", f"aws CLI not found — install it ({aws.AWS_CLI_INSTALL_URL})") in shown
        assert not any(text == "install the CLI note" for _kind, text in shown)

    def test_another_unreachable_cause_shows_its_note(self, monkeypatch, shown):
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
        reach = {
            "reachable": False,
            "cause": "region_rejects_credentials",
            "note": "pick another Region",
        }
        monkeypatch.setattr(iam, "reachability_check", lambda p, r: reach)
        assert cli_cloud._cloud_doctor(_args()) == 1
        assert ("detail", "pick another Region") in shown

    def test_a_reachable_account_is_listed_with_each_service_in_order(self, monkeypatch):
        shown: list[tuple[str, str]] = []
        monkeypatch.setattr(cli_cloud.ui, "ok", lambda msg: shown.append(("ok", msg)))
        monkeypatch.setattr(cli_cloud.ui, "warn", lambda msg: shown.append(("warn", msg)))
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
        reach = {"reachable": True, "account": "acct-demo", "ec2_reachable": True}
        reach |= {"cloudformation_reachable": False, "ssm_reachable": True}
        monkeypatch.setattr(iam, "reachability_check", lambda profile, region: reach)
        assert cli_cloud._cloud_doctor(_args()) == 0
        assert ("ok", "AWS reachable — account acct-demo · us-east-1") in shown
        services = [s for s in shown if s[1].startswith(("ec2", "cloudformation", "ssm"))]
        assert services == [
            ("ok", "ec2: reachable"),
            ("warn", "cloudformation: not reachable"),
            ("ok", "ssm: reachable"),
        ]

    @pytest.mark.parametrize(
        ("flag", "recorded", "warned"),
        [
            ("", "", True),
            ("eu-west-1", "", False),
            ("", "eu-west-2", False),
            ("", "us-east-1", False),
        ],
    )
    def test_a_profile_set_to_another_region_is_named_only_beside_the_default(
        self, monkeypatch, shown, flag, recorded, warned
    ):
        monkeypatch.setattr(cli_cloud, "_resolve", _REAL_RESOLVE)
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
        if recorded:
            LaunchState.record(profile="dev", region=recorded, last_tag="crew-a")
        calls: list[tuple[list[str], str, str]] = []

        def run_aws(args: list[str], profile: str = "", region: str = "", **_kw: Any):
            calls.append((args, profile, region))
            return 0, "eu-west-1\n", ""

        monkeypatch.setattr(aws, "run_aws", run_aws)
        assert cli_cloud._cloud_doctor(_args(profile="dev", region=flag)) == 0
        checked = flag or recorded or "us-east-1"
        assert ("ok", f"AWS reachable — account acct-demo · {checked}") in shown
        warning = (
            "Your AWS profile sets Region eu-west-1; Kiro Crew uses its default us-east-1 "
            "unless you pass --region eu-west-1."
        )
        assert [text for kind, text in shown if kind == "warn"] == ([warning] if warned else [])
        assert calls == ([(["configure", "get", "region"], "dev", "")] if warned else [])


@pytest.mark.parametrize("verb", ["launch", "list"])
@pytest.mark.parametrize(
    ("flag", "recorded", "tag", "noted"),
    [
        ("", "", "", True),
        ("sa-east-1", "", "", False),
        ("", "sa-east-1", "crew-a", False),
        ("", "us-east-1", "crew-a", False),
        # After `destroy`: the record keeps its Region and clears the tag.
        ("", "sa-east-1", "", False),
        ("", "us-east-1", "", True),
    ],
)
def test_an_unchosen_default_region_is_named_with_the_command_to_pass(
    monkeypatch, verb, flag, recorded, tag, noted
):
    """No verb reads the dashboard's Region, so an unchosen default says so."""
    monkeypatch.setattr(cli_cloud, "_resolve", _REAL_RESOLVE)
    if recorded:
        LaunchState.record(profile="dev", region=recorded, last_tag=tag)
    shown: list[tuple[str, str]] = []
    for kind in ("warn", "detail"):
        monkeypatch.setattr(cli_cloud.ui, kind, lambda msg, k=kind: shown.append((k, msg)))
    monkeypatch.setattr(cli_cloud, "discover_local_identity", lambda: {})
    monkeypatch.setattr(cli_cloud.wizard, "launch", lambda **_kw: 0)
    monkeypatch.setattr(ec2, "list_instances", lambda *_a, **_k: [])
    handler = {"launch": cli_cloud._cloud_launch, "list": cli_cloud._cloud_list}[verb]
    assert handler(_args(profile="dev", region=flag)) == 0
    note = [
        ("warn", "No --region given: using Kiro Crew's default Region us-east-1."),
        (
            "detail",
            "A Region set in the dashboard (Settings > Remote Crew) is not used here; "
            f"run `kirocrew cloud {verb} --region <region>` to use it.",
        ),
    ]
    assert [line for line in shown if "Region" in line[1]] == (note if noted else [])


class TestEnsurePlugin:
    @pytest.fixture(autouse=True)
    def _plugin_missing(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        _floor_monkeypatch.setattr(ssm, "reinstall_cannot_clear_refusal", lambda: False)
        _floor_monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: None)
        _floor_monkeypatch.setattr(ssm, "session_manager_plugin_can_install", lambda: True)

    def test_declining_the_prompt_returns_false_and_installs_nothing(self, monkeypatch, capsys):
        confirm, install = mock.Mock(return_value=False), mock.Mock()
        monkeypatch.setattr(cli_cloud.ui, "confirm", confirm)
        monkeypatch.setattr(ssm, "install_session_manager_plugin", install)
        monkeypatch.setattr(ssm, "session_manager_plugin_install_command", lambda: "sudo dnf x")
        assert cli_cloud._ensure_session_manager_plugin() is False
        confirm.assert_called_once_with("Install session-manager-plugin now?", default=True)
        install.assert_not_called()
        out = capsys.readouterr().out
        assert "session-manager-plugin is required for SSM dashboard tunnels." in out
        assert "It needs admin rights." in out
        assert "Cannot connect: it needs session-manager-plugin." in out
        assert "then rerun `kirocrew cloud connect`:" in out
        assert "  sudo dnf x" in out
        assert "cloud doctor" not in out

    def test_with_no_built_in_install_it_names_aws_page_and_asks_nothing(self, monkeypatch, capsys):
        """Windows has no install plan, so a yes could only fail."""
        monkeypatch.setattr(ssm, "session_manager_plugin_can_install", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_install_command", lambda: "")
        confirm, install = mock.Mock(), mock.Mock()
        monkeypatch.setattr(cli_cloud.ui, "confirm", confirm)
        monkeypatch.setattr(ssm, "install_session_manager_plugin", install)
        assert cli_cloud._ensure_session_manager_plugin() is False
        confirm.assert_not_called()
        install.assert_not_called()
        out = capsys.readouterr().out
        assert "Kiro Crew has no built-in install for it on this system." in out
        assert "Sudo may ask" not in out
        assert "Install it from AWS's page, then rerun `kirocrew cloud connect`:" in out
        assert ssm._SESSION_MANAGER_PLUGIN_DOC_URL in out

    @pytest.mark.parametrize(
        ("ok", "message", "shown"),
        [
            (True, "installed with the AWS package", "installed with the AWS package"),
            (True, "", "session-manager-plugin installed"),
            (False, "sudo: a password is required", "Could not install session-manager-plugin."),
        ],
    )
    def test_the_install_result_decides_the_answer(self, monkeypatch, capsys, ok, message, shown):
        monkeypatch.setattr(cli_cloud.ui, "confirm", lambda *_a, **_k: True)
        result = ssm.PluginInstallResult(ok=ok, message=message)
        monkeypatch.setattr(ssm, "install_session_manager_plugin", lambda: result)
        assert cli_cloud._ensure_session_manager_plugin() is ok
        out = capsys.readouterr().out
        assert "Installing session-manager-plugin locally." in out
        assert shown in out
        assert message in out


def test_a_denied_cloud_action_prints_the_reason_and_exits_one(monkeypatch, capsys):
    denied = mock.Mock(side_effect=CloudActionDenied("cloud stop is a human action"))
    monkeypatch.setitem(cli_cloud._DISPATCH, "stop", denied)
    assert cli_cloud.handle_cloud(_args(cloud_action="stop")) == 1
    assert "cloud stop is a human action" in capsys.readouterr().out
