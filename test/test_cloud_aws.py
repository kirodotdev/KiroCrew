"""Unit tests for the cloud AWS chokepoint (cloud/aws.py)."""

from __future__ import annotations

import contextlib
import functools
import inspect
import json
import logging
import os
import select
import signal
import subprocess
import sys
import threading
import types

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew import sandbox as kc_sandbox
from kiro_crew import sandbox_launch_mark
from kiro_crew.cloud import aws
from kiro_crew.deploy import engine
from kiro_crew.slack.gateway_runtime import service_boot
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until


class TestBuildArgv:
    @pytest.fixture(autouse=True)
    def _bare_resolver(self, monkeypatch):
        """Pin the shared resolver to the bare name so argv-shape assertions
        stay deterministic across hosts (with/without an installed CLI)."""
        monkeypatch.setattr(aws, "resolve_aws_bin", lambda: "aws")

    def test_bare(self):
        assert aws._build_argv(["sts", "get-caller-identity"], "", "") == [
            "aws",
            "sts",
            "get-caller-identity",
        ]

    def test_profile_and_region(self):
        argv = aws._build_argv(["ec2", "describe-vpcs"], "dev", "us-east-1")
        assert argv == ["aws", "ec2", "describe-vpcs", "--profile", "dev", "--region", "us-east-1"]

    def test_profile_only(self):
        argv = aws._build_argv(["s3", "ls"], "prod", "")
        assert argv == ["aws", "s3", "ls", "--profile", "prod"]

    def test_argv_head_resolved_absolutely_under_minimal_path(self, monkeypatch, tmp_path):
        """A GUI-launched gateway's minimal PATH must not yield a bare 'aws'
        head that fails execvp: the builder routes through the deploy engine's
        well-known-dirs resolver."""
        import os as _os

        if _os.name == "nt":
            pytest.skip("fallback install dirs are POSIX literals; dead on Windows by design")
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        fake_aws = tmp_path / "aws"
        fake_aws.write_text("#!/bin/sh\n")
        fake_aws.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(tmp_path),))
        monkeypatch.setattr(github_runner, "validate_provider_executable", lambda c: c)
        # Undo this class's bare-name pin: this test exercises the real resolver.
        monkeypatch.setattr(aws, "resolve_aws_bin", engine.resolve_aws_bin)

        argv = aws._build_argv(["sts", "get-caller-identity"], "dev", "")
        assert argv[0] == str(fake_aws)
        assert argv[1:] == ["sts", "get-caller-identity", "--profile", "dev"]


