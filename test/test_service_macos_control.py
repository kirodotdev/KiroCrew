"""Tests for the macOS service's control paths under launchd.

Install, uninstall, stop, restart, status and is_active, the launcher self-heal,
and the rule that only the real instance repairs the shared launcher.
"""

from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _clear_sudo_user,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
    _restart_settle_without_waiting,
)

from conftest import make_dir_link, requires_symlinks
from kiro_crew.service.common import LAUNCHD_LABEL


class TestMacOSControlPaths:
    """Cover uninstall, stop, status, is_active for macOS / launchd."""

    def test_install_unloads_existing_plist_before_writing(self, tmp_path, monkeypatch):
        """Re-running install on a host that already has the plist loaded
        should boot it out first, then write+bootstrap. Otherwise the new
        plist wouldn't take effect."""
        from kiro_crew.service import macos as svc_macos

        plist_dir = tmp_path / "LaunchAgents"
        plist_path = plist_dir / f"{LAUNCHD_LABEL}.plist"
        log_dir = tmp_path / "Logs"
        plist_dir.mkdir(parents=True)
        # Pre-create the plist so install hits the bootout-first branch.
        plist_path.write_text("<plist/>")
        monkeypatch.setattr(svc_macos, "PLIST_DIR", plist_dir)
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        monkeypatch.setattr(svc_macos, "LOG_DIR", log_dir)
        monkeypatch.setattr(svc_macos, "STDOUT_LOG", log_dir / "gateway.log")
        monkeypatch.setattr(svc_macos, "STDERR_LOG", log_dir / "gateway.err")
        # Every stubbed `print` answers "still loaded"; skip the settle wait.
        monkeypatch.setattr(svc_macos, "_BOOTOUT_SETTLE_SECS", 0.0)

        ok = MagicMock(returncode=0, stdout="", stderr="")
        with (
            patch(
                "kiro_crew.service.common.shutil.which",
                return_value="/opt/homebrew/bin/kirocrew",
            ),
            patch("kiro_crew.service.macos.subprocess.run", return_value=ok) as run,
        ):
            svc_macos.install()
        called = [c.args[0] for c in run.call_args_list]
        # The bootout must come BEFORE the bootstrap for the new plist to take effect.
        unload_idx = next(i for i, c in enumerate(called) if c[:2] == ["launchctl", "bootout"])
        load_idx = next(i for i, c in enumerate(called) if c[:2] == ["launchctl", "bootstrap"])
        assert unload_idx < load_idx

    def test_install_writes_a_launcher_that_runs_the_toolbox_launcher(self, tmp_path, monkeypatch):
        """A Toolbox install's launcher must survive the update that removes its version dir."""
        from kiro_crew.service import macos as svc_macos

        plist_dir = tmp_path / "LaunchAgents"
        log_dir = tmp_path / "Logs"
        launcher = tmp_path / "live-gateway"
        monkeypatch.setattr(svc_macos, "PLIST_DIR", plist_dir)
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_dir / f"{LAUNCHD_LABEL}.plist")
        monkeypatch.setattr(svc_macos, "LOG_DIR", log_dir)
        monkeypatch.setattr(svc_macos, "STDOUT_LOG", log_dir / "gateway.log")
        monkeypatch.setattr(svc_macos, "STDERR_LOG", log_dir / "gateway.err")
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", launcher)
        monkeypatch.setattr(svc_macos, "_BOOTOUT_SETTLE_SECS", 0.0)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        versioned, stable = TestEnsureLiveProgram._toolbox(tmp_path)
        monkeypatch.setattr(svc_macos.sys, "executable", str(Path(versioned).parent / "python3"))

        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=ok):
            svc_macos.install()

        assert launcher.read_text() == svc_macos.render_live_program(stable)

    def test_uninstall_unloads_and_removes_plist(self, tmp_path, monkeypatch):
        from kiro_crew.service import macos as svc_macos

        plist_dir = tmp_path / "LaunchAgents"
        plist_path = plist_dir / f"{LAUNCHD_LABEL}.plist"
        plist_dir.mkdir(parents=True)
        plist_path.write_text("<plist/>")
        data_home = tmp_path / "crew-home"
        data_home.mkdir()
        sentinel = data_home / "memory.db"
        sentinel.write_text("user data")
        monkeypatch.setenv("KIROCREW_HOME", str(data_home))
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)

        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=ok) as run:
            svc_macos.uninstall()
        assert not plist_path.exists()
        called = [c.args[0] for c in run.call_args_list]
        uid = getattr(os, "getuid", lambda: -1)()
        assert ["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"] in called
        assert sentinel.read_text() == "user data"

    def test_uninstall_reports_the_domain_that_still_holds_the_agent(self, tmp_path, monkeypatch):
        """A refused bootout leaves the agent loaded: uninstall names the
        domain holding it (here user/<uid>, an SSH install) and still removes
        the plist and the launcher."""
        from kiro_crew.service import macos as svc_macos

        plist_path = tmp_path / f"{LAUNCHD_LABEL}.plist"
        plist_path.write_text("<plist/>")
        launcher = tmp_path / "kirocrew-live"
        launcher.write_text("#!/bin/sh\n")
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", launcher)
        gui, user = svc_macos._legacy_domains()

        def _print(argv, **_kw):
            if argv[-1] == f"{user}/{LAUNCHD_LABEL}":
                return MagicMock(returncode=0, stdout="state = running\n", stderr="")
            return MagicMock(returncode=113, stdout="", stderr="Could not find service")

        with (
            patch.object(svc_macos, "_bootout", return_value=False),
            patch("kiro_crew.service.macos.subprocess.run", side_effect=_print),
        ):
            assert svc_macos.uninstall() == user
        assert not plist_path.exists()
        assert not launcher.exists()

    def test_uninstall_retry_still_reports_a_loaded_agent(self, tmp_path, monkeypatch):
        """A refused run already removed the plist; running uninstall again
        must not report success while launchd still holds the job."""
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setattr(svc_macos, "PLIST_PATH", tmp_path / "missing.plist")
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "kirocrew-live")
        loaded = MagicMock(returncode=0, stdout="state = running\n", stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=loaded):
            assert svc_macos.uninstall() == svc_macos._legacy_domains()[0]

    def test_uninstall_of_an_agent_never_loaded_succeeds(self, tmp_path, monkeypatch):
        """False from _bootout also means nothing was loaded: that is a clean
        uninstall, not a failure."""
        from kiro_crew.service import macos as svc_macos

        plist_path = tmp_path / f"{LAUNCHD_LABEL}.plist"
        plist_path.write_text("<plist/>")
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "kirocrew-live")

        absent = MagicMock(returncode=113, stdout="", stderr="Could not find service")
        with (
            patch.object(svc_macos, "_bootout", return_value=False),
            patch("kiro_crew.service.macos.subprocess.run", return_value=absent),
        ):
            assert svc_macos.uninstall() is None
        assert not plist_path.exists()

    def test_uninstall_does_not_probe_after_an_accepted_bootout(self, tmp_path, monkeypatch):
        """An accepted bootout is asynchronous: a probe right after it could
        still see the leaving job, so a clean uninstall never asks."""
        from kiro_crew.service import macos as svc_macos

        plist_path = tmp_path / f"{LAUNCHD_LABEL}.plist"
        plist_path.write_text("<plist/>")
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "kirocrew-live")
        with (
            patch.object(svc_macos, "_bootout", return_value=True),
            patch("kiro_crew.service.macos.subprocess.run") as run,
        ):
            assert svc_macos.uninstall() is None
        run.assert_not_called()

    def test_uninstall_with_nothing_installed_only_asks_launchd(self, tmp_path, monkeypatch):
        """Nothing installed: uninstall asks launchd, boots nothing out and
        reports success."""
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setattr(svc_macos, "PLIST_PATH", tmp_path / "missing.plist")
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "kirocrew-live")
        absent = MagicMock(returncode=113, stdout="", stderr="Could not find service")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=absent) as run:
            assert svc_macos.uninstall() is None
        verbs = [c.args[0][1] for c in run.call_args_list]
        assert verbs and set(verbs) == {"print"}

    def test_uninstall_idempotent_when_plist_missing(self, tmp_path, monkeypatch):
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setattr(svc_macos, "PLIST_PATH", tmp_path / "missing.plist")
        monkeypatch.setattr(svc_macos, "_loaded_domain", lambda: None)
        live = tmp_path / "kirocrew-live"
        live.write_text("#!/bin/sh\n")
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", live)
        with patch("kiro_crew.service.macos.subprocess.run") as run:
            assert svc_macos.uninstall() is None
        assert not live.exists()
        run.assert_not_called()

    def test_is_active_returns_false_when_launchctl_errors(self):
        from kiro_crew.service import macos as svc_macos

        not_loaded = MagicMock(returncode=1, stdout="", stderr="not loaded")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=not_loaded):
            assert svc_macos.is_active() is False

    def test_is_active_returns_true_with_pid_in_output(self):
        from kiro_crew.service import macos as svc_macos

        loaded = MagicMock(
            returncode=0,
            stdout='{\n\t"PID" = 1234;\n\t"Label" = "dev.kirocrew.gateway";\n}\n',
            stderr="",
        )
        with patch("kiro_crew.service.macos.subprocess.run", return_value=loaded):
            assert svc_macos.is_active() is True

    def test_is_active_returns_true_when_loaded_without_pid_line(self):
        """`launchctl list <label>` succeeds even if the agent is loaded
        but not running. We treat that as active so callers don't trip
        over a transient state."""
        from kiro_crew.service import macos as svc_macos

        loaded_no_pid = MagicMock(
            returncode=0,
            stdout='{\n\t"Label" = "dev.kirocrew.gateway";\n}\n',
            stderr="",
        )
        with patch("kiro_crew.service.macos.subprocess.run", return_value=loaded_no_pid):
            assert svc_macos.is_active() is True

    @pytest.mark.parametrize(
        ("returncode", "stdout", "up"),
        [
            (0, '{\n\t"PID" = 1234;\n\t"Label" = "dev.kirocrew.gateway";\n}\n', True),
            (0, '{\n\t"LastExitStatus" = 256;\n\t"Label" = "dev.kirocrew.gateway";\n}\n', False),
            (0, '{\n\t"PID" = -;\n\t"Label" = "dev.kirocrew.gateway";\n}\n', False),
            (113, "", False),
        ],
    )
    def test_is_up_needs_a_running_pid(self, returncode, stdout, up):
        """``status`` health: loaded without a PID (crashed, throttled) is down."""
        from kiro_crew.service import macos as svc_macos

        res = MagicMock(returncode=returncode, stdout=stdout, stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=res):
            assert svc_macos.is_up() is up

    def test_stop_unloads_plist_when_present(self, tmp_path, monkeypatch):
        # ``launchctl stop`` would just send SIGTERM and KeepAlive would
        # restart the agent immediately. ``bootout`` removes the job from its
        # domain, so there is nothing to respawn, while leaving the plist
        # enabled for the next login.
        from kiro_crew.service import macos as svc_macos

        plist_path = tmp_path / "agent.plist"
        plist_path.write_text("<plist/>")
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=ok) as run:
            assert svc_macos.stop() is True
        called = [c.args[0] for c in run.call_args_list]
        uid = getattr(os, "getuid", lambda: -1)()
        assert ["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"] in called
        # Crucially, we should NOT have called `launchctl stop`.
        assert not any(c[:2] == ["launchctl", "stop"] for c in called)

    def test_stop_no_op_when_plist_absent(self, tmp_path, monkeypatch):
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setattr(svc_macos, "PLIST_PATH", tmp_path / "missing.plist")
        with patch("kiro_crew.service.macos.subprocess.run") as run:
            assert svc_macos.stop() is False
        run.assert_not_called()

    def test_restart_kickstarts_the_service_target(self, tmp_path, monkeypatch):
        # ``launchctl restart`` is deprecated and behaves like ``stop`` under
        # KeepAlive (SIGTERM, immediate respawn — no plist re-read). The former
        # implementation used a transient unload+load, which cannot be issued
        # from INSIDE the gateway: the unload SIGTERMs the caller, so the load
        # never runs and the agent stays down. ``kickstart -k`` is performed by
        # launchd itself, so it survives the caller's death — the property Dev
        # Fleet's Restart control depends on.
        from kiro_crew.service import macos as svc_macos

        plist_path = tmp_path / "agent.plist"
        plist_path.write_text("<plist/>")
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=ok) as run:
            assert svc_macos.restart() is True
        called = [c.args[0] for c in run.call_args_list]
        assert len(called) == 1, "restart must be a single launchd operation"
        argv = called[0]
        assert argv[:3] == ["launchctl", "kickstart", "-k"]
        # Addressed as gui/<uid>/<label>, what the modern verbs require.
        assert argv[3].startswith("gui/")
        assert argv[3].endswith(f"/{LAUNCHD_LABEL}")
        # No unload anywhere: an unload would kill the caller mid-restart.
        assert not any(c[:2] == ["launchctl", "unload"] for c in called)

    def test_restart_is_false_when_launchd_rejects_it(self, tmp_path, monkeypatch):
        """A rejected kickstart must not be reported as a restart."""
        from kiro_crew.service import macos as svc_macos

        plist_path = tmp_path / "agent.plist"
        plist_path.write_text("<plist/>")
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_path)
        bad = MagicMock(returncode=1, stdout="", stderr="no such service")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=bad):
            assert svc_macos.restart() is False

    def test_restart_no_op_when_plist_absent(self, tmp_path, monkeypatch):
        # Restart on an uninstalled service is a no-op rather than an
        # error. The CLI controller decides whether to fall back to the
        # foreground-gateway path; this layer just refuses to invent a
        # plist that doesn't exist.
        from kiro_crew.service import macos as svc_macos

        monkeypatch.setattr(svc_macos, "PLIST_PATH", tmp_path / "missing.plist")
        with patch("kiro_crew.service.macos.subprocess.run") as run:
            assert svc_macos.restart() is False
        run.assert_not_called()

    def test_status_returns_launchctl_output_when_loaded(self):
        from kiro_crew.service import macos as svc_macos

        loaded = MagicMock(
            returncode=0,
            stdout='{\n\t"PID" = 1234;\n}\n',
            stderr="",
        )
        with patch("kiro_crew.service.macos.subprocess.run", return_value=loaded):
            out = svc_macos.status()
        assert "PID" in out

    def test_status_returns_friendly_message_when_not_loaded(self):
        from kiro_crew.service import macos as svc_macos

        not_loaded = MagicMock(returncode=1, stdout="", stderr="no entry")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=not_loaded):
            out = svc_macos.status()
        assert "not loaded" in out

    def test_kirocrew_bin_falls_back_to_argv0(self, monkeypatch):
        """If `kirocrew` is not on PATH, kirocrew_bin should resolve
        sys.argv[0] rather than crash."""
        from kiro_crew.service import common as svc_common

        monkeypatch.setattr(sys, "argv", ["/some/path/kirocrew"])
        with patch("kiro_crew.service.common.shutil.which", return_value=None):
            assert "kirocrew" in svc_common.kirocrew_bin()


