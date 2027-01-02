"""Tests for the CLI ``kirocrew update`` wheel-install dispatch.

Covers:
- Install layout detection (git, wheel, externally managed)
- Wheel update path: feed fetch, version comparison, installer invocation
- Externally managed installs print guidance instead of failing
"""

from __future__ import annotations

import json
import os
import subprocess  # noqa: F401 -- used via monkeypatch.setattr
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.frontend import FrontendBuildResult

#: A Windows venv interpreter, and the stop and start steps the plain-pip
#: refusal names for it: PowerShell-quoted, through ``-m kiro_crew``.
_WIN_PYTHON = "C:/Users/O'Brien/venv/Scripts/python.exe"
_WIN_STOP = "& 'C:/Users/O''Brien/venv/Scripts/python.exe' -m kiro_crew stop --keeps-grants"
_WIN_START = "& 'C:/Users/O''Brien/venv/Scripts/python.exe' -m kiro_crew gateway"


def _init_repo(path) -> None:
    """Make *path* the top level of a real git working tree.

    Detection asks git and anchors the answer to this exact directory, so a
    fabricated ``.git`` entry does not stand in for a repository.
    """
    subprocess.run(
        ["git", "init", "-q"], cwd=str(path), check=True, capture_output=True, timeout=30
    )


def _pin_probe_git(monkeypatch, tmp_path):
    """Resolve the worktree probe's git to a fake under ``tmp_path``.

    ``update_capability._git_toplevel`` finds git through ``trusted_git_bin``
    (fixed install directories, never PATH) and asks ``rev-parse --show-toplevel``
    about the install root. Left alone, that is the HOST's git running from the
    test process -- and on a host that keeps git outside those directories the
    probe silently degrades to the on-disk fallback, so which branch a test
    exercised depended on the machine. The fake answers the one question the
    probe asks the way git does: the ``-C`` root itself when it carries ``.git``,
    exit 128 otherwise. Every argv it sees is appended to ``git-calls.log``
    beside it. The probe's own reading of real repositories is covered in
    ``test_update_capability.py``; here the install shape is a precondition.
    """
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    log = bin_dir / "git-calls.log"
    if os.name == "nt":
        fake = bin_dir / "git.cmd"
        fake.write_text(
            "@echo off\r\n"
            f'echo %* >> "{log}"\r\n'
            ":loop\r\n"
            'if "%~1"=="" goto miss\r\n'
            'if "%~1"=="-C" (\r\n'
            '  if exist "%~2\\.git" (echo %~2& exit /b 0)\r\n'
            "  goto miss\r\n"
            ")\r\n"
            "shift\r\n"
            "goto loop\r\n"
            ":miss\r\n"
            "echo fatal: not a git repository 1>&2\r\n"
            "exit /b 128\r\n",
            encoding="utf-8",
        )
    else:
        fake = bin_dir / "git"
        fake.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' "$*" >> "{log}"\n'
            "root=\n"
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = "-C" ]; then root=$2; shift; fi\n'
            "  shift\n"
            "done\n"
            'if [ -n "$root" ] && [ -e "$root/.git" ]; then printf \'%s\\n\' "$root"; exit 0; fi\n'
            "echo 'fatal: not a git repository' >&2\n"
            "exit 128\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
    monkeypatch.setattr("kiro_crew.platform.update_capability.trusted_git_bin", lambda: str(fake))
    return fake