class TestRunAws:
    def test_success_returns_process_output(self, monkeypatch):
        class FakeProc:
            returncode = 0

            def communicate(self, timeout):
                return "out", "err"

        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: FakeProc())

        assert aws.run_aws(["sts", "get-caller-identity"]) == (0, "out", "err")

    def test_the_aws_child_gets_no_python_interpreter_settings(self, monkeypatch):
        """A Python ``aws`` (aws-cli v1) must not import the gateway's packages.

        This chokepoint is also the Polly consent gate's account probe, so an
        inherited ``PYTHONPATH`` breaks consent before any synthesis runs.
        """

        class FakeProc:
            returncode = 0

            def communicate(self, timeout):
                return "out", "err"

        seen: dict = {}

        def fake_popen(*a, **k):
            seen["env"] = k.get("env")
            return FakeProc()

        monkeypatch.setenv("PYTHONPATH", "/bundle/site-packages")
        monkeypatch.setenv("PYTHONHOME", "/bundle")
        monkeypatch.setenv("KC_UNRELATED_SETTING", "kept")
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "popen_limited", fake_popen)

        assert aws.run_aws(["sts", "get-caller-identity"]) == (0, "out", "err")
        env = seen["env"]
        assert "PYTHONPATH" not in env
        assert "PYTHONHOME" not in env
        assert env.get("KC_UNRELATED_SETTING") == "kept"

    def test_spawn_gets_widened_path_for_credential_process(self, monkeypatch, tmp_path):
        """A GUI-launched gateway's minimal PATH must not hide ``credential_process``.

        ``run_aws`` hands the child :func:`aws_spawn_env` for the resolved head, so
        the CLI's own by-name lookups search the AWS bin dirs too.
        """
        from kiro_crew.deploy import engine

        bin_dir = tmp_path / "aws-bin"
        bin_dir.mkdir()
        head = str(bin_dir / "aws")
        monkeypatch.setattr(aws, "resolve_aws_bin", lambda: head)
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(bin_dir),))
        monkeypatch.setattr(engine, "_TRUSTED_AWS_BIN_DIRS", ((str(bin_dir), str(bin_dir)),))
        monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: argv)
        seen: dict = {}

        class FakeProc:
            returncode = 0

            def communicate(self, timeout):
                return "", ""

        def fake_popen(argv, **kwargs):
            seen["argv"] = argv
            seen["env"] = kwargs.get("env")
            return FakeProc()

        monkeypatch.setattr(aws, "popen_limited", fake_popen)

        assert aws.run_aws(["sts", "get-caller-identity"]) == (0, "", "")
        assert seen["argv"][0] == head
        assert seen["env"] is not None
        assert seen["env"]["PATH"].split(os.pathsep) == ["/usr/bin", "/bin", str(bin_dir)]

    def test_spawn_decodes_child_output_as_utf8(self, monkeypatch):
        """The child inherits ``PYTHONUTF8=1`` and writes UTF-8 on every platform.

        A text-mode spawn without ``encoding=`` decodes with the locale's code
        page, which on Windows is the ANSI code page, so a non-ASCII stack name,
        path or localized error would come back as mojibake.
        """
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: argv)
        seen: dict = {}

        class FakeProc:
            returncode = 0

            def communicate(self, timeout):
                return "caf\u00e9", ""

        def fake_popen(argv, **kwargs):
            seen.update(kwargs)
            return FakeProc()

        monkeypatch.setattr(aws, "popen_limited", fake_popen)

        assert aws.run_aws(["sts", "get-caller-identity"]) == (0, "caf\u00e9", "")
        assert seen.get("text") is True
        assert seen.get("encoding") == "utf-8"
        assert seen.get("errors") == "replace"

    def test_aws_cli_missing_returns_127_not_traceback(self, monkeypatch):
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))

        def raise_fnf(*a, **k):
            raise FileNotFoundError("aws not found")

        monkeypatch.setattr(aws, "popen_limited", raise_fnf)
        rc, out, err = aws.run_aws(["sts", "get-caller-identity"])
        assert rc == 127
        assert "aws CLI not found" in err
        # The install guide only: cloud-install.sh is Linux/macOS-only and install.ps1
        # exists only in a source clone.
        assert aws.AWS_CLI_INSTALL_URL in err and "install.ps1" not in err
        assert out == ""

    @pytest.mark.parametrize("posix", [True, False])
    def test_aws_cli_missing_names_a_restart_only_on_windows(self, monkeypatch, posix):
        monkeypatch.setattr(aws, "IS_POSIX", posix)
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))

        def raise_fnf(*a, **k):
            raise FileNotFoundError("aws not found")

        monkeypatch.setattr(aws, "popen_limited", raise_fnf)
        _rc, _out, err = aws.run_aws(["sts", "get-caller-identity"])
        assert ("restart Kiro Crew" in err) is not posix

    def test_env_credentials_hint_when_env_auth(self, monkeypatch):
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
        hint = aws.env_credentials_hint()
        assert "environment variables" in hint
        assert "profile" in hint

    def test_env_credentials_hint_empty_without_env_auth(self, monkeypatch):
        monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
        monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
        assert aws.env_credentials_hint() == ""

    def test_keyboard_interrupt_terminates_child(self, monkeypatch):
        class FakeProc:
            terminated = False
            killed = False

            def communicate(self, timeout):
                raise KeyboardInterrupt

            def poll(self):
                return None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout):
                return 0

            def kill(self):
                self.killed = True

        proc = FakeProc()
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: proc)

        with pytest.raises(KeyboardInterrupt):
            aws.run_aws(["cloudformation", "deploy"])
        assert proc.terminated is True
        assert proc.killed is False


@pytest.mark.parametrize(
    ("answer", "want"),
    [((0, "eu-west-1\n", ""), "eu-west-1"), ((1, "", ""), ""), (aws.CloudActionDenied("x"), "")],
)
def test_configured_region_is_the_profiles_own_setting_or_empty(monkeypatch, answer, want):
    def run_aws(args, profile="", region=""):
        assert (args, profile, region) == (["configure", "get", "region"], "dev", "")
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(aws, "run_aws", run_aws)
    assert aws.configured_region("dev") == want


class TestAccessDeniedParsing:
    def test_is_access_denied_true(self):
        assert aws.is_access_denied("An error occurred (AccessDenied) when calling ...")
        assert aws.is_access_denied("User: arn:... is not authorized to perform: ec2:RunInstances")
        assert aws.is_access_denied("UnauthorizedOperation")

    def test_is_access_denied_false(self):
        assert not aws.is_access_denied("Parameter validation failed: invalid region")
        assert not aws.is_access_denied("")

    def test_map_missing_action_extracts_token(self):
        err = (
            "An error occurred (AccessDenied) when calling the RunInstances operation: "
            "User: arn:aws:iam::123:user/x is not authorized to perform: ec2:RunInstances "
            "on resource: arn:aws:ec2:..."
        )
        assert aws.map_missing_action(err) == "ec2:RunInstances"

    def test_map_missing_action_strips_trailing_punct(self):
        err = "is not authorized to perform: iam:PassRole."
        assert aws.map_missing_action(err) == "iam:PassRole"

    def test_map_missing_action_none_when_not_denied(self):
        assert aws.map_missing_action("some client error") is None

    def test_map_missing_action_none_when_no_marker(self):
        # Denied, but no "to perform:" clause (e.g. UnauthorizedOperation alone).
        assert aws.map_missing_action("UnauthorizedOperation") is None


