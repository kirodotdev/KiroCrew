"""Tests for the service's AppArmor profile.

Where the profile installs, its rendered shape, a fail-soft install that
validates before loading and verifies enforcement, and the ordering against
the unit start.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _booted_with_systemd,
    _clear_sudo_user,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
    _restart_settle_without_waiting,
    durable_dir_fixture,
)

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class TestAppArmorGate:
    """The profile must install ONLY where that mechanism is the one in play.

    Gating on the detected mechanism rather than the distro is deliberate:
    Ubuntu derivatives (Pop!_OS, Mint, Zorin, elementary) inherit the
    restriction and an ID check would miss them, while Debian 13 ships AppArmor
    *without* the restriction and must be left completely alone.
    """

    @staticmethod
    def _gate(
        monkeypatch,
        *,
        lsm="apparmor,capability",
        sysctl="1",
        parser="/usr/sbin/apparmor_parser",
        version=(5, 0),
    ):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "apparmor_is_active", lambda: "apparmor" in lsm)
        monkeypatch.setattr(aa, "userns_restricted", lambda: sysctl == "1")
        monkeypatch.setattr(aa, "parser_path", lambda: parser)
        monkeypatch.setattr(aa, "parser_version", lambda _p: version)
        return aa

    def test_skips_when_apparmor_is_not_an_active_lsm(self, monkeypatch):
        aa = self._gate(monkeypatch, lsm="selinux,capability")
        needed, reason = aa.should_install()
        assert needed is False
        assert "not an active LSM" in reason

    def test_skips_when_the_sysctl_is_not_one(self, monkeypatch):
        """Debian 13 has AppArmor loaded and is unaffected — the sysctl decides."""
        aa = self._gate(monkeypatch, sysctl="0")
        needed, reason = aa.should_install()
        assert needed is False
        assert "apparmor_restrict_unprivileged_userns" in reason

    def test_skips_when_parser_is_missing(self, monkeypatch):
        aa = self._gate(monkeypatch, parser=None)
        needed, reason = aa.should_install()
        assert needed is False
        assert "apparmor_parser is not installed" in reason

    def test_skips_when_parser_predates_the_userns_rule(self, monkeypatch):
        """The `userns,` rule needs AppArmor 4.x; on 3.x the profile would not compile."""
        aa = self._gate(monkeypatch, version=(3, 0))
        needed, reason = aa.should_install()
        assert needed is False
        assert "older than 4.x" in reason

    def test_proceeds_when_every_condition_holds(self, monkeypatch):
        aa = self._gate(monkeypatch)
        needed, reason = aa.should_install()
        assert needed is True
        assert "userns restricted" in reason

    def test_sysctl_absent_reads_as_unrestricted(self, monkeypatch, tmp_path):
        """An absent knob (Debian, older kernels) must not look like `1`."""
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "_SYSCTL_PATH", tmp_path / "nope")
        assert aa.userns_restricted() is False

    def test_lsm_read_failure_reads_as_inactive(self, monkeypatch, tmp_path):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "_LSM_PATH", tmp_path / "nope")
        assert aa.apparmor_is_active() is False


class TestAppArmorProfileRendering:
    """The rendered profile's shape is load-bearing for security."""

    _EXEC = Path("/opt/kirocrew-venv/bin/kirocrew")

    def test_attaches_to_the_given_path_and_nothing_else(self):
        """The attachment is the whole point, and it must be exactly the
        validated launcher path — never the interpreter behind its shebang,
        which is a symlink to the system python: attaching there would grant
        unprivileged userns to EVERY Python process on the host.
        """
        from kiro_crew.service import apparmor as aa

        text = aa.render_profile("4.0", self._EXEC)

        decl = [ln for ln in text.splitlines() if ln.startswith(f"profile {aa.PROFILE_NAME}")]
        assert decl == [f'profile {aa.PROFILE_NAME} "{self._EXEC}" flags=(unconfined) {{']
        # And no interpreter path anywhere in the RULES (comments may explain why).
        body = text.split("{", 1)[1]
        assert "python" not in body
        assert "crew-venv" not in body

    def test_grants_only_userns(self):
        from kiro_crew.service import apparmor as aa

        body = aa.render_profile("4.0", self._EXEC).split("{", 1)[1]

        assert "userns," in body
        # No capability/file grants smuggled in alongside.
        assert "capability" not in body
        assert " mr," not in body

    def test_abi_line_matches_the_detected_abi(self):
        from kiro_crew.service import apparmor as aa

        assert "abi <abi/4.0>," in aa.render_profile("4.0", self._EXEC)
        assert "abi <abi/5.0>," in aa.render_profile("5.0", self._EXEC)

    def test_abi_line_is_omitted_when_none_is_available(self):
        """Declaring an abi file the host lacks makes the profile fail to load."""
        from kiro_crew.service import apparmor as aa

        assert "abi <" not in aa.render_profile(None, self._EXEC)

    def test_detect_abi_picks_the_highest_numeric_file(self, monkeypatch, tmp_path):
        """Ubuntu 25.10 ships parser 5.x but only abi/3.0 and abi/4.0 on disk."""
        from kiro_crew.service import apparmor as aa

        for name in ("3.0", "4.0", "4.0-ip", "kernel-5.4-vanilla"):
            (tmp_path / name).write_text("", encoding="utf-8")
        monkeypatch.setattr(aa, "_ABI_DIR", tmp_path)

        assert aa.detect_abi() == "4.0"

    def test_detect_abi_returns_none_without_any_numeric_file(self, monkeypatch, tmp_path):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "_ABI_DIR", tmp_path / "missing")
        assert aa.detect_abi() is None

    def test_documents_that_removal_rebreaks_the_sandbox(self):
        """The file is the only record a future reader has — it must say why."""
        from kiro_crew.service import apparmor as aa

        text = aa.render_profile("4.0", self._EXEC)
        assert "Managed by Kiro Crew" in text
        assert "Removing this file" in text