class TestEnsureLiveProgram:
    """Self-heal for a deleted launchd launcher.

    The repair has to be surgical: re-running `service install` also restores the
    launcher, but it rewrites the plist and so throws away operator-added
    EnvironmentVariables. These lock in that only the launcher half moves, and
    that the helper stays quiet where there is no agent to repair.
    """

    def _agent(self, monkeypatch, tmp_path, *, indirected=True, fmt=None):
        from kiro_crew.service import macos as svc_macos

        launcher = tmp_path / "live-gateway"
        plist = tmp_path / "dev.kirocrew.gateway.plist"
        target = str(launcher) if indirected else "/usr/local/bin/kirocrew"
        # A REAL plist, in either wire format: launchd accepts XML and binary
        # alike, and the reconcile must not care which one it is handed.
        plist.write_bytes(
            plistlib.dumps(
                {
                    "Label": "dev.kirocrew.gateway",
                    "EnvironmentVariables": {"KIROCREW_PORT": "5477"},
                    "ProgramArguments": [target, "gateway", "--no-open"],
                },
                fmt=fmt or plistlib.FMT_XML,
            )
        )
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", launcher)
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist)
        return svc_macos, launcher, plist

    def test_reads_a_binary_plist_rather_than_assuming_utf8_text(self, monkeypatch, tmp_path):
        """launchd plists are legitimately binary or UTF-16.

        This runs during gateway startup, so decoding one as UTF-8 text would
        raise UnicodeDecodeError and take the whole gateway down over a check
        that only decides whether to rewrite a launcher.
        """
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path, fmt=plistlib.FMT_BINARY)
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(self._exe(tmp_path / "bin" / "kirocrew")))

        assert svc.ensure_live_program() is True
        assert launcher.exists()

    def test_writes_nothing_when_the_plist_is_not_a_plist(self, monkeypatch, tmp_path):
        """Garbage at the plist path must be declined, not raised through."""
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.write_bytes(b"\x00\x01 not a plist at all")

        assert svc.ensure_live_program() is False
        assert not launcher.exists()

    def test_a_malformed_xml_plist_cannot_take_the_gateway_down(self, monkeypatch, tmp_path):
        """An unescaped `&` in a hand-added value is the ordinary way to get one.

        plistlib surfaces that as xml.parsers.expat.ExpatError, whose base is
        Exception — and this runs at gateway startup, so anything escaping here is
        a crash loop under launchd KeepAlive rather than a skipped check.
        """
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.write_bytes(
            b'<?xml version="1.0"?><plist version="1.0"><dict>'
            b"<key>Label</key><string>a & b</string></dict></plist>"
        )

        assert svc.ensure_live_program() is False
        assert not launcher.exists()

    def test_a_plist_whose_root_is_an_array_is_declined(self, monkeypatch, tmp_path):
        """A plist root may legally be an array, which has no .get()."""
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.write_bytes(plistlib.dumps(["not", "a", "dict"]))

        assert svc.ensure_live_program() is False
        assert not launcher.exists()

    def test_a_non_list_program_arguments_is_declined(self, monkeypatch, tmp_path):
        """ProgramArguments carries no type guarantee either."""
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.write_bytes(plistlib.dumps({"ProgramArguments": "just a string"}))

        assert svc.ensure_live_program() is False
        assert not launcher.exists()

    @staticmethod
    def _exe(path: Path) -> Path:
        """An executable stub — the repair now refuses a non-executable target."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)  # fmt: skip
        return path

    def test_restores_a_deleted_launcher_and_leaves_the_plist_untouched(
        self, monkeypatch, tmp_path
    ):
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        pinned = self._exe(tmp_path / "opt" / "kirocrew")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(pinned))
        # Read the target back off the resolver rather than restating a literal:
        # kirocrew_bin() absolutizes, so the path SHAPE differs per platform
        # (Windows resolves a rooted POSIX path to a drive-qualified one).
        resolved = svc.kirocrew_bin()
        before = plist.read_bytes()

        assert svc.ensure_live_program() is True

        assert f"exec '{resolved}' \"$@\"" in launcher.read_text()
        assert os.access(launcher, os.X_OK), "launchd must be able to exec it"
        # The whole reason this exists rather than deferring to `service install`.
        assert plist.read_bytes() == before
        assert b"5477" in plist.read_bytes()

    @pytest.mark.skipif(
        os.name != "posix",
        reason="os.access(X_OK) has no permission meaning for a .py file on "
        "Windows, and this reconcile only ever runs on darwin",
    )
    def test_refuses_to_write_a_launcher_that_execs_a_non_executable(self, monkeypatch, tmp_path):
        """`python -m kiro_crew` with no console script resolves to `__main__.py`.

        Writing that would leave launchd unable to spawn the agent AND suppress
        every later repair, since the launcher would then exist — the self-heal
        would cement the broken state. Refusing keeps the next run able to fix it.
        """
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        not_exec = tmp_path / "pkg" / "__main__.py"
        not_exec.parent.mkdir()
        not_exec.write_text("# a module, not a program\n")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(not_exec))

        with pytest.raises(OSError, match="not an executable file"):
            svc.ensure_live_program()

        assert not launcher.exists(), "a later repair must still be possible"

    def test_refuses_rather_than_falling_back_to_path(self, monkeypatch, tmp_path):
        """No sibling script and no override: refuse, never resolve through PATH.

        PATH cannot answer "which install is running", so an unrelated or older
        `kirocrew` ahead of this one would be persisted into the agent — the
        mismatch this repair exists to end, recreated by the repair.
        """
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        stray = self._exe(tmp_path / "stray" / "kirocrew")
        from kiro_crew.service import common as svc_common

        monkeypatch.setattr(svc_common.shutil, "which", lambda _n: str(stray))
        # An interpreter directory with NO kirocrew beside it.
        bare = tmp_path / "bare"
        bare.mkdir()
        monkeypatch.setattr(svc.sys, "executable", str(bare / "python"))

        with pytest.raises(OSError, match="no kirocrew console script"):
            svc.ensure_live_program()

        assert not launcher.exists()

    def test_targets_the_repairing_install_not_whatever_path_finds(self, monkeypatch, tmp_path):
        """A stray `kirocrew` earlier on PATH must not be baked into the launcher.

        Restoring the agent onto some OTHER install is a quieter version of the
        mismatch this repair exists to end, so the target comes from the running
        interpreter rather than from PATH resolution.
        """
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        stray = self._exe(tmp_path / "stray" / "kirocrew")
        # kirocrew_bin() lives in service.common and resolves through ITS shutil.
        from kiro_crew.service import common as svc_common

        monkeypatch.setattr(svc_common.shutil, "which", lambda _n: str(stray))
        # The console script that ships beside the running interpreter.
        mine = self._exe(tmp_path / "mine" / ("kirocrew.exe" if os.name == "nt" else "kirocrew"))
        monkeypatch.setattr(svc.sys, "executable", str(mine.parent / "python"))

        assert svc.ensure_live_program() is True

        script = launcher.read_text()
        assert str(mine) in script
        assert str(stray) not in script

    def test_an_explicit_service_bin_override_still_wins(self, monkeypatch, tmp_path):
        """Pinning the service Program is operator intent, not PATH shadowing."""
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        pinned = self._exe(tmp_path / "pinned" / "kirocrew")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(pinned))
        resolved = svc.kirocrew_bin()

        assert svc.ensure_live_program() is True

        assert f"exec '{resolved}' \"$@\"" in launcher.read_text()

    def test_is_a_noop_when_the_launcher_is_already_there(self, monkeypatch, tmp_path):
        """An existing launcher may carry a Dev Fleet cutover — never clobber it."""
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        launcher.write_text(
            "#!/bin/sh\ncd '/wt/live' || exit 1\nexec '/wt/live/.venv/bin/kirocrew' \"$@\"\n"
        )

        assert svc.ensure_live_program() is False
        assert "/wt/live" in launcher.read_text()

    @classmethod
    def _toolbox(cls, tmp_path, *, launcher=True):
        """A Toolbox layout: one version dir and, optionally, the shared launcher."""
        name = "kirocrew.exe" if os.name == "nt" else "kirocrew"
        versioned = cls._exe(
            tmp_path / "home" / ".toolbox" / "tools" / "kirocrew" / "1.2.3" / "bin" / name
        )
        stable = tmp_path / "home" / ".toolbox" / "bin" / name
        if launcher:
            cls._exe(stable)
        return str(versioned), str(stable)

    def test_restores_a_deleted_launcher_onto_the_toolbox_launcher(self, monkeypatch, tmp_path):
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, stable = self._toolbox(tmp_path)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(svc.sys, "executable", str(Path(versioned).parent / "python3"))

        assert svc.ensure_live_program() is True

        assert launcher.read_text() == svc.render_live_program(stable)

    def test_repoints_a_plain_launcher_off_a_toolbox_version_dir(self, monkeypatch, tmp_path):
        """A Toolbox update removes old version dirs; the agent must not name one."""
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        versioned, stable = self._toolbox(tmp_path)
        svc.write_live_program(svc.render_live_program(versioned), launcher)
        before = plist.read_bytes()

        assert svc.ensure_live_program() is True

        assert launcher.read_text() == svc.render_live_program(stable)
        assert os.access(launcher, os.X_OK)
        assert plist.read_bytes() == before

    def test_repoints_a_launcher_left_on_an_older_toolbox_version(self, monkeypatch, tmp_path):
        """A newer gateway started by hand still heals a launcher on an old version dir."""
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, stable = self._toolbox(tmp_path)
        newer = self._exe(Path(versioned).parents[2] / "1.2.4" / "bin" / Path(versioned).name)
        monkeypatch.setattr(svc.sys, "executable", str(newer.parent / "python3"))
        svc.write_live_program(svc.render_live_program(versioned), launcher)

        assert svc.ensure_live_program() is True
        assert launcher.read_text() == svc.render_live_program(stable)

    def test_repoints_a_launcher_whose_version_folder_is_already_gone(self, monkeypatch, tmp_path):
        """The update that broke the agent removed the folder; the heal must not need it."""
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, stable = self._toolbox(tmp_path)
        svc.write_live_program(svc.render_live_program(versioned), launcher)
        Path(versioned).unlink()

        assert svc.ensure_live_program() is True
        assert launcher.read_text() == svc.render_live_program(stable)

    def test_never_repoints_a_launcher_outside_toolbox(self, monkeypatch, tmp_path):
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        self._toolbox(tmp_path)
        name = "kirocrew.exe" if os.name == "nt" else "kirocrew"
        target = self._exe(tmp_path / "opt" / name)
        contents = svc.render_live_program(str(target))
        svc.write_live_program(contents, launcher)

        assert svc.ensure_live_program() is False
        assert launcher.read_text() == contents

    def test_keeps_a_toolbox_version_launcher_when_the_service_bin_is_pinned(
        self, monkeypatch, tmp_path
    ):
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, _stable = self._toolbox(tmp_path)
        contents = svc.render_live_program(versioned)
        svc.write_live_program(contents, launcher)
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", versioned)

        assert svc.ensure_live_program() is False
        assert launcher.read_text(encoding="utf-8") == contents

    def test_keeps_a_toolbox_version_launcher_when_toolbox_has_no_launcher(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, _stable = self._toolbox(tmp_path, launcher=False)
        svc.write_live_program(svc.render_live_program(versioned), launcher)

        assert svc.ensure_live_program() is False
        assert launcher.read_text() == svc.render_live_program(versioned)

    def test_never_repoints_a_cutover_launcher(self, monkeypatch, tmp_path):
        """A launcher with a working dir is a Dev Fleet cutover, whatever it execs."""
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, _stable = self._toolbox(tmp_path)
        cutover = svc.render_live_program(versioned, working_dir="/wt/live")
        svc.write_live_program(cutover, launcher)

        assert svc.ensure_live_program() is False
        assert launcher.read_text() == cutover

    def test_writes_nothing_when_no_agent_is_installed(self, monkeypatch, tmp_path):
        """No plist means no job whose launcher this would be — writing it is litter."""
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.unlink()

        assert svc.ensure_live_program() is False
        assert not launcher.exists()

    def test_writes_nothing_when_the_agent_bypasses_the_launcher(self, monkeypatch, tmp_path):
        """An older agent execs the binary directly; a launcher it never runs is litter."""
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path, indirected=False)

        assert svc.ensure_live_program() is False
        assert not launcher.exists()

    def test_without_restore_a_missing_launcher_stays_missing(self, monkeypatch, tmp_path):
        """The desktop bundle must never write a launcher that names itself."""
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, _stable = self._toolbox(tmp_path)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(svc.sys, "executable", str(Path(versioned).parent / "python3"))

        assert svc.ensure_live_program(restore_missing=False) is False
        assert not launcher.exists()

    def test_without_restore_a_launcher_on_a_gone_version_is_still_repointed(
        self, monkeypatch, tmp_path
    ):
        """The report: a launcher an older install wrote names a version folder a
        Toolbox update removed, and only the bundle's gateway can start to heal it."""
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, stable = self._toolbox(tmp_path)
        svc.write_live_program(svc.render_live_program(versioned), launcher)
        Path(versioned).unlink()

        assert svc.ensure_live_program(restore_missing=False) is True
        assert launcher.read_text() == svc.render_live_program(stable)


