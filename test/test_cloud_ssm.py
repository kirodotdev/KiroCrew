"""Unit tests for SSM primitives (cloud/ssm.py)."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.cloud import aws, ssm
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: How long a killed tree's descendant may take to leave the process table.
#: Well under the 30 s the stand-in descendants sleep, so a test that waited on
#: a descendant's natural exit instead of the kill fails.
_DESCENDANT_KILL_SECS = 5.0

#: The ownership fix ``_plugin_ownership_remedy`` offers for AWS's own tree.
_PKG_TREE_REMEDY = "sudo chown -R root:wheel /usr/local/sessionmanagerplugin"


#: The gateway's uid in :func:`_owned_by_another_account`, and the other account's.
_GATEWAY_UID = 1000
_OTHER_UID = 1501


def _owned_by_another_account(monkeypatch, *trees: Path) -> None:
    """The gateway runs as :data:`_GATEWAY_UID` and owns every file and folder, except
    each of *trees* and all in it, which :data:`_OTHER_UID` owns (``os.stat`` says so)."""
    real_stat = os.stat
    roots = [os.path.realpath(tree) for tree in trees]

    def _stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if isinstance(path, int) or kwargs.get("dir_fd") is not None:
            return st
        text = os.fspath(path)
        seen = os.path.realpath(text) if kwargs.get("follow_symlinks", True) else text
        inside = any(os.path.commonpath([root, os.path.abspath(seen)]) == root for root in roots)
        fields = list(st)
        fields[4] = _OTHER_UID if inside else _GATEWAY_UID
        return os.stat_result(fields)

    monkeypatch.setattr(os, "stat", _stat)
    monkeypatch.setattr(os, "geteuid", lambda: _GATEWAY_UID)


def _pkg_tree_refusal() -> ssm.PluginRefusal:
    """A plugin refused inside AWS's install tree, with its known ownership fix."""
    return ssm.PluginRefusal(
        path="/usr/local/sessionmanagerplugin/bin/session-manager-plugin",
        reason="executable is owned by another user (uid 1501)",
        remedy_command=_PKG_TREE_REMEDY,
        code="other_owner",
    )


