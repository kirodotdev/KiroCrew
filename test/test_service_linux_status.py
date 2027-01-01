"""Tests for the Linux service's control paths and its status, stop and restart.

The basic install, uninstall, stop, status and is_active paths and the sudo
helper, the scope each verb reports on and acts in across both systemd scopes, the
restart confirmation window, the two health predicates, the alias holder, and
the stale loaded unit ``service status`` names.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _DEAD,
    _NO_BUS,
    _OURS_UNIT_TEXT,
    _RUNNING,
    _UNIT,
    _booted_with_systemd,
    _clear_sudo_user,
    _fake_systemctl,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
    _restart_settle_without_waiting,
)

from kiro_crew.platform.tree_liveness import TREE_MARKER
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.service.common import (
    RESTART_NOT_UP,
    RESTART_REFUSED,
    RESTART_UNCONFIRMED,
    SERVICE_NAME,
    Platform,
    systemd_quote,
)


class TestLinuxControlPaths:
    """Cover uninstall, stop, status, is_active, and the sudo helper paths."""

    def test_uninstall_runs_full_teardown_when_unit_exists(self, tmp_path, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        # Point UNIT_PATH at a real temp file so ``UNIT_PATH.exists()``
        # is True without monkeypatching ``Path.exists`` globally (which
        # would also affect pytest/fixture machinery).
        unit_path = tmp_path / "kirocrew.service"
        unit_path.write_text("")
        data_home = tmp_path / "crew-home"
        data_home.mkdir()
        sentinel = data_home / "memory.db"
        sentinel.write_text("user data")
        monkeypatch.setenv("KIROCREW_HOME", str(data_home))
        monkeypatch.setattr(svc_linux, "UNIT_PATH", unit_path)
        # A unit the system manager has LOADED (stopped): the teardown must stop
        # and disable it before the file goes.
        run = _fake_systemctl(system=_DEAD, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            svc_linux.uninstall()
        called = run.calls
        # Each step must use sudo since /etc/systemd/system requires root.
        assert ["sudo", "systemctl", "stop", f"{SERVICE_NAME}.service"] in called
        assert ["sudo", "systemctl", "disable", f"{SERVICE_NAME}.service"] in called
        assert any(
            c[:3] == ["sudo", "rm", "-f"] for c in called
        ), f"expected sudo rm of unit file; got {called}"
        assert ["sudo", "systemctl", "daemon-reload"] in called
        assert sentinel.read_text() == "user data"

    def test_is_active_returns_true_when_systemctl_says_active(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_active() is True
        # is_active must NOT use sudo (state is queryable as a regular user).
        assert all(
            "sudo" not in c for c in run.calls
        ), f"is_active must not call sudo; got {run.calls}"

    def test_is_active_returns_false_when_inactive(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_DEAD, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_active() is False

    def test_stop_invokes_systemctl_stop(self):
        from kiro_crew.service import linux as svc_linux

        # stop() acts on the scope(s) running the unit, so the system unit must
        # answer `show` first (unprivileged); the stop itself still goes through sudo.
        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            svc_linux.stop()
        assert ["sudo", "systemctl", "stop", f"{SERVICE_NAME}.service"] in run.calls
        assert not any("--user" in c and "stop" in c for c in run.calls), run.calls

    def test_restart_returns_true_on_success(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()
        assert report.ok is True and [o.scope for o in report.outcomes] == ["system"]
        assert ["sudo", "systemctl", "restart", f"{SERVICE_NAME}.service"] in run.calls

    def test_restart_returns_false_on_nonzero_exit(self):
        # An unprivileged / failed systemctl restart exits non-zero (systemd
        # refuses a system-scope restart without root). restart() must report
        # that failure, not swallow it -- this is the crux of the false-success
        # bug: the outcome has to reach restart_service() and its caller.
        from kiro_crew.service import linux as svc_linux

        refused = subprocess.CompletedProcess([], 1, "", "Interactive authentication required")
        run = _fake_systemctl(system=_RUNNING, user=None, overrides={"restart": refused})
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()
        assert report.ok is False
        (failure,) = report.failures
        assert failure.scope == "system" and failure.kind == RESTART_REFUSED
        assert "Interactive authentication required" in failure.reason
        assert failure.hint == "sudo systemctl restart kirocrew"
        assert ["sudo", "systemctl", "restart", f"{SERVICE_NAME}.service"] in run.calls

    def test_restart_invokes_systemctl_restart_atomic(self):
        # systemctl restart is preferred over stop+start: it's a single
        # atomic operation, smaller down-window, and the supervisor
        # stays in charge of the lifecycle the whole time.
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            svc_linux.restart()
        called = run.calls
        assert ["sudo", "systemctl", "restart", f"{SERVICE_NAME}.service"] in called
        # And critically, NOT a stop+start pair — that would widen the
        # down-window and lose atomicity.
        assert not any(
            c[:3] == ["sudo", "systemctl", "stop"] for c in called
        ), f"restart() should be atomic, not stop+start; got {called}"

    def test_status_returns_systemctl_output(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
        # The scope with a unit carries its `systemctl status` block.
        assert f"● {SERVICE_NAME}.service - Kiro Crew gateway (system scope block)" in out
        # status() must NOT use sudo.
        assert all("sudo" not in c for c in run.calls)

    def test_status_falls_back_to_stderr_when_stdout_empty(self):
        from kiro_crew.service import linux as svc_linux

        quiet = subprocess.CompletedProcess([], 3, "", "status printed to stderr\n")
        run = _fake_systemctl(system=_RUNNING, user=None, overrides={"status": quiet})
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
        assert "status printed to stderr" in out

    def _run_responder(self, *steps_and_results: tuple):
        """Helper: route subprocess.run by inspecting the command being run.

        Each step is (argv_token_to_match, result_mock). The first step whose
        token equals one of the command's argv elements is returned. Anything
        unmatched returns a default-success mock.

        This is more robust than a positional list because ``render_unit``
        also calls ``subprocess.run`` (for ``id -gn``), and the count of
        calls during install is not stable.

        The match is whole-token, never substring: the unit-file write's argv
        carries a ``tempfile.mkstemp`` path, and that path inherits ``TMPDIR``,
        which the suite's per-test mode names after the test's own nodeid. A
        substring match on ``"restart"`` would then select the *write* step of
        ``test_install_propagates_failure_at_restart`` and the failure under
        test would never be reached.
        """
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def respond(cmd_list, *_a, **_k):
            # subprocess.run is called positionally as run([...], **kwargs).
            # MagicMock side_effect receives the same args, so cmd_list is
            # the list of argv strings.
            tokens = list(cmd_list) if isinstance(cmd_list, list) else [str(cmd_list)]
            for needle, result in steps_and_results:
                if needle in tokens:
                    return result
            return ok

        return respond

    def test_install_propagates_failure_at_daemon_reload(self, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        reload_failed = MagicMock(returncode=1, stdout="", stderr="systemctl: bad config")
        responder = self._run_responder(("daemon-reload", reload_failed))

        with (
            patch(
                "kiro_crew.service.common.shutil.which",
                return_value="/usr/local/bin/kirocrew",
            ),
            patch("kiro_crew.service.linux.subprocess.run", side_effect=responder),
        ):
            with pytest.raises(svc_linux.ServiceInstallError) as exc_info:
                svc_linux.install()
        assert "daemon-reload" in str(exc_info.value)

    def test_a_systemd_failure_keeps_the_blocked_profile_warning(self, monkeypatch):
        """The parser warning is still owed after the operator fixes systemd."""
        from kiro_crew.service import apparmor
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setattr(
            apparmor,
            "should_install",
            lambda: (False, apparmor.BlockedReason("apparmor_parser is not installed")),
        )
        reload_failed = MagicMock(returncode=1, stdout="", stderr="systemctl: bad config")
        for step in ("daemon-reload", "install"):
            responder = self._run_responder((step, reload_failed))
            with (
                patch(
                    "kiro_crew.service.common.shutil.which",
                    return_value="/usr/local/bin/kirocrew",
                ),
                patch("kiro_crew.service.linux.subprocess.run", side_effect=responder),
            ):
                with pytest.raises(svc_linux.ServiceInstallError) as exc_info:
                    svc_linux.install()
            assert "apparmor package" in str(exc_info.value), step

    def test_install_propagates_failure_at_enable(self, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        enable_failed = MagicMock(returncode=1, stdout="", stderr="enable failed: unit invalid")
        responder = self._run_responder(
            ("enable", enable_failed),
        )

        with (
            patch(
                "kiro_crew.service.common.shutil.which",
                return_value="/usr/local/bin/kirocrew",
            ),
            patch("kiro_crew.service.linux.subprocess.run", side_effect=responder),
        ):
            with pytest.raises(svc_linux.ServiceInstallError) as exc_info:
                svc_linux.install()
        assert "enable" in str(exc_info.value)

    def test_install_propagates_failure_at_restart(self, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        restart_failed = MagicMock(returncode=1, stdout="", stderr="job failed")
        responder = self._run_responder(("restart", restart_failed))

        with (
            patch(
                "kiro_crew.service.common.shutil.which",
                return_value="/usr/local/bin/kirocrew",
            ),
            patch("kiro_crew.service.linux.subprocess.run", side_effect=responder),
        ):
            with pytest.raises(svc_linux.ServiceInstallError) as exc_info:
                svc_linux.install()
        # Error should mention restart and journalctl pointer for debugging.
        msg = str(exc_info.value)
        assert "restart" in msg
        assert "journalctl" in msg

    def test_current_group_falls_back_to_username_when_id_fails(self, monkeypatch):
        """If `id -gn` is missing or errors, fall back to using the username
        as the group name. Better to fail loudly at systemd start than to
        guess wrong here."""
        from kiro_crew.service import linux as svc_linux

        # `id` resolves to a trusted path, but the exec itself errors.
        monkeypatch.setattr(svc_linux, "trusted_system_bin", lambda _n: "/usr/bin/id")
        with patch(
            "kiro_crew.service.linux.subprocess.run",
            side_effect=FileNotFoundError("id"),
        ):
            assert svc_linux._current_group("alice") == "alice"

    def test_current_group_falls_back_when_id_not_in_trusted_dirs(self, monkeypatch):
        """When `id` is not in a trusted system directory the probe never shells
        out (a PATH shim must not run as root); it falls back to the username."""
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setattr(svc_linux, "trusted_system_bin", lambda _n: None)
        assert svc_linux._current_group("alice") == "alice"


class TestLinuxServiceScopesStatus:
    """``status`` / ``is_active`` / ``uninstall`` (and the ``stop`` / ``restart``
    that ``is_active`` gates) see BOTH systemd scopes and name the one they
    report on, so a gateway running as the SELinux remedy's user unit is never
    reported as a dead system unit.

    The systemctl runner is mocked in every test: the systemd user manager is
    host state, and a real ``systemctl --user`` from here would touch the
    operator's own units.
    """

    @pytest.fixture(autouse=True)
    def _not_root(self, _floor_monkeypatch, tmp_path):
        from kiro_crew.service import linux as svc_linux

        _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        _floor_monkeypatch.setenv("USER", "tester")
        # No system unit file unless a test writes one: uninstall's system-scope
        # probe is a stat of this path. The per-user unit's own path is the
        # remedy's layout under tmp_path, so a test that writes there owns the
        # file by path and one that writes elsewhere owns it by the marker.
        _floor_monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "absent" / _UNIT)
        _floor_monkeypatch.setattr(
            svc_linux,
            "user_unit_file_path",
            lambda: tmp_path / ".config" / "systemd" / "user" / _UNIT,
        )

    @staticmethod
    def _user_calls(run):
        return [c for c in run.calls if "--user" in c]

    # -- status -------------------------------------------------------------

    def test_status_names_a_running_user_unit_when_the_system_unit_is_absent(self):
        """The reported bug: a running user-scope gateway read as 'inactive (dead)'."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
            active = svc_linux.is_active()

        assert "system scope: not installed" in out
        assert "user scope: active (running)" in out
        assert "inactive (dead)" not in out, out
        assert active is True
        assert any(c[:3] == ["systemctl", "--user", "show"] for c in run.calls), run.calls
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_status_reports_both_scopes_as_not_installed(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
            active = svc_linux.is_active()

        assert "system scope: not installed" in out
        assert "user scope: not installed" in out
        assert "inactive" not in out, out
        assert "could not be found" not in out, out
        assert active is False

    def test_status_reports_an_unreachable_user_bus_as_not_reachable(self):
        """No session bus (root without a login session, a stripped environment):
        the user scope is 'not reachable from this shell', never 'inactive'."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user_bus_error=_NO_BUS)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
            active = svc_linux.is_active()

        assert "system scope: active (running)" in out
        assert "user scope: not reachable from this shell" in out
        assert _NO_BUS in out
        assert "user scope: inactive" not in out
        assert "user scope: not installed" not in out
        assert active is True

    def test_status_keeps_the_system_block_and_adds_the_user_line(self):
        """A system unit that is active keeps its `systemctl status` block."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()

        system_line = out.index("system scope: active (running)")
        block = out.index(f"● {_UNIT} - Kiro Crew gateway (system scope block)")
        user_line = out.index("user scope: not installed")
        assert system_line < block < user_line, out
        assert any(c[:3] == ["systemctl", "status", _UNIT] for c in run.calls), run.calls
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_status_shows_an_installed_but_stopped_system_unit_beside_the_user_unit(self):
        """The reporter's host: a disabled system unit AND the real user unit."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_DEAD, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
            active = svc_linux.is_active()

        assert "system scope: inactive (dead)" in out
        assert "user scope: active (running)" in out
        assert f"● {_UNIT} - Kiro Crew gateway (user scope block)" in out
        assert active is True

    def test_the_user_scope_spawn_carries_the_shared_backfilled_bus_env(
        self, monkeypatch, tmp_path
    ):
        """A shell spawned from a system unit (the gateway's own) inherits neither
        `XDG_RUNTIME_DIR` nor `DBUS_SESSION_BUS_ADDRESS`; the pod runtime already
        backfills both from the account's runtime dir when the bus socket exists.
        The service module's `systemctl --user` goes through the SAME resolver, so
        an `unreachable` reading is a host fact, never a missing-variable artifact.
        The system-scope spawn is left with the inherited environment."""
        from kiro_crew.pod import runtime as pod_runtime
        from kiro_crew.service import common as svc_common
        from kiro_crew.service import linux as svc_linux

        runtime_dir = tmp_path / "run"
        runtime_dir.mkdir()
        (runtime_dir / "bus").touch()
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        inner = _fake_systemctl(system=None, user=_RUNNING)
        envs: list[tuple[list[str], dict | None]] = []

        def run(argv, *a, **kw):
            envs.append((list(argv), kw.get("env")))
            return inner(argv, *a, **kw)

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            svc_linux.status()

        user_envs = [env for argv, env in envs if "--user" in argv]
        assert user_envs, envs
        for env in user_envs:
            assert env is not None
            assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={runtime_dir / 'bus'}"
            assert env["XDG_RUNTIME_DIR"] == str(runtime_dir)
        assert all(env is None for argv, env in envs if "--user" not in argv), envs
        # One resolver, two callers: the pod runtime's env is the same mapping plus
        # its own locale pin, so the two spawn sites cannot diverge on the bus again.
        shared = svc_common.systemctl_user_env()
        assert pod_runtime._systemctl_env() == {**shared, "LC_ALL": "C"}
        assert pod_runtime._session_runtime_dir is svc_common.session_runtime_dir

    def test_status_never_queries_a_user_scope_from_a_root_shell(self, monkeypatch):
        """Under sudo the process is root: `systemctl --user` would reach ROOT's
        manager, not the account's, so the scope is reported unreachable and no
        user-scope systemctl is spawned at all."""
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 0, raising=False)
        monkeypatch.setenv("SUDO_USER", "tester")
        run = _fake_systemctl(system=None, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            out = svc_linux.status()
            active = svc_linux.is_active()

        assert "user scope: not reachable from this shell" in out
        assert "tester" in out
        assert self._user_calls(run) == [], run.calls
        assert active is False

    # -- stop / restart follow the widened is_active -------------------------

    def test_stop_acts_on_the_scope_where_the_unit_runs(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            svc_linux.stop()

        assert ["systemctl", "--user", "stop", _UNIT] in run.calls, run.calls
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_restart_acts_on_the_scope_where_the_unit_runs(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()
        assert report.ok is True and [o.scope for o in report.outcomes] == ["user"]

        assert ["systemctl", "--user", "restart", _UNIT] in run.calls, run.calls
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_restart_reports_false_when_no_scope_runs_the_unit(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()
        assert not report and report.attempted is False

        assert not any("restart" in c for c in run.calls), run.calls

    # -- restart confirms the unit came back up ------------------------------

    _LOOPING = {"ActiveState": "activating", "SubState": "auto-restart", "Result": "exit-code"}

    def test_restart_into_a_crash_loop_is_a_failure_not_a_refusal(self):
        """`Type=simple`: `systemctl --user restart` exits 0 the moment the process
        is forked, and a gateway that exits on start is then in `activating
        (auto-restart)`. That is a FAILED restart with the unit's real state and
        Result, not success — and not a refusal either: no restart hint, since a
        hand-run restart fails the same way; the remedy is the journal."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING, restart_lands_in=self._LOOPING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()
            # The reach predicate still sees the unit: `kirocrew stop` can reach it.
            assert svc_linux.is_active() is True
            assert svc_linux.is_up() is False

        assert ["systemctl", "--user", "restart", _UNIT] in run.calls, run.calls
        assert report.ok is False and report.attempted is True
        (failure,) = report.failures
        assert failure.scope == "user"
        assert failure.kind == RESTART_NOT_UP
        assert failure.hint == "journalctl --user -u kirocrew.service -n 50 --no-pager"
        assert "activating (auto-restart)" in failure.reason
        assert "last result: exit-code" in failure.reason
        assert "sudo" not in failure.reason

    def test_restart_keeps_reading_past_a_first_active_answer(self):
        """The fork-then-die shape: the first `show` after the restart still says
        `active (running)` (the SIGCHLD has not landed), the next one
        `activating (auto-restart)`. One reading is not confirmation; the window
        is walked and the death inside it is reported."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(
            system=None, user=_RUNNING, restart_lands_in=[_RUNNING, self._LOOPING]
        )
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is False
        assert "activating (auto-restart)" in report.failures[0].reason
        assert svc_linux.time.sleeps, "the settle window was not walked"

    def test_restart_waits_for_a_unit_still_starting(self):
        """`activating (start)` is a unit on its way up (a Type=notify/forking
        edit of the unit): not a failure, wait for it. Up by the deadline → ok."""
        from kiro_crew.service import linux as svc_linux

        starting = {"ActiveState": "activating", "SubState": "start"}
        run = _fake_systemctl(
            system=None, user=_RUNNING, restart_lands_in=[starting, starting, _RUNNING]
        )
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is True
        assert len(svc_linux.time.sleeps) >= 2

    def test_restart_reports_a_unit_still_starting_at_the_deadline(self):
        from kiro_crew.service import linux as svc_linux

        starting = {"ActiveState": "activating", "SubState": "start"}
        run = _fake_systemctl(system=None, user=_RUNNING, restart_lands_in=starting)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is False
        (failure,) = report.failures
        assert failure.kind == RESTART_NOT_UP
        assert "still activating (start)" in failure.reason
        assert f"{svc_linux._RESTART_SETTLE_SECS:g}s after the restart" in failure.reason
        # The whole window was walked before giving up.
        assert sum(svc_linux.time.sleeps) >= svc_linux._RESTART_SETTLE_SECS

    def test_restart_confirmed_up_stays_ok_after_the_window(self):
        """A live gateway: `active (running)` at every poll → ok, with the window
        walked (a single immediate reading proves nothing for Type=simple)."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING, restart_lands_in=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is True
        assert sum(svc_linux.time.sleeps) >= svc_linux._RESTART_SETTLE_SECS

    def test_restart_catches_a_re_exec_the_state_reads_stepped_over(self):
        """`RestartSec=100ms`: the unit dies and is `active` again between two
        0.25 s reads, so every read says `active (running)`. The main process's
        start stamp changed between them, and that is a failed restart."""
        from kiro_crew.service import linux as svc_linux

        first = dict(_RUNNING, Started="5000000")
        again = dict(_RUNNING, Started="5300000")
        run = _fake_systemctl(system=None, user=_RUNNING, restart_lands_in=[first, again])
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is False
        (failure,) = report.failures
        assert failure.kind == RESTART_NOT_UP
        assert failure.hint == "journalctl --user -u kirocrew.service -n 50 --no-pager"
        assert "started again" in failure.reason
        assert "active (running)" in failure.reason

    def test_restart_with_a_steady_start_stamp_is_ok(self):
        """The same stamp at every read across the window: one exec, still up."""
        from kiro_crew.service import linux as svc_linux

        steady = dict(_RUNNING, Started="5000000")
        run = _fake_systemctl(system=None, user=_RUNNING, restart_lands_in=steady)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is True
        assert sum(svc_linux.time.sleeps) >= svc_linux._RESTART_SETTLE_SECS

    def test_restart_ignores_an_unset_start_stamp(self):
        """`0` is systemd's answer before the main process has ever been
        exec'd; going from `0` to a real stamp is the first exec, not a
        restart."""
        from kiro_crew.service import linux as svc_linux

        unset = dict(_RUNNING, Started="0")
        stamped = dict(_RUNNING, Started="5000000")
        run = _fake_systemctl(system=None, user=_RUNNING, restart_lands_in=[unset, stamped])
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is True

    def test_restart_into_a_start_limit_hit_is_a_failure(self):
        """Three crashes in the burst window: `failed` with Result=start-limit-hit."""
        from kiro_crew.service import linux as svc_linux

        limited = {"ActiveState": "failed", "SubState": "failed", "Result": "start-limit-hit"}
        run = _fake_systemctl(system=_RUNNING, user=None, restart_lands_in=limited)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is False
        (failure,) = report.failures
        assert failure.scope == "system" and failure.kind == RESTART_NOT_UP
        assert failure.hint == "sudo journalctl -u kirocrew.service -n 50 --no-pager"
        assert "failed (failed)" in failure.reason
        assert "start-limit-hit" in failure.reason

    @pytest.mark.parametrize("scope", ["system", "user"])
    def test_planned_restarts_never_spend_the_start_limit(self, scope):
        """The manager counts every start against ``StartLimitBurst``; each planned
        restart clears that count first, in the scope it restarts."""
        from kiro_crew.service import linux as svc_linux
        from kiro_crew.service.linux_unit import START_LIMIT_BURST

        limited = {"ActiveState": "failed", "SubState": "failed", "Result": "start-limit-hit"}
        refused = subprocess.CompletedProcess(
            [], 1, "", "Job for kirocrew.service failed: Start request repeated too quickly."
        )
        up = _fake_systemctl(**{scope: _RUNNING})
        down = _fake_systemctl(**{scope: limited}, overrides={"restart": refused})
        prefix = ["sudo", "systemctl"] if scope == "system" else ["systemctl", "--user"]
        # The optional step must never wait at a sudo password prompt.
        reset = ["sudo", "-n", "systemctl"] if scope == "system" else prefix
        reset = [*reset, "reset-failed", _UNIT]
        starts = 1  # the start that brought the unit up
        hit = False
        changes: list[list[str]] = []

        def manager(argv, *args, **kwargs):
            nonlocal starts, hit
            if argv == reset:
                changes.append(argv)
                starts = 0
            elif argv == [*prefix, "restart", _UNIT]:
                changes.append(argv)
                hit = starts >= START_LIMIT_BURST
                starts += not hit
            return (down if hit else up)(argv, *args, **kwargs)

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=manager):
            reports = [svc_linux.restart() for _ in range(START_LIMIT_BURST + 1)]

        assert [r.ok for r in reports] == [True] * (START_LIMIT_BURST + 1), reports
        assert changes == [reset, [*prefix, "restart", _UNIT]] * (START_LIMIT_BURST + 1)

    def test_a_refused_reset_failed_does_not_stop_the_restart(self):
        """Clearing the start count is best-effort: the restart decides the outcome."""
        from kiro_crew.service import linux as svc_linux

        running = _fake_systemctl(system=_RUNNING, user=None)
        verbs = []

        def manager(argv, *args, **kwargs):
            verbs.extend(v for v in ("reset-failed", "restart") if v in argv)
            if "reset-failed" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "Access denied")
            return running(argv, *args, **kwargs)

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=manager):
            report = svc_linux.restart()

        assert verbs == ["reset-failed", "restart"]
        assert report.ok is True

    def test_restart_reports_a_manager_that_vanished_mid_window_as_unconfirmed(self):
        """The bus goes away between the restart and the re-read: the unit's
        health is UNKNOWN — not "exits on start", not "restarted" — so the kind
        is unconfirmed and the remedy is to look, not a journal or a restart."""
        from kiro_crew.service import linux as svc_linux

        inner = _fake_systemctl(system=None, user=_RUNNING)

        def run(argv, *a, **k):
            tokens = list(argv)
            if (
                "--user" in tokens
                and "show" in tokens
                and "restart" in {t for c in inner.calls for t in c}
            ):
                inner.calls.append(tokens)
                return subprocess.CompletedProcess(tokens, 1, "", _NO_BUS + "\n")
            return inner(argv, *a, **k)

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        assert report.ok is False
        (failure,) = report.failures
        assert failure.kind == RESTART_UNCONFIRMED
        assert failure.hint == "kirocrew service status"
        assert "stopped answering after the restart" in failure.reason
        assert _NO_BUS in failure.reason
        assert "exits" not in failure.reason

    def test_a_nonzero_restart_that_left_the_unit_up_is_a_refusal(self):
        """`systemctl restart` exits non-zero and the unit is exactly as it was
        (still active): the manager did not run the job — an authorization
        refusal — so the remedy is the same restart with the privilege it needs."""
        from kiro_crew.service import linux as svc_linux

        refused = subprocess.CompletedProcess([], 1, "", "Interactive authentication required")
        run = _fake_systemctl(system=_RUNNING, user=None, overrides={"restart": refused})
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        (failure,) = report.failures
        assert failure.kind == RESTART_REFUSED
        assert failure.hint == "sudo systemctl restart kirocrew"
        assert "refused the restart: Interactive authentication required" in failure.reason
        # Classified by the unit's state after the exit: one extra `show`, no sudo.
        assert [c for c in run.calls if "show" in c and "sudo" in c] == []

    def test_the_report_hint_does_not_depend_on_the_host_running_the_module(self, monkeypatch):
        """The module drives systemd by construction, so a system-scope refusal
        names `sudo systemctl restart kirocrew` whatever `current_platform()`
        says about the PROCESS building the report — the Windows and macOS test
        shards answer UNSUPPORTED / LAUNCHD there and must read the same hint."""
        from kiro_crew.service import common as svc_common
        from kiro_crew.service import linux as svc_linux

        refused = subprocess.CompletedProcess([], 1, "", "Interactive authentication required")
        run = _fake_systemctl(system=_RUNNING, user=_RUNNING, overrides={"restart": refused})
        for plat in (Platform.UNSUPPORTED, Platform.LAUNCHD):
            monkeypatch.setattr(svc_common, "current_platform", lambda p=plat: p)
            with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
                report = svc_linux.restart()
            assert [f.hint for f in report.failures] == [
                "sudo systemctl restart kirocrew",
                "systemctl --user restart kirocrew",
            ], plat

    def test_a_manager_that_vanishes_after_stop_keeps_the_unit_file(self, tmp_path):
        """`stop` returned 0, then the re-read that must confirm the unit stopped
        got no answer (the bus went away). No answer is not "not running": the
        unlink rests on the manager's word, so the file stays and the scope is
        unfinished — never an unverified unlink."""
        from kiro_crew.service import linux as svc_linux

        fragment = tmp_path / ".config" / "systemd" / "user" / _UNIT
        fragment.parent.mkdir(parents=True)
        fragment.write_text(_OURS_UNIT_TEXT, encoding="utf-8")
        inner = _fake_systemctl(system=None, user=_RUNNING, user_fragment=str(fragment))

        def run(argv, *a, **k):
            tokens = list(argv)
            stopped = any("stop" in c for c in inner.calls)
            if "--user" in tokens and "show" in tokens and stopped:
                inner.calls.append(tokens)
                return subprocess.CompletedProcess(tokens, 1, "", _NO_BUS + "\n")
            return inner(argv, *a, **k)

        with (
            patch("kiro_crew.service.linux.subprocess.run", side_effect=run),
            patch.object(
                svc_linux.os, "unlink", side_effect=AssertionError("unlinked without confirmation")
            ),
        ):
            report = svc_linux.uninstall()

        assert fragment.exists()
        assert report.user.startswith("left in place (the user manager stopped answering after")
        assert _NO_BUS in report.user and "was not removed" in report.user
        assert report.unfinished == {"user"}
        assert not any("daemon-reload" in c for c in inner.calls), inner.calls

    def test_a_nonzero_restart_whose_job_ran_and_failed_is_not_a_refusal(self):
        """`systemctl restart` also exits non-zero when the manager RAN the job and
        the job failed (a start limit already hit, an `ExecStartPre=` that
        exits non-zero, a `Type=notify` unit that never signalled): the old
        process is gone and the unit reads `failed`. A privilege-oriented
        "run it yourself" hint would be wrong — the job would fail again — so
        the kind is not-up and the remedy is the journal."""
        from kiro_crew.service import linux as svc_linux

        job_failed = subprocess.CompletedProcess(
            [], 1, "", f"Job for {_UNIT} failed because the control process exited with error code."
        )
        limited = {"ActiveState": "failed", "SubState": "failed", "Result": "start-limit-hit"}
        run = _fake_systemctl(
            system=None, user=_RUNNING, overrides={"restart": job_failed}, restart_lands_in=limited
        )
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()

        (failure,) = report.failures
        assert failure.scope == "user" and failure.kind == RESTART_NOT_UP
        assert failure.hint == "journalctl --user -u kirocrew.service -n 50 --no-pager"
        assert "exited 1 (Job for kirocrew.service failed" in failure.reason
        assert "failed (failed) (last result: start-limit-hit)" in failure.reason
        assert "refused" not in failure.reason

    # -- the two predicates -------------------------------------------------

    @pytest.mark.parametrize("scope", ["system", "user"])
    def test_an_alias_is_never_stopped_restarted_or_counted(self, scope):
        """`Alias=kirocrew.service` on an operator's own unit: `show` on our name
        answers for THAT unit (`Id=shared.service`), and so would `stop` and
        `restart` issued on our name. The canonical-Id guard `uninstall` applies
        is one predicate for every verb: the alias is not selected, not counted
        as running or up, and the headline still says what it is."""
        from kiro_crew.service import linux as svc_linux

        kwargs = (
            dict(system=_RUNNING, user=None, system_id="shared.service")
            if scope == "system"
            else dict(system=None, user=_RUNNING, user_id="shared.service")
        )
        run = _fake_systemctl(**kwargs)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_active() is False
            assert svc_linux.is_up() is False
            svc_linux.stop()
            report = svc_linux.restart()
            headline = svc_linux.status()

        assert report.attempted is False
        assert not any("stop" in c for c in run.calls), run.calls
        assert not any("restart" in c for c in run.calls), run.calls
        assert f"{scope} scope: active (running), an alias of shared.service" in headline

    def test_a_running_alias_beside_our_stopped_unit_restarts_nothing(self):
        """Our unit stopped in one scope, an alias running in the other: neither
        is acted on — the stopped one is not running, the alias is not ours."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=_DEAD, system_id="shared.service")
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            report = svc_linux.restart()
            assert svc_linux.is_active() is False
        assert report.attempted is False
        assert not any("restart" in c for c in run.calls), run.calls

    def test_an_answer_with_no_canonical_id_fails_closed(self, tmp_path):
        """`Id=` blank in `show`'s answer: the identity every verb would act on
        was never verified. Not counted, not stopped or restarted, and
        `uninstall` leaves the file in place naming why — the guard is exact
        equality with `kirocrew.service`, not "not an alias"."""
        from kiro_crew.service import linux as svc_linux

        fragment = tmp_path / ".config" / "systemd" / "user" / _UNIT
        fragment.parent.mkdir(parents=True)
        fragment.write_text(_OURS_UNIT_TEXT, encoding="utf-8")
        run = _fake_systemctl(system=None, user=_RUNNING, user_id="", user_fragment=str(fragment))
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_active() is False
            assert svc_linux.is_up() is False
            svc_linux.stop()
            assert svc_linux.restart().attempted is False
            report = svc_linux.uninstall()
        assert fragment.exists()
        assert report.user.startswith("left in place (the manager did not report")
        assert "canonical Id" in report.user
        assert report.unfinished == {"user"}
        assert not any(verb in c for c in run.calls for verb in ("stop", "disable", "restart"))

    def test_logs_predicates_do_not_follow_an_alias(self):
        """`kirocrew logs` picks the user journal off these two answers; a name
        that is an alias of another unit is not the per-user gateway, so neither
        answers True for it."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING, user_id="shared.service")
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.user_unit_installed() is False
            assert svc_linux.user_unit_active() is False
        run = _fake_systemctl(system=None, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.user_unit_installed() is True
            assert svc_linux.user_unit_active() is True

    @pytest.mark.parametrize(
        "state, reach, up",
        [
            (_RUNNING, True, True),
            ({"ActiveState": "reloading", "SubState": "reload"}, True, True),
            ({"ActiveState": "activating", "SubState": "auto-restart"}, True, False),
            ({"ActiveState": "activating", "SubState": "start"}, True, False),
            ({"ActiveState": "deactivating", "SubState": "stop-sigterm"}, True, False),
            ({"ActiveState": "failed", "SubState": "failed"}, False, False),
            (_DEAD, False, False),
        ],
        ids=["active", "reloading", "auto-restart", "starting", "deactivating", "failed", "dead"],
    )
    def test_is_active_is_reach_and_is_up_is_health(self, state, reach, up):
        """`is_active()` — is there a unit `stop` / `restart` must reach — and
        `is_up()` — is the gateway running right now — are two predicates. They
        agree everywhere but on a unit the manager is between attempts on, or
        mid-transition: reachable, not up. `is_up()` is what `systemctl
        is-active` exits 0 for, so the `service status` exit code keeps the
        meaning the base gave it while reading both scopes."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=state)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_active() is reach
            assert svc_linux.is_up() is up
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_is_up_reads_either_scope(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_up() is True
        run = _fake_systemctl(system=_DEAD, user=_RUNNING)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_up() is True
        run = _fake_systemctl(system=None, user_bus_error=_NO_BUS)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.is_up() is False

    def test_the_selinux_remedy_no_longer_disowns_the_user_unit(self, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        with (
            patch(
                "kiro_crew.service.common.shutil.which",
                return_value="/home/tester/.local/bin/kirocrew",
            ),
            patch.object(svc_linux, "_home_for_user", return_value="/home/tester"),
        ):
            remedy = svc_linux._user_scope_remedy()

        assert "will not see" not in remedy
        assert "only looks at the system unit" not in remedy
        assert "kirocrew service status|uninstall" in remedy

    # -- alias_holder -------------------------------------------------------

    def test_alias_holder_names_the_scope_and_target_of_a_system_scope_alias(self):
        """`show kirocrew.service` on an alias answers for the resolved unit;
        `alias_holder()` reports the scope and that unit's canonical Id so the
        CLI can refuse before it signals the alias target's process."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None, system_id="other.service")
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            holder = svc_linux.alias_holder()

        assert holder == svc_linux.AliasHolder("system", "other.service")
        # The question is answerable without sudo, like status/is_active.
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_alias_holder_names_the_user_scope_when_only_it_is_an_alias(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=_RUNNING, user_id="other.service")
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            holder = svc_linux.alias_holder()

        assert holder == svc_linux.AliasHolder("user", "other.service")

    def test_alias_holder_prefers_the_system_scope_when_both_are_aliases(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(
            system=_RUNNING, user=_RUNNING, system_id="sys.service", user_id="usr.service"
        )
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            holder = svc_linux.alias_holder()

        assert holder == svc_linux.AliasHolder("system", "sys.service")

    def test_alias_holder_is_none_when_the_alias_target_is_stopped(self):
        """An alias whose target is `inactive`/`failed` is not reported: there is
        no supervised process, so a caller's SIGTERM would not land on another
        unit, and refusing would misdirect — the `systemctl` remedy names a unit
        that is already down while the real foreground gateway keeps running. The
        guard is `is_alias and running`, so a down alias lets the fallback proceed."""
        from kiro_crew.service import linux as svc_linux

        for stopped in (_DEAD, {"ActiveState": "failed", "SubState": "failed"}):
            run = _fake_systemctl(system=stopped, user=None, system_id="other.service")
            with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
                assert svc_linux.alias_holder() is None, stopped

    def test_alias_holder_is_none_for_our_own_unit(self):
        """Our canonical name in both scopes is not an alias — nothing to refuse."""
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=_RUNNING, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.alias_holder() is None

    def test_alias_holder_is_none_when_no_unit_is_installed(self):
        from kiro_crew.service import linux as svc_linux

        run = _fake_systemctl(system=None, user=None)
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            assert svc_linux.alias_holder() is None


class TestLinuxStatusNamesAStaleLoadedUnit:
    """``service status`` asks each scope's manager for the LOADED
    ``RestartPreventExitStatus`` of our unit and, when it does not name
    ``LIVE_HOLDER_EXIT_CODE``, prints one line naming the directive and the
    command that adds it. Nothing is rewritten, reloaded or run under sudo."""

    @pytest.fixture(autouse=True)
    def _not_root(self, _floor_monkeypatch, tmp_path):
        from kiro_crew.service import linux as svc_linux

        _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        _floor_monkeypatch.setenv("USER", "tester")
        _floor_monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "system" / _UNIT)
        user_unit = tmp_path / ".config" / "systemd" / "user" / _UNIT
        _floor_monkeypatch.setattr(svc_linux, "user_unit_file_path", lambda: user_unit)

    @staticmethod
    def _with_loaded(run, *, system=None, user=None):
        """Wrap a ``_fake_systemctl`` so the ``RestartPreventExitStatus`` query
        answers ``system`` / ``user`` per scope (``None``: no property line).

        The values the tests pass are the strings live managers print (systemd
        245 and 252): ``78``, ``1 78``, ``78 TERM`` (a signal prints without its
        ``SIG`` prefix), and an empty value for a unit without the directive."""

        def wrapped(argv, *a, **k):
            tokens = list(argv)
            if "show" in tokens and "RestartPreventExitStatus" in tokens:
                wrapped.calls.append(tokens)
                value = user if "--user" in tokens else system
                body = "" if value is None else f"RestartPreventExitStatus={value}\n"
                return subprocess.CompletedProcess(tokens, 0, body, "")
            result = run(argv, *a, **k)
            wrapped.calls.append(tokens)
            return result

        wrapped.calls = []
        return wrapped

    @staticmethod
    def _status(run):
        from kiro_crew.service import linux as svc_linux

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            return svc_linux.status()

    def test_a_system_unit_loaded_without_the_exemption_is_named_with_the_reinstall_remedy(self):
        run = self._with_loaded(_fake_systemctl(system=_RUNNING, user=None), system="")
        out = self._status(run)

        lines = out.splitlines()
        idx = next(i for i, line in enumerate(lines) if "lacks" in line)
        assert "`RestartPreventExitStatus=78`" in lines[idx], out
        assert "`kirocrew service install` without `sudo`" in lines[idx], out
        assert lines[idx - 1].startswith("system scope: active (running)"), out
        assert all("sudo" not in c for c in run.calls), run.calls
        assert not any("daemon-reload" in c for c in run.calls), run.calls

    def test_a_user_unit_loaded_without_the_exemption_gets_a_no_sudo_remedy(self, tmp_path):
        fragment = str(tmp_path / "u" / _UNIT)
        run = self._with_loaded(
            _fake_systemctl(system=None, user=_RUNNING, user_fragment=fragment), user=""
        )
        out = self._status(run)

        stale = [line for line in out.splitlines() if "lacks" in line]
        assert len(stale) == 1, out
        assert fragment in stale[0]
        assert "`systemctl --user daemon-reload`" in stale[0]
        assert "sudo" not in stale[0]
        assert not any("daemon-reload" in c for c in run.calls), run.calls

    @pytest.mark.parametrize("loaded", ["78", "78 TERM", "1 78"])
    def test_a_loaded_exemption_in_either_scope_reads_clean(self, loaded):
        run = self._with_loaded(
            _fake_systemctl(system=_RUNNING, user=_RUNNING), system=loaded, user=loaded
        )
        assert "lacks" not in self._status(run)

    def test_a_loaded_value_that_does_not_name_the_live_holder_code_is_reported(self):
        run = self._with_loaded(_fake_systemctl(system=_RUNNING, user=None), system="1 TERM")
        assert "lacks `RestartPreventExitStatus=78`" in self._status(run)

    def test_no_property_line_makes_no_claim(self):
        run = self._with_loaded(_fake_systemctl(system=_RUNNING, user=None), system=None)
        assert "lacks" not in self._status(run)

    @pytest.mark.parametrize(
        "kwargs",
        [{"system_load": "masked"}, {"system_id": "shared.service"}],
        ids=["masked", "alias"],
    )
    def test_a_unit_that_is_not_loaded_or_not_ours_is_not_asked(self, kwargs):
        run = self._with_loaded(_fake_systemctl(system=_RUNNING, user=None, **kwargs), system="")
        out = self._status(run)

        assert "lacks" not in out, out
        assert not any("RestartPreventExitStatus" in c for c in run.calls), run.calls

    def test_the_query_asks_for_empty_properties_too(self):
        """``--all`` keeps an unset property printed as ``Key=`` rather than
        omitted, so "unset" is not read as "systemctl did not answer"."""
        run = self._with_loaded(_fake_systemctl(system=_RUNNING, user=None), system="78")
        self._status(run)

        query = next(c for c in run.calls if "RestartPreventExitStatus" in c)
        assert query[:3] == ["systemctl", "show", "--all"], query

    def test_the_freshly_rendered_unit_carries_the_exemption(self):
        """The renderer and the check name the same code: a unit this build
        writes carries the value the check looks for."""
        from kiro_crew.service import linux as svc_linux

        with (
            patch.object(svc_linux, "_current_group", lambda _u: "tester"),
            patch.object(svc_linux.selinux, "installer_context", lambda _b: None),
        ):
            for user_scope in (False, True):
                rendered = svc_linux.render_unit(user_scope=user_scope).splitlines()
                assert f"RestartPreventExitStatus={svc_linux.LIVE_HOLDER_EXIT_CODE}" in rendered


@pytest.mark.skipif(not IS_POSIX, reason="the managed venv layout is POSIX-only")
class TestLinuxStatusNamesAUnitStartingTheInstallerVenv:
    """``service status`` names a LOADED ``ExecStart`` program in the legacy
    ``crew-venv`` once ``crew-venv-current`` names a tree an in-app update
    installed, with the command that points the unit through the link, and one
    inside a Toolbox version dir, with the remedy that names the launcher."""

    @pytest.fixture(autouse=True)
    def _not_root(self, _floor_monkeypatch, tmp_path):
        from kiro_crew.service import linux as svc_linux

        _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        _floor_monkeypatch.setenv("USER", "tester")
        _floor_monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "system" / _UNIT)
        user_unit = tmp_path / ".config" / "systemd" / "user" / _UNIT
        _floor_monkeypatch.setattr(svc_linux, "user_unit_file_path", lambda: user_unit)

    @staticmethod
    def _status(program, *, user=False):
        """``status()`` with one scope's unit loaded, starting *program*: the system
        unit, or with *user* the per-user unit at ``user_unit_file_path()``."""
        from kiro_crew.service import linux as svc_linux

        if user:
            fragment = str(svc_linux.user_unit_file_path())
            fake = _fake_systemctl(system=None, user=_RUNNING, user_fragment=fragment)
        else:
            fake = _fake_systemctl(system=_RUNNING, user=None)

        def run(argv, *a, **k):
            tokens = list(argv)
            if "show" in tokens and "ExecStart" in tokens and ("--user" in tokens) == user:
                body = (
                    f"ExecStart={{ path={program} ; argv[]={program} gateway "
                    "--no-open ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; "
                    "pid=0 ; code=(null) ; status=0/0 }\n"
                )
                return subprocess.CompletedProcess(tokens, 0, body, "")
            return fake(argv, *a, **k)

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            return svc_linux.status()

    def test_a_unit_starting_the_legacy_tree_is_named_once_an_update_moved_the_link(
        self, _floor_monkeypatch, tmp_path
    ):
        legacy, update = tmp_path / "crew-venv", tmp_path / "crew-venv-2.0"
        for tree in (legacy, update):
            (tree / "bin").mkdir(parents=True)
            (tree / "bin" / "kirocrew").write_text("", encoding="utf-8")
        (update / TREE_MARKER).write_text(f"{legacy}\n", encoding="utf-8")
        link = tmp_path / "crew-venv-current"
        link.symlink_to(legacy)
        _floor_monkeypatch.setenv("KIROCREW_VENV", str(legacy))
        program, stable = legacy / "bin" / "kirocrew", link / "bin" / "kirocrew"
        phrase = "which in-app updates never change"

        assert phrase not in self._status(program)
        link.unlink()
        link.symlink_to(update)
        named = [line for line in self._status(program).splitlines() if phrase in line]
        assert len(named) == 1, named
        assert f"`{program}`" in named[0] and "`crew-venv-2.0`" in named[0], named
        commands = [c for c in named[0].split("`")[1::2] if c.endswith(" service install")]
        assert len(commands) == 1, named
        assert shlex.split(commands[0]) == [str(stable), "service", "install"], named
        assert phrase not in self._status(stable)

    def test_the_printed_command_keeps_a_path_with_a_space_one_word(
        self, _floor_monkeypatch, tmp_path
    ):
        home = tmp_path / "Kiro Crew"
        legacy, update = home / "crew-venv", home / "crew-venv-2.0"
        for tree in (legacy, update):
            (tree / "bin").mkdir(parents=True)
            (tree / "bin" / "kirocrew").write_text("", encoding="utf-8")
        (update / TREE_MARKER).write_text(f"{legacy}\n", encoding="utf-8")
        link = home / "crew-venv-current"
        link.symlink_to(update)
        _floor_monkeypatch.setenv("KIROCREW_VENV", str(legacy))
        program, stable = legacy / "bin" / "kirocrew", link / "bin" / "kirocrew"
        phrase = "which in-app updates never change"

        named = [line for line in self._status(program).splitlines() if phrase in line]
        assert len(named) == 1, named
        commands = [c for c in named[0].split("`")[1::2] if c.endswith(" service install")]
        assert len(commands) == 1, named
        assert shlex.split(commands[0]) == [str(stable), "service", "install"], named

    def test_the_per_user_remedy_quotes_the_path_the_way_systemd_reads_it(
        self, _floor_monkeypatch, tmp_path
    ):
        home = tmp_path / "100%"
        legacy, update = home / "crew-venv", home / "crew-venv-2.0"
        for tree in (legacy, update):
            (tree / "bin").mkdir(parents=True)
            (tree / "bin" / "kirocrew").write_text("", encoding="utf-8")
        (update / TREE_MARKER).write_text(f"{legacy}\n", encoding="utf-8")
        link = home / "crew-venv-current"
        link.symlink_to(update)
        _floor_monkeypatch.setenv("KIROCREW_VENV", str(legacy))
        program, stable = legacy / "bin" / "kirocrew", link / "bin" / "kirocrew"
        phrase = "which in-app updates never change"

        rendered = self._status(program, user=True)
        named = [line for line in rendered.splitlines() if phrase in line]
        assert len(named) == 1, named
        value = named[0].rpartition(" at `")[2].partition("`")[0]
        assert value == systemd_quote(str(stable)), named
        assert "%%" in value, named

    def test_a_unit_starting_a_removed_toolbox_version_dir_names_the_launcher(
        self, _floor_monkeypatch, tmp_path
    ):
        toolbox = tmp_path / ".toolbox"
        current = toolbox / "tools" / "kirocrew" / "0.14.0"
        launcher, script = toolbox / "bin" / "kirocrew", current / "bin" / "kirocrew"
        mine = current / "python3.12" / "bin" / "kirocrew"
        for path in (launcher, script, mine):
            path.parent.mkdir(parents=True)
            path.write_text("#!/bin/sh\n", encoding="utf-8")
            path.chmod(0o755)
        _floor_monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        _floor_monkeypatch.setattr(sys, "executable", str(mine.parent / "python3"))
        # Never created: the update that installed 0.14.0 removed it.
        program = toolbox / "tools" / "kirocrew" / "0.13.1.2" / "python3.12" / "bin" / "kirocrew"
        phrase = "from a Toolbox version folder"

        system = [line for line in self._status(program).splitlines() if phrase in line]
        assert len(system) == 1, system
        assert f"`{program}`" in system[0], system
        assert "re-run `kirocrew service install` without `sudo`" in system[0], system
        user = [line for line in self._status(program, user=True).splitlines() if phrase in line]
        assert len(user) == 1, user
        assert f" at `{systemd_quote(str(launcher))}`, then run" in user[0], user
        assert "`systemctl --user reset-failed kirocrew.service`" in user[0], user
        assert "`systemctl --user restart kirocrew`" in user[0], user
        assert phrase not in self._status(launcher)
        # Without the script the launcher execs, this build's unit names the version dir too.
        script.unlink()
        assert phrase not in self._status(program)