class TestLauncherNotes:
    """`service status` and `doctor` name a launcher that cannot start the gateway."""

    _agent = TestEnsureLiveProgram._agent
    _exe = staticmethod(TestEnsureLiveProgram._exe)
    _toolbox = TestEnsureLiveProgram._toolbox

    def test_a_launcher_on_a_removed_version_folder_names_the_reinstall(
        self, monkeypatch, tmp_path
    ):
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        versioned, _stable = self._toolbox(tmp_path)
        svc.write_live_program(svc.render_live_program(versioned), launcher)
        Path(versioned).unlink()

        notes = svc.launcher_notes()

        assert len(notes) == 1
        assert versioned in notes[0]
        assert "`kirocrew service install`" in notes[0]

    def test_a_headless_service_keeps_its_mode_in_the_command(self, monkeypatch, tmp_path):
        svc, launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.write_bytes(
            plistlib.dumps(
                {"ProgramArguments": [str(launcher), "gateway", "--no-open", "--headless"]}
            )
        )
        svc.write_live_program(svc.render_live_program(str(tmp_path / "gone" / "kirocrew")))

        (note,) = svc.launcher_notes()

        assert "`kirocrew service install --headless`" in note

    def test_a_missing_launcher_names_the_reinstall(self, monkeypatch, tmp_path):
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)

        (note,) = svc.launcher_notes()

        assert str(launcher) in note
        assert "`kirocrew service install`" in note

    def test_a_launcher_whose_program_is_there_says_nothing(self, monkeypatch, tmp_path):
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        target = self._exe(tmp_path / "opt" / "kirocrew")
        svc.write_live_program(svc.render_live_program(str(target)), launcher)

        assert svc.launcher_notes() == []

    def test_an_agent_that_bypasses_the_launcher_says_nothing(self, monkeypatch, tmp_path):
        svc, _launcher, _plist = self._agent(monkeypatch, tmp_path, indirected=False)

        assert svc.launcher_notes() == []

    def test_no_agent_says_nothing(self, monkeypatch, tmp_path):
        svc, _launcher, plist = self._agent(monkeypatch, tmp_path)
        plist.unlink()

        assert svc.launcher_notes() == []

    def test_status_ends_with_the_note(self, monkeypatch, tmp_path):
        svc, launcher, _plist = self._agent(monkeypatch, tmp_path)
        svc.write_live_program(svc.render_live_program(str(tmp_path / "gone" / "kirocrew")))
        loaded = MagicMock(returncode=0, stdout='{\n\t"LastExitStatus" = 32256;\n}', stderr="")

        with patch("kiro_crew.service.macos.subprocess.run", return_value=loaded):
            out = svc.status()

        assert out.startswith(loaded.stdout + "\n")
        assert out.rstrip("\n").endswith(svc.launcher_notes()[0])

    def test_doctor_repeats_the_note(self, monkeypatch, tmp_path):
        from kiro_crew.service import controller

        svc, _launcher, _plist = self._agent(monkeypatch, tmp_path)
        monkeypatch.setattr(controller, "current_platform", lambda: controller.Platform.LAUNCHD)

        assert controller.stale_unit_notes() == svc.launcher_notes() != []