class TestArgvBuilders:
    @pytest.fixture(autouse=True)
    def _bare_resolver(self, monkeypatch):
        """Pin the shared resolver to the bare name so argv-shape assertions
        stay deterministic across hosts (with/without an installed CLI)."""
        monkeypatch.setattr(ssm, "resolve_aws_bin", lambda: "aws")

    def test_port_forward_argv(self):
        argv = ssm.build_port_forward_argv("i-0abc", 5476, 5599, "dev", "us-east-1")
        assert argv[:3] == ["aws", "ssm", "start-session"]
        assert "--target" in argv and "i-0abc" in argv
        assert "AWS-StartPortForwardingSession" in argv
        assert "portNumber=5476,localPortNumber=5599" in argv
        assert "--profile" in argv and "dev" in argv
        assert "--region" in argv and "us-east-1" in argv

    def test_port_forward_argv_no_profile(self):
        argv = ssm.build_port_forward_argv("i-0abc", 5476, 5599)
        assert "--profile" not in argv
        assert "--region" not in argv

    def test_ecs_argv_differs_from_ec2_only_in_the_target(self):
        """One argv serves both lanes, so the EC2 command cannot drift.

        Compared element-wise, so a Fargate-only flag or a swap to the ToRemoteHost
        document (whose caller-chosen ``host`` can reach a third machine) fails.
        """
        task = "0123456789abcdef0123456789abcdef"
        ecs_target = f"ecs:mycluster_{task}_{task}-1234567890"

        ec2 = ssm.build_port_forward_argv("i-0abc", 5476, 5599, "dev", "us-east-1")
        ecs = ssm.build_port_forward_argv(ecs_target, 5476, 5599, "dev", "us-east-1")

        assert len(ec2) == len(ecs)
        differing = [i for i, (a, b) in enumerate(zip(ec2, ecs)) if a != b]
        assert differing == [ec2.index("--target") + 1]
        assert ecs[differing[0]] == ecs_target
        # The document is the plain one for both, and carries no `host` parameter.
        assert "AWS-StartPortForwardingSession" in ecs
        assert "AWS-StartPortForwardingSessionToRemoteHost" not in ecs
        assert not any(arg.startswith("host=") or ",host=" in arg for arg in ecs)
        assert "portNumber=5476,localPortNumber=5599" in ecs

    def test_argv_heads_resolved_absolutely_under_minimal_path(self, monkeypatch, tmp_path):
        """``build_port_forward_argv`` must resolve the CLI absolutely under a
        GUI-launched gateway's minimal PATH via the deploy engine's shared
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
        monkeypatch.setattr(ssm, "resolve_aws_bin", engine.resolve_aws_bin)

        pf = ssm.build_port_forward_argv("i-0abc", 5476, 5599, "dev", "us-east-1")
        assert pf[0] == str(fake_aws)
        assert pf[1:3] == ["ssm", "start-session"]


class TestOpenPortForward:
    def test_tunnel_output_is_devnull_not_pipe(self, monkeypatch):
        # The long-lived tunnel child must NOT use PIPE: no caller drains the
        # pipes (they block on wait()), so a filled OS pipe buffer would
        # silently freeze the tunnel mid-session.
        import subprocess

        captured: dict = {}

        def fake_popen(argv, **kwargs):
            captured.update(kwargs, argv=argv)
            return object()

        monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        monkeypatch.setattr(ssm.subprocess, "Popen", fake_popen)
        ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1")
        assert captured["stdout"] == subprocess.DEVNULL
        assert captured["stderr"] == subprocess.DEVNULL
        assert captured["start_new_session"] is True

    def test_capture_stdout_pipes_and_drains_into_a_bounded_buffer(self, monkeypatch):
        # The sibling cloud.connect path opts in to capture so a failed tunnel
        # can name its cause. stdout is PIPEd (stderr still DEVNULL) and a daemon
        # thread drains it for the child's whole life, so the pipe never fills.
        import io
        import subprocess

        captured: dict = {}
        notice = b"Exiting session with sessionId: user-0123456789abcdef.\n"

        class _Proc:
            def __init__(self):
                self.stdout = io.BytesIO(notice)

        def fake_popen(argv, **kwargs):
            captured.update(kwargs, argv=argv)
            return _Proc()

        monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        monkeypatch.setattr(ssm.subprocess, "Popen", fake_popen)
        proc = ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1", capture_stdout=True)
        assert captured["stdout"] == subprocess.PIPE
        assert captured["stderr"] == subprocess.DEVNULL
        # The drain thread exposes a shared buffer and lands the notice at EOF.
        # The fake stdout is a finite BytesIO, so the drain reaches EOF and the
        # thread ends on its own; join it to read the result without a sleep.
        assert hasattr(proc, "stdout_buf")
        proc.stdout_drain.join(timeout=5)
        assert not proc.stdout_drain.is_alive()
        assert "Exiting session" in proc.stdout_buf[0]

    def test_capture_buffer_is_capped(self, monkeypatch):
        import io

        from kiro_crew.cloud.ssm_forward_stdout import MAX_FORWARD_STDOUT

        big = b"x" * (MAX_FORWARD_STDOUT * 3)

        class _Proc:
            def __init__(self):
                self.stdout = io.BytesIO(big)

        monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        monkeypatch.setattr(ssm.subprocess, "Popen", lambda *a, **k: _Proc())
        proc = ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1", capture_stdout=True)
        proc.stdout_drain.join(timeout=5)
        assert not proc.stdout_drain.is_alive()
        assert len(proc.stdout_buf[0]) == MAX_FORWARD_STDOUT

    def test_child_env_can_find_the_session_manager_plugin(self, monkeypatch, tmp_path):
        """The child needs its OWN widened PATH, not just a resolved argv head.

        The CLI finds ``session-manager-plugin`` by name on the child's PATH, which
        under a GUI-launched gateway is the minimal launchd one.
        """
        from kiro_crew.deploy import engine

        captured: dict = {}

        def fake_popen(argv, **kwargs):
            captured.update(kwargs, argv=argv)
            return object()

        # `aws` sits on the inherited PATH so the head resolves absolutely (no provenance
        # check) and the widening is offered. Windows resolves by PATHEXT, not the exec
        # bit, so the planted file differs there.
        inherited = tmp_path / "sysbin"
        inherited.mkdir()
        if os.name == "nt":
            fake_aws = inherited / "aws.cmd"
            fake_aws.write_text("@echo off\n")
            monkeypatch.setenv("PATHEXT", ".cmd")
        else:
            fake_aws = inherited / "aws"
            fake_aws.write_text("#!/bin/sh\n")
            fake_aws.chmod(0o755)
        install_dir = tmp_path / "install"
        install_dir.mkdir()
        # The PATH wiring is under test here, not the directory check, which has
        # its own tests in test_deploy_web_engine.py and refuses the Windows CI
        # runner's temp directory.
        from kiro_crew import github_runner

        monkeypatch.setattr(
            github_runner, "validate_provider_directory", lambda candidate: candidate
        )
        monkeypatch.setenv("PATH", str(inherited))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(install_dir),))
        monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        monkeypatch.setattr(ssm.subprocess, "Popen", fake_popen)

        ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1")

        assert captured["argv"][0] == str(fake_aws)  # absolute head
        child_path = captured["env"]["PATH"].split(os.pathsep)
        assert str(install_dir) in child_path  # the plugin's install dir
        assert child_path.index(str(inherited)) < child_path.index(str(install_dir))

    def test_child_gets_no_python_interpreter_settings(self, monkeypatch):
        """aws-cli v1 is Python: the gateway's PYTHONPATH/PYTHONHOME must not reach it.

        Everything else ``aws_spawn_env`` builds, the widened PATH included, still does.
        """
        captured: dict = {}

        def fake_popen(argv, **kwargs):
            captured.update(kwargs)
            return object()

        spawn_env = {
            "PATH": "<widened>",
            "PYTHONPATH": "<gw>",
            "PYTHONHOME": "<gw>",
            "AWS_PROFILE": "k",
        }
        monkeypatch.setattr(ssm, "aws_spawn_env", lambda head: dict(spawn_env))
        monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        monkeypatch.setattr(ssm.subprocess, "Popen", fake_popen)

        ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1")

        assert captured["env"] == {"PATH": "<widened>", "AWS_PROFILE": "k"}

    @pytest.mark.skipif(os.name == "nt", reason="provenance branch is dead on Windows")
    def test_refused_aws_binary_is_not_put_back_on_the_child_path(self, monkeypatch, tmp_path):
        """A provenance-REFUSED aws must not become reachable again via the env.

        The refusal is enforced only by the bare name failing execvp, so widening
        the child's PATH would run the refused binary with AWS credentials.
        """
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        captured: dict = {}

        def fake_popen(argv, **kwargs):
            captured.update(kwargs, argv=argv)
            return object()

        inherited = tmp_path / "sysbin"  # deliberately contains no aws
        inherited.mkdir()
        install_dir = tmp_path / "install"
        install_dir.mkdir()
        planted = install_dir / "aws"
        planted.write_text("#!/bin/sh\n")
        planted.chmod(0o755)
        monkeypatch.setenv("PATH", str(inherited))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(install_dir),))

        def _refuse(_candidate):
            raise ValueError("planted shim")

        monkeypatch.setattr(github_runner, "validate_provider_executable", _refuse)
        monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
        monkeypatch.setattr(ssm.subprocess, "Popen", fake_popen)

        ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1")

        assert captured["argv"][0] == "aws"  # refused -> bare name
        # The dir holding the refused binary must NOT be on the child's PATH.
        assert str(install_dir) not in captured["env"]["PATH"].split(os.pathsep)
        assert captured["env"]["PATH"] == str(inherited)


class TestSessionManagerPluginProbe:
    """The probe must agree with what the spawn actually does.

    A launchd gateway inherits /usr/bin:/bin:/usr/sbin:/sbin, so a bare shutil.which()
    misses /usr/local/bin/session-manager-plugin; those dirs are SIP-restricted on macOS.
    """

    @pytest.mark.skipif(
        os.name == "nt",
        reason="provenance validation needs POSIX uid semantics; the fallback "
        "dir branch is dead on Windows by design",
    )
    def test_probe_finds_plugin_in_install_dir_under_minimal_path(self, monkeypatch, tmp_path):
        from kiro_crew.deploy import engine

        plugin = tmp_path / "session-manager-plugin"
        plugin.write_text("#!/bin/sh\n")
        plugin.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        # A PATH that cannot see the plugin, standing in hermetically for the
        # minimal launchd one (a literal /usr/bin would flake on a host that has
        # the real plugin installed there).
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(tmp_path),))

        from kiro_crew import github_runner

        monkeypatch.setattr(github_runner, "validate_provider_executable", lambda c: c)

        assert ssm.session_manager_plugin_installed() is True

    def test_probe_false_when_the_plugin_is_absent_everywhere(self, monkeypatch, tmp_path):
        """Genuinely missing still reports missing — the actionable install hint
        must not be traded away for the false-negative fix."""
        from kiro_crew.deploy import engine

        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", ())

        assert ssm.session_manager_plugin_installed() is False
        with pytest.raises(aws.AWSError):
            ssm.require_session_manager_plugin()

    def test_no_refusal_to_explain_when_the_plugin_is_absent(self, monkeypatch, tmp_path):
        from kiro_crew.deploy import engine

        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(tmp_path / "nothing-here"),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())

        assert ssm.session_manager_plugin_refusal() is None

    @pytest.mark.skipif(
        os.name == "nt",
        reason="provenance validation needs POSIX uid semantics; the fallback "
        "dir branch is dead on Windows by design",
    )
    def test_a_refused_plugin_reports_its_path_and_reason(self, monkeypatch, tmp_path):
        """Found-but-refused is not "not installed": the install command would put
        the same refused file back, so the probe names the file and the reason."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        install = tmp_path / "brew"
        install.mkdir()
        plugin = install / "session-manager-plugin"
        plugin.write_text("#!/bin/sh\n")
        plugin.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(install),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())

        def _refuse(candidate):
            raise ValueError("executable parent is owned by another user (uid 1501)")

        monkeypatch.setattr(github_runner, "validate_provider_executable", _refuse)

        assert ssm.session_manager_plugin_installed() is False
        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.path == str(plugin)
        assert refusal.reason == "executable parent is owned by another user (uid 1501)"
        # Outside AWS's package prefix no ownership command is known to fix it.
        assert refusal.remedy_command == ""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_a_refused_plugin_is_not_reported_as_not_installed_at_tunnel_start(
        self, monkeypatch, tmp_path
    ):
        """The tunnel gate and the installer name the refusal, not "not
        installed" -- reinstalling puts the same refused file back."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        install = tmp_path / "pkgbin"
        install.mkdir()
        plugin = install / "session-manager-plugin"
        plugin.write_text("#!/bin/sh\n")
        plugin.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(install),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
        reason = "executable is owned by another user (uid 1501)"

        def _refuse(candidate):
            raise ValueError(reason)

        monkeypatch.setattr(github_runner, "validate_provider_executable", _refuse)

        with pytest.raises(aws.AWSError) as excinfo:
            ssm.require_session_manager_plugin()
        assert "not installed" not in str(excinfo.value)
        assert str(plugin) in str(excinfo.value)
        assert reason in str(excinfo.value)

    def test_a_plugin_refused_in_aws_install_tree_is_not_reinstalled(self, monkeypatch):
        """AWS's installer rewrites the same file and keeps its ownership."""
        refusal = _pkg_tree_refusal()
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)

        def _no_install(*_a, **_k):
            raise AssertionError("a plugin refused in AWS's tree must not be reinstalled")

        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", _no_install)

        assert ssm.reinstall_cannot_clear_refusal() is True
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert refusal.path in result.message
        assert refusal.remedy_command in result.message

    def test_a_world_writable_plugin_in_aws_install_tree_is_not_reinstalled_over(
        self, monkeypatch, tmp_path
    ):
        """Its step is to uninstall it first, and a reinstall over it may leave it as it is."""
        prefix = tmp_path / "sessionmanagerplugin"
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        refusal = ssm.PluginRefusal(
            path=str(prefix / "bin" / "session-manager-plugin"),
            reason="executable is world-writable",
            remedy_command="",
            code="world_writable",
        )
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)

        def _no_install(*_a, **_k):
            raise AssertionError("a world-writable plugin in AWS's tree must not be installed over")

        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", _no_install)

        assert ssm.reinstall_cannot_clear_refusal() is True
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert "Uninstall it, have an administrator remove" in result.message

    def test_the_next_step_for_a_refusal_in_aws_install_tree_is_its_fix(self, monkeypatch):
        """An install that leaves AWS's tree refused must not end by offering a reinstall."""
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", _pkg_tree_refusal)
        monkeypatch.setattr(ssm, "session_manager_plugin_install_command", lambda: "brew install x")
        assert ssm.session_manager_plugin_next_step("kirocrew cloud launch") == [
            "Run this command, then rerun `kirocrew cloud launch`:",
            f"  {_PKG_TREE_REMEDY}",
        ]

    def test_a_refusal_with_no_known_fix_still_installs(self, monkeypatch, tmp_path):
        """A refused copy outside AWS's tree (a second account's Homebrew) can be
        shadowed by a fresh AWS install, so the installer still runs."""
        # Both paths are the test's own: the rule resolves them and stats AWS's tree,
        # and a macOS runner's real /opt/homebrew link leads into an AWS tree another
        # account owns, which is the "no install" case.
        brew_bin = tmp_path / "opt-homebrew-bin"
        brew_bin.mkdir()
        (brew_bin / "session-manager-plugin").write_text("")
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(tmp_path / "sessionmanagerplugin"))
        refusal = ssm.PluginRefusal(
            path=str(brew_bin / "session-manager-plugin"),
            reason="executable is owned by another user (uid 1501)",
            remedy_command="",
        )
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)
        planned: list = []

        def _plan(tmpdir):
            planned.append(tmpdir)
            return None

        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", _plan)

        assert ssm.reinstall_cannot_clear_refusal() is False
        ssm.install_session_manager_plugin()
        assert planned

    def test_unavailable_message_carries_a_known_remedy(self, monkeypatch):
        refusal = _pkg_tree_refusal()
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)

        message = ssm.session_manager_plugin_unavailable_message()
        assert "not installed" not in message
        assert refusal.path in message
        assert refusal.remedy_command in message
        assert "reinstall it from AWS first" in message

    def test_unavailable_message_without_a_remedy_takes_the_per_code_next_step(self, monkeypatch):
        """A file another account owns, outside AWS's tree, gets the table's step
        (install AWS's copy), never the generic "fix the ownership" sentence."""
        refusal = ssm.PluginRefusal(
            path="/opt/homebrew/bin/session-manager-plugin",
            reason="executable is owned by another user (uid 1501)",
            remedy_command="",
            code="other_owner",
        )
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: refusal)

        message = ssm.session_manager_plugin_unavailable_message()
        assert message.endswith(ssm.REFUSAL_NEXT_STEP["other_owner"])
        assert ssm.REFUSAL_NEXT_STEP[""] not in message

    def test_unavailable_message_is_the_install_hint_when_absent(self, monkeypatch):
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: None)

        assert (
            ssm.session_manager_plugin_unavailable_message()
            == ssm.session_manager_plugin_install_hint()
        )

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_an_accepted_plugin_has_no_refusal(self, monkeypatch, tmp_path):
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        plugin = tmp_path / "session-manager-plugin"
        plugin.write_text("#!/bin/sh\n")
        plugin.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(tmp_path),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
        monkeypatch.setattr(github_runner, "validate_provider_executable", lambda c: c)

        assert ssm.session_manager_plugin_refusal() is None

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_aws_package_tree_owned_by_a_third_account_gets_the_chown_remedy(
        self, monkeypatch, tmp_path
    ):
        """AWS's macOS .pkg stamps its install tree with the packager's uid. The
        remedy for that exact state is making the tree root-owned."""
        prefix = tmp_path / "sessionmanagerplugin"
        (prefix / "bin").mkdir(parents=True)
        binary = prefix / "bin" / "session-manager-plugin"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        link_dir = tmp_path / "brew"
        link_dir.mkdir()
        link = link_dir / "session-manager-plugin"
        link.symlink_to(binary)
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        # Only the tree belongs to a third account: the command alone clears that.
        _owned_by_another_account(monkeypatch, prefix)
        monkeypatch.setattr(ssm.platform, "system", lambda: "Darwin")

        reason = "executable parent is owned by another user (uid 1501)"
        assert ssm._plugin_ownership_remedy(str(link), reason) == (
            f"sudo chown -R root:wheel {prefix}"
        )

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    @pytest.mark.parametrize(
        "reason",
        [
            "provider execution is disabled for a root gateway",
            "executable is not root-owned",
            "executable parent is writable by the gateway user",
            "executable parent is world-writable",
            "executable hierarchy is not accessible",
        ],
    )
    def test_no_chown_remedy_for_a_refusal_ownership_cannot_clear(
        self, monkeypatch, tmp_path, reason
    ):
        """The tree is in the third-account state the command fixes, but the
        refusal is for something else, so the command would leave it refused."""
        prefix = tmp_path / "sessionmanagerplugin"
        (prefix / "bin").mkdir(parents=True)
        binary = prefix / "bin" / "session-manager-plugin"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        monkeypatch.setattr(os, "geteuid", lambda: binary.stat().st_uid + 1)

        assert ssm._plugin_ownership_remedy(str(binary), reason) == ""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    @pytest.mark.parametrize("aws_link", [True, False], ids=["aws-link", "cask-link"])
    def test_no_chown_when_the_folder_holding_the_link_is_refused_too(
        self, monkeypatch, tmp_path, aws_link
    ):
        """The command makes only AWS's tree root-owned. With the folder that holds the
        link owned by the other account too, it would leave the plugin refused, so the
        step for another account's file is given instead. No install is offered over
        that tree: not for AWS's own link, nor for a Homebrew cask's link into it."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        link_dir = tmp_path / "usr-local-bin"
        link_dir.mkdir()
        link = link_dir / "session-manager-plugin"
        link.symlink_to(binary)
        if aws_link:
            monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_LINK", str(link))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        _owned_by_another_account(monkeypatch, prefix, link_dir)

        def _no_install(*_a, **_k):
            raise AssertionError("an install puts the same refused tree back")

        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", _no_install)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.remedy_command == ""
        message = ssm.session_manager_plugin_unavailable_message()
        assert "sudo chown" not in message
        owned = f"executable parent is owned by another user (uid {_OTHER_UID})"
        assert f"{os.path.realpath(link_dir)}: {owned}" in message
        assert message.endswith(ssm.REFUSAL_NEXT_STEP["other_owner"])
        assert ssm.reinstall_cannot_clear_refusal() is True
        assert ssm.install_session_manager_plugin().ok is False

    @staticmethod
    def _aws_package_install(monkeypatch, tmp_path) -> tuple[Path, Path]:
        """AWS's package layout with the plugin dir as the resolver's install dir."""
        from kiro_crew.deploy import engine

        prefix = tmp_path / "sessionmanagerplugin"
        (prefix / "bin").mkdir(parents=True)
        binary = prefix / "bin" / "session-manager-plugin"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(prefix / "bin"),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        monkeypatch.setattr(ssm.platform, "system", lambda: "Darwin")
        return prefix, binary

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_third_account_refusal_gets_the_chown_remedy(
        self, monkeypatch, tmp_path
    ):
        """Runs the provenance check itself, so its ownership wording and the
        remedy's category match cannot drift apart."""
        from kiro_crew import github_runner

        prefix, _binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        _owned_by_another_account(monkeypatch, prefix)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert "is owned by another user (uid " in refusal.reason
        assert refusal.remedy_command == f"sudo chown -R root:wheel {prefix}"

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_root_gateway_refusal_gets_no_chown_remedy(self, monkeypatch, tmp_path):
        """A root gateway is refused before ownership is read; making the tree
        root-owned leaves that refusal in place, so no command is offered."""
        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(os, "geteuid", lambda: 0)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.reason == "provider execution is disabled for a root gateway"
        assert refusal.remedy_command == ""
        assert refusal.path == str(binary)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_strict_policy_refusal_gets_no_chown_remedy(self, monkeypatch, tmp_path):
        """The strict policy refuses on its own terms (root-owned AND not writable
        by the gateway user), so the third-account command is not offered."""
        from kiro_crew import github_runner

        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: True)
        monkeypatch.setattr(os, "geteuid", lambda: binary.stat().st_uid + 1)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert "is owned by another user" not in refusal.reason
        assert refusal.remedy_command == ""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_third_account_refusal_carries_its_code_and_owner(
        self, monkeypatch, tmp_path
    ):
        """The code is read from the check's own wording, so these run the check:
        a wording change that broke the match fails here, not in a translation."""
        import pwd

        from kiro_crew import github_runner

        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        owner_uid = binary.stat().st_uid
        monkeypatch.setattr(os, "geteuid", lambda: owner_uid + 1)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.code == "other_owner"
        assert refusal.owner_uid == owner_uid
        # The owner is the account running the tests, named when this host knows it.
        try:
            expected_name = pwd.getpwuid(owner_uid).pw_name
        except KeyError:
            expected_name = ""
        assert refusal.owner == expected_name

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_root_gateway_refusal_carries_its_code(self, monkeypatch, tmp_path):
        self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(os, "geteuid", lambda: 0)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert (refusal.code, refusal.owner, refusal.owner_uid) == ("root_gateway", "", None)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_strict_policy_refusal_carries_its_code(self, monkeypatch, tmp_path):
        from kiro_crew import github_runner

        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: True)
        monkeypatch.setattr(os, "geteuid", lambda: binary.stat().st_uid + 1)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.code == "strict_policy"

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_strict_policy_step_names_the_folder_and_the_link_rule(self, monkeypatch, tmp_path):
        """The strict check reads a copy only in the gateway's own folders and refuses a
        path through a link, so its step says both and who sets it up."""
        from kiro_crew import github_runner

        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: True)
        monkeypatch.setattr(os, "geteuid", lambda: binary.stat().st_uid + 1)

        message = ssm.session_manager_plugin_unavailable_message()
        assert (
            "a program in /usr/local/bin is used only if its path there goes through no "
            "symbolic link, and only root can change it and every folder above it" in message
        )
        assert message.endswith(
            "An administrator of the computer that runs the gateway has to set that up; then rerun."
        )

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_world_writable_refusal_carries_its_code(self, monkeypatch, tmp_path):
        from kiro_crew import github_runner

        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        binary.chmod(0o777)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.reason == "executable is world-writable"
        assert refusal.code == "world_writable"
        # Any account could have changed it: the step never makes it pass as it is.
        message = ssm.session_manager_plugin_unavailable_message()
        assert "and rerun. Do not make it pass by changing its permissions" in message
        assert ssm.REFUSAL_NEXT_STEP[""] not in message

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_message_names_every_file_and_folder_the_check_refuses(self, monkeypatch, tmp_path):
        """The check stops at the first refused component. The message names the
        others too, the bin folder holding the link included, so clearing the first
        does not lead to the next one on the next try."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        link_dir = tmp_path / "usr-local-bin"
        link_dir.mkdir()
        (link_dir / "session-manager-plugin").symlink_to(binary)
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        # Every file and folder this test made belongs to "another user" now.
        uid = binary.stat().st_uid
        monkeypatch.setattr(os, "geteuid", lambda: uid + 1)

        message = ssm.session_manager_plugin_unavailable_message()

        owned = f"is owned by another user (uid {uid})"
        assert (
            f"but was refused: executable {owned}. The ownership check refuses each of these: "
            in message
        )
        assert f"{os.path.realpath(binary)}: executable {owned}" in message
        for folder in (link_dir, prefix, prefix / "bin"):
            assert f"{os.path.realpath(folder)}: executable parent {owned}" in message
        # The command makes only that tree root-owned, which leaves the others refused.
        assert "sudo chown" not in message
        assert message.endswith(ssm.REFUSAL_NEXT_STEP["other_owner"])
        # Only a lone refused file shown at its own path is left out: shown as the
        # link, the message names neither the file nor its path.
        refusal = ssm.session_manager_plugin_refusal()
        lone = ((os.path.realpath(binary), refusal.reason),)
        as_link = dataclasses.replace(
            refusal, path=str(link_dir / "session-manager-plugin"), refused_components=lone
        )
        assert ssm.refused_components_to_name(as_link) == lone
        assert ssm.refused_components_to_name(dataclasses.replace(as_link, path=lone[0][0])) == ()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_a_refused_folder_is_named_with_its_path(self, monkeypatch, tmp_path):
        """A folder's reason carries no path, so the folder is named beside it,
        here with the file itself accepted."""
        import shutil

        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        # Looked up before the layout below empties PATH.
        target = os.path.realpath(shutil.which("true") or "/bin/true")
        if os.stat(target).st_uid != 0:
            pytest.skip("needs a root-owned `true` on this host")
        self._aws_package_install(monkeypatch, tmp_path)
        link_dir = tmp_path / "usr-local-bin"
        link_dir.mkdir()
        (link_dir / "session-manager-plugin").symlink_to(target)
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        # The folders this test made belong to "another user" now; the file is root's.
        uid = link_dir.stat().st_uid
        monkeypatch.setattr(os, "geteuid", lambda: uid + 1)

        message = ssm.session_manager_plugin_unavailable_message()

        owned = f"executable parent is owned by another user (uid {uid})"
        assert f"but was refused: {owned}. The ownership check refuses each of these: " in message
        assert f"{os.path.realpath(link_dir)}: {owned}" in message
        assert f"{target}:" not in message

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_a_refused_folder_name_is_printed_on_one_line(self, monkeypatch, tmp_path):
        """A folder the link passes through is named with its newline shown as an
        escape and its terminal codes left out."""
        import shutil

        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        # Looked up before the layout below empties PATH.
        target = os.path.realpath(shutil.which("true") or "/bin/true")
        if os.stat(target).st_uid != 0:
            pytest.skip("needs a root-owned `true` on this host")
        self._aws_package_install(monkeypatch, tmp_path)
        # Off the bin dir, so only the walk reads this folder's name.
        odd = tmp_path / "odd\nRefused: x\x1b[31m"
        odd.mkdir()
        (odd / "session-manager-plugin").symlink_to(target)
        link_dir = tmp_path / "usr-local-bin"
        link_dir.mkdir()
        (link_dir / "session-manager-plugin").symlink_to(odd / "session-manager-plugin")
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        # The folders this test made belong to "another user" now; the file is root's.
        uid = link_dir.stat().st_uid
        monkeypatch.setattr(os, "geteuid", lambda: uid + 1)

        message = ssm.session_manager_plugin_unavailable_message()

        owned = f"executable parent is owned by another user (uid {uid})"
        shown = os.path.join(os.path.realpath(tmp_path), "odd\\x0aRefused: x")
        assert f"{shown}: {owned}" in message
        assert "\x1b" not in message
        assert "\n" not in message

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_a_world_writable_refusal_keeps_the_one_reason_message(self, monkeypatch, tmp_path):
        """Only an ownership refusal lists the others; a world-writable one says what it did."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        _prefix, binary = self._aws_package_install(monkeypatch, tmp_path)
        link_dir = tmp_path / "usr-local-bin"
        link_dir.mkdir()
        (link_dir / "session-manager-plugin").symlink_to(binary)
        link_dir.chmod(0o777)
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        # The check walks down from the root, and in a user namespace that maps only
        # the caller a root-owned folder stats as another account: it would be
        # refused before the world-writable folder is read. A folder above tmp_path
        # is checked as its own owner's; what the test made keeps the real check.
        above = {*tmp_path.parents, *tmp_path.resolve().parents}
        real_check = github_runner.check_provider_path_component

        def check(path, *, label, uid, strict):
            if path in above:
                uid = path.stat().st_uid
            real_check(path, label=label, uid=uid, strict=strict)

        monkeypatch.setattr(github_runner, "check_provider_path_component", check)

        message = ssm.session_manager_plugin_unavailable_message()

        assert "but was refused: executable parent is world-writable." in message
        assert "refuses each of these" not in message

    @pytest.mark.parametrize(
        ("reason", "expected"),
        [
            ("executable is owned by another user (uid 502)", ("other_owner", 502)),
            ("executable parent is owned by another user (uid 1501)", ("other_owner", 1501)),
            ("executable parent is world-writable", ("world_writable", None)),
            ("provider execution is disabled for a root gateway", ("root_gateway", None)),
            ("executable is not root-owned", ("strict_policy", None)),
            ("executable parent is writable by the gateway user", ("strict_policy", None)),
            ("path must be canonical and contain no symlinks", ("strict_policy", None)),
            ("executable hierarchy is not accessible", ("", None)),
            ("executable is inside the agent-writable tree /work", ("", None)),
            # Matched whole: a reason that only contains a known one is not it.
            ("note: executable is world-writable", ("", None)),
            ("executable is owned by another user (uid 502) and more", ("", None)),
        ],
    )
    def test_refusal_reasons_map_to_stable_codes(self, reason, expected):
        assert ssm._classify_refusal(reason) == expected

    def test_an_owner_uid_with_no_account_has_no_name(self, monkeypatch):
        """AWS's macOS package stamps its tree with the packager's uid, which
        usually names no account on the user's Mac."""
        pwd = pytest.importorskip("pwd")

        def _missing(uid):
            raise KeyError(uid)

        monkeypatch.setattr(pwd, "getpwuid", _missing)
        assert ssm._account_name(1501) == ""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_a_refusal_with_the_chown_remedy_names_the_file_inside_that_folder(
        self, monkeypatch, tmp_path
    ):
        """The resolver finds the bin-directory link; the command targets the
        package folder. The row names the real file so both point at one place."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        prefix = tmp_path / "sessionmanagerplugin"
        (prefix / "bin").mkdir(parents=True)
        binary = prefix / "bin" / "session-manager-plugin"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        link_dir = tmp_path / "brew"
        link_dir.mkdir()
        (link_dir / "session-manager-plugin").symlink_to(binary)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(link_dir),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        _owned_by_another_account(monkeypatch, prefix)
        monkeypatch.setattr(ssm.platform, "system", lambda: "Darwin")

        def _refuse(candidate):
            raise ValueError("executable is owned by another user (uid 1501)")

        monkeypatch.setattr(github_runner, "validate_provider_executable", _refuse)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.remedy_command == f"sudo chown -R root:wheel {prefix}"
        assert refusal.path == os.path.realpath(binary)
        assert Path(refusal.path).is_relative_to(Path(os.path.realpath(prefix)))

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_a_later_aws_copy_with_the_chown_remedy_is_reported_over_an_earlier_refusal(
        self, monkeypatch, tmp_path
    ):
        """A second account's Homebrew copy sorts first; once AWS's package is
        installed too, the row must name AWS's copy and its command, or the
        "install AWS's copy" step would leave the same row on screen."""
        from kiro_crew import github_runner
        from kiro_crew.deploy import engine

        prefix = tmp_path / "sessionmanagerplugin"
        (prefix / "bin").mkdir(parents=True)
        binary = prefix / "bin" / "session-manager-plugin"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        brew_dir = tmp_path / "opt-homebrew-bin"
        brew_dir.mkdir()
        brew_copy = brew_dir / "session-manager-plugin"
        brew_copy.write_text("#!/bin/sh\n")
        brew_copy.chmod(0o755)
        link_dir = tmp_path / "usr-local-bin"
        link_dir.mkdir()
        (link_dir / "session-manager-plugin").symlink_to(binary)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(brew_dir), str(link_dir)))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        _owned_by_another_account(monkeypatch, prefix)
        monkeypatch.setattr(ssm.platform, "system", lambda: "Darwin")

        def _refuse(candidate):
            raise ValueError("executable is owned by another user (uid 1501)")

        monkeypatch.setattr(github_runner, "validate_provider_executable", _refuse)

        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert refusal.remedy_command == f"sudo chown -R root:wheel {prefix}"
        assert refusal.path == os.path.realpath(binary)
        # With no fixable copy, the first refusal is still the one reported.
        (link_dir / "session-manager-plugin").unlink()
        refusal = ssm.session_manager_plugin_refusal()
        assert refusal is not None
        assert (refusal.path, refusal.remedy_command) == (str(brew_copy), "")

    @pytest.mark.skipif(os.name == "nt", reason="AWS's package prefix is a POSIX path")
    def test_the_package_prefix_is_where_aws_installs_the_plugin(self):
        assert ssm._AWS_PKG_PLUGIN_PREFIX == "/usr/local/sessionmanagerplugin"

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_no_chown_remedy_when_the_package_tree_is_already_trusted(self, monkeypatch, tmp_path):
        prefix = tmp_path / "sessionmanagerplugin"
        (prefix / "bin").mkdir(parents=True)
        binary = prefix / "bin" / "session-manager-plugin"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(prefix))
        monkeypatch.setattr(os, "geteuid", lambda: binary.stat().st_uid)

        reason = "executable is owned by another user (uid 1501)"
        assert ssm._plugin_ownership_remedy(str(binary), reason) == ""
        # And a binary outside the package prefix never gets the command.
        other = tmp_path / "elsewhere"
        other.write_text("#!/bin/sh\n")
        monkeypatch.setattr(os, "geteuid", lambda: other.stat().st_uid + 1)
        assert ssm._plugin_ownership_remedy(str(other), reason) == ""

    def test_open_port_forward_refused_under_agent_session(self, monkeypatch):
        # The streaming tunnel bypasses run_aws, so it carries its own
        # human-action guard: an agent session must not open a tunnel.
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "sess-1")
        monkeypatch.setattr(
            ssm.subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn tunnel")
        )
        with pytest.raises(ssm.aws.CloudActionDenied):
            ssm.open_port_forward("i-0abc", 5476, 5599, "dev", "us-east-1")


class TestKillPortForward:
    def test_kills_whole_group_incl_plugin_child(self, tmp_path):
        # The tunnel is spawned start_new_session=True, so the plugin child is in
        # the wrapper's group. kill_port_forward must reap the WHOLE tree — a
        # plain terminate() would leave the plugin (holding the forwarded port)
        # alive. The mechanism differs per platform (POSIX killpg vs. Windows
        # `taskkill /T`) but the invariant is the same: no descendant survives.
        import subprocess
        import sys

        pidfile = tmp_path / "child.pid"
        script = (
            "import subprocess,sys,time;"
            "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
            f"open({str(pidfile)!r},'w').write(str(c.pid));"
            "time.sleep(30)"
        )
        # Group isolation the platform way: bare `start_new_session=True` is a no-op on
        # Windows, and `taskkill /T` (the Windows branch of kill_port_forward) needs the
        # wrapper to own a real process group for the grandchild to be in its tree.
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            # A child inherits pytest's CWD (the checkout) unless told otherwise.
            cwd=tmp_path,
            start_new_session=platform_compat.IS_POSIX,
            **(
                {}
                if platform_compat.IS_POSIX
                else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            ),
        )
        wait_until(
            lambda: pidfile.exists() and pidfile.read_text(encoding="utf-8").strip(),
            describe=lambda: f"{pidfile} was never written",
        )
        child_pid = int(pidfile.read_text(encoding="utf-8").strip())

        # `platform_compat.pid_exists`, NOT `os.kill(pid, 0)`: on Windows signal 0
        # is signal.CTRL_C_EVENT, which CPython routes to
        # GenerateConsoleCtrlEvent — a console-group signal whose return value
        # says nothing about whether pid exists. The shim uses OpenProcess +
        # GetExitCodeProcess there and os.kill(pid, 0) on POSIX.
        _alive = platform_compat.pid_exists

        assert _alive(child_pid)
        ssm.kill_port_forward(proc)
        assert proc.poll() is not None
        # Bounded well under the child's own 30 s sleep, so its natural exit can
        # never stand in for the kill.
        wait_until(
            lambda: not _alive(child_pid),
            timeout=_DESCENDANT_KILL_SECS,
            describe=lambda: "plugin child (same tree) must be killed",
        )

    def test_escalates_to_kill_when_terminate_does_not_reap(self, monkeypatch):
        """The SIGKILL escalation must actually run, on Windows too.

        Windows has no ``signal.SIGKILL``; naming it raises inside the handler's own
        ``except Exception`` and skips ``proc.kill()``, so signals come from
        ``platform_compat``. taskkill and the group signal are stubbed to fail so the
        per-process escalation runs.
        """
        import subprocess as sp

        called = {"terminate": False, "kill": False}

        class Stubborn:
            """terminate() never reaps it; only .kill() would."""

            # A pid that is NOT this process: the escalation under test is the
            # per-process one, so `killpg` must never actually fire (see the
            # getpgid stub below).
            pid = 4321

            def poll(self):
                return None

            def terminate(self):
                called["terminate"] = True

            def kill(self):
                called["kill"] = True

            def wait(self, timeout=None):
                raise sp.TimeoutExpired("aws", timeout or 5)

        # taskkill unavailable -> the Windows branch falls through to escalation.
        monkeypatch.setattr(
            ssm.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no taskkill"))
        )
        # Force the group signal to fail so the per-process path is what runs.
        # Mandatory on POSIX, where `os.killpg`/`os.getpgid` are REAL: pid 4321
        # may well belong to an unrelated live process, and the group lookup
        # would then succeed and SIGKILL a stranger's process group instead of
        # reaching the `proc.kill()` this test asserts on.
        monkeypatch.setattr(
            ssm.os,
            "getpgid",
            lambda pid: (_ for _ in ()).throw(ProcessLookupError()),
            raising=False,
        )
        monkeypatch.setattr(
            ssm.os,
            "killpg",
            lambda pgid, sig: (_ for _ in ()).throw(ProcessLookupError()),
            raising=False,
        )
        ssm.kill_port_forward(Stubborn())

        assert called["terminate"], "graceful terminate should be attempted first"
        assert called["kill"], "escalation must reach proc.kill(), else the port stays bound"

    def test_none_and_dead_are_noops(self):
        ssm.kill_port_forward(None)

        class Dead:
            def poll(self):
                return 0

        ssm.kill_port_forward(Dead())


#: A stand-in ``session-manager-plugin``: ignores SIGTERM (as a plugin closing a
#: session to a terminated target does), writes its pid once that is in place,
#: then lives until the pytest process named in argv[2] is gone, 60 s at most,
#: so a failed test cannot strand it.
_STUBBORN_PLUGIN = (
    "import os,signal,sys,time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
    "owner = int(sys.argv[2]); end = time.monotonic() + 60\n"
    "while time.monotonic() < end:\n"
    "    try:\n"
    "        os.kill(owner, 0)\n"
    "    except OSError:\n"
    "        break\n"
    "    time.sleep(0.2)\n"
)


def _stopped(pid: int) -> bool:
    """Whether *pid* has stopped running: gone, or a zombie waiting to be reaped.

    The killed plugin is an orphan once its wrapper is reaped, so it is
    collected by whatever adopts it; a host whose init does not reap leaves it
    a zombie, which ``pid_exists`` still reports.
    """
    return not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid) is True


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX process groups")
class TestKillPortForwardPluginOutlivesWrapper:
    """The plugin left in the forward's group after the ``aws`` wrapper exits."""

    @pytest.fixture
    def spawn_forward(self, tmp_path: Path, request):
        """Spawn a wrapper leading its own group with a stubborn plugin child in it.

        Shaped like :func:`ssm.open_port_forward`'s child. Cleanup is registered before
        any wait that can fail and SIGKILLs the whole group, which the plugin stays in.
        """
        import subprocess
        import sys

        def _spawn(name: str, *, wrapper_exits: bool):
            plugin = tmp_path / f"{name}-plugin.py"
            plugin.write_text(_STUBBORN_PLUGIN, encoding="utf-8")
            pidfile = tmp_path / f"{name}.pid"
            tail = "" if wrapper_exits else "time.sleep(60)\n"
            wrapper = (
                "import os,subprocess,sys,time\n"
                f"subprocess.Popen([sys.executable, {str(plugin)!r}, {str(pidfile)!r},"
                f" {str(os.getpid())!r}])\n"
                "end = time.monotonic() + 30\n"
                f"while not os.path.exists({str(pidfile)!r}) and time.monotonic() < end:\n"
                "    time.sleep(0.05)\n" + tail
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", wrapper], cwd=tmp_path, start_new_session=True
            )

            def _cleanup() -> None:
                with contextlib.suppress(OSError, ValueError):
                    platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=_DESCENDANT_KILL_SECS)

            request.addfinalizer(_cleanup)
            proc.ssm_pgid = ssm._spawned_group(proc)
            wait_until(
                lambda: pidfile.exists() and pidfile.read_text(encoding="utf-8").strip(),
                describe=lambda: f"{pidfile} was never written",
            )
            return proc, int(pidfile.read_text(encoding="utf-8").strip())

        return _spawn

    def test_spawned_group_is_the_wrapper_pid(self, spawn_forward):
        proc, _ = spawn_forward("rec", wrapper_exits=False)
        assert proc.ssm_pgid == proc.pid

    def test_plugin_of_an_already_exited_wrapper_is_killed(self, spawn_forward):
        proc, plugin_pid = spawn_forward("exited", wrapper_exits=True)
        other, other_plugin = spawn_forward("other", wrapper_exits=False)
        proc.wait(timeout=30)  # the wrapper is gone and reaped; the plugin is not
        assert platform_compat.pid_exists(plugin_pid)

        ssm.kill_port_forward(proc)

        wait_until(
            lambda: _stopped(plugin_pid),
            timeout=_DESCENDANT_KILL_SECS,
            describe=lambda: "plugin that outlived its wrapper must be killed",
        )
        # Another forward's group is never signalled.
        assert other.poll() is None
        assert platform_compat.pid_exists(other_plugin)

    def test_plugin_that_survives_the_wrappers_sigterm_is_killed(self, spawn_forward):
        proc, plugin_pid = spawn_forward("term", wrapper_exits=False)

        ssm.kill_port_forward(proc)

        assert proc.poll() is not None
        wait_until(
            lambda: _stopped(plugin_pid),
            timeout=_DESCENDANT_KILL_SECS,
            describe=lambda: "plugin that ignored SIGTERM must be killed",
        )

    def test_sigkilled_wrapper_is_reaped_before_the_survivor_check(self, tmp_path, request, caplog):
        """A wrapper that ignores SIGTERM is SIGKILLed, then reaped, so the group
        reads as empty: no second wait and no false 'survived SIGKILL' warning."""
        import logging
        import subprocess
        import sys

        script = tmp_path / "stubborn-wrapper.py"
        script.write_text(_STUBBORN_PLUGIN, encoding="utf-8")
        pidfile = tmp_path / "wrapper.pid"
        proc = subprocess.Popen(
            [sys.executable, str(script), str(pidfile), str(os.getpid())],
            cwd=tmp_path,
            start_new_session=True,
        )

        def _cleanup() -> None:
            with contextlib.suppress(OSError, ValueError):
                platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=_DESCENDANT_KILL_SECS)

        request.addfinalizer(_cleanup)
        proc.ssm_pgid = ssm._spawned_group(proc)
        wait_until(
            lambda: pidfile.exists() and pidfile.read_text(encoding="utf-8").strip(),
            describe=lambda: f"{pidfile} was never written",
        )

        with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
            ssm.kill_port_forward(proc)

        assert proc.returncode is not None
        assert not [r for r in caplog.records if "survived SIGKILL" in r.getMessage()]

    def test_exited_wrapper_with_an_empty_group_signals_nothing(self, monkeypatch):
        class Exited:
            pid = 4321
            ssm_pgid = 4321

            def poll(self):
                return 0

        monkeypatch.setattr(ssm.platform_compat, "pgroup_exists", lambda pgid: False)
        monkeypatch.setattr(
            ssm.platform_compat,
            "kill_process_group",
            lambda pgid, sig: pytest.fail("an empty group must not be signalled"),
        )
        ssm.kill_port_forward(Exited())