class TestAppArmorInstall:
    """Install must be fail-soft, validate before loading, and verify enforcement."""

    # A stand-in launcher path for tests that exercise branches past exec-path
    # validation; tests that reach validation stub validate_exec_path to accept it.
    _EXEC = "/opt/kirocrew-venv/bin/kirocrew"

    @staticmethod
    def _writers():
        writes: list[tuple[str, str]] = []
        runs: list[tuple[str, ...]] = []

        def write(text, dest):
            writes.append((text, str(dest)))

        def run(*argv):
            runs.append(argv)

        return writes, runs, write, run

    @staticmethod
    def _accept_exec_path(monkeypatch):
        """Stub exec-path validation so a test can reach the branch it is about.

        Validation itself has its own tests (TestValidateExecPath); here it
        would otherwise refuse the stand-in path for not existing on disk.
        """
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(
            aa,
            "validate_exec_path",
            lambda raw, expected_uid=None: (Path(raw), ""),
        )

    def test_skips_cleanly_when_the_host_does_not_need_it(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        writes, runs, write, run = self._writers()
        monkeypatch.setattr(aa, "should_install", lambda: (False, "no restriction here"))

        outcome = aa.install(write, run, lambda *_a: (0, ""), 1000, 1000, self._EXEC)

        assert outcome.changed is False
        assert outcome.ok is True  # a skip is not a failure
        assert writes == [] and runs == []

    def test_refuses_to_install_a_profile_that_does_not_compile(self, monkeypatch):
        """Loading a broken profile is how you get a service that will not start."""
        from kiro_crew.service import apparmor as aa

        writes, runs, write, run = self._writers()
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: "5.0")
        monkeypatch.setattr(aa, "validate", lambda _p, _t: (False, "syntax error at line 9"))
        self._accept_exec_path(monkeypatch)

        outcome = aa.install(write, run, lambda *_a: (0, ""), 1000, 1000, self._EXEC)

        assert outcome.ok is False
        assert outcome.changed is False
        assert "did NOT compile" in outcome.message
        assert writes == [] and runs == [], "must not touch the host after a failed validate"

    def test_a_sudo_failure_warns_and_never_raises(self, monkeypatch):
        """An install must never die because a hardening step failed."""
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: "5.0")
        monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
        self._accept_exec_path(monkeypatch)

        def boom(*_a, **_k):
            raise RuntimeError("sudo: a password is required")

        outcome = aa.install(boom, lambda *_a: None, lambda *_a: (0, ""), 1000, 1000, self._EXEC)

        assert outcome.ok is False
        assert outcome.changed is False
        assert "still start" in outcome.message
        assert "fail closed" in outcome.message

    def test_does_not_claim_success_when_enforcement_cannot_be_verified(self, monkeypatch):
        """A profile that loads but does not take effect is worse than none."""
        from kiro_crew.service import apparmor as aa

        writes, runs, write, run = self._writers()
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: "5.0")
        monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
        monkeypatch.setattr(
            aa, "verify_enforcement", lambda _c, _u, _g: (False, "probe still fails")
        )
        self._accept_exec_path(monkeypatch)

        outcome = aa.install(write, run, lambda *_a: (0, ""), 1000, 1000, self._EXEC)

        assert outcome.changed is True  # the file WAS written
        assert outcome.ok is False
        assert "Not claiming success" in outcome.message

    def test_happy_path_validates_loads_then_verifies(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        writes, runs, write, run = self._writers()
        order: list[str] = []
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: "5.0")
        monkeypatch.setattr(
            aa, "validate", lambda _p, _t: (order.append("validate"), (True, ""))[1]
        )
        monkeypatch.setattr(
            aa,
            "verify_enforcement",
            lambda _c, _u, _g: (order.append("verify"), (True, None))[1],
        )

        def tracked_write(text, dest):
            order.append("write")
            write(text, dest)

        def tracked_run(*argv):
            order.append("load")
            run(*argv)

        self._accept_exec_path(monkeypatch)

        outcome = aa.install(
            tracked_write, tracked_run, lambda *_a: (0, ""), 1000, 1000, self._EXEC
        )

        assert outcome.ok is True and outcome.changed is True
        assert str(aa.PROFILE_PATH) in outcome.message
        # Validate BEFORE writing, load before verifying.
        assert order == ["validate", "write", "load", "verify"]
        assert writes[0][1] == str(aa.PROFILE_PATH)
        assert runs[0][1:] == ("-r", "-W", str(aa.PROFILE_PATH))

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="validate_exec_path refuses Windows paths outright (backslash is an "
        "AppArmor glob metachar); the service profile is Linux-only",
    )
    def test_exec_path_attaches_the_profile_to_the_resolved_launcher(
        self, monkeypatch, durable_dir
    ):
        """A valid ``exec_path`` makes the WRITTEN profile text carry an
        attachment to the resolved script, not just a bare named profile.

        ``durable_dir`` (not raw ``tmp_path``): on Linux CI the pytest temp dir
        lives under ``/tmp``, which the prefix denylist and the mode walk both
        refuse — correctly, and each refusal has its own test. This test is
        about the RENDERED attachment, so those rules are neutralised.
        """
        from kiro_crew.service import apparmor as aa

        launcher = durable_dir / "kirocrew"
        launcher.write_text("#!/bin/sh\n")
        os.chmod(launcher, 0o755)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a launcher fixture must carry the exec bit a real venv launcher has; the file lives in a test-owned tmp dir.  # noqa: E501  # fmt: skip
        writes, runs, write, run = self._writers()
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: None)
        monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
        monkeypatch.setattr(aa, "verify_enforcement", lambda _c, _u, _g: (True, None))
        expected_uid = launcher.stat().st_uid

        outcome = aa.install(
            write,
            run,
            lambda *_a: (0, ""),
            1000,
            1000,
            exec_path=str(launcher),
            expected_uid=expected_uid,
        )

        assert outcome.ok is True and outcome.changed is True
        assert str(launcher.resolve()) in outcome.message
        written_text = writes[0][0]
        assert f'profile {aa.PROFILE_NAME} "{launcher.resolve()}"' in written_text

    def test_an_unresolvable_exec_path_is_a_clean_non_fatal_skip(self, monkeypatch):
        """A launcher path that fails validation must not write anything, and
        must not be confused with a compile failure or a sudo failure — it is
        its own named case with its own message."""
        from kiro_crew.service import apparmor as aa

        writes, runs, write, run = self._writers()
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))

        outcome = aa.install(
            write,
            run,
            lambda *_a: (0, ""),
            1000,
            1000,
            exec_path="/nonexistent/path/kirocrew",
        )

        assert outcome.ok is False
        assert outcome.changed is False
        assert "AppArmor profile not installed" in outcome.message
        assert writes == [] and runs == []

    def test_uninstall_is_a_noop_when_no_profile_is_present(self, monkeypatch, tmp_path):
        from kiro_crew.service import apparmor as aa

        _w, runs, _write, run = self._writers()
        monkeypatch.setattr(aa, "PROFILE_PATH", tmp_path / "absent")

        outcome = aa.uninstall(run)

        assert outcome.changed is False
        assert runs == []

    def test_uninstall_unloads_then_removes(self, monkeypatch, tmp_path):
        """Whatever removes the service removes the grant — no orphaned profile."""
        from kiro_crew.service import apparmor as aa

        profile = tmp_path / aa.PROFILE_NAME
        profile.write_text("profile", encoding="utf-8")
        _w, runs, _write, run = self._writers()
        monkeypatch.setattr(aa, "PROFILE_PATH", profile)
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")

        outcome = aa.uninstall(run)

        assert outcome.changed is True
        assert runs[0][1:] == ("-R", str(profile))
        assert runs[1] == ("rm", "-f", str(profile))


