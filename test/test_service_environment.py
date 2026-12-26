"""Tests for the environment the installed service runs with.

The resolved kirocrew binary and its ``KIROCREW_SERVICE_BIN`` override, and the
locale, binary pin and quoting the unit and plist carry into the service.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    POSIX_INSTALLER_PATH,
    _clear_sudo_user,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
    _restart_settle_without_waiting,
)

from kiro_crew.service import common
from kiro_crew.service.common import kirocrew_bin, service_environment
from kiro_crew.testing.links import make_dir_link

#: An absolute launcher path in this host's own form: a bare "/usr/..." is not
#: absolute on Windows, so the resolver would prefix the working drive.
_NATIVE_LAUNCHER = os.path.abspath(os.path.join(os.sep, "usr", "local", "bin", "kirocrew"))


@pytest.fixture
def _interpreter_without_console_script(monkeypatch, tmp_path):
    """Run a test under an interpreter whose ``bin/`` holds no kirocrew.

    The resolver prefers the console script beside ``sys.executable``, and
    the test venv's own ``bin/kirocrew`` would otherwise answer every test
    that is about the PATH and argv fallbacks.
    """
    interp = tmp_path / "interp" / "bin"
    interp.mkdir(parents=True)
    monkeypatch.setattr(common.sys, "executable", str(interp / "python3"))


@pytest.mark.usefixtures("_interpreter_without_console_script")
class TestKirocrewBinOverride:
    @staticmethod
    def _console_script(bin_dir):
        bin_dir.mkdir(parents=True, exist_ok=True)
        script = bin_dir / ("kirocrew.exe" if os.name == "nt" else "kirocrew")
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)  # fmt: skip
        return script

    def test_running_install_wins_over_a_shared_launcher_on_path(self, monkeypatch, tmp_path):
        """A launcher another install repointed must not become the service.

        ``~/.local/bin/kirocrew`` is first on PATH and points at a source
        clone; the install running ``service install`` is a different one. The
        persisted path must name the running install, so repointing the shared
        launcher later cannot move the service.
        """
        mine = self._console_script(tmp_path / "crew-venv" / "bin")
        clone = self._console_script(tmp_path / "clone" / ".venv" / "bin")
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))
        monkeypatch.setattr(common.shutil, "which", lambda _name, **_kw: str(clone))

        assert kirocrew_bin() == str(mine)

    def test_running_install_in_a_linked_worktree_falls_back_to_path(self, monkeypatch, tmp_path):
        """A linked worktree is reaped later, so it is never persisted."""
        worktree = tmp_path / "wt"
        mine = self._console_script(worktree / ".venv" / "bin")
        (worktree / ".git").write_text("gitdir: /repo/.git/worktrees/wt\n", encoding="utf-8")
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))
        monkeypatch.setattr(common.shutil, "which", lambda _name, **_kw: _NATIVE_LAUNCHER)

        assert kirocrew_bin() == _NATIVE_LAUNCHER

    def test_service_bin_override_wins_over_the_running_install(self, monkeypatch, tmp_path):
        mine = self._console_script(tmp_path / "crew-venv" / "bin")
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "/opt/wrapper/kirocrew")

        assert kirocrew_bin() == os.path.abspath("/opt/wrapper/kirocrew")

    @pytest.mark.parametrize("source", ["running", "which", "argv"])
    def test_managed_tree_launch_path_is_persisted_through_the_stable_link(
        self, source, monkeypatch, tmp_path
    ):
        from kiro_crew.platform import tree_liveness, wheel_engine

        tree = tmp_path / "crew-venv-1.0"
        binary = tree / "bin" / "kirocrew"
        binary.parent.mkdir(parents=True)
        binary.touch()
        if source == "running":
            binary.chmod(0o755)  # fmt: skip
            monkeypatch.setattr(common.sys, "executable", str(binary.parent / "python3"))
        (tree / tree_liveness.TREE_MARKER).write_text("layout\n", encoding="utf-8")
        stable = str(tmp_path / "crew-venv-current" / "bin" / "kirocrew")
        rewrite = MagicMock(return_value=stable)
        monkeypatch.setattr(wheel_engine, "stable_launch_path", rewrite)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(
            common.shutil, "which", lambda _name, **_kw: str(binary) if source == "which" else None
        )
        monkeypatch.setattr(common.sys, "argv", [str(binary)])

        assert kirocrew_bin() == stable
        rewrite.assert_called_once_with(str(binary.resolve()))

    @pytest.mark.parametrize("has_launcher", [True, False])
    def test_toolbox_version_dir_is_started_through_the_toolbox_launcher(
        self, has_launcher, monkeypatch, tmp_path
    ):
        """A Toolbox update removes old version dirs, so ExecStart names the launcher.

        Without a launcher to point at, the running install's own path is kept.
        ``kirocrew_bin`` keeps naming the script the launcher runs: a path-attached
        AppArmor profile must never be attached to a dispatcher every tool shares.
        """
        from kiro_crew.service import linux as svc_linux

        home = tmp_path / "home"
        version = home / ".toolbox" / "tools" / "kirocrew" / "1.2.3"
        mine = self._console_script(version / "python3.12" / "bin")
        self._console_script(version / "bin")
        launcher = home / ".toolbox" / "bin" / mine.name
        if has_launcher:
            self._console_script(launcher.parent)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setenv("USER", "tester")
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))

        assert kirocrew_bin() == str(mine)
        started = launcher if has_launcher else mine
        assert (
            f"ExecStart={svc_linux._sd_quote(str(started))} gateway --no-open\n"
            in svc_linux.render_unit()
        )

    @pytest.mark.parametrize("has_launcher", [True, False])
    def test_the_profile_attaches_to_the_script_the_toolbox_launcher_execs(
        self, has_launcher, monkeypatch, tmp_path
    ):
        """The launcher execs ``<version>/bin/kirocrew``, never the console script."""
        version = tmp_path / "home" / ".toolbox" / "tools" / "kirocrew" / "1.2.3"
        mine = self._console_script(version / "python3.12" / "bin")
        script = self._console_script(version / "bin")
        if has_launcher:
            self._console_script(tmp_path / "home" / ".toolbox" / "bin")
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))

        expected = script if has_launcher else mine
        assert common.service_attach_path(kirocrew_bin()) == str(expected)

    def test_no_version_script_keeps_the_start_and_the_attach_point_together(
        self, monkeypatch, tmp_path
    ):
        """Without the script the launcher execs, the service runs the console script
        directly, so it starts the same file the profile attaches to."""
        home = tmp_path / "home"
        mine = self._console_script(
            home / ".toolbox" / "tools" / "kirocrew" / "1.2.3" / "python3.12" / "bin"
        )
        self._console_script(home / ".toolbox" / "bin")
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))

        assert common.service_exec_path(kirocrew_bin()) == str(mine)
        assert common.service_attach_path(kirocrew_bin()) == str(mine)

    def test_the_installed_profile_attaches_to_the_toolbox_version_script(
        self, monkeypatch, tmp_path
    ):
        """The install hands the AppArmor install the attach point, not the console script."""
        from kiro_crew.service import linux_install

        version = tmp_path / "home" / ".toolbox" / "tools" / "kirocrew" / "1.2.3"
        mine = self._console_script(version / "python3.12" / "bin")
        script = self._console_script(version / "bin")
        self._console_script(tmp_path / "home" / ".toolbox" / "bin")
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(common.sys, "executable", str(mine.parent / "python3"))
        seen = {}

        def fake_install(*_args, exec_path, expected_uid):
            seen["exec_path"] = exec_path
            return linux_install.apparmor.ProfileOutcome(False, "stub")

        monkeypatch.setattr(linux_install.apparmor, "install", fake_install)
        monkeypatch.setattr(linux_install.os, "getuid", lambda: 1000, raising=False)
        monkeypatch.setattr(linux_install.os, "getgid", lambda: 1000, raising=False)

        linux_install.install_apparmor_profile(1000)

        assert seen["exec_path"] == str(script)

    def test_service_bin_override_is_started_as_given_inside_toolbox(self, monkeypatch, tmp_path):
        home = tmp_path / "home"
        pinned = self._console_script(home / ".toolbox" / "tools" / "kirocrew" / "1.2.3" / "bin")
        self._console_script(home / ".toolbox" / "bin")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(pinned))

        assert common.service_exec_path(kirocrew_bin()) == os.path.abspath(pinned)

    def test_service_bin_override_wins_over_which(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "/opt/wrapper/kirocrew")
        with patch(
            "kiro_crew.service.common.shutil.which",
            return_value="/usr/local/bin/kirocrew",
        ):
            assert kirocrew_bin() == "/opt/wrapper/kirocrew"

    def test_falls_back_to_which_when_override_unset(self, monkeypatch):
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        with patch(
            "kiro_crew.service.common.shutil.which",
            return_value=_NATIVE_LAUNCHER,
        ):
            assert kirocrew_bin() == _NATIVE_LAUNCHER

    def test_blank_override_is_ignored(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "   ")
        with patch(
            "kiro_crew.service.common.shutil.which",
            return_value=_NATIVE_LAUNCHER,
        ):
            assert kirocrew_bin() == _NATIVE_LAUNCHER

    def test_relative_override_is_made_absolute(self, monkeypatch):
        # A relative override would produce an invalid ExecStart/ProgramArguments
        # under launchd/systemd (no meaningful cwd), so it must be absolutised.
        import os

        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "./.venv/bin/kirocrew")
        result = kirocrew_bin()
        assert os.path.isabs(result)
        assert result == os.path.abspath("./.venv/bin/kirocrew")


class TestServiceEnvironment:
    # The pinned UTF-8 locale is platform-specific: en_US.UTF-8 on macOS (BSD
    # libc has no C.UTF-8), C.UTF-8 on Linux (always present on glibc/musl).
    EXPECTED_UTF8 = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"

    @pytest.fixture(autouse=True)
    def _installer_path_names_no_installed_tree(self, _floor_monkeypatch):
        """Every test here reads the fixed installer ``$PATH`` it already reads on Windows.

        ``service_path`` persists an entry that lies in an installed tree through
        that tree's stable link, and finding the link resolves the data home, which
        creates it. A shell started by a gateway that runs from an installed tree
        carries such an entry, so a test that names a crew home outside ``tmp_path``
        would create that home on the host, or fail where it cannot.
        """
        _floor_monkeypatch.setenv("PATH", POSIX_INSTALLER_PATH)

    def test_always_sets_home_path_and_locale(self, monkeypatch):
        monkeypatch.delenv("LANG", raising=False)
        monkeypatch.delenv("LC_ALL", raising=False)
        monkeypatch.delenv("KIROCREW_KIRO_BIN", raising=False)
        env = service_environment("/home/tester")
        assert env["HOME"] == "/home/tester"
        assert "PATH" in env
        # A valid UTF-8 locale is pinned so subprocesses that read non-ASCII
        # files do not crash under the US-ASCII default codec.
        assert env["LANG"] == self.EXPECTED_UTF8
        assert env["LC_ALL"] == self.EXPECTED_UTF8

    def test_locale_is_pinned_ignoring_installer(self, monkeypatch):
        # The installer's locale is NOT trusted. A UTF-8-named installer locale
        # can still be one the target host never generated (SSH-forwarded
        # LC_ALL=zz_ZZ.UTF-8), where setlocale falls back to C; the fixed
        # platform UTF-8 locale is used regardless.
        monkeypatch.setenv("LANG", "en_GB.UTF-8")
        monkeypatch.setenv("LC_ALL", "zz_ZZ.UTF-8")
        env = service_environment("/home/tester")
        assert env["LANG"] == self.EXPECTED_UTF8
        assert env["LC_ALL"] == self.EXPECTED_UTF8

    def test_locale_is_platform_appropriate(self, monkeypatch):
        # C.UTF-8 is invalid on macOS BSD libc; en_US.UTF-8 is invalid-by-
        # absence on minimal Linux. Assert each platform gets its always-valid
        # UTF-8 locale.
        env = service_environment("/home/tester")
        if sys.platform == "darwin":
            assert env["LANG"] == "en_US.UTF-8"
            assert env["LC_ALL"] == "en_US.UTF-8"
        else:
            assert env["LANG"] == "C.UTF-8"
            assert env["LC_ALL"] == "C.UTF-8"

    def test_propagates_port_only_when_set(self, monkeypatch):
        """KIROCREW_PORT reaches the installed service.

        It is the ONLY input DASHBOARD_PORT reads, so a service definition that
        cannot carry it can only ever bind the default 5476 — broken by
        construction on any host where that port is taken, which includes every
        host running Kiro Crew's own instance tunnel (it pins
        local_port == remote_port).
        """
        monkeypatch.delenv("KIROCREW_PORT", raising=False)
        assert "KIROCREW_PORT" not in service_environment("/home/tester")
        monkeypatch.setenv("KIROCREW_PORT", "5477")
        assert service_environment("/home/tester")["KIROCREW_PORT"] == "5477"

    def test_port_reaches_both_rendered_service_definitions(self, monkeypatch, tmp_path):
        """End-to-end, not just present in the dict.

        `service_environment()` feeds the launchd plist's EnvironmentVariables and
        the systemd unit's Environment= lines. Asserting only the dict would pass
        even if a renderer dropped the key on the way out.
        """
        from kiro_crew.service import linux as svc_linux
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setenv("KIROCREW_PORT", "5477")
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "live-gateway")
        with patch(
            "kiro_crew.service.common.shutil.which", return_value="/opt/homebrew/bin/kirocrew"
        ):
            plist = svc_macos.render_plist()
        envs = plist.split("<key>EnvironmentVariables</key>", 1)[1].split("</dict>", 1)[0]
        assert "<key>KIROCREW_PORT</key>" in envs and "<string>5477</string>" in envs
        assert "<key>KIROCREW_SERVICE_MANAGED</key>" in envs

        monkeypatch.setenv("USER", "tester")
        gid = MagicMock(returncode=0, stdout="staff\n", stderr="")
        with (
            patch("kiro_crew.service.common.shutil.which", return_value="/usr/local/bin/kirocrew"),
            patch("kiro_crew.service.linux.subprocess.run", return_value=gid),
        ):
            unit = svc_linux.render_unit()
        assert "KIROCREW_PORT=5477" in unit
        assert "KIROCREW_SERVICE_MANAGED=1" in unit

    def test_propagates_crew_home_only_when_set(self, monkeypatch):
        """Without KIROCREW_HOME the service starts a new, empty crew in ~/.kiro/crew."""
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        assert "KIROCREW_HOME" not in service_environment("/home/tester")
        monkeypatch.setenv("KIROCREW_HOME", "")
        assert "KIROCREW_HOME" not in service_environment("/home/tester")
        monkeypatch.setenv("KIROCREW_HOME", "/srv/crew-data")
        assert service_environment("/home/tester")["KIROCREW_HOME"] == "/srv/crew-data"
        # Not trimmed: config_dir() resolves the raw value, so must the service.
        monkeypatch.setenv("KIROCREW_HOME", "/srv/crew-data ")
        assert service_environment("/home/tester")["KIROCREW_HOME"] == "/srv/crew-data "

    def test_relative_crew_home_is_absolutized_and_tilde_kept(self, monkeypatch):
        # The service runs from another cwd, so a relative home is made absolute.
        # A "~" is left for config_dir() to expand against the baked HOME.
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv("KIROCREW_HOME", "crew-data")
        baked = service_environment("/home/tester")["KIROCREW_HOME"]
        assert baked == os.path.join(os.getcwd(), "crew-data") and os.path.isabs(baked)
        monkeypatch.setenv("KIROCREW_HOME", "~/crew-data")
        assert service_environment("/home/tester")["KIROCREW_HOME"] == "~/crew-data"

    def test_crew_home_dotdot_is_not_collapsed_before_symlinks(self, monkeypatch, tmp_path):
        # config_dir() resolves symlinks before "..", so the service must get the
        # raw path, or it would select a different crew than the installer.
        real = tmp_path / "releases" / "v1"
        real.mkdir(parents=True)
        (tmp_path / "srv").mkdir()
        make_dir_link(tmp_path / "srv" / "current", real)
        raw = str(tmp_path / "srv" / "current" / ".." / "data")
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv("KIROCREW_HOME", raw)
        baked = service_environment("/home/tester")["KIROCREW_HOME"]
        assert baked == raw
        # Windows' Path.resolve() collapses ".." before following the junction,
        # so only POSIX can show where the raw path really lands.
        if not sys.platform.startswith("win"):
            assert Path(baked).resolve() == (tmp_path / "releases" / "data").resolve()

    def test_pod_home_is_never_baked(self, monkeypatch):
        # `pod down` deletes a pod's home, so a host service must not start there.
        monkeypatch.setenv("KIROCREW_HOME", "/srv/pods/p1/home")
        monkeypatch.setenv("KIROCREW_POD", "1")
        assert "KIROCREW_HOME" not in service_environment("/home/tester")

    def test_crew_home_reaches_both_rendered_service_definitions(self, monkeypatch, tmp_path):
        """End-to-end through both renderers, with a space that needs quoting."""
        from kiro_crew.service import linux as svc_linux
        from kiro_crew.service import macos as svc_macos

        home = str(tmp_path / "crew data")
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv("KIROCREW_HOME", home)
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "live-gateway")
        with patch(
            "kiro_crew.service.common.shutil.which", return_value="/opt/homebrew/bin/kirocrew"
        ):
            plist = svc_macos.render_plist()
        envs = plist.split("<key>EnvironmentVariables</key>", 1)[1].split("</dict>", 1)[0]
        assert "<key>KIROCREW_HOME</key>" in envs and f"<string>{home}</string>" in envs

        monkeypatch.setenv("USER", "tester")
        gid = MagicMock(returncode=0, stdout="staff\n", stderr="")
        with (
            patch("kiro_crew.service.common.shutil.which", return_value="/usr/local/bin/kirocrew"),
            patch("kiro_crew.service.linux.subprocess.run", return_value=gid),
        ):
            unit = svc_linux.render_unit()
        # systemd_quote doubles a Windows tmp_path's backslashes.
        assert f"Environment={common.systemd_quote(f'KIROCREW_HOME={home}')}" in unit

    def test_propagates_kiro_bin_pin_only_when_set(self, monkeypatch):
        monkeypatch.delenv("KIROCREW_KIRO_BIN", raising=False)
        assert "KIROCREW_KIRO_BIN" not in service_environment("/home/tester")
        monkeypatch.setenv("KIROCREW_KIRO_BIN", "/opt/shim/kiro-cli")
        env = service_environment("/home/tester")
        assert env["KIROCREW_KIRO_BIN"] == "/opt/shim/kiro-cli"

    def test_kiro_bin_pin_is_absolutized(self, monkeypatch):
        # A relative pin is meaningless once the service runs from a different
        # cwd; it must be absolutised like the service-bin override.
        import os

        monkeypatch.setenv("KIROCREW_KIRO_BIN", "./kiro-cli")
        env = service_environment("/home/tester")
        assert os.path.isabs(env["KIROCREW_KIRO_BIN"])
        assert env["KIROCREW_KIRO_BIN"] == os.path.abspath("./kiro-cli")

    def test_non_utf8_installer_locale_not_preserved(self, monkeypatch):
        # LANG=C / POSIX must NOT be preserved: with LC_ALL then explicitly set
        # to it, PEP 538 coercion is suppressed and subprocesses crash on the
        # ASCII codec. The fixed platform UTF-8 locale is used instead.
        for bad in ("C", "POSIX", "en_US"):
            monkeypatch.setenv("LANG", bad)
            monkeypatch.delenv("LC_ALL", raising=False)
            env = service_environment("/home/tester")
            assert env["LANG"] == self.EXPECTED_UTF8, bad
            assert env["LC_ALL"] == self.EXPECTED_UTF8, bad

    def test_plist_includes_locale_and_kiro_bin(self, monkeypatch):
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setenv("KIROCREW_KIRO_BIN", "/opt/shim/kiro-cli")
        monkeypatch.setenv("LANG", "en_US.UTF-8")
        with patch(
            "kiro_crew.service.common.shutil.which",
            return_value="/opt/homebrew/bin/kirocrew",
        ):
            plist = svc_macos.render_plist()
        assert "<key>LANG</key>" in plist
        assert "<key>LC_ALL</key>" in plist
        assert "<key>KIROCREW_KIRO_BIN</key>" in plist
        assert "<string>/opt/shim/kiro-cli</string>" in plist
        assert "<key>HOME</key>" in plist
        assert "<key>PATH</key>" in plist

    def test_unit_includes_locale_and_kiro_bin(self, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setenv("KIROCREW_KIRO_BIN", "/opt/shim/kiro-cli")
        with patch(
            "kiro_crew.service.common.shutil.which",
            return_value="/usr/local/bin/kirocrew",
        ):
            unit = svc_linux.render_unit()
        # Environment values are double-quoted (systemd tokenizes on whitespace).
        assert 'Environment="USER=tester"\n' in unit
        assert 'Environment="LANG=' in unit
        assert 'Environment="KIROCREW_KIRO_BIN=/opt/shim/kiro-cli"\n' in unit

    def test_unit_quotes_spaced_program_and_env(self, monkeypatch):
        # A spaced KIROCREW_SERVICE_BIN / KIROCREW_KIRO_BIN must not split the
        # ExecStart exec (203/EXEC) or truncate the env value at the space.
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "/opt/Kiro Crew/kirocrew")
        monkeypatch.setenv("KIROCREW_KIRO_BIN", "/opt/Kiro Crew/kiro-cli")
        unit = svc_linux.render_unit()
        assert 'ExecStart="/opt/Kiro Crew/kirocrew" gateway' in unit
        assert 'Environment="KIROCREW_KIRO_BIN=/opt/Kiro Crew/kiro-cli"\n' in unit
        # The bare unquoted forms must NOT appear (would break systemd parsing).
        assert "ExecStart=/opt/Kiro Crew/kirocrew gateway" not in unit

    def test_unit_escapes_percent_specifiers(self, monkeypatch):
        # systemd expands %-specifiers (%h=home, %i=instance) in ExecStart /
        # Environment= regardless of quoting; a literal % in a path (e.g. a dir
        # named "100%") must be escaped to %% or the exec targets the wrong path.
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "/opt/100%/kirocrew")
        unit = svc_linux.render_unit()
        assert 'ExecStart="/opt/100%%/kirocrew" gateway' in unit
        # The single-% form must NOT survive (systemd would treat %/ as a
        # specifier). Guard against a bare "/opt/100%/kirocrew" in ExecStart.
        assert "/opt/100%/kirocrew" not in unit

    def test_sd_quote_escape_order(self):
        from kiro_crew.service.linux import _sd_quote

        # %% before \\ before \" — a value with all three renders correctly.
        assert _sd_quote("a%b") == '"a%%b"'
        assert _sd_quote('x"y') == '"x\\"y"'
        assert _sd_quote("p\\q") == '"p\\\\q"'

    def test_sd_quote_rejects_control_chars(self):
        # A newline (or other C0/DEL) in a value would break out of the quoted
        # systemd token and let the remainder be parsed as fresh unit
        # directives (e.g. User=root injection into the root-owned unit) — must
        # raise, not escape.
        from kiro_crew.service.linux import _sd_quote

        for bad in ("/opt/x\nUser=root", "a\tb", "a\x00b", "a\x7fb", "a\rb"):
            with pytest.raises(ValueError):
                _sd_quote(bad)

    def test_render_unit_rejects_newline_injection(self, monkeypatch):
        # End-to-end: a newline-bearing override must abort render_unit(), not
        # emit an injectable unit file.
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "/opt/x/kirocrew\nUser=root\nExecStart=/evil")
        with pytest.raises(ValueError):
            svc_linux.render_unit()

    @pytest.mark.skipif(
        os.name != "posix",
        reason=(
            "creates a real symlink to exercise the launchd live-gateway link; "
            "the code under test is macOS-only and Windows has no unprivileged "
            "symlink creation. Still runs on Linux CI and on the macOS job "
            "(which now includes test_service.py), so coverage is not lost."
        ),
    )
    def test_live_program_quotes_a_spaced_override(self, monkeypatch, tmp_path):
        # The resolved binary now goes into a generated shell script, so a spaced
        # path must be QUOTED there or the launcher would exec the wrong argv.
        # Compared against what kirocrew_bin() actually returned rather than a
        # literal, so the test does not re-encode one platform's path shape.
        from kiro_crew.service import macos as svc_macos

        link = tmp_path / "live-gateway"
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", link)
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", "/opt/Kiro Crew/kirocrew")
        resolved = svc_macos.kirocrew_bin()
        assert " " in resolved, "the spaced override must survive resolution"
        svc_macos.write_live_program(svc_macos.render_live_program(resolved))
        script = link.read_text()
        assert f"exec '{resolved}' \"$@\"" in script
        assert os.access(link, os.X_OK), "launchd must be able to exec it"

    def test_live_program_escapes_a_single_quote_in_the_path(self):
        # A path containing ' would otherwise terminate the shell quoting and
        # turn the rest of the path into separate argv words.
        from kiro_crew.service import macos as svc_macos

        script = svc_macos.render_live_program("/opt/it's/kirocrew")
        assert """exec '/opt/it'\\''s/kirocrew' "$@\"""" in script

    @pytest.mark.skipif(
        os.name != "posix",
        reason="real-symlink test for macOS-only code; see the test above",
    )
    def test_write_live_program_is_atomic_and_leaves_no_temp_files(self, monkeypatch, tmp_path):
        """Rewriting must never expose a partial or non-executable launcher.

        The agent can be kickstarted at any moment, so the write goes through a
        temp sibling that is chmod'd before the rename.
        """
        from kiro_crew.service import macos as svc_macos

        link = tmp_path / "live-gateway"
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", link)
        svc_macos.write_live_program(svc_macos.render_live_program("/first/kirocrew"))
        svc_macos.write_live_program(svc_macos.render_live_program("/second/kirocrew"))
        assert "'/second/kirocrew'" in link.read_text()
        assert "'/first/kirocrew'" not in link.read_text()
        assert os.access(link, os.X_OK)
        # No temp siblings left behind.
        assert [p.name for p in tmp_path.iterdir()] == ["live-gateway"]