class TestDetectInstallLayout:
    """Tests for platform/update_layout.detect_install_layout."""

    def test_git_checkout_detected(self, monkeypatch, tmp_path) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        _pin_probe_git(monkeypatch, tmp_path)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability.running_from_checkout",
            lambda root, **kw: True,
        )

        from kiro_crew.platform.update_layout import detect_install_layout

        layout = detect_install_layout()
        assert layout.kind == "git"
        assert layout.is_git is True
        assert layout.is_externally_managed is False
        assert layout.proj == str(proj)

    def test_the_running_checkout_is_the_layout_without_a_project_dir(
        self, monkeypatch, tmp_path
    ) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        _pin_probe_git(monkeypatch, tmp_path)
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability._source_checkout_root", lambda: proj
        )

        from kiro_crew.platform.update_layout import detect_install_layout

        layout = detect_install_layout()
        assert layout.kind == "git"
        assert layout.proj == str(proj)

    def test_an_externally_managed_stamp_beats_a_mounted_checkout(
        self, monkeypatch, tmp_path
    ) -> None:
        """The layout must not call a container a git install.

        Operators do mount a checkout into a container. Classifying that as "git"
        made the channel endpoint refuse a switch with "a git checkout follows its
        git remote" instead of naming the surface that actually updates the install —
        and it is the same inverted precedence the CLI dispatch had, in a second
        consumer, which is exactly what deriving from one contract prevents.
        """
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        monkeypatch.setattr("kiro_crew.platform.update_capability.distribution", lambda: "docker")
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "docker")

        from kiro_crew.platform.update_layout import detect_install_layout

        layout = detect_install_layout()
        assert layout.kind == "docker"
        assert layout.is_git is False
        assert layout.is_externally_managed is True
        assert layout.guidance, "an externally managed layout must carry its guidance"

    def test_git_worktree_file_detected(self, monkeypatch, tmp_path) -> None:
        """A .git FILE (worktree/submodule) is still detected as git."""
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        _pin_probe_git(monkeypatch, tmp_path)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability.running_from_checkout",
            lambda root, **kw: True,
        )

        from kiro_crew.platform.update_layout import detect_install_layout

        layout = detect_install_layout()
        assert layout.kind == "git"
        assert layout.is_git is True

    @pytest.mark.parametrize(
        "kind",
        [
            pytest.param("wheel", id="no_project_dir_falls_to_distribution"),
            # unstamped builds (no _build_info) report 'source' and stay feed-checkable
            pytest.param("source", id="source_distribution_treated_as_wheel"),
        ],
    )
    def test_distribution_is_not_git(self, monkeypatch, kind) -> None:
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: kind)

        from kiro_crew.platform.update_layout import detect_install_layout

        layout = detect_install_layout()
        assert layout.kind == kind
        assert layout.is_git is False
        assert layout.is_externally_managed is False

    @pytest.mark.parametrize(
        "kind, guidance",
        [
            pytest.param("dmg", "desktop app", id="dmg"),
            pytest.param("docker", "docker pull", id="docker"),
        ],
    )
    def test_is_externally_managed(self, monkeypatch, kind, guidance) -> None:
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: kind)

        from kiro_crew.platform.update_layout import detect_install_layout

        layout = detect_install_layout()
        assert layout.kind == kind
        assert layout.is_externally_managed is True
        assert guidance in layout.guidance.lower()


class TestReleaseChannel:
    """Tests for platform/update_layout.release_channel.

    The seam is ``data_home``, not ``config_dir``: ``release_channel`` is reached
    from the async update check, and ``config_dir`` is resolve-AND-maintain (it
    refreshes the recovery breadcrumb and re-runs a leftover-archive sweep that can
    ``shutil.rmtree``), so calling it there put a destructive sweep on the event
    loop. ``test_no_config_dir_in_async.py`` guards the production
    side; patch whichever name that module actually uses.
    """

    @pytest.mark.parametrize(
        "content, channel",
        [
            pytest.param("insider\n", "insider", id="reads_channel_file"),
            pytest.param("bogus-channel\n", "stable", id="invalid_channel_falls_to_stable"),
        ],
    )
    def test_channel_file(self, monkeypatch, tmp_path, content, channel) -> None:
        (tmp_path / "channel").write_text(content)
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)

        from kiro_crew.platform.update_layout import release_channel

        assert release_channel() == channel

    def test_defaults_to_stable(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)

        from kiro_crew.platform.update_layout import release_channel

        assert release_channel() == "stable"


class TestWheelUpdateCommand:
    """Tests for platform/update_layout.wheel_update_command."""

    def test_includes_channel(self, monkeypatch, tmp_path) -> None:
        (tmp_path / "channel").write_text("nightly\n")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)

        from kiro_crew.platform.update_layout import wheel_update_command

        cmd = wheel_update_command("nightly")
        assert "--channel nightly" in cmd
        assert "https://download.crew.kiro.dev/cli.sh" in cmd
        assert "--proto '=https'" in cmd

    def test_cdn_override(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("KIROCREW_CDN_BASE", "https://custom.cdn.example")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)

        from kiro_crew.platform.update_layout import wheel_update_command

        cmd = wheel_update_command("stable")
        assert "https://custom.cdn.example/cli.sh" in cmd