class TestRestartRepairsADeadLauncher:
    """`kirocrew restart` kickstarts the loaded agent, so it heals a dead launcher first."""

    _agent = TestEnsureLiveProgram._agent
    _exe = staticmethod(TestEnsureLiveProgram._exe)
    _toolbox = TestEnsureLiveProgram._toolbox

    def _dead(self, monkeypatch, tmp_path, *, launcher=True):
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, live, _plist = self._agent(monkeypatch, tmp_path)
        versioned, stable = self._toolbox(tmp_path, launcher=launcher)
        svc.write_live_program(svc.render_live_program(versioned), live)
        Path(versioned).unlink()
        return svc, live, stable

    def test_a_launcher_on_a_removed_folder_is_repointed(self, monkeypatch, tmp_path):
        svc, live, stable = self._dead(monkeypatch, tmp_path)

        assert svc.repair_dead_launcher() is True
        assert live.read_text() == svc.render_live_program(stable)

    def test_without_the_toolbox_launcher_nothing_is_written(self, monkeypatch, tmp_path):
        svc, live, _stable = self._dead(monkeypatch, tmp_path, launcher=False)
        before = live.read_text()

        assert svc.repair_dead_launcher() is False
        assert live.read_text() == before

    def test_a_missing_launcher_is_not_created(self, monkeypatch, tmp_path):
        svc, live, _plist = self._agent(monkeypatch, tmp_path)
        self._toolbox(tmp_path)

        assert svc.repair_dead_launcher() is False
        assert not live.exists()

    def test_a_launcher_whose_program_is_there_is_left_alone(self, monkeypatch, tmp_path):
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, live, _plist = self._agent(monkeypatch, tmp_path)
        versioned, _stable = self._toolbox(tmp_path)
        contents = svc.render_live_program(versioned)
        svc.write_live_program(contents, live)

        assert svc.repair_dead_launcher() is False
        assert live.read_text() == contents

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
    def test_a_symlinked_launcher_is_left_alone(self, monkeypatch, tmp_path):
        svc, live, _stable = self._dead(monkeypatch, tmp_path)
        real = tmp_path / "real-launcher"
        live.rename(real)
        live.symlink_to(real)
        before = real.read_text()

        assert svc.repair_dead_launcher() is False
        assert live.is_symlink()
        assert real.read_text() == before

    def test_a_relative_target_is_left_alone(self, monkeypatch, tmp_path):
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        svc, live, _plist = self._agent(monkeypatch, tmp_path)
        self._toolbox(tmp_path)
        monkeypatch.chdir(tmp_path / "home")
        contents = svc.render_live_program(".toolbox/tools/kirocrew/0.0.1/bin/kirocrew")
        svc.write_live_program(contents, live)

        assert svc.repair_dead_launcher() is False
        assert live.read_text() == contents

    def _restart(self, monkeypatch, *, default_home):
        from kiro_crew import beacon
        from kiro_crew.service import controller, macos

        calls: list[str] = []
        monkeypatch.setattr(controller, "current_platform", lambda: controller.Platform.LAUNCHD)
        monkeypatch.setattr(beacon, "is_default_home", lambda: default_home)
        monkeypatch.setattr(macos, "is_loaded", lambda: True)
        monkeypatch.setattr(macos, "repair_dead_launcher", lambda: calls.append("repair"))
        monkeypatch.setattr(macos, "restart", lambda: calls.append("kickstart") or True)
        controller.restart_service()
        return calls

    def test_restart_repairs_before_it_kickstarts(self, monkeypatch):
        assert self._restart(monkeypatch, default_home=True) == ["repair", "kickstart"]

    def test_a_dev_home_restart_never_touches_the_launcher(self, monkeypatch):
        assert self._restart(monkeypatch, default_home=False) == ["kickstart"]

    @pytest.mark.parametrize("error", [OSError, AttributeError])
    def test_a_repair_that_fails_still_restarts(self, monkeypatch, error):
        from kiro_crew import beacon
        from kiro_crew.service import controller, macos

        def boom():
            raise error("unreadable plist")

        monkeypatch.setattr(controller, "current_platform", lambda: controller.Platform.LAUNCHD)
        monkeypatch.setattr(beacon, "is_default_home", lambda: True)
        monkeypatch.setattr(macos, "is_loaded", lambda: True)
        monkeypatch.setattr(macos, "repair_dead_launcher", boom)
        monkeypatch.setattr(macos, "restart", lambda: True)

        assert controller.restart_service()