@pytest.mark.skipif(os.name != "posix", reason="the service PATH is colon-joined POSIX paths")
class TestServicePathMiseShims:
    """The baked service PATH carries mise's shims ahead of the system dirs.

    The unit keeps its PATH until the next ``service install``, so a Node that
    mise installs after the install is reachable only through the shims; without
    them a ``#!/usr/bin/env node`` adapter runs the system Node instead.
    """

    @pytest.fixture(autouse=True)
    def _linux_without_mise_overrides(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(common.sys, "platform", "linux")
        _floor_monkeypatch.delenv("MISE_DATA_DIR", raising=False)
        _floor_monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    def test_shims_are_added_when_the_installer_path_lacks_them(self, monkeypatch):
        installer = ["/opt/tools/bin", "/usr/bin", "/bin"]
        monkeypatch.setenv("PATH", ":".join(installer))

        dirs = service_environment("/home/tester")["PATH"].split(":")

        shims = "/home/tester/.local/share/mise/shims"
        assert dirs[:3] == ["/home/tester/.local/bin", shims, "/usr/local/bin"]
        assert dirs.index(shims) < dirs.index("/usr/bin")
        assert all(p in dirs for p in installer)
        assert len(dirs) == len(set(dirs))

    def test_installer_shims_behind_usr_bin_move_ahead_of_it(self, monkeypatch):
        shims = "/home/tester/.local/share/mise/shims"
        monkeypatch.setenv("PATH", f"/usr/bin:{shims}:/opt/tools/bin")

        dirs = common.service_path("/home/tester").split(":")

        assert dirs.count(shims) == 1
        assert dirs.index(shims) < dirs.index("/usr/bin")
        assert "/opt/tools/bin" in dirs

    def test_installer_nvm_bin_behind_usr_bin_moves_ahead_of_it(self, monkeypatch):
        nvm = "/home/tester/.nvm/versions/node/v22.22.2/bin"
        monkeypatch.setenv("PATH", f"/usr/bin:/opt/tools/bin:{nvm}")

        dirs = common.service_path("/home/tester").split(":")

        assert dirs.count(nvm) == 1
        assert dirs.index(nvm) < dirs.index("/usr/local/bin") < dirs.index("/usr/bin")
        assert "/opt/tools/bin" in dirs

    def test_nvm_bin_follows_the_mise_shims(self, monkeypatch):
        shims = "/home/tester/.local/share/mise/shims"
        nvm = "/home/tester/.nvm/versions/node/v24.1.0/bin"
        monkeypatch.setenv("PATH", f"/usr/bin:{nvm}")

        dirs = common.service_path("/home/tester").split(":")

        assert dirs[:4] == ["/home/tester/.local/bin", shims, nvm, "/usr/local/bin"]

    def test_xdg_nvm_root_is_promoted(self, monkeypatch):
        nvm = "/home/tester/.config/nvm/versions/node/v24.1.0/bin"
        monkeypatch.setenv("PATH", f"/usr/bin:{nvm}")

        dirs = common.service_path("/home/tester").split(":")

        assert dirs.index(nvm) < dirs.index("/usr/bin")

    def test_custom_nvm_dir_is_promoted(self, monkeypatch):
        nvm = "/opt/tools/node-manager/versions/node/v22.22.2/bin"
        monkeypatch.setenv("NVM_DIR", "/opt/tools/node-manager")
        monkeypatch.setenv("PATH", f"/usr/bin:{nvm}")

        dirs = common.service_path("/home/tester").split(":")

        assert dirs.index(nvm) < dirs.index("/usr/bin")

    @pytest.mark.parametrize(
        "entry",
        [
            "/home/tester/.nvm/versions/node/v22.22.2",  # version dir, not its bin
            "/home/tester/.nvm/bin",  # not a versioned Node
            "/opt/node/v22/bin",  # not under an nvm root
            "/opt/other/versions/node/v22/bin",  # nvm layout, but no nvm root
            ".nvm/versions/node/v22.22.2/bin",  # relative
        ],
    )
    def test_non_nvm_entries_are_not_promoted(self, monkeypatch, entry):
        monkeypatch.delenv("NVM_DIR", raising=False)
        monkeypatch.setenv("PATH", f"/usr/bin:{entry}")

        dirs = common.service_path("/home/tester").split(":")

        # Not ahead of the system dirs; the relative one is not kept at all.
        assert entry not in dirs[: dirs.index("/usr/bin")]
        assert (entry in dirs) is entry.startswith("/")

    def test_mise_data_dir_is_honoured(self, monkeypatch):
        monkeypatch.setenv("MISE_DATA_DIR", "/data/mise")
        monkeypatch.setenv("PATH", "/usr/bin")

        dirs = common.service_path("/home/tester").split(":")

        assert dirs[1] == "/data/mise/shims"
        assert "/home/tester/.local/share/mise/shims" not in dirs

    @pytest.mark.parametrize("data_dir", ["rel/mise", "/a:/b"])
    def test_unusable_mise_data_dir_adds_nothing(self, monkeypatch, data_dir):
        monkeypatch.setenv("MISE_DATA_DIR", data_dir)
        monkeypatch.setenv("PATH", "/usr/bin")

        path = common.service_path("/home/tester")

        assert path == "/home/tester/.local/bin:/usr/local/bin:/usr/bin:/bin"


@pytest.mark.skipif(os.name != "posix", reason="the service PATH is colon-joined POSIX paths")
class TestLaunchdServicePath:
    """The plist PATH leads with mise's shims and nvm's dirs, as the unit does.

    A LaunchAgent starts with only this PATH, and every MCP child runs on
    ``env.augmented_path`` over it. With the installer's nvm dir behind
    ``/bin``, a Node in ``/opt/homebrew/bin`` or ``/usr/local/bin``, or nvm's
    newest version, ran the user's servers instead of the Node their shell had
    selected.
    """

    _NVM = "/Users/tester/.nvm/versions/node/v22.22.2/bin"

    @pytest.fixture(autouse=True)
    def _darwin_without_overrides(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(common.sys, "platform", "darwin")
        for name in ("MISE_DATA_DIR", "XDG_DATA_HOME", "NVM_DIR", "KIROCREW_NODE_BIN_DIR"):
            _floor_monkeypatch.delenv(name, raising=False)

    def test_without_nvm_only_the_mise_shims_are_added(self, monkeypatch):
        monkeypatch.setenv("PATH", "/usr/bin")

        path = common.service_path("/Users/tester")

        assert path == (
            "/Users/tester/.local/bin:/Users/tester/.local/share/mise/shims"
            ":/usr/local/bin:/usr/bin:/bin"
        )

    def test_installer_nvm_bin_leads_homebrew_and_the_system_dirs(self, monkeypatch):
        monkeypatch.setenv("PATH", f"{self._NVM}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")

        dirs = common.service_path("/Users/tester").split(":")

        assert dirs == [
            "/Users/tester/.local/bin",
            "/Users/tester/.local/share/mise/shims",
            self._NVM,
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
        ]

    def test_sudo_reads_no_nvm_install_from_the_home(self, monkeypatch):
        monkeypatch.setenv("SUDO_USER", "tester")
        monkeypatch.setattr(
            common, "_sudo_user_nvm_bin_dirs", lambda home: pytest.fail("Linux-only lookup")
        )
        monkeypatch.setenv("PATH", "/var/root/.local/bin:/usr/bin")

        dirs = common.service_path("/Users/tester").split(":")

        assert "/opt/homebrew/bin" not in dirs

    def test_mcp_children_resolve_the_installers_nvm_node_first(self, monkeypatch, tmp_path):
        from kiro_crew import env

        home = str(tmp_path)
        nvm = tmp_path / ".nvm" / "versions" / "node"
        for version in ("v22.22.2", "v24.1.0"):
            (nvm / version / "bin").mkdir(parents=True)
        selected, newer = str(nvm / "v22.22.2" / "bin"), str(nvm / "v24.1.0" / "bin")
        monkeypatch.setenv("HOME", home)
        monkeypatch.setenv("PATH", f"{selected}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        env._node_all_bin_dirs.cache_clear()
        try:
            dirs = env.augmented_path(common.service_path(home)).split(":")
        finally:
            env._node_all_bin_dirs.cache_clear()

        first = dirs.index(selected)
        assert first < dirs.index("/opt/homebrew/bin") < dirs.index("/usr/local/bin")
        assert first < dirs.index(newer)


def test_installer_path_is_split_on_the_host_separator(monkeypatch):
    """A Windows ``PATH`` splits on ``;``, so ``C:\\ghcup\\bin`` stays one entry.

    A ``:`` split cuts it into ``\\ghcup\\bin;C``, which ``realpath`` reads as
    a UNC share. Entries that do not start with ``/`` never reach the persisting
    step (:func:`common.inheritable_path_entry`), so the drive-letter entries
    here are spelled ``/c:/...``, which a ``:`` split would still cut.
    """
    seen: list[str] = []

    def record(entry, home):
        seen.append(entry)
        return entry

    monkeypatch.setattr(common, "_persistable_path_entry", record)
    monkeypatch.setattr(common.os, "pathsep", ";")
    monkeypatch.setattr(common.sys, "platform", "win32")
    monkeypatch.setenv("PATH", r"/c:/ghcup/bin;/c:/Windows/system32")

    common.service_path("/home/tester")

    assert seen == [r"/c:/ghcup/bin", r"/c:/Windows/system32"]


@pytest.mark.skipif(os.name != "posix", reason="the service PATH is colon-joined POSIX paths")
class TestInheritedPathEntries:
    """The unit ``PATH`` keeps only inherited entries any process can search.

    A relative entry is searched against the working directory of whichever
    process the service starts, so a checkout's ``node_modules/.bin`` could
    shadow a configured tool; an entry with a control character cannot be
    written into a unit at all. ``cutover_path`` drops both the same way.
    """

    @pytest.fixture(autouse=True)
    def _linux_without_mise_overrides(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(common.sys, "platform", "linux")
        _floor_monkeypatch.delenv("MISE_DATA_DIR", raising=False)
        _floor_monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    def test_relative_entries_are_dropped_and_absolute_ones_keep_their_order(self, monkeypatch):
        absolute = ["/opt/tools/bin", "/usr/bin", "/bin", "/opt/tools/bin", "/home/tester/bin"]
        monkeypatch.setenv("PATH", ":".join(absolute))
        expected = common.service_path("/home/tester")

        mixed = ["node_modules/.bin", ".", "/opt/tools/bin", "bin", "/usr/bin", "", "~/bin"]
        monkeypatch.setenv("PATH", ":".join(mixed + ["/bin", "/opt/tools/bin", "/home/tester/bin"]))

        assert common.service_path("/home/tester") == expected
        assert all(entry.startswith("/") for entry in expected.split(":"))

    def test_an_entry_is_checked_before_it_is_rewritten(self, monkeypatch):
        """A Toolbox version dir is persisted as ``~/.toolbox/bin``; a broken one
        is dropped, not turned into that clean dir."""
        monkeypatch.setenv("PATH", "/home/tester/.toolbox/tools/demo/1\t0/bin:/usr/bin")

        dirs = common.service_path("/home/tester").split(":")

        assert "/home/tester/.toolbox/bin" not in dirs
        assert all("\t" not in entry for entry in dirs)

    @pytest.mark.parametrize("user_scope", [False, True])
    def test_a_control_character_entry_is_dropped_from_the_rendered_unit(
        self, monkeypatch, user_scope
    ):
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setenv("PATH", "/opt/a\tb:/opt/tools/bin:/usr/bin:/bin")
        gid_result = MagicMock(returncode=0, stdout="tester\n", stderr="")
        with (
            patch(
                "kiro_crew.service.common.shutil.which",
                return_value="/home/u/.toolbox/bin/kirocrew",
            ),
            patch("kiro_crew.service.linux.subprocess.run", return_value=gid_result),
        ):
            unit = svc_linux.render_unit(user_scope=user_scope)

        (path_line,) = [ln for ln in unit.splitlines() if ln.startswith('Environment="PATH=')]
        entries = path_line[len('Environment="PATH=') : -1].split(":")
        assert "/opt/tools/bin" in entries
        assert all(entry.startswith("/") and "\t" not in entry for entry in entries)