class TestUpdateWheelCli:
    """Integration tests for ``_update_wheel`` in cli_server_update.py."""

    def _make_manifest(self, version: str = "0.2.0", channel: str = "stable") -> bytes:
        return json.dumps(
            {
                "schema": "kirocrew-cli-artifact-manifest-v1",
                "channel": channel,
                "version": version,
                "pub_date": "2026-08-06T12:00:00Z",
            }
        ).encode("utf-8")

    def test_up_to_date_exits_cleanly(self, monkeypatch, tmp_path, capsys) -> None:
        """When local == remote, prints 'already on latest' and returns."""
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)

        # Pretend local is 0.2.0 and feed also reports 0.2.0
        monkeypatch.setattr("kiro_crew.cli_server.__version__", "0.2.0")
        monkeypatch.setattr("kiro_crew.__version__", "0.2.0")

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

        # Mock urllib to return a matching version

        manifest = self._make_manifest("0.2.0")

        class FakeResp:
            def read(self, n=-1):
                return manifest

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResp())

        cs._update_wheel(layout)
        out = capsys.readouterr().out
        assert "latest version" in out.lower()

    def test_newer_version_runs_installer(self, monkeypatch, tmp_path, capsys) -> None:
        """When feed has a newer version on a pipx install, runs the shell installer.

        pipx owns its venv and the installer re-run upgrades it in place, so this
        shape keeps the installer path. (A plain-pip install refuses instead —
        see ``test_non_managed_pip_refuses_with_hint``.)"""
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
        # The managed venv takes the shadow path; a pipx install takes the
        # installer re-run this test asserts on.
        monkeypatch.setattr(
            "kiro_crew.platform.wheel_engine.running_from_managed_venv", lambda: False
        )
        monkeypatch.setattr("kiro_crew.platform.wheel_engine.running_from_pipx", lambda: True)

        monkeypatch.setattr("kiro_crew.cli_server.__version__", "0.1.3")
        monkeypatch.setattr("kiro_crew.__version__", "0.1.3")

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

        manifest = self._make_manifest("0.2.0")

        class FakeResp:
            def read(self, n=-1):
                return manifest

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResp())

        # Mock subprocess.Popen to capture the installer invocation
        calls: list[tuple] = []

        def fake_popen(*args, **kwargs):
            calls.append(args)
            proc = MagicMock()
            # Above every pid_max: no stop path could signal a live process.
            proc.pid = 99_999_999_999
            proc.wait.return_value = 0
            return proc

        monkeypatch.setattr("subprocess.Popen", fake_popen)
        # Ensure the platform guard doesn't short-circuit on Windows CI.
        monkeypatch.setattr("sys.platform", "linux")

        cs._update_wheel(layout)
        out = capsys.readouterr().out
        assert "updated to 0.2.0" in out.lower()
        assert calls, "installer should have been invoked"
        # The installer should be run via sh -c
        assert calls[0][0][0] == "sh"
        assert calls[0][0][1] == "-c"

    def _drive_non_managed_pip(
        self, monkeypatch, tmp_path, platform: str, cdn_base: str = "", command: str = ""
    ):
        """Run ``_update_wheel`` for a newer version on a plain-pip install.

        Simulates the shape the issue is about: not the managed venv, not pipx —
        a user's own ``pip install`` into an environment they manage. Returns the
        captured ``SystemExit`` so the caller asserts on the exit code and output.
        Any ``subprocess.run`` is a test failure: the whole point is that the
        installer re-run must NOT fire for this shape.
        """
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        if cdn_base:
            monkeypatch.setenv("KIROCREW_CDN_BASE", cdn_base)
        else:
            monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
        monkeypatch.setattr("kiro_crew.cli_server.__version__", "0.1.3")
        monkeypatch.setattr("kiro_crew.__version__", "0.1.3")
        monkeypatch.setattr(
            "kiro_crew.platform.wheel_engine.running_from_managed_venv", lambda: False
        )
        monkeypatch.setattr("kiro_crew.platform.wheel_engine.running_from_pipx", lambda: False)
        monkeypatch.setattr("sys.platform", platform)

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

        # The in-place hint prefers the signed pinned wheel, which fetches +
        # openssl-verifies the manifest. This path drives the verification-
        # FAILURE report deterministically (no CDN in the test), so make the
        # fetch raise cleanly rather than hit the `subprocess.run` guard below.
        # The refusal then reports the failure with manual-install guidance and
        # emits no name-resolving command.
        from kiro_crew.platform.wheel_engine import WheelUpdateError

        def _no_manifest(*a, **k):
            raise WheelUpdateError("no CDN in test")

        monkeypatch.setattr("kiro_crew.platform.wheel_engine.fetch_verified_manifest", _no_manifest)
        if command:
            # A resolved signed wheel: hand the refusal a runnable command.
            from kiro_crew.platform.update_layout import PipUpgradeHint

            monkeypatch.setattr(
                "kiro_crew.platform.update_layout.non_managed_pip_upgrade_command",
                lambda channel=None: PipUpgradeHint(command=command, note=""),
            )

        manifest = self._make_manifest("0.2.0")

        class FakeResp:
            def read(self, n=-1):
                return manifest

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResp())

        def _no_installer(*a, **k):  # pragma: no cover - must not be called
            raise AssertionError("the installer re-run must not fire for a plain-pip install")

        monkeypatch.setattr("subprocess.run", _no_installer)
        # The snapshot step would try to reach a running gateway; a refusal must
        # happen before any of that, so stub it to a no-op to keep the test local.
        monkeypatch.setattr(cs, "_snapshot_memory_or_exit", lambda: None)

        with pytest.raises(SystemExit) as exc:
            cs._update_wheel(layout)
        return exc

    def test_non_managed_pip_refuses_with_hint(self, monkeypatch, tmp_path, capsys) -> None:
        """A plain-pip install refuses and never runs the installer (the
        second-copy bug). With no CDN reachable in the test, the signed wheel
        cannot be verified, so the refusal REPORTS the failure with manual-
        install guidance and emits no name-resolving command."""
        exc = self._drive_non_managed_pip(monkeypatch, tmp_path, "linux")
        assert exc.value.code == 1
        out = capsys.readouterr().out
        # The report points at the channel's artifact directory for a manual,
        # hash-verified install — it must NOT hand out the dependency-confusion
        # `--extra-index-url ... -U kirocrew` form.
        assert "https://download.crew.kiro.dev/cli/stable/" in out
        assert "SHA256SUMS" in out
        assert "--extra-index-url" not in out
        assert "-U kirocrew" not in out
        assert "/simple/" not in out
        assert "kirocrew restart" in out
        assert "-m kiro_crew stop" not in out
        # It must not have printed the installer-run banner or a success line.
        assert "Running installer" not in out
        assert "updated to 0.2.0" not in out.lower()

    def test_non_managed_pip_refuses_with_hint_on_windows(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        """On Windows the same shape gives an actionable report instead of the
        uninformative exit 1 the installer path produced. Windows plain-pip
        hosts often lack a trusted openssl, so this is the common path — and it
        must still refuse the name-based form."""
        monkeypatch.setattr("sys.executable", _WIN_PYTHON)
        exc = self._drive_non_managed_pip(monkeypatch, tmp_path, "win32")
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "https://download.crew.kiro.dev/cli/stable/" in out
        assert "--extra-index-url" not in out
        assert "-U kirocrew" not in out
        # The old Windows message was "not supported on Windows" with no next step.
        assert "not supported on Windows" not in out
        # Windows cannot replace a running kirocrew.exe, so the stop comes first,
        # and the start afterwards is the person's own launch command: a restart
        # after a stop cannot read the stopped gateway's --headless or --port.
        # Both name this install's interpreter, so a shell with no bare
        # `kirocrew` can run them.
        assert out.index(_WIN_STOP) < out.index(_WIN_START)
        assert out.index("--port") < out.index(_WIN_STOP)
        assert "--headless" in out
        assert "kirocrew restart" not in out

    @pytest.mark.parametrize("platform", ["win32", "linux"])
    def test_a_runnable_hint_says_to_stop_first_only_on_windows(
        self, monkeypatch, tmp_path, capsys, platform
    ) -> None:
        """RED-THEN-GREEN. With a runnable upgrade command, Windows says to
        stop the gateway before it, since an install into the running
        environment fails with "Access is denied" on kirocrew.exe, and to start
        it again with the person's own launch command, which keeps --headless.
        Elsewhere a running gateway does not block the install, so no stop line
        and the restart keeps the live gateway's mode."""
        monkeypatch.setattr("sys.executable", _WIN_PYTHON)
        exc = self._drive_non_managed_pip(
            monkeypatch, tmp_path, platform, command='uv pip install --python py "w#sha256=x"'
        )
        assert exc.value.code == 1
        out = capsys.readouterr().out
        upgrade_at = out.index('uv pip install --python py "w#sha256=x"')
        if platform == "win32":
            assert out.index(_WIN_STOP) < upgrade_at < out.index(_WIN_START)
            assert out.index("--port") < out.index(_WIN_STOP)
            assert "--headless" in out
            assert "kirocrew restart" not in out
        else:
            assert "-m kiro_crew stop" not in out
            assert upgrade_at < out.index("kirocrew restart")

    def test_non_managed_pip_refusal_redacts_cdn_userinfo_from_the_print(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        """A userinfo-bearing KIROCREW_CDN_BASE (user:pass@host) passes
        _SAFE_CDN_BASE_RE and reaches the CLI output, which lands in terminal
        scrollback — so the credential must be redacted everywhere it is
        printed: the feed-fetch diagnostic AND the refusal hint. The host and
        index path survive so the command is still recognizable."""
        exc = self._drive_non_managed_pip(
            monkeypatch, tmp_path, "linux", cdn_base="https://user:s3cr3t@cdn.example.invalid"
        )
        assert exc.value.code == 1
        out = capsys.readouterr().out
        # The secret must not appear anywhere in the printed output — neither the
        # "Checking <feed_url>" diagnostic nor the refusal report.
        assert "s3cr3t" not in out
        # The verification-failure report still shows the artifact host + path
        # (credentials stripped) so the operator can install manually.
        report_block = out.split("The signed upgrade", 1)[1]
        assert "cdn.example.invalid/cli/" in report_block
        # And the feed-fetch diagnostic still names the host (redacted of creds).
        assert "cdn.example.invalid" in out.split("Checking", 1)[1].split("\n", 1)[0]

    def test_feed_unreachable_prints_manual_command(self, monkeypatch, tmp_path, capsys) -> None:
        """Network failure prints the manual update command."""
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
        (tmp_path / "channel").write_text("stable\n")

        import urllib.error

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

        def raise_url_error(*a, **k):
            raise urllib.error.URLError("Network is down")

        monkeypatch.setattr("urllib.request.urlopen", raise_url_error)

        with pytest.raises(SystemExit) as exc_info:
            cs._update_wheel(layout)
        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "curl" in out  # shows manual command
        assert "cli.sh" in out

    @pytest.mark.parametrize(
        "reason,shown",
        [
            (ConnectionRefusedError(111, "Connection refused"), "connection refused"),
            ("Network is down", "<urlopen error Network is down>"),
        ],
        ids=["refused", "other-keeps-its-text"],
    )
    def test_an_unreachable_feed_is_reported_with_the_cause(
        self, monkeypatch, tmp_path, capsys, reason, shown
    ) -> None:
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
        (tmp_path / "channel").write_text("stable\n")

        import urllib.error

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

        def unreachable(*a, **k):
            raise urllib.error.URLError(reason)

        monkeypatch.setattr("urllib.request.urlopen", unreachable)

        with pytest.raises(SystemExit):
            cs._update_wheel(layout)
        out = capsys.readouterr().out
        assert f"  ❌ Could not reach release feed: {shown}\n" in out
        assert "cli.sh" in out  # the manual command still follows

    def test_a_feed_that_never_answers_is_given_up_at_the_deadline(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        # A stalled name lookup sits before the socket timeout, so only the whole-fetch
        # deadline ends the wait.
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
        (tmp_path / "channel").write_text("stable\n")

        import threading

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )
        entered = threading.Event()
        release = threading.Event()
        left = threading.Event()

        def stalled(*a, **k):
            entered.set()
            try:
                if not release.wait(5):
                    raise AssertionError("the test never released the stalled fetch")
                raise OSError("released")
            finally:
                left.set()

        monkeypatch.setattr("urllib.request.urlopen", stalled)
        monkeypatch.setattr(cs, "_FEED_TIMEOUT_SECS", 0)

        try:
            with pytest.raises(SystemExit):
                cs._update_wheel(layout)
            # The worker is parked in the stub, so it cannot reach the real urlopen.
            assert entered.wait(5)
        finally:
            release.set()
            # Held until the worker leaves the stub, before the patch is undone.
            assert left.wait(5)
        out = capsys.readouterr().out
        assert "  ❌ Could not reach release feed: timed out\n" in out
        assert "cli.sh" in out

    def test_schema_mismatch_exits(self, monkeypatch, tmp_path, capsys) -> None:
        """Feed with wrong schema prints guidance and exits."""
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
        monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
        monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)

        import kiro_crew.cli_server as cs
        from kiro_crew.platform.update_layout import InstallLayout

        layout = InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

        bad_manifest = json.dumps({"schema": "wrong", "version": "1.0.0"}).encode()

        class FakeResp:
            def read(self, n=-1):
                return bad_manifest

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResp())

        with pytest.raises(SystemExit) as exc_info:
            cs._update_wheel(layout)
        assert exc_info.value.code == 1


