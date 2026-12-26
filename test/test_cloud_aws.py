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
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from spawn_test_helpers import set_child_subreaper, unblocked_signals

from kiro_crew import platform_compat, platform_compat_env, platform_compat_kill
from kiro_crew import sandbox as kc_sandbox
from kiro_crew import sandbox_launch_mark
from kiro_crew.cloud import aws, wizard
from kiro_crew.deploy import engine
from kiro_crew.pod.detached import _can_signal_by_pidfd
from kiro_crew.slack.gateway_runtime import service_boot
from kiro_crew.testing.clock import ManualClock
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
        monkeypatch.setattr(aws, "end_aws_tree", lambda p: p.terminate())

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


# A timed-out ``aws`` call returns promptly even while a process that left the CLI's
# tree holds the pipes: ending the tree does not reach it, so the drain is bounded. Real
# ``run_aws`` and ``popen_limited``; the stand-ins block on a pipe the test holds, so no
# sleep decides how long anything runs.
_JOIN_BOUND_SECS = 8


def _stand_in_cli(hold_fd, ready_fd=None):
    """Argv for a python stand-in CLI that blocks until ``hold_fd`` reaches end of file.

    With ``ready_fd`` it first forks a helper that inherits the piped stdout and
    stderr, whose parent has exited and whose environment is empty, so nothing links it
    to the call. The helper writes its pid to ``ready_fd`` and then blocks on ``hold_fd``
    too, holding the pipes until the test closes the other end of ``hold_fd``. The CLI
    writes ``+`` there once the helper's parent has exited.
    """
    # The runner may ignore SIGTERM, and a child inherits that.
    src = "import os, signal\nsignal.signal(signal.SIGTERM, signal.SIG_DFL)\n"
    if ready_fd is not None:
        src += (
            "if os.fork() == 0:\n"
            "    if os.fork() == 0:\n"
            "        helper = 'echo $$ >/dev/fd/{ready}; read x </dev/fd/{hold}'\n"
            "        os.execve('/bin/sh', ['sh', '-c', helper], {{}})\n"
            "    os._exit(0)\n"
            "os.wait()\n"
            "os.write({ready}, b'+')\n"
        )
    src += "os.read({hold}, 1)\n"
    return [sys.executable, "-c", src.format(hold=hold_fd, ready=ready_fd)]


@pytest.fixture
def adopts_orphans():
    """On Linux this process adopts the orphans a test leaves; the test collects them by pid."""
    if sys.platform == "linux":
        set_child_subreaper(True)
    yield
    if sys.platform == "linux":
        set_child_subreaper(False)