class TestChecked:
    def test_success_returns_stdout(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, "OK", ""))
        assert (
            aws.checked(["sts", "get-caller-identity"], "dev", action="sts:GetCallerIdentity")
            == "OK"
        )

    def test_failure_raises_with_missing_action(self, monkeypatch):
        err = "is not authorized to perform: ec2:RunInstances on resource ..."
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (255, "", err))
        with pytest.raises(aws.AWSError) as ei:
            aws.checked(["ec2", "run-instances"], "dev", action="ec2:RunInstances")
        assert ei.value.missing_action == "ec2:RunInstances"
        assert "grant `ec2:RunInstances`" in str(ei.value)
        assert ei.value.returncode == 255

    @pytest.mark.parametrize(
        ("denial", "remedy"),
        [
            (" is not authorized to perform: ec2:DescribeVpcs", "grant `ec2:DescribeVpcs`"),
            (" UnauthorizedOperation", "add the missing permission"),
        ],
    )
    def test_failure_leads_with_the_remedy(self, monkeypatch, denial, remedy):
        # The dashboard keeps a launch error's first 400 characters; a long role
        # ARN alone fills them, so a remedy after the raw text never shows there.
        err = "User: arn:aws:sts::123456789012:assumed-role/" + "r" * 400 + denial
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (254, "", err))
        with pytest.raises(aws.AWSError) as ei:
            aws.checked(["ec2", "describe-vpcs"], "dev", action="ec2:DescribeVpcs")
        assert str(ei.value).startswith(
            f"ec2:DescribeVpcs failed: {remedy} (see `kirocrew cloud iam-policy`) and retry — "
        )

    def test_an_explicit_deny_names_the_deny_and_offers_no_grant(self, monkeypatch):
        err = (
            "An error occurred (AccessDeniedException) when calling the CreateInstances "
            "operation: User: arn:aws:sts::000000000000:assumed-role/r/s is not authorized to "
            "perform: lightsail:TagResource on resource: arn:aws:lightsail:us-east-1:"
            "000000000000:Instance/5f0c with an explicit deny in an identity-based policy"
        )
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (254, "", err))
        with pytest.raises(aws.AWSError) as ei:
            aws.checked(
                ["lightsail", "create-instances"], "dev", action="lightsail:CreateInstances"
            )
        assert ei.value.summary == (
            "lightsail:CreateInstances failed: a Deny statement refused `lightsail:TagResource` "
            '(the service: "with an explicit deny in an identity-based policy"); a grant does '
            "not lift it, so find that statement in the policies of this AWS profile's "
            "principal and retry"
        )
        assert "grant `" not in str(ei.value)

    @pytest.mark.parametrize("see_policy", [True, False])
    def test_every_remedy_site_reads_a_deny_the_same_way(self, see_policy):
        deny = "AccessDenied: not authorized to perform: x:Y with an explicit deny in a policy"
        allow = "AccessDenied: not authorized to perform: x:Y because no policy allows it"
        assert aws.grant_remedy("x:Y", deny, see_policy=see_policy).startswith(
            "a Deny statement refused `x:Y`"
        )
        assert aws.grant_remedy("x:Y", allow, see_policy=see_policy).startswith("grant `x:Y`")

    def test_failure_non_auth_has_no_missing_action(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (2, "", "Parameter validation failed"))
        with pytest.raises(aws.AWSError) as ei:
            aws.checked(["ec2", "run-instances"], "dev", action="ec2:RunInstances")
        assert ei.value.missing_action is None
        assert "Parameter validation failed" in str(ei.value)


class TestCheckedJson:
    def test_parses_json(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, json.dumps({"Account": "123"}), ""))
        out = aws.checked_json(
            ["sts", "get-caller-identity"], "dev", action="sts:GetCallerIdentity"
        )
        assert out == {"Account": "123"}

    def test_appends_output_json(self, monkeypatch):
        captured: dict = {}

        def fake_run(args, profile="", region="", *, timeout=aws.DEFAULT_TIMEOUT):
            captured["args"] = args
            return (0, "{}", "")

        monkeypatch.setattr(aws, "run_aws", fake_run)
        aws.checked_json(["ec2", "describe-vpcs"], "dev", action="ec2:DescribeVpcs")
        assert "--output" in captured["args"]
        assert "json" in captured["args"]

    def test_bad_json_raises(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, "not json", ""))
        with pytest.raises(aws.AWSError):
            aws.checked_json(["ec2", "describe-vpcs"], "dev", action="ec2:DescribeVpcs")


_REAL_AGENT_CONFINEMENT = getattr(aws, "_agent_confinement", None)