class TestLauncherFollowsTheStableLinkFromTheInstallerVenv:
    """A launcher written from the installer's ``crew-venv`` execs ``crew-venv-current``.

    An in-app update installs the next version beside the installer's venv and
    repoints only the link, so a launcher naming the venv itself keeps starting
    the version the installer put there.
    """

    SCRIPT = "kirocrew.exe" if os.name == "nt" else "kirocrew"

    def _layout(self, monkeypatch, tmp_path, *, link=True):
        legacy = tmp_path / "crew-venv"
        TestEnsureLiveProgram._exe(legacy / "bin" / self.SCRIPT)
        TestEnsureLiveProgram._exe(tmp_path / "crew-venv-1.2.3" / "bin" / self.SCRIPT)
        # `is_managed_tree` knows a versioned tree by this name on every platform.
        TestEnsureLiveProgram._exe(tmp_path / "crew-venv-1.2.3" / "bin" / "kirocrew")
        TestEnsureLiveProgram._exe(tmp_path / "crew-venv-1.2.3" / "bin" / "python3")
        stable = tmp_path / "crew-venv-current"
        if link:
            make_dir_link(stable, tmp_path / "crew-venv-1.2.3")
        monkeypatch.setenv("KIROCREW_VENV", str(legacy))
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        monkeypatch.setattr(sys, "executable", str(legacy / "bin" / "python3"))
        return legacy / "bin" / self.SCRIPT, stable / "bin" / self.SCRIPT

    def _install(self, monkeypatch, tmp_path):
        from kiro_crew.service import macos as svc_macos

        plist_dir = tmp_path / "LaunchAgents"
        log_dir = tmp_path / "Logs"
        launcher = tmp_path / "live-gateway"
        monkeypatch.setattr(svc_macos, "PLIST_DIR", plist_dir)
        monkeypatch.setattr(svc_macos, "PLIST_PATH", plist_dir / f"{LAUNCHD_LABEL}.plist")
        monkeypatch.setattr(svc_macos, "LOG_DIR", log_dir)
        monkeypatch.setattr(svc_macos, "STDOUT_LOG", log_dir / "gateway.log")
        monkeypatch.setattr(svc_macos, "STDERR_LOG", log_dir / "gateway.err")
        monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", launcher)
        monkeypatch.setattr(svc_macos, "_BOOTOUT_SETTLE_SECS", 0.0)
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("kiro_crew.service.macos.subprocess.run", return_value=ok):
            svc_macos.install()
        return svc_macos, launcher.read_text()

    def test_install_from_the_installer_venv_execs_the_link(self, monkeypatch, tmp_path):
        _legacy, through = self._layout(monkeypatch, tmp_path)

        svc, script = self._install(monkeypatch, tmp_path)

        assert script == svc.render_live_program(str(through))

    def test_install_keeps_the_installer_venv_when_there_is_no_link(self, monkeypatch, tmp_path):
        legacy, _through = self._layout(monkeypatch, tmp_path, link=False)

        svc, script = self._install(monkeypatch, tmp_path)

        assert script == svc.render_live_program(str(legacy))

    def test_install_keeps_a_pinned_service_bin(self, monkeypatch, tmp_path):
        legacy, _through = self._layout(monkeypatch, tmp_path)
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(legacy))

        svc, script = self._install(monkeypatch, tmp_path)

        assert script == svc.render_live_program(str(legacy))

    def test_install_keeps_a_link_that_leaves_the_layout(self, monkeypatch, tmp_path):
        legacy, _through = self._layout(monkeypatch, tmp_path, link=False)
        elsewhere = TestEnsureLiveProgram._exe(tmp_path / "other" / "bin" / self.SCRIPT)
        make_dir_link(tmp_path / "crew-venv-current", elsewhere.parent.parent)

        svc, script = self._install(monkeypatch, tmp_path)

        assert script == svc.render_live_program(str(legacy))

    @pytest.mark.parametrize("shape", ["directory", pytest.param("cycle", marks=requires_symlinks)])
    def test_a_stable_name_that_is_no_usable_link_is_not_followed(
        self, monkeypatch, tmp_path, shape
    ):
        legacy, through = self._layout(monkeypatch, tmp_path, link=False)
        if shape == "directory":
            TestEnsureLiveProgram._exe(through)
        else:
            # A junction needs a target that resolves, so a cycle takes a symlink.
            stable = tmp_path / "crew-venv-current"
            stable.symlink_to(stable, target_is_directory=True)

        svc, script = self._install(monkeypatch, tmp_path)

        assert script == svc.render_live_program(str(legacy))
        assert svc._repairer_bin() == str(legacy)

    def test_a_restored_launcher_execs_the_link(self, monkeypatch, tmp_path):
        _legacy, through = self._layout(monkeypatch, tmp_path)
        svc, launcher, _plist = TestEnsureLiveProgram()._agent(monkeypatch, tmp_path)

        assert svc.ensure_live_program() is True

        assert launcher.read_text() == svc.render_live_program(str(through))

    @pytest.mark.parametrize("heal", ["ensure_live_program", "repair_dead_launcher"])
    @pytest.mark.parametrize(
        "case", ["older install", "no python3", "another folder", "own wrapper"]
    )
    def test_only_a_launcher_of_an_older_install_moves(self, monkeypatch, tmp_path, heal, case):
        # A Mac's program has this name, also where the test itself runs on Windows.
        named, through = (
            TestEnsureLiveProgram._exe(p.with_name("kirocrew"))
            for p in self._layout(monkeypatch, tmp_path)
        )
        if case == "no python3":
            (through.parent / "python3").unlink()
        if case == "another folder":
            # It leads into the installer's venv, but only a look at the disk tells.
            make_dir_link(tmp_path / "pin", tmp_path / "crew-venv")
            named = tmp_path / "pin" / "bin" / "kirocrew"
        if case == "own wrapper":
            # Here the link's tree has it too. The next update's tree does not.
            TestEnsureLiveProgram._exe(through.parent / "start-crew")
            named = TestEnsureLiveProgram._exe(named.parent / "start-crew")
        svc, launcher, _plist = TestEnsureLiveProgram()._agent(monkeypatch, tmp_path)
        svc.write_live_program(svc.render_live_program(str(named)), launcher)
        moves = case == "older install"

        assert getattr(svc, heal)() is moves

        assert launcher.read_text() == svc.render_live_program(str(through if moves else named))

    @pytest.mark.parametrize("heal", ["ensure_live_program", "repair_dead_launcher"])
    def test_an_older_install_launcher_through_the_app_moves_and_keeps_the_app(
        self, monkeypatch, tmp_path, heal
    ):
        named, through = (
            TestEnsureLiveProgram._exe(p.with_name("kirocrew"))
            for p in self._layout(monkeypatch, tmp_path)
        )
        app = f"{tmp_path}/KiroCrew.app/Contents/MacOS/KiroCrew"
        svc, launcher, _plist = TestEnsureLiveProgram()._agent(monkeypatch, tmp_path)
        svc.write_live_program(svc.render_live_program(str(named), app_executable=app), launcher)

        assert getattr(svc, heal)() is True

        assert launcher.read_text() == svc.render_live_program(str(through), app_executable=app)