class TestPortChecks:
    def test_port_is_free_true_when_nothing_listening(self, monkeypatch):
        import socket

        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def settimeout(self, _t):
                pass

            def connect_ex(self, _addr):
                return 111  # ECONNREFUSED -> nothing listening

        monkeypatch.setattr(socket, "socket", lambda *a, **k: FakeSock())
        assert ssm.port_is_free(5599) is True

    def test_port_is_free_false_when_occupied(self, monkeypatch):
        import socket

        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def settimeout(self, _t):
                pass

            def connect_ex(self, _addr):
                return 0  # accepted -> something is already listening

        monkeypatch.setattr(socket, "socket", lambda *a, **k: FakeSock())
        assert ssm.port_is_free(5599) is False

    def test_wait_for_local_port_bails_when_child_exited(self, monkeypatch):
        # If the SSM child has died, a listener on that port is NOT our tunnel,
        # so the wait must return False without ever probing the socket.
        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)

        class DeadProc:
            def poll(self):
                return 1  # already exited

        import socket

        def _boom(*a, **k):  # pragma: no cover - must not be called
            raise AssertionError("must not probe the socket once the child is dead")

        monkeypatch.setattr(socket, "socket", _boom)
        assert ssm.wait_for_local_port(5599, proc=DeadProc()) is False