class TestAgentSessionSignals:
    """``_in_agent_session`` reads every marker Kiro Crew sets on an agent tree,
    not only ``KIROCREW_SESSION_KEY``: a worker on the shared runtime has no
    session key but carries the runtime and launcher markers, the remembered
    sandbox marker, and (on Linux) the agents cgroup. Any one of them must refuse
    a cloud mutation."""

    @pytest.fixture(autouse=True)
    def _no_ambient_signal(self, _floor_monkeypatch):
        monkeypatch = _floor_monkeypatch
        for name in (
            "KIROCREW_SESSION_KEY",
            "KIROCREW_SPAWNED",
            "KIROCREW_RUNTIME_AGENT",
            "KIROCREW_HOST_PID",
            sandbox_launch_mark.SANDBOX_MARKER,
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", False)
        monkeypatch.setattr(kc_sandbox, "agent_confinement_evidence", lambda *a, **k: None)
        # test/conftest.py pins this off for every other test; run the real one here.
        monkeypatch.setattr(aws, "_agent_confinement", _REAL_AGENT_CONFINEMENT, raising=False)
        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: pytest.fail("must not spawn aws"))

    def test_bare_terminal_is_human(self):
        assert aws._in_agent_session() is False
        aws.assert_human_action("iam:CreatePolicyVersion")  # must not raise

    def test_worker_without_session_key_is_refused(self, monkeypatch):
        # The shape seen in a gateway chat worker: no KIROCREW_SESSION_KEY.
        monkeypatch.setenv("KIROCREW_SPAWNED", "1")
        monkeypatch.setenv("KIROCREW_RUNTIME_AGENT", "kirocrew-worker")
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        with pytest.raises(aws.CloudActionDenied):
            aws.assert_human_action("iam:CreatePolicyVersion")
        with pytest.raises(aws.CloudActionDenied):
            aws.run_aws(["iam", "create-policy-version", "--policy-arn", "arn:x"])

    @pytest.mark.parametrize("name", ["KIROCREW_RUNTIME_AGENT", "KIROCREW_HOST_PID"])
    def test_each_spawn_marker_alone_is_refused(self, monkeypatch, name):
        monkeypatch.setenv(name, "1")
        with pytest.raises(aws.CloudActionDenied):
            aws.assert_human_action("ec2:StopInstances")

    def test_spawned_marker_alone_stays_human(self, monkeypatch):
        # An app backend, or a gateway one restarted (Dev Fleet foreground
        # restart), carries only KIROCREW_SPAWNED. The owner's dashboard cloud
        # actions run there, so that marker alone must not refuse them.
        monkeypatch.setenv("KIROCREW_SPAWNED", "1")
        assert aws._in_agent_session() is False
        aws.assert_human_action("ec2:StopInstances")  # must not raise

    def test_sandbox_marker_dropped_by_cli_main_is_remembered(self, monkeypatch):
        # cli.main notes then pops KIROCREW_SANDBOX_ACTIVE before the subcommand.
        monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", True)
        with pytest.raises(aws.CloudActionDenied):
            aws.assert_human_action("cloudformation:DeleteStack")

    def test_confinement_evidence_alone_is_refused(self, monkeypatch):
        # Env scrubbed (``env -u``) but still in the agents cgroup.
        monkeypatch.setattr(
            kc_sandbox, "agent_confinement_evidence", lambda *a, **k: "agents cgroup"
        )
        with pytest.raises(aws.CloudActionDenied):
            aws.assert_human_action("ssm:StartSession")

    def test_a_gateway_started_from_an_agent_session_warns_once(self, monkeypatch, caplog):
        # A restart run from an agent's shell: the child inherits its session key.
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:abc")
        with caplog.at_level(logging.WARNING, logger=aws.logger.name):
            assert aws.warn_if_started_from_agent_session() is True
        warnings = [r for r in caplog.records if r.name == aws.logger.name]
        assert len(warnings) == 1
        assert "Restart the gateway from a normal terminal" in warnings[0].getMessage()

    def test_a_gateway_started_from_a_terminal_does_not_warn(self, caplog):
        with caplog.at_level(logging.WARNING, logger=aws.logger.name):
            assert aws.warn_if_started_from_agent_session() is False
        assert not [r for r in caplog.records if r.name == aws.logger.name]


def test_the_gateway_warns_after_readiness_off_the_loop():
    source = inspect.getsource(service_boot.run)
    warns = "for _warn in (warn_if_running_from_git_checkout, warn_if_started_from_agent_session):"
    assert warns in source
    assert source.index('print(f"KIROCREW_READY:') < source.index(warns)
    assert "asyncio.create_task(asyncio.to_thread(_warn))" in source


class TestChokepointHumanActionGuard:
    """run_aws must refuse non-read-only calls from an agent session
    (KIROCREW_SESSION_KEY set), covering mutations AND token-minting SSM calls
    even when run_aws is imported directly, bypassing the shell denylist."""

    def test_readonly_calls_allowed_under_agent_session(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "sess-1")
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))

        class FakeProc:
            returncode = 0

            def communicate(self, timeout):
                return "out", ""

        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: FakeProc())
        for readonly in (
            ["sts", "get-caller-identity"],
            ["ec2", "describe-instances"],
            ["cloudformation", "list-stacks"],
            ["ssm", "describe-instance-information"],
            ["resourcegroupstaggingapi", "get-resources"],
        ):
            rc, _o, _e = aws.run_aws(readonly)
            assert rc == 0, f"read-only {readonly} should be allowed"

    def test_mutations_and_token_mint_refused_under_agent_session(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "sess-1")
        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: pytest.fail("must not spawn aws"))
        for sensitive in (
            ["cloudformation", "delete-stack", "--stack-name", "kirocrew-x"],
            ["cloudformation", "deploy"],
            ["ec2", "terminate-instances", "--instance-ids", "i-1"],
            ["ec2", "stop-instances", "--instance-ids", "i-1"],
            ["ssm", "send-command", "--instance-ids", "i-1"],  # token mint path
            ["ssm", "start-session", "--target", "i-1"],
            ["s3", "rm", "s3://kirocrew-src-x/y"],
        ):
            with pytest.raises(aws.CloudActionDenied):
                aws.run_aws(sensitive)

    def test_secret_reads_denied_under_agent_session(self, monkeypatch):
        # An EXACT allowlist (not a get-*/list-* prefix) must deny secret-bearing
        # reads even though they start with get-/list-.
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "sess-1")
        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: pytest.fail("must not spawn aws"))
        for secret_read in (
            ["secretsmanager", "get-secret-value", "--secret-id", "x"],
            ["ssm", "get-parameter", "--name", "x", "--with-decryption"],
            ["ssm", "get-command-invocation", "--command-id", "c"],  # returns token output
            ["ssm", "list-command-invocations"],
            ["iam", "list-access-keys"],
        ):
            with pytest.raises(aws.CloudActionDenied):
                aws.run_aws(secret_read)

    def test_all_allowed_without_session_key(self, monkeypatch):
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))

        class FakeProc:
            returncode = 0

            def communicate(self, timeout):
                return "", ""

        monkeypatch.setattr(aws, "popen_limited", lambda *a, **k: FakeProc())
        # A human terminal (no session key) can run a mutation.
        rc, _o, _e = aws.run_aws(["cloudformation", "delete-stack", "--stack-name", "x"])
        assert rc == 0