class TestAppArmorUnitDirective:
    """The retired ``AppArmorProfile=`` directive must never reappear in the unit.

    The profile is attached by path; when both mechanisms are present,
    systemd's ``change_onexec`` silently wins and defeats the path attachment.
    """

    def test_no_directive_by_default(self, monkeypatch):
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        gid = MagicMock(returncode=0, stdout="tester\n", stderr="")
        with (
            patch("kiro_crew.service.common.shutil.which", return_value="/usr/bin/kirocrew"),
            patch("kiro_crew.service.linux.subprocess.run", return_value=gid),
        ):
            unit = svc_linux.render_unit()

        assert "AppArmorProfile" not in unit

    def test_install_never_writes_the_directive_even_when_the_host_needs_a_profile(
        self, monkeypatch
    ):
        """The unit ``linux.install()`` writes must never carry the
        directive — a unit written WITH it silently defeats the path-attached
        profile it installs (systemd's change_onexec wins over the kernel's
        automatic path attachment). Asserted end-to-end through ``install()``,
        not just on ``render_unit`` in isolation, so a regression that starts
        threading a profile name back into the written unit is caught."""
        from kiro_crew.service import apparmor as aa
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setenv("USER", "tester")
        monkeypatch.setattr(svc_linux, "_current_user", lambda: "tester")
        monkeypatch.setattr(svc_linux, "_current_uid", lambda _u: 1000)
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(
            svc_linux, "install_apparmor_profile", lambda _uid: aa.ProfileOutcome(True, "ok")
        )
        monkeypatch.setattr(svc_linux, "_seed_env_file", lambda: None)
        written: list[str] = []
        monkeypatch.setattr(
            svc_linux,
            "_write_unit_via_sudo",
            lambda contents: (written.append(contents), MagicMock(returncode=0))[1],
        )
        ok = MagicMock(returncode=0, stdout="", stderr="")
        monkeypatch.setattr(svc_linux, "_systemctl", lambda *a, **k: ok)

        svc_linux.install()

        assert written, "render_unit's output was never written"
        assert "AppArmorProfile" not in written[0]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="install_apparmor_profile() calls os.getuid(), absent on Windows; "
    "the systemd service path is Linux-only",
)
class TestInstallApparmorProfileAttachesToTheLauncher:
    """The service caller must hand ``apparmor.install`` the launcher
    path and the SERVICE account's uid, not the installer process's own uid."""

    def test_passes_kirocrew_bin_as_exec_path_and_threads_expected_uid(self, monkeypatch):
        from kiro_crew.service import apparmor as aa
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setattr(svc_linux, "kirocrew_bin", lambda: "/opt/kirocrew-venv/bin/kirocrew")
        calls = []

        def fake_install(*args, **kwargs):
            calls.append((args, kwargs))
            return aa.ProfileOutcome(True, "ok")

        monkeypatch.setattr(aa, "install", fake_install)

        outcome = svc_linux.install_apparmor_profile(4242)

        assert outcome.ok is True
        assert len(calls) == 1
        _args, kwargs = calls[0]
        assert kwargs["exec_path"] == "/opt/kirocrew-venv/bin/kirocrew"
        assert kwargs["expected_uid"] == 4242

    def test_an_unresolved_service_account_skips_the_install(self, monkeypatch):
        """``_current_uid`` returns None on a lookup failure; the install must
        SKIP rather than forward None: ``_substitutable_by_others`` reads None
        as "check against the calling process's uid", which under ``sudo`` is
        root — a root-owned shared launcher would then pass the ownership
        check and the userns grant would extend to every account on the host."""
        from kiro_crew.service import apparmor as aa
        from kiro_crew.service import linux as svc_linux

        monkeypatch.setattr(svc_linux, "kirocrew_bin", lambda: "/opt/kirocrew-venv/bin/kirocrew")
        calls = []
        monkeypatch.setattr(
            aa, "install", lambda *a, **kw: (calls.append(kw), aa.ProfileOutcome(True, "ok"))[1]
        )

        outcome = svc_linux.install_apparmor_profile(None)

        assert calls == [], "apparmor.install must not run without a resolved service uid"
        assert outcome.changed is False
        assert outcome.ok is False
        assert "could not be resolved" in outcome.message
        assert "re-run" in outcome.message.lower()


class TestAppArmorNeverFailsTheInstall:
    """A hardening step must not be able to turn a working install into a failure.

    Every other step in ``linux.install()`` is fail-hard; this one deliberately is
    not. A gateway running without the profile is the pre-existing status quo,
    whereas aborting the install because a profile could not be loaded would be a
    regression that leaves the user with no service at all.
    """

    @staticmethod
    def _patched(monkeypatch, outcome):
        from kiro_crew.service import controller
        from kiro_crew.service.common import Platform

        monkeypatch.setattr(controller, "current_platform", lambda: Platform.SYSTEMD)
        monkeypatch.setattr(controller.linux, "install", lambda **_kw: outcome)
        monkeypatch.setattr(controller, "installed_unit_path", lambda: None)
        # The install also turns linger on for the service account and reports it
        # with its own warning sign; stub that step out so the assertions here see
        # the AppArmor outcome alone, whatever the host running the suite has set.
        monkeypatch.setattr(controller.linux, "enable_service_account_linger", lambda: None)
        return controller

    def test_install_still_succeeds_when_the_profile_fails(self, monkeypatch, capsys):
        from kiro_crew.service.apparmor import ProfileOutcome

        controller = self._patched(
            monkeypatch,
            ProfileOutcome(False, "AppArmor profile could not be installed (boom)", ok=False),
        )

        rc = controller.install_service()

        assert rc == 0, "a failed hardening step must not fail the service install"
        out = capsys.readouterr().out
        assert "kirocrew service installed and started" in out
        assert "Warning:" in out, "the failure must still be surfaced, not swallowed"
        assert "could not be installed" in out

    def test_install_reports_the_profile_on_success(self, monkeypatch, capsys):
        from kiro_crew.service.apparmor import ProfileOutcome

        controller = self._patched(
            monkeypatch, ProfileOutcome(True, "AppArmor profile installed at /etc/apparmor.d/x")
        )

        rc = controller.install_service()

        out = capsys.readouterr().out
        assert rc == 0
        assert "AppArmor profile installed at" in out
        assert "Warning:" not in out

    def test_a_silent_skip_prints_nothing_extra(self, monkeypatch, capsys):
        """On Debian/Arch/RHEL the step must be invisible, not chatty."""
        from kiro_crew.service.apparmor import ProfileOutcome

        controller = self._patched(monkeypatch, ProfileOutcome(False, ""))

        rc = controller.install_service()

        out = capsys.readouterr().out
        assert rc == 0
        assert "AppArmor" not in out
        assert "Warning:" not in out

    def test_uninstall_removes_the_profile_and_still_reports_success(self, monkeypatch, capsys):
        from kiro_crew.service import controller
        from kiro_crew.service.apparmor import ProfileOutcome
        from kiro_crew.service.common import Platform

        removed: list[bool] = []

        def remove():
            removed.append(True)
            return ProfileOutcome(True, "AppArmor profile removed from /etc/apparmor.d/x")

        monkeypatch.setattr(controller, "current_platform", lambda: Platform.SYSTEMD)
        monkeypatch.setattr(
            controller.linux,
            "uninstall",
            lambda: controller.linux.UninstallReport("removed (/etc/x.service)", "not installed"),
        )
        monkeypatch.setattr(controller.linux, "remove_apparmor_profile", remove)

        rc = controller.uninstall_service()

        assert rc == 0
        assert removed == [True], "uninstall must not leave an orphaned userns grant"
        assert "AppArmor profile removed" in capsys.readouterr().out