class TestLauncherReconcileIsProductionOnly:
    """Only the real instance may repair the shared launchd launcher.

    LIVE_PROGRAM is a per-user path that KIROCREW_HOME does not scope, so a dev,
    pod, or worktree gateway "repairing" it would repoint the user's REAL agent
    at its own venv — the serving-vs-managed mismatch the reconcile exists to
    prevent, authored by the reconcile itself.
    """

    def test_the_default_home_on_darwin_reconciles(self, monkeypatch):
        from kiro_crew import cli_server

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(cli_server.sys, "platform", "darwin")

        assert cli_server._should_reconcile_launchd_launcher() is True

    def test_an_isolated_home_does_not_reconcile(self, monkeypatch, tmp_path):
        from kiro_crew import cli_server

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ".kirocrew-dev"))
        monkeypatch.setattr(cli_server.sys, "platform", "darwin")

        assert cli_server._should_reconcile_launchd_launcher() is False

    def test_non_darwin_never_reconciles(self, monkeypatch):
        from kiro_crew import cli_server

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(cli_server.sys, "platform", "linux")

        assert cli_server._should_reconcile_launchd_launcher() is False

    def test_the_desktop_bundle_never_restores_a_launcher(self, monkeypatch, tmp_path):
        """The bundle may repoint a launcher, never write one naming itself.

        launchd would run the bundled interpreter WITHOUT the environment the app
        supplies it — notably PYTHONPYCACHEPREFIX — so bytecode would land inside
        the signed bundle and invalidate its signature. A Toolbox install runs
        this bundle, so it still moves a launcher off a removed version folder.
        """
        from kiro_crew import cli_server, platform_compat

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(cli_server.sys, "platform", "darwin")
        # Drive the real predicate with a bundle-shaped interpreter path rather
        # than stubbing it, so this test and the packaging layout cannot agree on
        # a shape the build never ships.
        bundled_python = (
            tmp_path
            / platform_compat.BUNDLED_BACKEND_DIST_DIRNAME
            / "kirocrew-backend"
            / "bin"
            / "python3.12"
        )
        monkeypatch.setattr(cli_server.sys, "executable", str(bundled_python))

        assert cli_server._should_reconcile_launchd_launcher() is True
        assert cli_server._launchd_launcher_restore_allowed() is False

    def test_outside_the_bundle_a_launcher_may_be_restored(self, monkeypatch):
        from kiro_crew import cli_server, platform_compat

        monkeypatch.setattr(platform_compat, "is_bundled_interpreter", lambda: False)

        assert cli_server._launchd_launcher_restore_allowed() is True