# A timed-out ``aws`` call returns promptly even while a child of the CLI holds the
# pipes: ``proc.kill()`` stops only the CLI, so the drain is bounded. Real ``run_aws``
# and ``popen_limited``; the stand-ins block on a pipe the test holds, so no sleep
# decides how long anything runs.
_JOIN_BOUND_SECS = 8


def _stand_in_cli(hold_fd, ready_fd=None):
    """Argv for a python stand-in CLI that blocks until ``hold_fd`` reaches end of file.

    With ``ready_fd`` it first forks a helper that inherits the piped stdout and
    stderr, the shape of a process the CLI started that outlives a killed CLI. The
    helper writes one byte to ``ready_fd`` and then blocks on ``hold_fd`` too, holding
    the pipes until the test closes the other end of ``hold_fd``.
    """
    src = "import os\n"
    if ready_fd is not None:
        src += (
            "if os.fork() == 0:\n"
            "    os.write({ready}, b'r')\n"
            "    os.read({hold}, 1)\n"
            "    os._exit(0)\n"
        )
    src += "os.read({hold}, 1)\n"
    return [sys.executable, "-c", src.format(hold=hold_fd, ready=ready_fd)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX reproducer: the stand-in forks")
class TestATimedOutCallReturnsWhileAHelperHoldsThePipes:
    @pytest.fixture(autouse=True)
    def _children_run_in_tmp_path(self, tmp_path, _floor_monkeypatch):
        """Every real child these tests start runs in ``tmp_path``, never in the checkout."""
        real = aws.popen_limited
        _floor_monkeypatch.setattr(aws, "popen_limited", functools.partial(real, cwd=tmp_path))

    def _run_in_thread(self, monkeypatch, args, *, timeout, pass_fds=()):
        monkeypatch.setattr(aws, "assert_chokepoint_allowed", lambda a: None)
        monkeypatch.setattr(aws, "_build_argv", lambda a, p, r: list(a))
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: argv)
        monkeypatch.setattr(aws, "aws_spawn_env", lambda head: dict(os.environ))
        if pass_fds:
            spawn, held = aws.popen_limited, pass_fds

            def _spawn(*a, pass_fds=(), **k):
                # run_aws passes its own descriptors (the launch-refused pipe on Linux,
                # none elsewhere); the stand-in's go with them.
                return spawn(*a, pass_fds=(*pass_fds, *held), **k)

            monkeypatch.setattr(aws, "popen_limited", _spawn)
        captured: dict = {}
        procs: list = []

        def _call():
            captured["value"] = aws.run_aws(args, timeout=timeout, proc_sink=procs.append)

        thread = threading.Thread(target=_call, daemon=True)
        thread.start()
        thread.join(_JOIN_BOUND_SECS)
        return thread, captured, procs

    def test_a_timed_out_call_returns_while_a_helper_holds_the_pipes(self, monkeypatch):
        # The call times out at 2 s and drains for at most 1 s, well inside the join
        # bound, while the helper holds the pipes until `finally` closes `hold_w`.
        monkeypatch.setattr(aws, "_POST_KILL_DRAIN_SECS", 1, raising=False)
        hold_r, hold_w = os.pipe()
        ready_r, ready_w = os.pipe()
        thread = None
        try:
            args = _stand_in_cli(hold_r, ready_w)
            thread, captured, procs = self._run_in_thread(
                monkeypatch, args, timeout=2, pass_fds=(hold_r, ready_w)
            )
            up, _, _ = select.select([ready_r], [], [], _JOIN_BOUND_SECS)
            assert up and os.read(ready_r, 1) == b"r", "the helper never started"
            assert not thread.is_alive(), (
                "run_aws stayed blocked past its 2s timeout and its drain bound: "
                "a helper still held the pipes"
            )
            rc, out, err = captured["value"]
            assert (rc, out) == (124, "")
            assert "timed out after 2s" in err
            assert procs[0].stdout.closed and procs[0].stderr.closed, "our read ends stayed open"
        finally:
            os.close(hold_w)  # end of file: the helper exits, and on main the call returns
            if thread is not None:
                thread.join(_JOIN_BOUND_SECS)
            for fd in (hold_r, ready_r, ready_w):
                os.close(fd)

    def test_timed_out_call_with_no_helper_returns_124(self, monkeypatch):
        hold_r, hold_w = os.pipe()
        thread = None
        try:
            args = _stand_in_cli(hold_r)
            thread, captured, _procs = self._run_in_thread(
                monkeypatch, args, timeout=1, pass_fds=(hold_r,)
            )
            assert not thread.is_alive()
            rc, _out, err = captured["value"]
            assert rc == 124
            assert "timed out after 1s" in err
        finally:
            os.close(hold_w)
            if thread is not None:
                thread.join(_JOIN_BOUND_SECS)
            os.close(hold_r)

    def test_call_that_finishes_in_time_is_unchanged(self, monkeypatch):
        args = [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('ok'); sys.stderr.write('e')",
        ]
        thread, captured, _procs = self._run_in_thread(monkeypatch, args, timeout=30)
        thread.join(_JOIN_BOUND_SECS)
        assert not thread.is_alive()
        assert captured["value"] == (0, "ok", "e")

    def test_utf8_output_decodes_and_a_bad_byte_degrades(self, monkeypatch):
        # A real child writes UTF-8 plus one byte that is not valid UTF-8. The
        # call returns the text with U+FFFD in that one spot instead of raising
        # UnicodeDecodeError out of communicate().
        args = [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'caf\\xc3\\xa9 \\xff');"
            " sys.stderr.buffer.write(b'\\xe2\\x9c\\x93')",
        ]
        thread, captured, _procs = self._run_in_thread(monkeypatch, args, timeout=30)
        assert not thread.is_alive()
        assert captured["value"] == (0, "caf\u00e9 \ufffd", "\u2713")

    def test_the_cli_runs_in_tmp_path_not_in_the_checkout(self, tmp_path, monkeypatch):
        args = [sys.executable, "-c", "import os, sys; sys.stdout.write(os.getcwd())"]
        thread, captured, _procs = self._run_in_thread(monkeypatch, args, timeout=30)
        assert not thread.is_alive()
        rc, out, _err = captured["value"]
        assert rc == 0
        ran_in = os.path.realpath(out)
        assert ran_in == os.path.realpath(tmp_path), f"the CLI ran in {out}, not in {tmp_path}"