class TestUpdateDispatch:
    """Tests for the top-level _update() dispatch in cli_server_update.py."""

    def test_externally_managed_prints_guidance(self, monkeypatch, capsys) -> None:
        """Desktop/Docker installs get guidance, not an error."""
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        # Both readers are bound at import, so patching `beacon.distribution`
        # alone would not reach them: the capability module decides the branch and
        # cli_server only names the stamp in the message.
        monkeypatch.setattr("kiro_crew.platform.update_capability.distribution", lambda: "dmg")
        monkeypatch.setattr("kiro_crew.cli_server.distribution", lambda: "dmg")

        import kiro_crew.cli_server as cs

        cs._update()
        out = capsys.readouterr().out
        assert "externally" in out.lower() or "desktop" in out.lower()

    def test_an_externally_managed_stamp_wins_over_a_mounted_checkout(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        """A container pointed at a real checkout must NOT take the git path.

        The git path is fetch + reset, so treating the mount as this install's
        source discards whatever the operator has in that tree — and the image,
        not the checkout, is what updates a container.
        """
        _init_repo(tmp_path)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr("kiro_crew.platform.update_capability.distribution", lambda: "docker")
        monkeypatch.setattr("kiro_crew.cli_server.distribution", lambda: "docker")

        def _no_git(*_a, **_k):  # pragma: no cover - must not be called
            raise AssertionError("the git update path must not run for a container")

        monkeypatch.setattr("subprocess.run", _no_git)

        import kiro_crew.cli_server as cs

        cs._update()
        out = capsys.readouterr().out.lower()
        assert "managed externally" in out
        assert "image" in out

    def test_git_checkout_still_works(self, monkeypatch, tmp_path) -> None:
        """Git installs still take the existing git fetch+reset path."""
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability.running_from_checkout",
            lambda root, **kw: True,
        )

        import kiro_crew.cli_server as cs

        # Stub out git subprocess calls to verify we reach the git path
        calls: list[list[str]] = []

        def fake_run(args, **kwargs):
            calls.append(args)
            result = MagicMock()
            result.returncode = 0
            # The detection asks for the working tree's own root and compares it
            # to the install root, so the fake has to answer with that root
            # rather than a branch name.
            result.stdout = f"{proj}\n" if "--show-toplevel" in args else "main\n"
            return result

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.resolve_remote_url", lambda *a, **k: ""
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.update_blocked_reason", lambda *a: ""
        )
        # The fake `subprocess.run` cannot answer the repo-config probe; that refusal
        # is covered against a real repo in test_host_git_repo_exec_neutralization.
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.repo_exec_config_reason", lambda proj, **_k: ""
        )

        # The function will call git rev-parse, then git fetch, then git diff.
        # After git diff returns 0 (no new commits), it prints "Already up to date!"
        cs._update()
        git_calls = [c for c in calls if c[0] == "git"]
        assert any("rev-parse" in c for c in git_calls)

    def test_a_source_checkout_with_no_project_dir_takes_the_git_path(
        self, monkeypatch, tmp_path
    ) -> None:
        """Run outside its clone with no saved project dir, a checkout still updates by git.

        With KIROCREW_PROJECT_DIR unset, the checkout the package loads from is the
        install root, so the update fetches there instead of checking the release feed.
        """
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)

        import kiro_crew.cli_server as cs

        # raising=False: without the fallback the test still reaches its assertion.
        monkeypatch.setattr(cs, "_source_checkout_root", lambda: proj, raising=False)
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability.running_from_checkout",
            lambda root, **kw: root == str(proj),
        )

        def _no_wheel(_layout):  # pragma: no cover - must not be called
            raise AssertionError("a source checkout must not take the release-feed path")

        monkeypatch.setattr(cs, "_update_wheel", _no_wheel)
        calls: list[tuple[list[str], object]] = []

        def fake_run(args, **kwargs):
            calls.append((args, kwargs.get("cwd")))
            result = MagicMock()
            result.returncode = 0
            result.stdout = f"{proj}\n" if "--show-toplevel" in args else "main\n"
            return result

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.resolve_remote_url", lambda *a, **k: ""
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.update_blocked_reason", lambda *a: ""
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.repo_exec_config_reason", lambda proj, **_k: ""
        )

        cs._update()
        assert any(args[:2] == ["git", "fetch"] and cwd == str(proj) for args, cwd in calls)