class TestLinuxStatusNamesALoadedStartLimitOtherThanTheUnits:
    """``service status`` asks each scope's manager for the LOADED start-rate cap
    of our unit and, when it is not the unit's 3 starts in 300 seconds, prints one
    line naming both caps and the remedy. A unit written before v0.10.0 carries the cap
    under ``[Unit]`` only, which systemd 219 ignores, keeping 5 starts in 10s."""

    @pytest.fixture(autouse=True)
    def _not_root(self, _floor_monkeypatch, tmp_path):
        from kiro_crew.service import linux as svc_linux

        _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        _floor_monkeypatch.setenv("USER", "tester")
        _floor_monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "system" / _UNIT)
        user_unit = tmp_path / ".config" / "systemd" / "user" / _UNIT
        _floor_monkeypatch.setattr(svc_linux, "user_unit_file_path", lambda: user_unit)

    @staticmethod
    def _with_cap(run, *, system=None, user=None):
        """Wrap a ``_fake_systemctl`` so the start-limit query answers the
        ``systemctl show`` lines ``system`` / ``user`` per scope (``None``: none)."""

        def wrapped(argv, *a, **k):
            tokens = list(argv)
            if "show" in tokens and "StartLimitBurst" in tokens:
                wrapped.calls.append(tokens)
                body = (user if "--user" in tokens else system) or ""
                return subprocess.CompletedProcess(tokens, 0, body, "")
            result = run(argv, *a, **k)
            wrapped.calls.append(tokens)
            return result

        wrapped.calls = []
        return wrapped

    @staticmethod
    def _status(run):
        from kiro_crew.service import linux as svc_linux

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            return svc_linux.status()

    @pytest.mark.parametrize(
        "loaded",
        [
            "StartLimitBurst=5\nStartLimitInterval=10000000\n",
            "StartLimitBurst=5\nStartLimitIntervalUSec=10s\n",
        ],
        ids=["systemd-219", "systemd-252"],
    )
    def test_a_system_unit_loaded_with_another_cap_names_both_and_the_reinstall(self, loaded):
        run = self._with_cap(_fake_systemctl(system=_RUNNING, user=None), system=loaded)
        lines = self._status(run).splitlines()

        idx = next(i for i, line in enumerate(lines) if "caps restarts" in line)
        assert "5 starts in 10s" in lines[idx], lines
        assert "3 in 300s" in lines[idx], lines
        assert "`kirocrew service install` without `sudo`" in lines[idx], lines
        assert lines[idx - 1].startswith("system scope: active (running)"), lines
        assert all("sudo" not in c for c in run.calls), run.calls

    @pytest.mark.parametrize(
        "loaded",
        [
            "StartLimitBurst=3\nStartLimitIntervalUSec=5min\n",
            "StartLimitBurst=3\nStartLimitInterval=300000000\n",
            "",
        ],
        ids=["the-unit-252", "the-unit-219", "no-property-line"],
    )
    def test_the_units_own_cap_or_no_answer_reads_clean(self, loaded):
        from kiro_crew.service import linux as svc_linux

        # `5min` is how systemd prints the unit's interval; a new one needs a new span.
        assert (svc_linux.START_LIMIT_BURST, svc_linux.START_LIMIT_INTERVAL_SECS) == (3, 300)
        run = self._with_cap(_fake_systemctl(system=_RUNNING, user=None), system=loaded)
        assert "caps restarts" not in self._status(run)

    def test_a_user_unit_gets_a_no_sudo_remedy_naming_its_file(self, tmp_path):
        fragment = str(tmp_path / "u" / _UNIT)
        run = self._with_cap(
            _fake_systemctl(system=None, user=_RUNNING, user_fragment=fragment),
            user="StartLimitBurst=5\nStartLimitInterval=10000000\n",
        )
        stale = [line for line in self._status(run).splitlines() if "caps restarts" in line]

        assert len(stale) == 1, stale
        assert fragment in stale[0]
        assert "`StartLimitBurst=3` and `StartLimitInterval=300`" in stale[0]
        assert "`systemctl --user daemon-reload`" in stale[0]
        assert "sudo" not in stale[0]

    def test_the_notes_doctor_repeats_name_the_scope(self):
        from kiro_crew.service import linux as svc_linux

        run = self._with_cap(
            _fake_systemctl(system=_RUNNING, user=None),
            system="StartLimitBurst=5\nStartLimitInterval=10000000\n",
        )
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            notes = svc_linux.stale_unit_notes()

        assert len(notes) == 1, notes
        assert notes[0].startswith(f"{_UNIT} (system scope): the loaded unit caps restarts")