def _can_signal_through_a_pidfd():
    """Whether this host opens a pidfd and signals through it: a sandbox may refuse either.

    Through the product's own calls, which need no pidfd support in the interpreter.
    """
    if not _process_group_supervisor.can_reap():
        return False
    fd = _process_group_supervisor._pidfd_open(os.getpid())
    try:
        _process_group_supervisor._pidfd_send_signal(fd, 0)
    except (AttributeError, OSError):
        return False
    finally:
        os.close(fd)
    return True


# Each case ends its own shell, so they cannot share one; the group starts one at a time.
@pytest.mark.xdist_group("cloud_aws_timed_out_launcher")
@pytest.mark.skipif(not _can_signal_through_a_pidfd(), reason="ending the CLI needs Linux pidfds")
@pytest.mark.parametrize(
    ("launcher", "behind", "found"),
    [
        ("launcher", 0, [1]),
        ("launcher", 1, [0, 1]),
        ("launcher", 2, [0, 0]),
        (None, 1, []),  # the call is the CLI itself: killed at once, with no look
    ],
)
def test_no_cli_outlives_a_timed_out_call(monkeypatch, tmp_path, launcher, behind, found):
    # A shell in the launcher's place forks the CLI and only waits for it. It may fork once
    # `behind` looks are over; behind the second one it has to stand still.
    script = "read x <go; (echo >up; read x <hold) >/dev/null 2>&1 & wait"
    look, members = engine.pinned_descendants, platform_compat.linux_session_members
    fds, looks, procs, told = {}, [], [], []

    def _may_fork(pid):
        if len(looks) == behind:
            if behind == 2:  # a stop still on its way would let it fork
                wait_until(lambda: platform_compat.read_proc_stat(pid).state == "T")
            os.write(fds["go"], b"\n")
            if behind < 2:
                assert select.select([fds["up"]], [], [], FALLBACK_TIMEOUT_SECS)[0], "no CLI"
            told.append(pid)  # checked below: the call swallows what a look raises

    def _spawn(argv, **k):  # in a session of its own, so its members are what still runs
        with unblocked_signals():
            procs.append(subprocess.Popen(argv, cwd=tmp_path, start_new_session=True, **k))
        _may_fork(procs[0].pid)
        return procs[0]

    def _look(pid):
        looks.append(look(pid))
        _may_fork(pid)
        return looks[-1]

    monkeypatch.setattr(aws, "assert_chokepoint_allowed", lambda a: None)
    monkeypatch.setattr(aws, "_build_argv", lambda a, p, r: ["/bin/sh", "-c", *a])
    monkeypatch.setattr(aws, "wrap_argv", lambda a, mode: (a, launcher and str(tmp_path / "l")))
    monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(aws, "aws_spawn_env", lambda head: dict(os.environ))
    monkeypatch.setattr(aws, "popen_limited", _spawn)
    monkeypatch.setattr(engine, "pinned_descendants", _look)
    try:
        for name in ("go", "up", "hold"):
            os.mkfifo(tmp_path / name)
            fds[name] = os.open(tmp_path / name, os.O_RDWR)
        rc, _out, _err = aws.run_aws([script], timeout=0)
        # A SIGKILL is sent before its target is gone; a CLI left behind never ends by itself.
        wait_until(lambda: members(procs[0].pid) == {})
        assert (rc, [len(tree) for tree in looks]) == (124, found)
        assert len(told) == (1 if launcher else 0), "the fork was not set up as this case needs"
    finally:
        for proc in procs:
            if members(proc.pid):  # while it has one, the group's id is not reused
                with contextlib.suppress(OSError):
                    platform_compat.kill_process_group(proc.pid, signal.SIGKILL)
            if proc.returncode is None:
                proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
            wait_until(lambda: not members(procs[0].pid))
        for fd in fds.values():
            os.close(fd)