class TestUpdateDivergenceGuard:
    """The git update path refuses a hard reset on a DIVERGED checkout.

    ``git reset --hard origin/<branch>`` discards committed local work, and the
    uncommitted-changes prompt only covers dirty files — a checkout both ahead
    of and behind its upstream passed it silently. The dashboard's update check
    only offers fast-forwardable updates for the same reason; the CLI mirrors
    that verdict, with ``--force`` as the operator's explicit opt-in.
    """

    def _run_update(
        self,
        monkeypatch,
        tmp_path,
        *,
        counts: str,
        revlist_rc: int = 0,
        force: bool = False,
        porcelain: str = "",
        answer: str = "y",
        calls: list[list[str]] | None = None,
        later_counts: str | None = None,
    ) -> list[list[str]]:
        """Drive ``cs._update`` through a faked git checkout; return the call log.

        ``calls`` may be supplied by the caller so the log stays readable when
        the update exits via ``SystemExit`` (the return value never lands then).
        """
        proj = tmp_path / "project"
        proj.mkdir()
        _init_repo(proj)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability.running_from_checkout",
            lambda root, **kw: True,
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.resolve_remote_url", lambda *a, **k: ""
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.update_blocked_reason", lambda *a: ""
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.repo_exec_config_reason", lambda proj, **_k: ""
        )

        import kiro_crew.cli_server as cs

        if calls is None:
            calls = []
        seen_revlist = [0]

        def fake_run(args, **kwargs):
            calls.append(list(args))
            result = MagicMock()
            result.returncode = 0
            result.stdout = ""
            result.stderr = ""
            if args[0] == "git":
                if "--show-toplevel" in args:
                    result.stdout = f"{proj}\n"
                elif "--abbrev-ref" in args:
                    result.stdout = "main\n"
                elif "--verify" in args:
                    # The upstream pin every later judgment and the reset name.
                    result.stdout = "0123456789abcdef0123456789abcdef01234567\n"
                elif "diff" in args and "--name-status" in args:
                    # The changed-path listing: BYTES, exit 0.
                    result.stdout = b""
                elif "diff" in args:
                    # Non-zero: the upstream has new commits, so the update
                    # proceeds past the up-to-date early return.
                    result.returncode = 1
                elif "rev-list" in args:
                    result.returncode = revlist_rc
                    # ``later_counts`` models HEAD moving between the guard's
                    # count and the pre-reset re-check (the operator committing
                    # while the prompt waits): every call after the first
                    # answers with the new distance.
                    seen_revlist[0] += 1
                    if later_counts is not None and seen_revlist[0] > 1:
                        result.stdout = later_counts
                    else:
                        result.stdout = counts
                elif "status" in args:
                    result.stdout = porcelain
                elif "show" in args:
                    # The pre-reset interpreter-floor gate reads pyproject /
                    # setup.cfg out of the fetched commit, capturing BYTES like
                    # the real call. Answer "no such path" in git's own words
                    # (the gate distinguishes an absent path from a failed
                    # read by them) so the gate does not fire: the divergence
                    # guard is what these tests are about.
                    result.returncode = 128
                    result.stdout = b""
                    result.stderr = b"fatal: path 'pyproject.toml' does not exist in 'origin/main'"
            return result

        monkeypatch.setattr("subprocess.run", fake_run)
        # Short-circuit everything after the reset: the guard under test sits
        # before these steps, and they are not what these tests assert on.
        monkeypatch.setattr("kiro_crew.cli_server.shutil.which", lambda *_: None)
        monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda *_: None)
        # The update puts the recorded node dirs first on PATH; restore it at teardown.
        monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
        monkeypatch.setattr(
            "kiro_crew.cli_server.build_frontend_sync",
            lambda *_: FrontendBuildResult("built"),
        )
        monkeypatch.setattr("kiro_crew.cli_server.dep_sync.sync_or_reinstall", lambda *a, **k: 0)
        monkeypatch.setattr("builtins.input", lambda *_: answer)

        cs._update(force=force)
        return calls

    @staticmethod
    def _reset_calls(calls: list[list[str]]) -> list[list[str]]:
        return [c for c in calls if c[0] == "git" and "reset" in c]

    def test_diverged_refuses_without_reset(self, monkeypatch, tmp_path, capsys) -> None:
        """Ahead AND behind → refuse with counts + guidance, exit 1, NO reset."""
        calls: list[list[str]] = []
        with pytest.raises(SystemExit) as exc:
            self._run_update(monkeypatch, tmp_path, counts="2\t5\n", calls=calls)
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "diverged" in out
        assert "2 local commit(s)" in out
        assert "5 behind" in out
        assert "git rebase origin/main" in out
        assert "--force" in out
        assert not self._reset_calls(calls)

    def test_diverged_with_force_resets(self, monkeypatch, tmp_path, capsys) -> None:
        """``--force`` is the explicit opt-in: the reset runs, with a warning."""
        calls = self._run_update(monkeypatch, tmp_path, counts="2\t5\n", force=True)
        assert self._reset_calls(calls)
        out = capsys.readouterr().out
        assert "discarding 2 local commit(s)" in out

    def test_behind_only_still_updates(self, monkeypatch, tmp_path, capsys) -> None:
        """A fast-forwardable checkout (behind, not ahead) resets as before."""
        calls = self._run_update(monkeypatch, tmp_path, counts="0\t5\n")
        assert self._reset_calls(calls)
        assert "diverged" not in capsys.readouterr().out

    def test_ahead_only_reports_up_to_date_without_reset(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        """Ahead-only has nothing to pull: no reset, reported as up to date.

        With behind = 0 the upstream is an ancestor of HEAD, so a hard reset
        could only REMOVE the local commits and never bring anything in.
        """
        calls = self._run_update(monkeypatch, tmp_path, counts="3\t0\n")
        assert not self._reset_calls(calls)
        out = capsys.readouterr().out
        assert "Already up to date" in out
        assert "3 local commit(s) ahead" in out

    def test_ahead_only_force_still_never_resets(self, monkeypatch, tmp_path, capsys) -> None:
        """--force lets a real update discard diverged work; with nothing to
        pull it must not become a commit-deletion command."""
        calls = self._run_update(monkeypatch, tmp_path, counts="3\t0\n", force=True)
        assert not self._reset_calls(calls)
        assert "Already up to date" in capsys.readouterr().out

    def test_unreadable_counts_fail_closed(self, monkeypatch, tmp_path, capsys) -> None:
        """A failed rev-list must not wave the destructive reset through."""
        calls: list[list[str]] = []
        with pytest.raises(SystemExit) as exc:
            self._run_update(monkeypatch, tmp_path, counts="", revlist_rc=128, calls=calls)
        assert exc.value.code == 1
        assert "Could not compare" in capsys.readouterr().out
        assert not self._reset_calls(calls)

    def test_unparseable_counts_fail_closed(self, monkeypatch, tmp_path, capsys) -> None:
        """rev-list succeeding with garbage output is still a refusal."""
        with pytest.raises(SystemExit) as exc:
            self._run_update(monkeypatch, tmp_path, counts="not-a-count\n")
        assert exc.value.code == 1
        assert "Could not parse the commit counts" in capsys.readouterr().out

    def test_uncommitted_prompt_abort_unchanged(self, monkeypatch, tmp_path, capsys) -> None:
        """The dirty-tree prompt still runs and still aborts on anything but y."""
        calls: list[list[str]] = []
        with pytest.raises(SystemExit) as exc:
            self._run_update(
                monkeypatch,
                tmp_path,
                counts="0\t5\n",
                porcelain=" M file.py\n",
                answer="n",
                calls=calls,
            )
        assert exc.value.code == 0
        assert "Aborted" in capsys.readouterr().out
        assert not self._reset_calls(calls)

    def test_uncommitted_prompt_continue_unchanged(self, monkeypatch, tmp_path) -> None:
        """Answering y at the dirty-tree prompt still proceeds to the reset."""
        calls = self._run_update(
            monkeypatch, tmp_path, counts="0\t5\n", porcelain=" M file.py\n", answer="y"
        )
        assert self._reset_calls(calls)

    def test_commits_made_while_the_prompt_waits_are_not_reset(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        """Committing the listed changes during the prompt must not lose them.

        The first count is a snapshot and the prompt makes the gap to the reset
        unbounded. Rescuing the listed edits with a commit in another terminal
        is the natural response to that prompt, and it is exactly what makes
        the snapshot's ``ahead`` stale.
        """
        calls: list[list[str]] = []
        with pytest.raises(SystemExit) as exc:
            self._run_update(
                monkeypatch,
                tmp_path,
                counts="0\t5\n",  # fast-forwardable when the guard looked
                later_counts="2\t5\n",  # two commits appeared during the prompt
                porcelain=" M file.py\n",
                answer="y",
                calls=calls,
            )
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "appeared on HEAD while" in out
        assert "2 local commit(s)" in out
        assert not self._reset_calls(calls)

    def test_force_still_resets_commits_made_during_the_prompt(self, monkeypatch, tmp_path) -> None:
        """``--force`` keeps its meaning across the re-check: discard and reset."""
        calls = self._run_update(
            monkeypatch,
            tmp_path,
            counts="0\t5\n",
            later_counts="2\t5\n",
            porcelain=" M file.py\n",
            answer="y",
            force=True,
            calls=[],
        )
        assert self._reset_calls(calls)

    def test_recheck_fails_closed_when_it_cannot_count(self, monkeypatch, tmp_path, capsys) -> None:
        """An unreadable re-check refuses too — the reset is the destructive step."""
        calls: list[list[str]] = []
        with pytest.raises(SystemExit) as exc:
            self._run_update(
                monkeypatch,
                tmp_path,
                counts="0\t5\n",
                later_counts="garbage\n",
                porcelain=" M file.py\n",
                answer="y",
                calls=calls,
            )
        assert exc.value.code == 1
        assert "Could not parse the commit counts" in capsys.readouterr().out
        assert not self._reset_calls(calls)

    def test_rebased_during_the_prompt_is_never_reset_even_with_force(
        self, monkeypatch, tmp_path, capsys
    ) -> None:
        """Ahead-only after the prompt must not reset, ``--force`` included.

        Committing the listed edits and then rebasing them onto the upstream is
        the natural two-step rescue. It leaves the checkout ahead-only, where a
        reset can only delete those commits — so the re-check has to recognise
        `up_to_date` exactly as the first pass does, rather than only asking
        whether the checkout is diverged.
        """
        calls: list[list[str]] = []
        self._run_update(
            monkeypatch,
            tmp_path,
            counts="0\t5\n",  # fast-forwardable when the guard looked
            later_counts="3\t0\n",  # committed + rebased during the prompt
            porcelain=" M file.py\n",
            answer="y",
            force=True,
            calls=calls,
        )
        assert not self._reset_calls(calls)
        out = capsys.readouterr().out
        assert "Already up to date" in out
        assert "3 local commit(s) ahead" in out

    @pytest.mark.parametrize(
        "later, resets, force",
        [
            ("0\t5\n", True, False),  # still fast-forwardable -> reset
            ("2\t5\n", False, False),  # became diverged -> refuse
            ("2\t5\n", True, True),  # became diverged, opted in -> reset
            ("3\t0\n", False, False),  # became ahead-only -> nothing to pull
            ("3\t0\n", False, True),  # ...and --force does not change that
            ("garbage\n", False, False),  # unreadable -> fail closed
            ("garbage\n", False, True),  # ...and --force does not change that
        ],
    )
    def test_recheck_recognises_the_same_states_as_the_first_pass(
        self, monkeypatch, tmp_path, later, resets, force
    ) -> None:
        """The two passes may differ in wording, never in which states they see.

        Both route through one classifier; this pins every verdict at the
        second call site so a state handled before the prompt cannot be
        forgotten after it.
        """
        calls: list[list[str]] = []
        try:
            self._run_update(
                monkeypatch,
                tmp_path,
                counts="0\t5\n",
                later_counts=later,
                porcelain=" M file.py\n",
                answer="y",
                force=force,
                calls=calls,
            )
        except SystemExit as exc:
            assert exc.code == 1, "a refusal after the prompt is an error exit"
        assert bool(self._reset_calls(calls)) is resets

    def test_cli_wires_force_flag(self, monkeypatch) -> None:
        """``kirocrew update --force`` reaches ``_update(force=True)``."""
        import sys

        with (
            patch.object(sys, "argv", ["kirocrew", "update", "--force"]),
            # These tests exercise argparse wiring only. Real logging setup
            # attaches a RotatingFileHandler on gateway.log that outlives the
            # test, and an open fd there blocks the isolated home's cleanup on
            # Windows.
            patch("kiro_crew.cli._setup_cli_logging"),
            patch("kiro_crew.cli_server._update") as mock_update,
        ):
            from kiro_crew.cli import main

            main()
            mock_update.assert_called_once_with(force=True, release=None)

    def test_cli_defaults_force_off(self, monkeypatch) -> None:
        """A bare ``kirocrew update`` keeps the guard armed (force=False)."""
        import sys

        with (
            patch.object(sys, "argv", ["kirocrew", "update"]),
            patch("kiro_crew.cli._setup_cli_logging"),
            patch("kiro_crew.cli_server._update") as mock_update,
        ):
            from kiro_crew.cli import main

            main()
            mock_update.assert_called_once_with(force=False, release=None)