class TestSessionManagerPlugin:
    def test_require_session_manager_plugin_raises_when_missing(self, monkeypatch):
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        with pytest.raises(aws.AWSError, match="session-manager-plugin"):
            ssm.require_session_manager_plugin()

    def test_install_session_manager_plugin_downloads_and_runs_plan(self, monkeypatch):
        installed = iter([False, True])
        downloaded: list[tuple[str, Path]] = []
        commands: list[list[str]] = []

        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: next(installed))
        monkeypatch.setattr(ssm, "_sudo_cannot_prompt", lambda: False)
        monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: None)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmpdir: (
                "https://example.com/session-manager-plugin.deb",
                "0" * 64,
                tmpdir / "session-manager-plugin.deb",
                [["sudo", "dpkg", "-i", str(tmpdir / "session-manager-plugin.deb")]],
            ),
        )
        monkeypatch.setattr(
            ssm, "_download_file", lambda url, dest, _sha256: downloaded.append((url, dest))
        )
        monkeypatch.setattr(
            ssm, "_run_install_command", lambda argv: commands.append(argv) or (0, "", "")
        )

        result = ssm.install_session_manager_plugin()

        assert result.ok is True
        assert downloaded[0][0] == "https://example.com/session-manager-plugin.deb"
        assert commands == [["sudo", "dpkg", "-i", str(downloaded[0][1])]]

    def test_install_plan_uses_macos_arm64_pkg(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ssm.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(ssm.platform, "machine", lambda: "arm64")

        plan = ssm._session_manager_plugin_install_plan(tmp_path)

        assert plan is not None
        url, _sha256, package_path, commands = plan
        assert "mac_arm64/session-manager-plugin.pkg" in url
        assert package_path.name == "session-manager-plugin.pkg"
        assert commands[0][:3] == ["sudo", "installer", "-pkg"]

    def test_install_plan_uses_ubuntu_arm64_deb(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ssm.platform, "system", lambda: "Linux")
        monkeypatch.setattr(ssm.platform, "machine", lambda: "aarch64")
        monkeypatch.setattr(
            ssm.shutil, "which", lambda name: "/usr/bin/dpkg" if name == "dpkg" else None
        )

        plan = ssm._session_manager_plugin_install_plan(tmp_path)

        assert plan is not None
        url, _sha256, package_path, commands = plan
        assert "ubuntu_arm64/session-manager-plugin.deb" in url
        assert package_path.name == "session-manager-plugin.deb"
        assert commands == [["sudo", "dpkg", "-i", str(package_path)]]


class TestRunCommand:
    def test_the_time_each_read_takes_counts_toward_the_wait(self, monkeypatch):
        clock = [0.0]
        reads: list[float] = []

        def sleep(secs):
            clock[0] += secs

        def slow_read(args, profile="", region="", *, timeout=aws.DEFAULT_TIMEOUT):
            reads.append(clock[0])
            clock[0] += 60.0  # a read that hangs for its whole timeout
            return (0, json.dumps({"Status": "InProgress"}), "")

        monkeypatch.setattr(ssm, "_sleep", sleep)
        monkeypatch.setattr(ssm, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(aws, "checked_json", lambda *a, **k: {"Command": {"CommandId": "c"}})
        monkeypatch.setattr(aws, "run_aws", slow_read)
        res = ssm.run_command("i-0abc", "true", "dev", total_wait=100, poll_secs=5)
        assert res.status == "TimedOut"
        assert reads == [0.0, 65.0], "the second read already passed the 100 s bound"

    def test_a_cancel_stops_the_wait_between_reads(self, monkeypatch):
        reads: list[int] = []

        def read(args, profile="", region="", *, timeout=aws.DEFAULT_TIMEOUT):
            reads.append(1)
            return (0, json.dumps({"Status": "InProgress"}), "")

        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)
        monkeypatch.setattr(aws, "checked_json", lambda *a, **k: {"Command": {"CommandId": "c"}})
        monkeypatch.setattr(aws, "run_aws", read)
        res = ssm.run_command("i-0abc", "true", "dev", total_wait=600, cancelled=lambda: True)
        assert res.status == "Cancelled" and res.ok is False
        assert reads == [1]

    def test_success(self, monkeypatch):
        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)

        def fake_json(args, profile="", region="", *, action, timeout=aws.DEFAULT_TIMEOUT):
            return {"Command": {"CommandId": "cmd-1"}}

        def fake_run(args, profile="", region="", *, timeout=aws.DEFAULT_TIMEOUT):
            inv = {
                "Status": "Success",
                "StandardOutputContent": "hello",
                "StandardErrorContent": "",
                "ResponseCode": 0,
            }
            return (0, json.dumps(inv), "")

        monkeypatch.setattr(aws, "checked_json", fake_json)
        monkeypatch.setattr(aws, "run_aws", fake_run)
        res = ssm.run_command("i-0abc", "echo hello", "dev", "us-east-1")
        assert res.ok is True
        assert res.stdout == "hello"

    def test_failed_exit_code(self, monkeypatch):
        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)
        monkeypatch.setattr(aws, "checked_json", lambda *a, **k: {"Command": {"CommandId": "c"}})

        def fake_run(args, profile="", region="", *, timeout=aws.DEFAULT_TIMEOUT):
            inv = {
                "Status": "Failed",
                "StandardOutputContent": "",
                "StandardErrorContent": "boom",
                "ResponseCode": 2,
            }
            return (0, json.dumps(inv), "")

        monkeypatch.setattr(aws, "run_aws", fake_run)
        res = ssm.run_command("i-0abc", "false", "dev")
        assert res.ok is False
        assert res.status == "Failed"
        assert res.exit_code == 2

    def test_no_command_id_raises(self, monkeypatch):
        monkeypatch.setattr(aws, "checked_json", lambda *a, **k: {"Command": {}})
        with pytest.raises(aws.AWSError, match="CommandId"):
            ssm.run_command("i-0abc", "echo", "dev")

    def test_invalid_run_as_rejected(self, monkeypatch):
        # run_as is interpolated into `sudo -u <run_as>`; a bad value must be
        # rejected before it reaches the command string.
        monkeypatch.setattr(aws, "checked_json", lambda *a, **k: pytest.fail("must reject first"))
        with pytest.raises(aws.AWSError, match="run_as"):
            ssm.run_command("i-0abc", "echo hi", "dev", run_as="root; rm -rf /")

    def test_default_run_as_ok(self):
        assert ssm._USERNAME_RE.match("ec2-user")
        assert not ssm._USERNAME_RE.match("bad user")
        assert not ssm._USERNAME_RE.match("-leadingdash")

    def test_run_as_rejects_trailing_newline(self, monkeypatch):
        """A trailing newline must not reach the remote command string.

        ``run_as`` goes into ``_wrap_remote_command``'s single line
        (``… | sudo -u {run_as} -i bash``), where a newline starts a second statement.
        The pattern is anchored with ``\\Z`` because ``$`` also matches before a final
        newline.
        """
        assert not ssm._USERNAME_RE.match("ec2-user\n")
        monkeypatch.setattr(aws, "checked_json", lambda *a, **k: pytest.fail("must reject first"))
        with pytest.raises(aws.AWSError, match="run_as"):
            ssm.run_command("i-0abc", "echo hi", "dev", run_as="ec2-user\n")

    def test_wrapped_command_never_contains_a_newline_from_run_as(self):
        """The property the anchor protects, asserted on the built string itself."""
        wrapped = ssm._wrap_remote_command("echo hi", "ec2-user")
        assert "\n" not in wrapped