@pytest.mark.xdist_group("cloud_aws_timed_out_launcher")
@pytest.mark.skipif(not _can_signal_through_a_pidfd(), reason="ending the CLI needs Linux pidfds")
def test_no_cli_outlives_a_timed_out_deploy_call(monkeypatch, tmp_path):
    # The deploy call's twin of the case above: a shell in the launcher's place has forked
    # the CLI before the timeout, and only waits for it.
    script = "(echo >up; read x <hold) >/dev/null 2>&1 & wait"
    members = platform_compat.linux_session_members
    fds, procs = {}, []
    real_popen = subprocess.Popen

    class _Spawn(real_popen):  # in a session of its own, so its members are what still runs
        def __init__(self, argv, **k):
            if script not in argv:  # another thread's spawn: left as it is
                super().__init__(argv, **k)
                return
            with unblocked_signals():
                super().__init__(argv, cwd=tmp_path, start_new_session=True, **k)
            procs.append(self)
            assert select.select([fds["up"]], [], [], FALLBACK_TIMEOUT_SECS)[0], "no CLI"

    monkeypatch.setattr(engine, "_aws", lambda a, p: ["/bin/sh", "-c", *a])
    monkeypatch.setattr(engine, "wrap_argv", lambda a, **k: (a, str(tmp_path / "l")))
    monkeypatch.setattr(engine, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(engine, "aws_spawn_env", lambda head: dict(os.environ))
    try:
        for name in ("up", "hold"):
            os.mkfifo(tmp_path / name)
            fds[name] = os.open(tmp_path / name, os.O_RDWR)
        monkeypatch.setattr(subprocess, "Popen", _Spawn)
        with pytest.raises(subprocess.TimeoutExpired):
            engine.run_aws([script], "", timeout=0)
        monkeypatch.setattr(subprocess, "Popen", real_popen)
        assert len(procs) == 1
        # A SIGKILL is sent before its target is gone; a CLI left behind never ends by itself.
        wait_until(lambda: members(procs[0].pid) == {}, describe=lambda: "the CLI still runs")
    finally:
        monkeypatch.setattr(subprocess, "Popen", real_popen)
        for proc in procs:
            if members(proc.pid):  # while it has one, the group's id is not reused
                with contextlib.suppress(OSError):
                    platform_compat.kill_process_group(proc.pid, signal.SIGKILL)
            if proc.returncode is None:
                proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
            wait_until(lambda: not members(procs[0].pid))
        for fd in fds.values():
            os.close(fd)


@pytest.mark.parametrize(
    ("linux", "launcher", "ends_the_tree"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_only_a_linux_launcher_call_ends_the_tree(
    monkeypatch, tmp_path, linux, launcher, ends_the_tree
):
    seen = []

    def _run_limited(argv, **kwargs):
        seen.append(kwargs.get("end_on_timeout"))
        return subprocess.CompletedProcess(argv, 0, "", "")

    cleanup = str(tmp_path / "launcher") if launcher else ""
    monkeypatch.setattr(engine, "IS_LINUX", linux)
    monkeypatch.setattr(engine, "_aws", lambda a, p: ["aws", *a])
    monkeypatch.setattr(engine, "wrap_argv", lambda a, **k: (a, cleanup))
    monkeypatch.setattr(engine, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(engine, "aws_spawn_command", lambda argv: argv)
    monkeypatch.setattr(engine, "aws_spawn_env", lambda head: {})
    monkeypatch.setattr(engine, "launch_refused_pipe", lambda env, path: (None, ()))
    monkeypatch.setattr(engine, "run_limited", _run_limited)
    # The stubbed run returns at once, so the timeout only has to be passed.
    result = engine.run_aws(["sts", "get-caller-identity"], "", timeout=FALLBACK_TIMEOUT_SECS)
    assert result == (0, "", "")
    assert seen == [engine.end_timed_out_aws if ends_the_tree else None]


@pytest.mark.parametrize(
    ("polls", "looks", "stats", "did"),
    [
        ([], [], "", "look kill"),  # the look fails
        ([0], [[]], "", "look kill"),  # collected before the stop
        ([None, 0], [[], ["cli"]], "T", "look STOP read look CONT kill"),  # a stranger's child
        (
            [None, None],
            [[], ["cli", "helper"]],
            "SRT",
            "look STOP read read read look CONT end helper cli kill",
        ),
        ([None], [[], []], "Z", "look STOP read look kill"),
        ([None], [[], []], "-", "look STOP read look kill"),  # unreadable
        ([None], [[], []], "S" * 20, f"look STOP {'read ' * 20}look kill"),  # never stands
    ],
)
def test_the_order_of_the_stop_the_looks_and_the_kill(monkeypatch, polls, looks, stats, did):
    done = []

    def _in_turn(name, answers):
        return lambda pid, left=iter(answers): done.append(name) or next(left)

    def _signal(pid, start_id, sig):
        assert (pid, start_id) == (UNALLOCATABLE_PID, "start")
        return done.append(sig) is None

    stats = [None if s == "-" else platform_compat.ProcStat(state=s) for s in stats]
    # Every process call is replaced, so this runs on Windows too, which has neither signal.
    monkeypatch.setattr(engine, "IS_LINUX", True)
    monkeypatch.setattr(engine, "signal", types.SimpleNamespace(SIGSTOP="STOP", SIGCONT="CONT"))
    monkeypatch.setattr(engine, "get_process_start_id", lambda pid: "start")
    monkeypatch.setattr(engine, "pinned_descendants", _in_turn("look", looks))
    monkeypatch.setattr(engine, "read_proc_stat", _in_turn("read", stats))
    monkeypatch.setattr(engine, "signal_pid_pinned", _signal)
    monkeypatch.setattr(engine, "terminate_pids_pinned", lambda t: done.extend(["end", *t]))
    proc = types.SimpleNamespace(pid=UNALLOCATABLE_PID, kill=lambda: done.append("kill"))
    proc.poll = functools.partial(next, iter(polls))
    engine.end_timed_out_aws(proc)
    assert " ".join(done) == did
    monkeypatch.setattr(engine, "IS_LINUX", False)  # elsewhere the launcher alone ends
    engine.end_timed_out_aws(proc)
    assert " ".join(done) == f"{did} kill"


#: A stand-in ``credential_process`` helper: it writes its pid, then runs until the stop
#: file appears, at most twice the test's wait for its end, so it outlives that wait.
_HELPER_SRC = (
    "import os,sys,time\n"
    "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
    f"end = time.monotonic() + {2 * FALLBACK_TIMEOUT_SECS}\n"
    "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
)

#: A stand-in CLI: it starts the helper on its own piped stdout and stderr, as the CLI
#: hands them to a ``credential_process``, then runs until the same stop file appears.
_CLI_SRC = (
    "import os,subprocess,sys,time\n"
    "subprocess.Popen([sys.executable] + sys.argv[1:], stdout=sys.stdout, stderr=sys.stderr)\n"
    f"end = time.monotonic() + {2 * FALLBACK_TIMEOUT_SECS}\n"
    "while not os.path.exists(sys.argv[3]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
)


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="Windows process tree")
class TestATimedOutCallEndsTheHelperTheCliStarted:
    def test_the_helper_holding_the_pipes_ends_with_the_cli(self, tmp_path, monkeypatch, request):
        helper = tmp_path / "helper.py"
        helper.write_text(_HELPER_SRC, encoding="utf-8")
        pidfile = tmp_path / "helper.pid"
        stop = tmp_path / "helper.stop"

        def _cleanup() -> None:
            # The stop file ends whatever the call left running; no pid is signalled.
            stop.write_text("", encoding="utf-8")
            with contextlib.suppress(OSError, ValueError, AssertionError):
                left = int(pidfile.read_text(encoding="utf-8").strip())
                wait_until(lambda: not platform_compat.pid_exists(left))

        request.addfinalizer(_cleanup)
        monkeypatch.setattr(aws, "assert_chokepoint_allowed", lambda a: None)
        monkeypatch.setattr(aws, "_build_argv", lambda a, p, r: list(a))
        monkeypatch.setattr(aws, "wrap_argv", lambda argv, mode: (argv, ""))
        monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: argv)
        monkeypatch.setattr(aws, "aws_spawn_env", lambda head: dict(os.environ))
        spawn = aws.popen_limited
        monkeypatch.setattr(aws, "popen_limited", functools.partial(spawn, cwd=tmp_path))
        # The base interpreter, not the venv redirector's extra pid, so the spawned
        # process is the stand-in CLI itself, as it is ``aws.exe``.
        python = getattr(sys, "_base_executable", sys.executable)
        args = [python, "-c", _CLI_SRC, str(helper), str(pidfile), str(stop)]
        procs: list = []

        def _sink(proc) -> None:
            # ``run_aws`` hands over the live CLI before it waits on it, so the timeout
            # under test starts only once the helper holds the pipes.
            procs.append(proc)
            wait_until(
                lambda: pidfile.read_text(encoding="utf-8").strip(),
                ignoring=(FileNotFoundError, PermissionError),
                describe=lambda: f"{pidfile} was never written",
            )

        rc, out, err = aws.run_aws(
            args, timeout=2, proc_sink=_sink  # flake-ok: the timeout under test
        )

        assert (rc, out) == (124, "")
        assert "timed out after 2s" in err
        assert len(procs) == 1
        helper_pid = int(pidfile.read_text(encoding="utf-8").strip())
        wait_until(
            lambda: not platform_compat.pid_exists(helper_pid),
            timeout=FALLBACK_TIMEOUT_SECS,
            describe=lambda: "the helper the timed-out CLI started is still running",
        )


def test_a_lightsail_denial_points_to_the_lightsail_lanes_policy() -> None:
    from kiro_crew.cloud import aws as aws_mod

    lane = "kirocrew cloud iam-policy --lane aws_lightsail"
    assert "--lane" not in aws_mod.grant_remedy("ssm:CreateActivation", "denied")
    with aws_mod.lane_policy(lane):
        # Any denied action of a Lightsail launch, its SSM activation included.
        assert lane in aws_mod.grant_remedy("ssm:CreateActivation", "denied")
        assert aws_mod.policy_command() == lane
    assert aws_mod.policy_command() == "kirocrew cloud iam-policy"