def _collect(pid: int) -> None:
    """Return once *pid* has ended and been reaped: here if this process adopted it."""

    def _reaped() -> bool:
        try:
            return os.waitpid(pid, os.WNOHANG)[0] == pid
        except ChildProcessError:  # not ours yet, or its own parent reaped it
            return not platform_compat.pid_exists(pid)

    wait_until(_reaped, timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX reproducer: the stand-in forks")
class TestATimedOutCallReturnsWhileAHelperHoldsThePipes:
    @pytest.fixture(autouse=True)
    def _children_run_in_tmp_path(self, tmp_path, _floor_monkeypatch):
        """Every real child these tests start runs in ``tmp_path``, never in the checkout."""
        real = aws.popen_limited
        _floor_monkeypatch.setattr(aws, "popen_limited", functools.partial(real, cwd=tmp_path))

    def _run_in_thread(self, monkeypatch, args, *, timeout, pass_fds=(), ready_fd=None):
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
        waiting = threading.Event()

        def _sink(proc):
            # Runs before the call's timeout starts: the helper is up and orphaned by then.
            procs.append(proc)
            said = b""
            while ready_fd is not None and not (b"\n" in said and b"+" in said):
                if not select.select([ready_fd], [], [], FALLBACK_TIMEOUT_SECS)[0]:
                    break
                said += os.read(ready_fd, 32)
            captured["ready"] = said
            waiting.set()

        def _call():
            captured["value"] = aws.run_aws(args, timeout=timeout, proc_sink=_sink)

        thread = threading.Thread(target=_call, daemon=True)
        thread.start()
        waiting.wait(FALLBACK_TIMEOUT_SECS)
        thread.join(_JOIN_BOUND_SECS)
        return thread, captured, procs

    def test_a_timed_out_call_returns_while_a_helper_holds_the_pipes(
        self, monkeypatch, adopts_orphans
    ):
        # The call times out at 2 s and drains for at most 1 s, well inside the join
        # bound, while the helper holds the pipes until `finally` closes `hold_w`.
        monkeypatch.setattr(aws, "_POST_KILL_DRAIN_SECS", 1, raising=False)
        hold_r, hold_w = os.pipe()
        ready_r, ready_w = os.pipe()
        thread = helper = None
        try:
            args = _stand_in_cli(hold_r, ready_w)
            thread, captured, procs = self._run_in_thread(
                monkeypatch, args, timeout=2, pass_fds=(hold_r, ready_w), ready_fd=ready_r
            )
            assert b"+" in captured["ready"], "the helper's parent never exited"
            helper = int(captured["ready"].replace(b"+", b""))
            assert not thread.is_alive(), (
                "run_aws stayed blocked past its 2s timeout and its drain bound: "
                "a helper still held the pipes"
            )
            rc, out, err = captured["value"]
            assert (rc, out) == (124, "")
            assert "timed out after 2s" in err
            assert procs[0].stdout.closed and procs[0].stderr.closed, "our read ends stayed open"
            assert platform_compat.pid_exists(helper), "the helper no longer held the pipes"
        finally:
            os.close(hold_w)  # end of file: the helper exits, and on main the call returns
            if thread is not None:
                thread.join(_JOIN_BOUND_SECS)
            for fd in (hold_r, ready_r, ready_w):
                os.close(fd)
            if helper is not None:
                _collect(helper)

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


#: The Linux sandbox launcher's shape: fork the CLI and wait for it. The stand-in CLI says
#: it is up on one pipe and blocks on another. A shell, not Python: every case ends its
#: own child, so none can be shared, and a shell has no interpreter to cold-start. The CLI
#: ignores SIGINT, as a shell's background job does, and the signal ``CLI_IGNORES`` names.
#: The launcher tells the CLI's pid on the first pipe.
_LAUNCHER_SRC = (
    "(trap '' INT ${{CLI_IGNORES:-INT}}; printf r >/dev/fd/{alive}; read x </dev/fd/{hold}) &"
    " echo $! >/dev/fd/{alive}; wait"
)


#: macOS hides the environment of its own ``/bin/sh``, so the stand-in's mark is unreadable.
_LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc/<pid>/environ")


def _interrupt_launcher(proc) -> None:
    """End the launcher as a terminal's Ctrl+C does; the CLI ignores it and is orphaned."""
    proc.send_signal(signal.SIGINT)
    assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == -signal.SIGINT


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher forks")
class TestAStoppedCallEndsTheCliUnderTheLauncher:
    """No path that stops an ``aws`` call leaves the CLI the launcher forked running."""

    @pytest.fixture
    def cli_ended(self, tmp_path, monkeypatch, adopts_orphans):
        """Route both chokepoints to the stand-in; the value says whether the CLI ended."""
        hold_r, hold_w = os.pipe()
        alive_r, alive_w = os.pipe()
        argv = ["/bin/sh", "-c", _LAUNCHER_SRC.format(alive=alive_w, hold=hold_r)]
        started: list = []
        collectors: list = []

        def _spawn(_argv, *, pass_fds=(), **kw):
            fds = (*pass_fds, hold_r, alive_w)
            with unblocked_signals():
                proc = subprocess.Popen(argv, cwd=tmp_path, pass_fds=fds, **kw)
            started.append(proc)
            os.close(alive_w)  # the stand-ins hold the only write ends now
            said = b""  # the CLI's "r" and the launcher's line, in either order
            while not (b"r" in said and b"\n" in said):
                up, _, _ = select.select([alive_r], [], [], FALLBACK_TIMEOUT_SECS)
                more = os.read(alive_r, 32) if up else b""
                assert more, "the stand-in CLI never started"
                said += more
            # At once, not in the teardown: the stop reads an unreaped child as alive.
            cli = int(said.replace(b"r", b""))
            collectors.append(threading.Thread(target=_collect, args=(cli,), daemon=True))
            collectors[-1].start()
            return proc

        for module in (aws, engine):
            monkeypatch.setattr(module, "resolve_aws_bin", lambda: "aws")
            monkeypatch.setattr(module, "wrap_argv", lambda argv, **kw: (argv, None))
            monkeypatch.setattr(module, "cgroup_scope_argv", lambda argv: argv)
            monkeypatch.setattr(module, "popen_limited", _spawn)
        monkeypatch.setattr(aws, "assert_chokepoint_allowed", lambda a: None)

        def _ended() -> bool:
            # End of file: every process of the call has exited. Nothing else is written.
            up, _, _ = select.select([alive_r], [], [], FALLBACK_TIMEOUT_SECS)
            return bool(up) and os.read(alive_r, 1) == b""

        try:
            yield _ended
        finally:
            os.close(hold_w)  # whatever is still running reads end of file and exits
            for collector in collectors:
                collector.join(FALLBACK_TIMEOUT_SECS)
            for proc in started:
                proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
            os.close(hold_r)
            os.close(alive_r)

    def test_a_timed_out_cloud_call(self, cli_ended):
        args = ["sts", "get-caller-identity"]
        rc, out, err = aws.run_aws(args, timeout=1)  # flake-ok: the timeout under test
        assert (rc, out) == (124, "")
        assert err == "aws call timed out after 1s: sts get-caller-identity"
        assert cli_ended()

    def test_a_timed_out_deploy_call(self, cli_ended):
        with pytest.raises(subprocess.TimeoutExpired):
            engine.run_aws(["sts"], "", timeout=1)  # flake-ok: the timeout under test
        assert cli_ended()

    @pytest.mark.parametrize("launcher_gone", [False, pytest.param(True, marks=_LINUX_ONLY)])
    @pytest.mark.parametrize("in_spawn", [True, False])
    @pytest.mark.parametrize("module", [aws, engine])
    def test_an_interrupted_call(self, cli_ended, monkeypatch, module, in_spawn, launcher_gone):
        spawn = module.popen_limited

        def _spawn(*args, **kw):
            proc = spawn(*args, **kw)
            if launcher_gone:
                _interrupt_launcher(proc)
            if in_spawn:  # the child runs, and the caller has no handle yet
                signal.raise_signal(signal.SIGINT)
            monkeypatch.setattr(proc, "communicate", _interrupt)
            return proc

        def _interrupt(timeout):
            assert not in_spawn, "the held interrupt was not delivered"
            raise KeyboardInterrupt

        monkeypatch.setattr(module, "popen_limited", _spawn)
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            with pytest.raises(KeyboardInterrupt), unblocked_signals():
                module.run_aws(["sts", "get-caller-identity"], "")
            assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
        finally:
            signal.signal(signal.SIGINT, previous)
        assert cli_ended()

    @pytest.mark.parametrize("module", [aws, engine])
    def test_a_ctrl_c_while_a_timed_out_call_is_stopped(self, cli_ended, monkeypatch, module):
        monkeypatch.setenv("CLI_IGNORES", "TERM")  # so the stop waits its grace out

        class _Clock(ManualClock):
            def sleep(self, seconds):
                super().sleep(seconds)
                if len(self.sleeps) == 1:
                    signal.raise_signal(signal.SIGINT)

        clock = _Clock()
        clock.install(monkeypatch, platform_compat_kill)
        spawn = module.popen_limited

        def _spawn(*args, **kw):
            proc = spawn(*args, **kw)
            expired = subprocess.TimeoutExpired("aws", 1)
            monkeypatch.setattr(proc, "communicate", Mock(side_effect=expired))
            return proc

        monkeypatch.setattr(module, "popen_limited", _spawn)
        stop = Mock(side_effect=module.end_aws_tree)
        monkeypatch.setattr(module, "end_aws_tree", stop)
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            with pytest.raises(KeyboardInterrupt), unblocked_signals():
                module.run_aws(["sts", "get-caller-identity"], "")
        finally:
            signal.signal(signal.SIGINT, previous)
        assert clock.sleeps, "the interrupt was never raised"
        assert stop.call_count == 1, "the Ctrl+C started the stop over"
        assert cli_ended()

    @pytest.mark.parametrize("launcher_gone", [False, pytest.param(True, marks=_LINUX_ONLY)])
    def test_a_deploy_the_wizard_stops(self, cli_ended, launcher_gone):
        env = dict(os.environ)
        mark = engine.mark_aws_call(env)
        proc = aws.popen_limited([], env=env)
        engine.remember_aws_call(proc, mark)
        if launcher_gone:
            _interrupt_launcher(proc)
        wizard._terminate_deploy(proc)
        assert cli_ended()

    @_LINUX_ONLY
    def test_a_child_whose_mark_cannot_be_read_is_found_while_the_launcher_is_paused(
        self, cli_ended, monkeypatch
    ):
        states: list = []
        read = platform_compat_env.pinned_descendants

        def _read(pid):
            with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
                states.append(stat.read().rpartition(")")[2].split()[0])
            return read(pid)

        monkeypatch.setattr(platform_compat_env, "pinned_descendants", _read)
        # The one second the pause may take lasts FALLBACK_TIMEOUT_SECS here.
        slow = SimpleNamespace(
            monotonic=lambda: time.monotonic() / FALLBACK_TIMEOUT_SECS, sleep=time.sleep
        )
        monkeypatch.setattr(platform_compat_env, "time", slow)
        # The later read comes too late, and a child still setting up hides its environment.
        monkeypatch.setattr(platform_compat, "pinned_descendants", lambda pid: [])
        monkeypatch.setattr(engine, "processes_with_env", lambda name, value: [])
        proc = aws.popen_limited([])
        if not _can_signal_by_pidfd():
            pytest.skip("this host cannot signal through a pidfd")
        assert platform_compat_env.terminate_paused(proc.pid, "another process") == []
        assert states == [], "a process that took the launcher's pid was walked"
        engine.remember_aws_call(proc, "mark")
        engine.end_aws_tree(proc)
        assert states == ["T"], "the launcher could still fork"
        assert proc.returncode == -signal.SIGTERM
        assert cli_ended()

    @_LINUX_ONLY
    def test_a_process_the_first_look_missed(self, cli_ended, monkeypatch):
        looks: list = []

        def _look(name, value):
            looks.append(platform_compat_env.processes_with_env(name, value))
            return looks[-1] if len(looks) > 1 else []  # as if started just after it

        monkeypatch.setattr(engine, "processes_with_env", _look)
        env = dict(os.environ)
        mark = engine.mark_aws_call(env)
        proc = aws.popen_limited([], env=env)
        engine.remember_aws_call(proc, mark)
        _interrupt_launcher(proc)
        engine.end_aws_tree(proc)
        assert cli_ended()
        assert looks[1], "the second look did not find it"


def test_windows_ends_the_tree_and_keeps_what_the_call_wrote(monkeypatch):
    ended: list = []
    monkeypatch.setattr(engine, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "kill_popen_tree", lambda proc, start_id: ended.append(proc))
    answers = [subprocess.TimeoutExpired("aws", 1), ("out", "err")]
    proc = SimpleNamespace(communicate=Mock(side_effect=answers))
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        engine.finish_aws_call(1, {}, lambda: proc)
    assert ended == [proc]
    assert (caught.value.stdout, caught.value.stderr) == ("out", "err")


@pytest.mark.parametrize(
    ("answer", "fell_back"),
    [
        ({"return_value": True}, False),
        ({"return_value": False}, True),
        ({"side_effect": OSError("no drain")}, True),
    ],
)
def test_windows_pins_the_tree_of_a_cli_that_has_exited(monkeypatch, answer, fell_back):
    pinned = Mock(**answer)
    for module in (engine, platform_compat):
        monkeypatch.setattr(module, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "get_process_start_id", lambda pid: f"start-of-{pid}")
    monkeypatch.setattr(platform_compat, "kill_process_tree_pinned", pinned)
    waited = Mock(side_effect=KeyboardInterrupt)
    pid = UNALLOCATABLE_PID
    proc = SimpleNamespace(pid=pid, returncode=1, communicate=waited, kill=Mock())
    with pytest.raises(KeyboardInterrupt):
        engine.finish_aws_call(1, {}, lambda: proc)
    pinned.assert_called_once_with(pid, f"start-of-{pid}")
    assert proc.kill.called is fell_back, "the plain stop's last step"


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