class TestManaged:
    def test_online(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, "Online\n", ""))
        assert ssm.instance_is_managed("i-0abc", "dev") is True

    def test_not_online(self, monkeypatch):
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: (0, "ConnectionLost\n", ""))
        assert ssm.instance_is_managed("i-0abc", "dev") is False


class TestShellQuote:
    def test_json_str_list(self):
        assert ssm._json_str_list(["a", "b"]) == '["a", "b"]'


class TestWrapRemoteCommand:
    def test_multiline_script_is_base64_single_line(self):
        # SSM strips newlines from multi-line commands; base64-wrapping keeps
        # the script intact and produces a single line SSM can't mangle.
        import base64

        script = "set -e\necho one\necho two\nexit 0"
        wrapped = ssm._wrap_remote_command(script, "ec2-user")
        assert "\n" not in wrapped
        assert "base64 -d" in wrapped
        assert "sudo -u ec2-user -i bash" in wrapped
        # The embedded payload decodes back to the exact original script.
        token = wrapped.split()[1]
        assert base64.b64decode(token).decode() == script

    @pytest.mark.skipif(os.name == "nt", reason="the line runs under bash on the remote")
    def test_an_unknown_user_gets_the_english_line_in_any_locale(self, tmp_path):
        """sudo words its refusal in the remote's language; the classifiers read the
        English line, so the wrapper writes it for a user ``id`` cannot find, and
        hands the script to sudo for a user it can."""
        import getpass
        import subprocess

        stub = tmp_path / "sudo"
        stub.write_text('#!/bin/sh\necho "ran sudo $*"; cat\n', encoding="utf-8")
        stub.chmod(0o755)
        env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "LC_ALL": "de_DE.UTF-8"}

        def run(user: str) -> subprocess.CompletedProcess[str]:
            line = ssm._wrap_remote_command("echo payload", user)
            return subprocess.run(
                ["bash", "-c", line],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=FALLBACK_TIMEOUT_SECS,
            )

        unknown = run("kc-no-such-user")
        assert unknown.returncode == 1
        assert "sudo: unknown user kc-no-such-user" in unknown.stderr
        assert "ran sudo" not in unknown.stdout
        known = run(getpass.getuser())
        assert known.returncode == 0, known.stderr
        assert f"ran sudo -u {getpass.getuser()} -i bash" in known.stdout
        assert "echo payload" in known.stdout