class TestEnforcementVerificationIsSafeAndFaithful:
    """Verification must be privileged enough to work, and safe enough to trust.

    Three properties, each of which was a real bug or a real vulnerability:
    it needs privilege to ENTER the profile (bare aa-exec silently execs
    unconfined and yields a false negative); it must not execute anything
    user-writable as root (the venv interpreter is user-writable, so running it
    under sudo is a local privilege escalation); and the probe itself must run
    UNPRIVILEGED or it proves nothing, since root may create namespaces
    regardless of the restriction.
    """

    def test_never_spawns_unprivileged_and_drops_back_to_the_caller(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(
            aa.subprocess,
            "run",
            lambda *_a, **_k: pytest.fail("verification must not spawn unprivileged"),
        )
        monkeypatch.setattr(aa, "_resolve_trusted", lambda name: f"/usr/bin/{name}")

        def sudo_capture(*argv):
            calls.append(argv)
            return (0, "")

        ok, problem = aa.verify_enforcement(sudo_capture, 1000, 1000)

        assert ok is True and problem is None
        argv = calls[0]
        assert argv[:3] == ("/usr/bin/aa-exec", "-p", aa.PROFILE_NAME)
        # Privilege is dropped back to the invoking user INSIDE the profile.
        assert "/usr/bin/setpriv" in argv
        assert "--reuid=1000" in argv and "--regid=1000" in argv
        assert "--clear-groups" in argv

    def test_uses_a_trusted_python_never_the_user_writable_venv(self, monkeypatch):
        """sys.executable is user-writable; running it under sudo would be an LPE."""
        import sys as _sys

        from kiro_crew.service import apparmor as aa

        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(aa, "_resolve_trusted", lambda name: f"/usr/bin/{name}")
        aa.verify_enforcement(lambda *argv: (calls.append(argv), (0, ""))[1], 1000, 1000)

        argv = calls[0]
        assert "/usr/bin/python3" in argv
        assert _sys.executable not in argv
        # And the payload must not import our own (user-writable) package.
        assert "kiro_crew" not in " ".join(argv)

    def test_runs_the_trusted_python_in_isolated_mode(self, monkeypatch):
        """Under `sudo kirocrew service install` this python is root."""
        from kiro_crew.service import apparmor as aa

        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(aa, "_resolve_trusted", lambda name: f"/usr/bin/{name}")
        aa.verify_enforcement(lambda *argv: (calls.append(argv), (0, ""))[1], 1000, 1000)

        argv = calls[0]
        at = argv.index("/usr/bin/python3")
        assert argv[at + 1 : at + 4] == ("-I", "-c", aa._VERIFY_SNIPPET)

    def test_privileged_capture_starts_in_root_without_python_env(self, monkeypatch):
        """Never the operator's cwd, never an inherited PYTHON* variable."""
        from kiro_crew.service import linux

        seen: dict = {}

        def fake_run(argv, **kwargs):
            seen.update(kwargs, argv=argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(linux.subprocess, "run", fake_run)
        monkeypatch.setattr(linux, "_privilege_prefix", lambda: ["sudo"])
        monkeypatch.setenv("PYTHONPATH", "/tmp/planted")
        monkeypatch.setenv("PYTHONSTARTUP", "/tmp/planted/s.py")
        monkeypatch.setenv("KC_8414_KEEP", "kept")

        assert linux._sudo_capture("aa-exec", "-p", "x") == (0, "")

        assert seen["argv"] == ["sudo", "aa-exec", "-p", "x"]
        assert seen["cwd"] == "/"
        assert not [k for k in seen["env"] if k.startswith("PYTHON")]
        assert seen["env"]["KC_8414_KEEP"] == "kept"

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX service install path")
    @pytest.mark.parametrize("via", ["bare-runner", "service-capture"])
    def test_code_planted_in_cwd_or_pythonpath_never_runs(self, monkeypatch, tmp_path, via):
        """End to end: `cd /tmp && sudo kirocrew service install` with a
        planted ctypes.py / sitecustomize.py. The probe's own first import must
        resolve to the stdlib, and no planted file may run.

        `bare-runner` runs the built argv from the planted cwd with PYTHONPATH
        set, so only `-I` stands between it and the plant. `service-capture`
        goes through the real privileged-capture helper (sudo stubbed out).
        """
        from kiro_crew.service import apparmor as aa
        from kiro_crew.service import linux

        planted = tmp_path / "planted"
        planted.mkdir()
        marker = tmp_path / "PLANTED_RAN"
        hook = f"open({str(marker)!r}, 'a').write(__name__ + '\\n')\n"
        (planted / "ctypes.py").write_text(hook, encoding="utf-8")
        (planted / "sitecustomize.py").write_text(hook, encoding="utf-8")
        (planted / "usercustomize.py").write_text(hook, encoding="utf-8")

        python = sys.executable
        monkeypatch.setattr(
            aa, "_resolve_trusted", lambda name: python if name == "python3" else f"/usr/bin/{name}"
        )
        # The snippet's real first line (its import), then report what it got.
        first_line = aa._VERIFY_SNIPPET.splitlines()[0]
        assert first_line.startswith("import ctypes")
        monkeypatch.setattr(
            aa,
            "_VERIFY_SNIPPET",
            first_line + "\nprint(ctypes.__file__)\n",
        )
        monkeypatch.chdir(planted)
        monkeypatch.setenv("PYTHONPATH", str(planted))
        monkeypatch.setenv("PYTHONUSERBASE", str(planted))

        import subprocess as _sp

        def python_part(argv):
            # Drop the aa-exec / setpriv wrappers: they need root and a loaded
            # profile; the interpreter and its flags are what is under test.
            return argv[argv.index(python) :]

        if via == "bare-runner":

            def sudo_capture(*argv):
                res = _sp.run(
                    python_part(argv),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                return (res.returncode, res.stderr + res.stdout)

        else:
            monkeypatch.setattr(linux, "_privilege_prefix", lambda: [])

            def sudo_capture(*argv):
                return linux._sudo_capture(*python_part(argv))

        ok, problem = aa.verify_enforcement(sudo_capture, os.getuid(), os.getgid())

        assert ok is True, problem
        assert not marker.exists(), marker.read_text(encoding="utf-8")

    def test_a_missing_trusted_tool_is_inconclusive_not_a_failure_claim(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(
            aa, "_resolve_trusted", lambda name: None if name == "setpriv" else "/usr/bin/x"
        )

        ok, problem = aa.verify_enforcement(lambda *_a: (0, ""), 1000, 1000)

        assert ok is False
        assert "could not verify" in problem
        assert "setpriv" in problem

    def test_a_failing_probe_inside_the_profile_is_surfaced(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "_resolve_trusted", lambda name: f"/usr/bin/{name}")

        ok, problem = aa.verify_enforcement(
            lambda *_a: (1, "unshare(CLONE_NEWNS) failed with errno 1 (EPERM)"), 1000, 1000
        )

        assert ok is False
        assert "CLONE_NEWNS" in problem


class TestTrustedToolResolution:
    """Anything handed to sudo must not be resolvable through the user's $PATH."""

    def test_rejects_a_binary_outside_the_trusted_dirs(self, monkeypatch, tmp_path):
        from kiro_crew.service import apparmor as aa

        fake = tmp_path / "apparmor_parser"
        fake.write_text("#!/bin/sh\n", encoding="utf-8")
        fake.chmod(0o755)
        # A PATH-based lookup would find this; a trusted-dir lookup must not.
        monkeypatch.setenv("PATH", f"{tmp_path}:/usr/sbin:/usr/bin")
        monkeypatch.setattr(aa, "_TRUSTED_BIN_DIRS", (str(tmp_path),))

        # Present but user-owned -> refused.
        assert aa._resolve_trusted("apparmor_parser") is None

    def test_rejects_a_group_or_world_writable_binary(self, monkeypatch, tmp_path):
        from kiro_crew.service import apparmor as aa

        target = tmp_path / "aa-exec"
        target.write_text("#!/bin/sh\n", encoding="utf-8")
        target.chmod(0o777)
        monkeypatch.setattr(aa, "_TRUSTED_BIN_DIRS", (str(tmp_path),))

        assert aa._resolve_trusted("aa-exec") is None

    def test_missing_binary_returns_none(self, monkeypatch, tmp_path):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "_TRUSTED_BIN_DIRS", (str(tmp_path),))
        assert aa._resolve_trusted("nope") is None

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="asserts POSIX ownership/permission semantics on a real system binary; "
        "Windows has neither /bin/sh nor a root uid, and the AppArmor path is Linux-only",
    )
    @pytest.mark.skipif(
        os.path.exists("/bin/sh") and os.stat("/bin/sh").st_uid != 0,
        reason="system binaries are not root-owned on this host",
    )
    def test_resolves_a_real_root_owned_system_binary(self):
        """Against the real filesystem, not a fixture: /bin/sh must resolve."""
        from kiro_crew.service import apparmor as aa

        resolved = aa._resolve_trusted("sh")
        assert resolved is not None and resolved.startswith("/")


class TestProfileLoadsBeforeTheServiceStarts:
    """Ordering is load-bearing: the directive only applies at unit START.

    Loading the profile after `systemctl restart` leaves the FIRST gateway process
    unprofiled, so every agent spawn fails closed until someone restarts again —
    which is exactly the state this feature exists to prevent.
    """

    def test_profile_is_installed_before_daemon_reload_and_restart(self, monkeypatch):
        from kiro_crew.service import apparmor as aa
        from kiro_crew.service import linux as svc_linux

        order: list[str] = []
        monkeypatch.setenv("USER", "tester")
        monkeypatch.setattr(svc_linux, "_current_user", lambda: "tester")
        # A root runner reads the user scope as unreachable and skips its `show`.
        monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        monkeypatch.setattr(svc_linux, "render_unit", lambda *_a, **_kw: "unit")
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(
            svc_linux,
            "_write_unit_via_sudo",
            lambda _c: (order.append("write-unit"), MagicMock(returncode=0))[1],
        )
        monkeypatch.setattr(
            svc_linux,
            "install_apparmor_profile",
            lambda _uid: (order.append("load-profile"), aa.ProfileOutcome(True, "installed"))[1],
        )
        # The one unprivileged `show` before the write asks the user scope about
        # our unit; an empty answer reads as unreachable, so the install goes on.
        monkeypatch.setattr(
            svc_linux,
            "_systemctl",
            lambda *args, **_kw: (
                order.append(args[0]),
                MagicMock(returncode=0, stdout="", stderr=""),
            )[1],
        )
        # _seed_env_file calls _sudo_run("test", "-e", ...) which blocks for a
        # sudo password on non-Linux hosts (macOS). The function is best-effort
        # and not under test here — patch it to a no-op.
        monkeypatch.setattr(svc_linux, "_seed_env_file", lambda: None)
        monkeypatch.setattr(svc_linux, "_running_gateway_refusal", lambda _user: None)
        monkeypatch.setattr(svc_linux, "_require_privilege", lambda: None)  # needs no sudo

        outcome = svc_linux.install()

        assert outcome.ok is True
        assert order == [
            "show",
            "write-unit",
            "load-profile",
            "daemon-reload",
            "enable",
            "reset-failed",
            "restart",
        ], order
        # The profile must be loaded strictly before the unit is started.
        assert order.index("load-profile") < order.index("restart")


class TestAppArmorProfileValidation:
    """``validate`` parses a profile WITHOUT loading it.

    Loading needs root and a wrong profile that loads is a confined gateway that
    cannot start; parsing first is what turns that into a message. ``--skip-cache``
    is load-bearing: writing ``/var/cache/apparmor`` needs root and this runs
    before any privileged step.
    """

    @staticmethod
    def _fake_run(monkeypatch, *, returncode=0, stdout="", stderr="", raises=None):
        from kiro_crew.service import apparmor as aa

        seen: dict = {}

        def _run(argv, **kw):
            seen["argv"] = list(argv)
            seen["kw"] = kw
            if raises is not None:
                raise raises
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

        monkeypatch.setattr(aa.subprocess, "run", _run)
        return seen

    def test_a_clean_parse_reports_ok(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        seen = self._fake_run(monkeypatch)
        ok, detail = aa.validate("/usr/sbin/apparmor_parser", "profile x {}")

        assert (ok, detail) == (True, "")
        assert seen["argv"][:3] == ["/usr/sbin/apparmor_parser", "-Q", "--skip-cache"]

    def test_the_profile_text_reaches_the_parser_and_the_temp_file_is_removed(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        seen = self._fake_run(monkeypatch)
        written: dict = {}

        def _capture(argv, **kw):
            written["text"] = Path(argv[-1]).read_text(encoding="utf-8")
            written["path"] = argv[-1]
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(aa.subprocess, "run", _capture)
        aa.validate("/usr/sbin/apparmor_parser", "profile marker {}")

        assert written["text"] == "profile marker {}"
        # The temp file carries a profile, not a secret, but leaving one per
        # install attempt is still a leak of /tmp entries.
        assert not Path(written["path"]).exists()
        assert seen == {}

    def test_a_parse_failure_returns_the_parsers_own_words(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        self._fake_run(monkeypatch, returncode=1, stderr="  syntax error at line 3  ")
        assert aa.validate("/usr/sbin/apparmor_parser", "bad") == (
            False,
            "syntax error at line 3",
        )

    def test_stdout_is_used_when_stderr_is_empty(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        self._fake_run(monkeypatch, returncode=1, stdout="told you so")
        assert aa.validate("/usr/sbin/apparmor_parser", "bad") == (False, "told you so")

    def test_a_missing_parser_is_a_failure_not_a_crash(self, monkeypatch):
        from kiro_crew.service import apparmor as aa

        self._fake_run(monkeypatch, raises=OSError("no such file"))
        ok, detail = aa.validate("/usr/sbin/apparmor_parser", "profile x {}")

        assert ok is False
        assert "no such file" in detail

    def test_a_parser_timeout_is_a_failure_not_a_crash(self, monkeypatch):
        import subprocess

        from kiro_crew.service import apparmor as aa

        self._fake_run(monkeypatch, raises=subprocess.TimeoutExpired("p", 30))
        assert aa.validate("/usr/sbin/apparmor_parser", "profile x {}")[0] is False


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the service profile is Linux-only, and validate_exec_path refuses Windows "
    "paths outright (backslash is an AppArmor glob metachar)",
)
class TestServiceAttachmentFollowsUpdates:
    """An update must not detach the service profile.

    Every update installs the next version as a sibling tree,
    ``crew-venv-<version>``, and repoints ``crew-venv-current`` at it. The
    kernel matches an attachment against the path ``ExecStart`` resolves to, so
    a profile attached to one tree's launcher stops applying at the first fresh
    start after an update and the sandbox fails closed.
    """

    @staticmethod
    def _host(monkeypatch):
        from kiro_crew.service import apparmor as aa

        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (4, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: None)
        monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
        monkeypatch.setattr(aa, "verify_enforcement", lambda _c, _u, _g: (True, None))
        return aa

    @staticmethod
    def _layout(monkeypatch, root: Path):
        from kiro_crew.platform import wheel_engine

        layout = wheel_engine.ManagedVenvLayout(
            legacy=root / "crew-venv", stable_link=root / "crew-venv-current"
        )
        monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: layout)
        return layout

    @staticmethod
    def _launcher(path: Path) -> Path:
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        return path

    @staticmethod
    def _attachment(aa, exec_path: Path) -> str:
        """Run the real install and return what the written profile attaches to."""
        writes: list[str] = []
        outcome = aa.install(
            lambda text, _dest: writes.append(text),
            lambda *_a: None,
            lambda *_a: (0, ""),
            1000,
            1000,
            exec_path=str(exec_path),
            expected_uid=exec_path.stat().st_uid,
        )
        assert outcome.ok is True and outcome.changed is True, outcome.message
        decl = [ln for ln in writes[0].splitlines() if ln.startswith(f"profile {aa.PROFILE_NAME} ")]
        assert len(decl) == 1, writes[0]
        return decl[0].split('"')[1]

    def test_a_versioned_tree_launcher_attaches_to_every_sibling_tree(
        self, monkeypatch, durable_dir
    ):
        aa = self._host(monkeypatch)
        layout = self._layout(monkeypatch, durable_dir)
        self._launcher(layout.versioned_tree("0.13.0") / "bin" / "kirocrew")
        layout.stable_link.symlink_to(layout.versioned_tree("0.13.0"))

        attached = self._attachment(aa, layout.stable_link / "bin" / "kirocrew")

        assert attached == f"{durable_dir.resolve()}/crew-venv-*/bin/kirocrew"
        promoted = durable_dir.resolve() / "crew-venv-0.14.0" / "bin" / "kirocrew"
        assert aa.attachment_covers(attached, str(promoted))

    def test_a_parent_another_account_can_write_keeps_the_exact_path(
        self, monkeypatch, durable_dir
    ):
        """``KIROCREW_VENV=/srv/crew`` beside another account's ``/srv/crew-dev``:
        a glob under a parent this account does not own alone would grant the
        other account's launcher too, so the parent must pass the launcher's
        own takeover check."""
        aa = self._host(monkeypatch)
        layout = self._layout(monkeypatch, durable_dir)
        launcher = self._launcher(layout.versioned_tree("0.13.0") / "bin" / "kirocrew")
        parent = durable_dir.resolve()
        checked: list[Path] = []

        def takeover(path, expected_uid=None, candidate=None):
            checked.append(path)
            return "writable by another account" if path == parent else None

        monkeypatch.setattr(aa, "_substitutable_by_others", takeover)

        attached = self._attachment(aa, launcher)

        assert attached == str(launcher.resolve())
        assert parent in checked

    @pytest.mark.parametrize(
        "relative",
        [
            "crew-dev-1.0/bin/kirocrew",
            "crew-venv-1.0/bin/kirocrew-dev",
            "elsewhere/bin/kirocrew",
        ],
    )
    def test_a_launcher_outside_the_versioned_trees_keeps_the_exact_path(
        self, monkeypatch, durable_dir, relative
    ):
        """A sibling of another name, another console script and a launcher
        outside the layout are each one file, never a family."""
        aa = self._host(monkeypatch)
        self._layout(monkeypatch, durable_dir)
        launcher = self._launcher(durable_dir / relative)

        assert self._attachment(aa, launcher) == str(launcher.resolve())

    @pytest.mark.parametrize("start", ["installer-venv", "update-tree"])
    def test_the_installer_venv_and_the_update_trees_share_one_attachment(
        self, monkeypatch, durable_dir, start
    ):
        """An installer re-run points the link back at the installer's venv, and an
        update points it at the next tree, so whichever one ``service install`` ran
        from, the profile covers both."""
        aa = self._host(monkeypatch)
        layout = self._layout(monkeypatch, durable_dir)
        self._launcher(layout.legacy / "bin" / "kirocrew")
        self._launcher(layout.versioned_tree("0.14.0") / "bin" / "kirocrew")
        tree = layout.legacy if start == "installer-venv" else layout.versioned_tree("0.14.0")

        attached = self._attachment(aa, tree / "bin" / "kirocrew")

        root = durable_dir.resolve()
        assert attached == f"{root}/crew-venv{{,-*}}/bin/kirocrew"
        assert aa.attachment_covers(attached, f"{root}/crew-venv/bin/kirocrew")
        assert aa.attachment_covers(attached, f"{root}/crew-venv-0.15.0/bin/kirocrew")
        assert not aa.attachment_covers(attached, f"{root}/crew-venvX/bin/kirocrew")

    @pytest.mark.parametrize(
        ("case", "start", "expected"),
        [
            ("symlinked-venv", "installer-venv", "exact"),
            ("symlinked-venv", "update-tree", "update-trees"),
            ("venv-launcher-refused", "update-tree", "update-trees"),
            ("foreign-parent", "installer-venv", "exact"),
        ],
    )
    def test_the_installer_venv_joins_only_beside_the_update_trees_and_validated(
        self, monkeypatch, durable_dir, case, start, expected
    ):
        """The installer's venv joins only when its launcher passes the check every
        attached launcher passes and sits in the directory the update trees are
        built in; otherwise each start keeps what it had before."""
        aa = self._host(monkeypatch)
        layout = self._layout(monkeypatch, durable_dir)
        root = durable_dir.resolve()
        if case == "symlinked-venv":
            moved = self._launcher(durable_dir / "elsewhere" / "crew-venv" / "bin" / "kirocrew")
            layout.legacy.symlink_to(moved.parent.parent)
        else:
            self._launcher(layout.legacy / "bin" / "kirocrew")
        update = self._launcher(layout.versioned_tree("0.14.0") / "bin" / "kirocrew")
        flagged = {
            "venv-launcher-refused": root / "crew-venv" / "bin" / "kirocrew",
            "foreign-parent": root,
        }.get(case)

        def takeover(path, expected_uid=None, candidate=None):
            return "writable by another account" if path == flagged else None

        monkeypatch.setattr(aa, "_substitutable_by_others", takeover)
        launcher = layout.legacy / "bin" / "kirocrew" if start == "installer-venv" else update

        attached = self._attachment(aa, launcher)

        if expected == "exact":
            assert attached == str(launcher.resolve())
        else:
            assert attached == f"{root}/crew-venv-*/bin/kirocrew"

    def test_a_managed_update_version_script_attaches_to_every_version_of_this_tool(
        self, monkeypatch, durable_dir
    ):
        """The shared launcher execs the current version's script, so every version
        folder of this tool is covered, and no other tool the launcher dispatches."""
        aa = self._host(monkeypatch)
        self._layout(monkeypatch, durable_dir)
        tools = durable_dir / "tools"
        script = self._launcher(tools / "kirocrew" / "0.12.2.4" / "bin" / "kirocrew")

        attached = self._attachment(aa, script)

        root = tools.resolve()
        assert attached == f"{root}/kirocrew/*/bin/kirocrew"
        assert aa.attachment_covers(attached, f"{root}/kirocrew/0.12.2.5/bin/kirocrew")
        assert not aa.attachment_covers(attached, f"{root}/other/0.12.2.5/bin/kirocrew")
        assert not aa.attachment_covers(
            attached, f"{root}/kirocrew/0.12.2.5/python3.12/bin/python3"
        )

    def test_a_managed_update_root_another_account_can_write_keeps_the_exact_path(
        self, monkeypatch, durable_dir
    ):
        aa = self._host(monkeypatch)
        self._layout(monkeypatch, durable_dir)
        script = self._launcher(
            durable_dir / "tools" / "kirocrew" / "0.12.2.4" / "bin" / "kirocrew"
        )
        tool = (durable_dir / "tools" / "kirocrew").resolve()

        def takeover(path, expected_uid=None, candidate=None):
            return "writable by another account" if path == tool else None

        monkeypatch.setattr(aa, "_substitutable_by_others", takeover)

        assert self._attachment(aa, script) == str(script.resolve())

    @pytest.mark.parametrize(
        "relative",
        [
            "tools/other/0.12.2.4/bin/kirocrew",
            "tools/kirocrew/latest/bin/kirocrew",
            "tooling/kirocrew/0.12.2.4/bin/kirocrew",
        ],
    )
    def test_a_script_outside_this_tools_version_folders_keeps_the_exact_path(
        self, monkeypatch, durable_dir, relative
    ):
        aa = self._host(monkeypatch)
        self._layout(monkeypatch, durable_dir)
        script = self._launcher(durable_dir / relative)

        assert self._attachment(aa, script) == str(script.resolve())


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the systemd unit is Linux-only, and the test reads os.getuid(), absent on Windows",
)
class TestAUnitFromTheInstallerVenvFollowsUpdates:
    """A unit installed from the installer's fixed venv starts it through the stable link.

    An update installs the next version beside the venv and repoints only
    ``crew-venv-current``, so a unit naming the venv's own launcher would keep
    starting the version the installer put there.
    """

    _trees = TestServiceAttachmentFollowsUpdates

    @staticmethod
    def _exec_start(monkeypatch, launcher: Path) -> str:
        """``ExecStart=`` of the unit rendered while *launcher*'s venv runs ``service install``."""
        from kiro_crew.service import common
        from kiro_crew.service import linux as svc_linux

        launcher.chmod(0o755)  # fmt: skip
        monkeypatch.setenv("USER", "tester")
        monkeypatch.setattr(svc_linux, "_current_uid", lambda _user: os.getuid())
        monkeypatch.setattr(common.sys, "executable", str(launcher.parent / "python3"))
        unit = svc_linux.render_unit()
        return next(line for line in unit.splitlines() if line.startswith("ExecStart="))

    @staticmethod
    def _started(path: Path) -> str:
        from kiro_crew.service import linux as svc_linux

        return f"ExecStart={svc_linux._sd_quote(str(path))} gateway --no-open"

    @pytest.mark.parametrize("profile", [False, True], ids=["no-profile", "profile"])
    @pytest.mark.parametrize("linked", ["installer-venv", "update-tree"])
    def test_it_starts_the_launcher_through_the_stable_link(
        self, monkeypatch, durable_dir, profile, linked
    ):
        aa = self._trees._host(monkeypatch)
        if not profile:
            monkeypatch.setattr(aa, "should_install", lambda: (False, "not restricted"))
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        layout = self._trees._layout(monkeypatch, durable_dir)
        launcher = self._trees._launcher(layout.legacy / "bin" / "kirocrew")
        target = layout.legacy
        if linked == "update-tree":
            target = layout.versioned_tree("0.14.0")
            self._trees._launcher(target / "bin" / "kirocrew")
        layout.stable_link.symlink_to(target)

        assert self._exec_start(monkeypatch, launcher) == self._started(
            layout.stable_link / "bin" / "kirocrew"
        )

    @pytest.mark.parametrize(
        "case", ["foreign-parent", "symlinked-venv", "directory-at-the-link", "service-bin"]
    )
    def test_it_keeps_the_venv_launcher_where_the_link_or_the_profile_cannot_follow(
        self, monkeypatch, durable_dir, case
    ):
        """A profile that cannot cover the update trees keeps the unit on the file it
        attaches to; a stable name that is not a link, and an operator's pinned
        program, are never rerouted."""
        aa = self._trees._host(monkeypatch)
        monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
        layout = self._trees._layout(monkeypatch, durable_dir)
        if case == "symlinked-venv":
            moved = self._trees._launcher(
                durable_dir / "elsewhere" / "crew-venv" / "bin" / "kirocrew"
            )
            layout.legacy.symlink_to(moved.parent.parent)
        else:
            self._trees._launcher(layout.legacy / "bin" / "kirocrew")
        launcher = layout.legacy / "bin" / "kirocrew"
        if case == "directory-at-the-link":
            self._trees._launcher(layout.stable_link / "bin" / "kirocrew")
        else:
            layout.stable_link.symlink_to(layout.legacy)
        if case == "foreign-parent":
            parent = durable_dir.resolve()

            def takeover(path, expected_uid=None, candidate=None):
                return "writable by another account" if path == parent else None

            monkeypatch.setattr(aa, "_substitutable_by_others", takeover)
        if case == "service-bin":
            monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(launcher))

        assert self._exec_start(monkeypatch, launcher) == self._started(launcher)


class TestAttachmentCovers:
    """The kernel's attachment-glob semantics, which doctor and the update hold share."""

    _GLOB = "/home/u/.kiro/crew-venv-*/bin/kirocrew"

    def test_a_star_matches_each_sibling_tree_and_never_crosses_a_slash(self):
        from kiro_crew.service import apparmor as aa

        assert aa.attachment_covers(self._GLOB, "/home/u/.kiro/crew-venv-0.13.0/bin/kirocrew")
        assert aa.attachment_covers(self._GLOB, "/home/u/.kiro/crew-venv-0.14.0/bin/kirocrew")
        assert not aa.attachment_covers(self._GLOB, "/home/u/.kiro/crew-venv-0/x/bin/kirocrew")
        assert not aa.attachment_covers(self._GLOB, "/home/u/.kiro/crew-venv/bin/kirocrew")
        assert not aa.attachment_covers(self._GLOB, "/home/u/.kiro/other/bin/kirocrew")
        assert not aa.attachment_covers(self._GLOB, "/home/u/.kiro/crew-venv-1/bin/kirocrew-x")

    def test_an_exact_attachment_covers_only_its_own_file(self):
        from kiro_crew.service import apparmor as aa

        exact = "/home/u/.kiro/crew-venv-0.13.0/bin/kirocrew"
        assert aa.attachment_covers(exact, exact)
        assert not aa.attachment_covers(exact, "/home/u/.kiro/crew-venv-0.14.0/bin/kirocrew")
        # A dot is literal, not a regex wildcard.
        assert not aa.attachment_covers(exact, "/home/u/.kiro/crew-venv-0x13.0/bin/kirocrew")

    def test_a_question_mark_is_one_character_and_a_double_star_crosses_slashes(self):
        from kiro_crew.service import apparmor as aa

        assert aa.attachment_covers("/a/crew-?/kirocrew", "/a/crew-1/kirocrew")
        assert not aa.attachment_covers("/a/crew-?/kirocrew", "/a/crew-10/kirocrew")
        assert aa.attachment_covers("/a/**/kirocrew", "/a/b/c/kirocrew")

    def test_the_installer_venv_group_covers_the_venv_and_each_update_tree(self):
        from kiro_crew.service import apparmor as aa

        group = "/home/u/.kiro/crew-venv{,-*}/bin/kirocrew"
        assert aa.attachment_covers(group, "/home/u/.kiro/crew-venv/bin/kirocrew")
        assert aa.attachment_covers(group, "/home/u/.kiro/crew-venv-0.14.0/bin/kirocrew")
        assert not aa.attachment_covers(group, "/home/u/.kiro/crew-venvX/bin/kirocrew")
        assert not aa.attachment_covers(group, "/home/u/.kiro/crew-venv-0/x/bin/kirocrew")
        # Only the one group it renders is read; a second one is hand-written.
        assert not aa.attachment_covers("/a/x{,-*}/y{,-*}/k", "/a/x/y/k")
        # Read in place: dropping the group never joins two stars into a `**`.
        assert not aa.attachment_covers("/a/*{,-*}*/k", "/a/b/c/k")

    def test_glob_syntax_it_never_renders_is_compared_literally(self):
        """A hand-written ``{a,b}`` or ``[...]`` attachment is not guessed at."""
        from kiro_crew.service import apparmor as aa

        assert not aa.attachment_covers("/a/{b,c}/kirocrew", "/a/b/kirocrew")
        assert not aa.attachment_covers("/a/[bc]/kirocrew", "/a/b/kirocrew")


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the service profile is Linux-only, and validate_exec_path refuses Windows paths",
)
class TestInstallWithoutSudo:
    """What ``service install`` says when sudo refuses and the host needs the profile."""

    @pytest.fixture
    def host(self, monkeypatch, durable_dir):
        """A restricted host with no profile; returns the module and the launcher."""
        from kiro_crew.service import apparmor as aa
        from kiro_crew.service import linux as svc_linux

        launcher = durable_dir / "my venv" / "bin" / "kirocrew"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        launcher.chmod(0o755)
        monkeypatch.setenv("USER", "tester")
        monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(launcher))
        uid = launcher.stat().st_uid
        monkeypatch.setattr(svc_linux, "_current_uid", lambda _user: uid)
        # The host running the suite may have no sudo binary.
        monkeypatch.setattr(svc_linux, "_require_privilege", lambda: None)
        monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
        monkeypatch.setattr(aa, "userns_restricted", lambda: True)
        monkeypatch.setattr(aa, "apparmor_is_active", lambda: True)
        monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
        monkeypatch.setattr(aa, "parser_version", lambda _p: (4, 0))
        monkeypatch.setattr(aa, "detect_abi", lambda: "4.0")
        monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
        monkeypatch.setattr(aa, "_resolve_trusted", lambda _name: "/bin/sh")
        etc = durable_dir / "etc apparmor"
        etc.mkdir()
        monkeypatch.setattr(aa, "PROFILE_PATH", etc / "kirocrew-userns")
        monkeypatch.setattr(aa, "LAUNCHER_PROFILE_PATH", etc / "kirocrew-launcher")
        return aa, launcher

    @staticmethod
    def _paste(msg: str, cwd: Path) -> int:
        """Run the printed administrator command in a real shell, without real privilege.

        PATH holds no tool: the command must name every program it runs in full.
        """
        command = msg[msg.index("sudo /bin/sh -c") : msg.index("\n\n   If it fails")]
        assert "<<" not in command  # fish has no heredoc
        return subprocess.run(
            ["/bin/sh", "-c", 'sudo() { "$@"; }\n' + command],
            timeout=FALLBACK_TIMEOUT_SECS,
            cwd=cwd,
            env={"PATH": str(cwd / "no-tools")},
        ).returncode

    @staticmethod
    def _parser(monkeypatch, aa, root: Path, rc: int) -> Path:
        """Stand in for apparmor_parser, exiting *rc*; returns the file it logs its argv to."""
        parser = root / "my parser"
        log = root / "loaded"
        parser.write_text(f'#!/bin/sh\necho "$@" > "{log}"\nexit {rc}\n', encoding="utf-8")
        parser.chmod(0o755)
        monkeypatch.setattr(aa, "parser_path", lambda: str(parser))
        return log

    @staticmethod
    def _message() -> str:
        from kiro_crew.service import linux as svc_linux

        refused = MagicMock(returncode=1, stdout="", stderr="sudo: 3 incorrect password attempts")
        with (
            patch("kiro_crew.service.linux.subprocess.run", return_value=refused),
            pytest.raises(svc_linux.ServiceInstallError) as exc_info,
        ):
            svc_linux.install()
        return str(exc_info.value)

    def test_it_names_the_missing_profile_and_the_administrator_command(self, host):
        aa, launcher = host
        msg = self._message()

        flat = " ".join(msg.split())
        assert "The AppArmor profile was not installed" in flat
        assert "Agents cannot run on this machine without it, under tmux or screen too" in flat
        assert "An administrator must run this one command" in flat
        assert "Without sudo rights, keep" not in flat
        assert f'profile {aa.PROFILE_NAME} "{launcher.resolve()}" flags=(unconfined) {{' in msg
        # Root must never run a file this account can edit.
        command = msg[msg.index("sudo /bin/sh -c") : msg.index("# Managed by Kiro Crew")]
        assert str(launcher) not in command

    @pytest.mark.parametrize("parser_rc", [0, 1])
    def test_the_printed_command_writes_and_loads_the_profile(
        self, host, tmp_path, monkeypatch, parser_rc
    ):
        aa, launcher = host
        log = self._parser(monkeypatch, aa, root=tmp_path, rc=parser_rc)
        msg = self._message()

        assert self._paste(msg, tmp_path) == parser_rc

        assert aa.installed_attachment(aa.PROFILE_PATH, aa.PROFILE_NAME) == str(launcher.resolve())
        assert aa.PROFILE_PATH.stat().st_mode & 0o777 == 0o644
        assert log.read_text(encoding="utf-8") == f"-r -W {aa.PROFILE_PATH}\n"
        # A service may hold the gateway's lock, so no start command is given.
        assert "restart the gateway" in msg and "' gateway" not in msg
        # The installed unit may start another launcher, or override the attachment.
        assert f"The profile covers {launcher}. If the service's unit starts another" in msg
        assert "has an AppArmorProfile= line" in msg
        # The file alone does not prove a load, so the next run gives the load step only.
        again = self._message()
        assert "only root can see whether it is" in again
        assert f"\nsudo '{tmp_path / 'my parser'}' -r -W '{aa.PROFILE_PATH}'\n" in again
        assert "sudo /bin/sh -c" not in again
        assert "restart the gateway" in again and "' gateway" not in again

    def test_a_command_pasted_after_another_install_leaves_its_profile_alone(
        self, host, tmp_path, monkeypatch
    ):
        aa, _launcher = host
        log = self._parser(monkeypatch, aa, root=tmp_path, rc=0)
        msg = self._message()
        other = aa.render_profile("4.0", "/opt/other/kirocrew")
        aa.PROFILE_PATH.write_text(other, encoding="utf-8")

        assert self._paste(msg, tmp_path) != 0

        assert aa.PROFILE_PATH.read_text(encoding="utf-8") == other
        assert not log.exists()

    def test_a_profile_that_serves_another_launcher_is_never_overwritten(self, host):
        aa, _launcher = host
        aa.PROFILE_PATH.write_text(aa.render_profile("4.0", "/opt/other/kirocrew"), "utf-8")
        msg = self._message()

        assert f"{aa.PROFILE_PATH} already serves /opt/other/kirocrew" in msg
        assert "sudo /bin/sh -c" not in msg

    @pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
    def test_a_write_that_fails_leaves_no_file_to_block_the_next_run(
        self, host, tmp_path, monkeypatch
    ):
        aa, _launcher = host
        log = self._parser(monkeypatch, aa, root=tmp_path, rc=0)
        msg = self._message()
        aa.PROFILE_PATH.symlink_to("/dev/full")  # opens, then every write fails: a full disk

        assert self._paste(msg, tmp_path) != 0

        assert not os.path.lexists(aa.PROFILE_PATH)
        assert not log.exists()

    @pytest.mark.parametrize("which", ["PROFILE", "LAUNCHER_PROFILE"])
    def test_a_covering_profile_is_only_loaded_while_the_launcher_is_safe(
        self, host, monkeypatch, which
    ):
        aa, launcher = host
        path, name = getattr(aa, f"{which}_PATH"), getattr(aa, f"{which}_NAME")
        path.write_text(f'profile {name} "{launcher.resolve()}" {{\n}}\n', encoding="utf-8")
        msg = self._message()
        assert f"\nsudo /usr/sbin/apparmor_parser -r -W '{path}'\n" in msg
        assert "sudo /bin/sh -c" not in msg

        monkeypatch.setattr(aa, "_substitutable_by_others", lambda *_a, **_k: "OTHERS CAN WRITE")
        msg = self._message()
        assert "OTHERS CAN WRITE" in msg
        assert "\nsudo " not in msg

    def test_an_unreadable_lsm_list_is_left_to_the_administrator(self, host, monkeypatch):
        aa, _launcher = host
        assert str(aa._LSM_PATH) not in self._message()
        monkeypatch.setattr(aa, "apparmor_is_active", lambda: False)
        monkeypatch.setattr(aa, "should_install", lambda: (False, "not an active LSM"))
        msg = self._message()
        assert "\nsudo /bin/sh -c" in msg
        assert f"cannot see AppArmor in {aa._LSM_PATH}" in msg

    @pytest.mark.parametrize("case", ["loop", "mode", "parser", "compile", "shell", "uid"])
    def test_a_profile_that_cannot_be_prepared_gives_the_reason_and_no_command(
        self, host, monkeypatch, case
    ):
        aa, launcher = host
        if case == "loop":
            launcher.unlink()
            launcher.symlink_to(launcher)
            reason = "could not be resolved"
        elif case == "mode":
            launcher.chmod(0o644)
            reason = "is not executable by this account"
        elif case == "parser":
            monkeypatch.setattr(aa, "should_install", lambda: (False, "older than 4.x"))
            monkeypatch.setattr(aa, "parser_version", lambda _p: (3, 0))
            reason = "apparmor_parser 4.x or newer was not found"
        elif case == "compile":
            monkeypatch.setattr(aa, "validate", lambda _p, _t: (False, "syntax error"))
            reason = "did not compile: syntax error"
        elif case == "shell":
            monkeypatch.setattr(aa, "_resolve_trusted", lambda _name: None)
            reason = "a trusted sh"
        else:
            monkeypatch.setattr("kiro_crew.service.linux._current_uid", lambda _user: None)
            reason = "this account's uid could not be found"
        msg = self._message()

        assert reason in msg
        assert "under tmux or screen too" in msg
        assert "\nsudo " not in msg