class TestLinuxStatusWarnsOnALoadedRestartOtherThanAlways:
    """``service status`` asks each scope's manager for the LOADED ``Restart=`` of
    our unit and, when it is not ``always``, prints one advisory line with the
    remedy. A unit written before ``Restart=always`` landed carries
    ``on-failure``, which never relaunches a gateway that exits 0."""

    @pytest.fixture(autouse=True)
    def _not_root(self, _floor_monkeypatch, tmp_path):
        from kiro_crew.service import linux as svc_linux

        _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        _floor_monkeypatch.setenv("USER", "tester")
        _floor_monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "system" / _UNIT)
        user_unit = tmp_path / ".config" / "systemd" / "user" / _UNIT
        _floor_monkeypatch.setattr(svc_linux, "user_unit_file_path", lambda: user_unit)

    @staticmethod
    def _with_restart(run, *, system=None, user=None, system_drop_ins="", user_drop_ins=""):
        """Wrap a ``_fake_systemctl`` so the ``Restart`` and ``DropInPaths``
        queries answer per scope (``None``: no property line)."""

        def wrapped(argv, *a, **k):
            tokens = list(argv)
            if "show" in tokens and "Restart" in tokens:
                wrapped.calls.append(tokens)
                value = user if "--user" in tokens else system
                body = "" if value is None else f"Restart={value}\n"
                return subprocess.CompletedProcess(tokens, 0, body, "")
            if "show" in tokens and "DropInPaths" in tokens:
                wrapped.calls.append(tokens)
                value = user_drop_ins if "--user" in tokens else system_drop_ins
                body = "" if value is None else f"DropInPaths={value}\n"
                return subprocess.CompletedProcess(tokens, 0, body, "")
            result = run(argv, *a, **k)
            wrapped.calls.append(tokens)
            return result

        wrapped.calls = []
        return wrapped

    @staticmethod
    def _status(run):
        from kiro_crew.service import linux as svc_linux

        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            return svc_linux.status()

    @pytest.mark.parametrize("value", ["on-failure", "on-success"])
    def test_a_system_unit_not_on_always_names_the_reinstall_and_the_drop_in(self, value):
        run = self._with_restart(_fake_systemctl(system=_RUNNING, user=None), system=value)
        lines = self._status(run).splitlines()

        idx = next(i for i, line in enumerate(lines) if f"`Restart={value}`" in line)
        assert "does not relaunch the gateway after every exit" in lines[idx], lines
        assert "`kirocrew service install` without `sudo`" in lines[idx], lines
        assert f"/etc/systemd/system/{_UNIT}.d/" in lines[idx], lines
        assert "`Restart=always`" in lines[idx], lines
        assert lines[idx - 1].startswith("system scope: active (running)"), lines
        assert all("sudo" not in c for c in run.calls), run.calls

    def test_an_overriding_system_drop_in_is_the_first_remedy(self):
        drop_in = f"/etc/systemd/system/{_UNIT}.d/override.conf"
        run = self._with_restart(
            _fake_systemctl(system=_RUNNING, user=None),
            system="on-failure",
            system_drop_ins=drop_in,
        )
        warned = [line for line in self._status(run).splitlines() if "does not relaunch" in line]

        assert len(warned) == 1, warned
        assert drop_in in warned[0]
        assert warned[0].index("`sudo systemctl daemon-reload`") < warned[0].index(
            "`kirocrew service install` without `sudo`"
        )

    @pytest.mark.parametrize("value", ["always", None], ids=["always", "no-property-line"])
    def test_always_or_no_answer_reads_clean(self, value):
        run = self._with_restart(_fake_systemctl(system=_RUNNING, user=None), system=value)
        assert "does not relaunch" not in self._status(run)

    def test_no_unit_in_either_scope_never_asks(self):
        run = self._with_restart(_fake_systemctl(system=None, user=None), system="on-failure")
        assert "does not relaunch" not in self._status(run)
        assert not any("Restart" in c for c in run.calls), run.calls

    def test_a_user_unit_gets_a_no_sudo_remedy_naming_its_file(self, tmp_path):
        fragment = str(tmp_path / "u" / _UNIT)
        run = self._with_restart(
            _fake_systemctl(system=None, user=_RUNNING, user_fragment=fragment),
            user="on-failure",
        )
        warned = [line for line in self._status(run).splitlines() if "does not relaunch" in line]

        assert len(warned) == 1, warned
        assert fragment in warned[0]
        assert "`systemctl --user daemon-reload`" in warned[0]
        assert "sudo" not in warned[0]

    def test_an_overriding_user_drop_in_is_the_first_remedy(self, tmp_path):
        fragment = str(tmp_path / "u" / _UNIT)
        drop_in = str(tmp_path / "u" / f"{_UNIT}.d" / "override.conf")
        run = self._with_restart(
            _fake_systemctl(system=None, user=_RUNNING, user_fragment=fragment),
            user="on-failure",
            user_drop_ins=drop_in,
        )
        warned = [line for line in self._status(run).splitlines() if "does not relaunch" in line]

        assert len(warned) == 1, warned
        assert drop_in in warned[0]
        fallback = f"otherwise add `Restart=always` under [Service] in {fragment}"
        assert fallback in warned[0]
        assert warned[0].index("`systemctl --user daemon-reload`") < warned[0].index(fallback)
        assert "sudo" not in warned[0]

    def test_doctor_gets_it_as_an_advisory_note_not_a_lag_note(self):
        from kiro_crew.service import linux as svc_linux

        run = self._with_restart(_fake_systemctl(system=_RUNNING, user=None), system="on-failure")
        with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
            advisory = svc_linux.restart_policy_notes()
            lag = svc_linux.stale_unit_notes()

        assert len(advisory) == 1, advisory
        assert advisory[0].startswith(f"{_UNIT} (system scope): the loaded unit has `Restart=")
        assert not any("Restart=on-failure" in note for note in lag), lag

    @pytest.mark.parametrize("platform", ["LAUNCHD", "UNSUPPORTED"])
    def test_the_controller_is_silent_off_systemd(self, monkeypatch, platform):
        from kiro_crew.service import controller
        from kiro_crew.service.common import Platform

        monkeypatch.setattr(controller, "current_platform", lambda: Platform[platform])
        monkeypatch.setattr(
            controller.linux,
            "restart_policy_notes",
            lambda: pytest.fail("asked systemd off systemd"),
        )
        assert controller.restart_policy_notes() == []