class TestAwsCliRefusal:
    """The ``aws`` CLI's found-but-refused reading, the plugin's twin."""

    @staticmethod
    def _install(monkeypatch, tmp_path) -> Path:
        """An ``aws`` reachable only through the resolver's install dirs."""
        from kiro_crew.deploy import engine

        install = tmp_path / "sessionmanagerplugin" / "bin"
        install.mkdir(parents=True)
        cli = install / "aws"
        cli.write_text("#!/bin/sh\n")
        cli.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(install),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())
        # Even inside the tree the plugin's ownership command targets, no command
        # is offered for the CLI: none is known to clear its refusal.
        monkeypatch.setattr(ssm, "_AWS_PKG_PLUGIN_PREFIX", str(tmp_path / "sessionmanagerplugin"))
        return cli

    def test_no_refusal_when_the_cli_is_absent(self, monkeypatch, tmp_path):
        from kiro_crew.deploy import engine

        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(tmp_path / "nothing-here"),))
        monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", set())

        assert ssm.aws_cli_refusal() is None

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_an_accepted_cli_has_no_refusal(self, monkeypatch, tmp_path):
        from kiro_crew import github_runner

        self._install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "validate_provider_executable", lambda c: c)

        assert ssm.aws_cli_refusal() is None

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_third_account_refusal_names_the_cli_with_no_command(
        self, monkeypatch, tmp_path
    ):
        from kiro_crew import github_runner

        cli = self._install(monkeypatch, tmp_path)
        monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
        monkeypatch.setattr(os, "geteuid", lambda: cli.stat().st_uid + 1)

        refusal = ssm.aws_cli_refusal()
        assert refusal is not None
        assert refusal.path == str(cli)
        assert "is owned by another user (uid " in refusal.reason
        assert refusal.code == "other_owner"
        assert refusal.owner_uid == cli.stat().st_uid
        assert refusal.remedy_command == ""

    @pytest.mark.skipif(os.name == "nt", reason="POSIX ownership semantics")
    def test_the_real_check_root_gateway_refusal_carries_its_code(self, monkeypatch, tmp_path):
        cli = self._install(monkeypatch, tmp_path)
        monkeypatch.setattr(os, "geteuid", lambda: 0)

        refusal = ssm.aws_cli_refusal()
        assert refusal is not None
        assert refusal.path == str(cli)
        assert refusal.code == "root_gateway"
        assert refusal.remedy_command == ""
