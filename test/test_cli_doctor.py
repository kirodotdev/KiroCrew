"""Tests for the `kirocrew doctor` OS-aware fix hints.

Guards _os_fix_hint: Homebrew on Darwin, Linux/AL2023 guidance otherwise.
Other doctor sections are tested in the sibling ``test_cli_doctor_*.py`` files.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import make_dir_link
from kiro_crew import cli_doctor
from kiro_crew.doctor_checks import resources as doctor_resources
from kiro_crew.taskq import store as taskq_store


class TestManagedServicePolicyDoctor:
    @pytest.fixture(autouse=True)
    def _no_loaded_unit_lag(self, _floor_monkeypatch):
        """The loaded-unit read asks the host's systemd; each test names its answer."""
        _floor_monkeypatch.setattr(cli_doctor.service_controller, "stale_unit_notes", lambda: [])
        _floor_monkeypatch.setattr(
            cli_doctor.service_controller, "restart_policy_notes", lambda: []
        )
        _floor_monkeypatch.setattr(
            cli_doctor.service_controller, "two_scope_unit_note", lambda: None
        )

    def test_no_service_is_silent(self, monkeypatch, capsys):
        monkeypatch.setattr(
            cli_doctor.service_controller,
            "installed_service_has_managed_marker",
            lambda: None,
        )
        issues: list[str] = []
        cli_doctor._doctor_managed_service_policy(issues)
        assert capsys.readouterr().out == ""
        assert issues == []

    def test_stale_service_names_the_one_time_fix(self, monkeypatch, capsys):
        monkeypatch.setattr(
            cli_doctor.service_controller,
            "installed_service_has_managed_marker",
            lambda: False,
        )
        issues: list[str] = []
        cli_doctor._doctor_managed_service_policy(issues)
        output = capsys.readouterr().out
        assert "kirocrew service install" in output
        assert "managed-service defaults" in output
        assert issues == ["managed service definition is outdated"]

    def test_current_service_reports_managed_policy(self, monkeypatch, capsys):
        monkeypatch.setattr(
            cli_doctor.service_controller,
            "installed_service_has_managed_marker",
            lambda: True,
        )
        issues: list[str] = []
        cli_doctor._doctor_managed_service_policy(issues)
        assert "managed-service policy marker installed" in capsys.readouterr().out
        assert issues == []

    def test_a_loaded_unit_that_lags_this_build_is_named_with_its_remedy(self, monkeypatch, capsys):
        note = (
            "kirocrew.service (system scope): the loaded unit caps restarts at 5 starts "
            "in 10s, not this build's 3 in 300s, ...: re-run `sudo kirocrew service install`"
        )
        monkeypatch.setattr(
            cli_doctor.service_controller, "installed_service_has_managed_marker", lambda: True
        )
        monkeypatch.setattr(cli_doctor.service_controller, "stale_unit_notes", lambda: [note])
        issues: list[str] = []
        cli_doctor._doctor_managed_service_policy(issues)
        assert f"unit:        ⚠️  {note}" in capsys.readouterr().out
        assert issues == ["managed service unit lags this build"]

    def test_a_restart_policy_other_than_always_warns_without_an_issue(self, monkeypatch, capsys):
        note = (
            "kirocrew.service (system scope): the loaded unit has `Restart=on-failure`, "
            "...: re-run `sudo kirocrew service install` to re-render it"
        )
        monkeypatch.setattr(
            cli_doctor.service_controller, "installed_service_has_managed_marker", lambda: True
        )
        monkeypatch.setattr(cli_doctor.service_controller, "restart_policy_notes", lambda: [note])
        issues: list[str] = []
        cli_doctor._doctor_managed_service_policy(issues)
        assert f"restart:     ⚠️  {note}" in capsys.readouterr().out
        assert issues == []

    def test_a_unit_in_both_systemd_scopes_is_an_issue_with_the_cleanup(self, monkeypatch, capsys):
        note = (
            "kirocrew.service is installed in both systemd scopes ...:\n"
            "systemctl --user stop kirocrew.service\n"
            "systemctl --user disable kirocrew.service\n"
            "mv -i /home/t/.config/systemd/user/kirocrew.service /home/t/kirocrew.service.user-unit.bak\n"
            "systemctl --user daemon-reload"
        )
        monkeypatch.setattr(
            cli_doctor.service_controller, "installed_service_has_managed_marker", lambda: True
        )
        monkeypatch.setattr(cli_doctor.service_controller, "two_scope_unit_note", lambda: note)
        issues: list[str] = []
        cli_doctor._doctor_managed_service_policy(issues)
        out = capsys.readouterr().out
        assert "scopes:      ⚠️  kirocrew.service is installed in both systemd scopes" in out
        assert "               systemctl --user stop kirocrew.service\n" in out
        assert "               systemctl --user daemon-reload\n" in out
        assert issues == ["managed service unit is installed in both systemd scopes"]


class TestFixHint:
    """OS-aware `kirocrew doctor` fix hints."""

    def test_os_fix_hint_macos_returns_brew(self, monkeypatch) -> None:
        monkeypatch.setattr(cli_doctor._plat, "system", lambda: "Darwin")
        assert (
            cli_doctor._os_fix_hint("brew install ffmpeg", "static build") == "brew install ffmpeg"
        )

    def test_os_fix_hint_linux_returns_linux_guidance(self, monkeypatch) -> None:
        monkeypatch.setattr(cli_doctor._plat, "system", lambda: "Linux")
        assert cli_doctor._os_fix_hint("brew install ffmpeg", "static build") == "static build"

    def test_os_fix_hint_windows_returns_windows_arm(self, monkeypatch) -> None:
        monkeypatch.setattr(cli_doctor._plat, "system", lambda: "Windows")
        assert (
            cli_doctor._os_fix_hint("brew x", "linux x", windows="winget install Gyan.FFmpeg")
            == "winget install Gyan.FFmpeg"
        )

    def test_os_fix_hint_windows_falls_back_to_linux_without_arm(self, monkeypatch) -> None:
        # No Windows arm supplied → keep the Linux text rather than inventing one.
        monkeypatch.setattr(cli_doctor._plat, "system", lambda: "Windows")
        assert cli_doctor._os_fix_hint("brew x", "linux x") == "linux x"


class TestFfmpegLinuxHintResolvable:
    """The Linux missing-ffmpeg hint names only locations the resolver searches.

    ``transcribe._find_ffmpeg`` never searches ``~/.local/bin``, so the hint is held
    against the resolver's own candidate list rather than frozen prose.
    """

    def test_hint_does_not_name_the_deliberately_excluded_dir(self) -> None:
        assert ".local/bin" not in cli_doctor._FFMPEG_LINUX_HINT

    def test_every_directory_named_is_actually_searched(self, monkeypatch) -> None:
        from kiro_crew import platform_compat, transcribe

        # The Linux search set, whatever host runs this.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        searched = transcribe._ffmpeg_candidate_dirs()
        dirs = re.findall(r"/[A-Za-z0-9._/-]+", cli_doctor._FFMPEG_LINUX_HINT)
        assert dirs, "the hint must name at least one concrete install directory"
        for directory in dirs:
            assert (
                directory in searched
            ), f"{directory} is in the doctor hint but _find_ffmpeg never searches it"

    def test_hint_offers_the_managed_store_download(self) -> None:
        # The store download is the remedy that needs no PATH reasoning and works
        # on distros with no packaged ffmpeg (the AL2023 case the old hint cited).
        # Anchored to the decoder table, not the prose alone: if the pinned Linux
        # artifacts were ever dropped, the hint would promise a download the
        # gateway refuses (409 decoder_unsupported_platform).
        from kiro_crew.stt import decoder

        assert "dashboard" in cli_doctor._FFMPEG_LINUX_HINT
        assert decoder.artifact_for("Linux", "x86_64") is not None
        assert decoder.artifact_for("Linux", "aarch64") is not None


class TestSttSettingsPathMatchesTheDashboard:
    """The doctor's Speech-to-Text pointer names the tab and section the UI shows.

    It once said ``Settings → Speech-to-Text``, a tab that does not exist: the
    controls are a section of the Voice tab. The expected path is built from the
    English catalog's own labels, so renaming the tab or the section in the UI
    fails here instead of leaving the doctor pointing at nothing.
    """

    _LOCALES = Path(__file__).resolve().parents[1] / "website" / "src" / "i18n" / "locales"

    def _ui_path(self) -> str:
        manual = json.loads((self._LOCALES / "en.manual.json").read_text(encoding="utf-8"))
        catalog = json.loads((self._LOCALES / "en.json").read_text(encoding="utf-8"))
        tab = manual["settings"]["tabs"]["voice"]["label"]
        section = catalog["pages"]["settings"]["voicePanel"]["speech_to_text"]
        return f"Settings → {tab} → {section}"

    def test_the_path_matches_the_dashboard_labels(self) -> None:
        from kiro_crew.doctor_checks import features

        assert features._STT_SETTINGS_PATH == self._ui_path()

    def test_the_ffmpeg_hint_uses_that_path(self) -> None:
        assert f"({self._ui_path()})" in cli_doctor._FFMPEG_LINUX_HINT


class TestDataHome:
    """`kirocrew doctor` Data Home section — location + leftover legacy home."""

    def test_legacy_present_default_path_says_not_the_data_home(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        # A leftover top-level ~/.kirocrew on the default path is not the data
        # home — the doctor notes it as safe to delete, never as active state.
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.delenv("KIROCREW_HOME", raising=False)  # default-path case
        home = tmp_path / ".kiro" / "crew"
        monkeypatch.setattr(cli_doctor, "config_dir", lambda: home)
        home.mkdir(parents=True)
        legacy = tmp_path / cli_doctor.LEGACY_CONFIG_DIR_NAME
        legacy.mkdir()
        (legacy / "config.json").write_text("{}", encoding="utf-8")

        cli_doctor._doctor_data_home()

        out = capsys.readouterr().out
        assert "not the data home" in out
        assert "ACTIVE" not in out

    def test_legacy_override_points_at_legacy_says_active_not_ignored(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        # KIROCREW_HOME=~/.kirocrew makes the legacy dir the ACTIVE home, not
        # ignored debris — the doctor must not mislabel the home the process is
        # actually using.
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        legacy = tmp_path / cli_doctor.LEGACY_CONFIG_DIR_NAME
        legacy.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(legacy))
        # config_dir() resolves to the override (== legacy) when set
        monkeypatch.setattr(cli_doctor, "config_dir", lambda: legacy.resolve())

        cli_doctor._doctor_data_home()

        out = capsys.readouterr().out
        assert "ACTIVE data home" in out
        assert "IGNORED" not in out
        assert "will retry on next cold start" not in out

    def test_legacy_with_venv_is_never_advised_deletable(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        # An older wheel install could nest its managed venv inside ~/.kirocrew,
        # so the leftover dir may hold the running interpreter. The doctor must
        # NOT tell the user it is safe to delete — that would remove their live
        # install.
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(cli_doctor, "config_dir", lambda: tmp_path / ".kiro" / "crew")
        legacy = tmp_path / cli_doctor.LEGACY_CONFIG_DIR_NAME
        (legacy / "venv" / "bin").mkdir(parents=True)

        cli_doctor._doctor_data_home()

        out = capsys.readouterr().out
        assert "Do NOT delete" in out
        assert "virtual environment" in out and "venv" in out
        assert "safe to delete" not in out

    def test_no_legacy_stays_quiet(self, monkeypatch, tmp_path: Path, capsys) -> None:
        # Fresh install: only the location line, no leftover-legacy nag.
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.setattr(cli_doctor, "config_dir", lambda: tmp_path / ".kiro" / "crew")

        cli_doctor._doctor_data_home()

        out = capsys.readouterr().out
        assert "Data Home" in out
        assert "legacy:" not in out
        assert "rm -rf" not in out

    def test_location_prints_the_symlink_resolved_spelling(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        # A data home reached through a ``current`` symlink to a versioned
        # directory is printed as its canonical target, so it cannot read as a
        # second install beside the (already canonical) PATH launcher row.
        versioned = tmp_path / "install" / "1.2.3"
        versioned.mkdir(parents=True)
        current = tmp_path / "install" / "current"
        make_dir_link(current, versioned)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.setattr(cli_doctor, "config_dir", lambda: current)

        cli_doctor._doctor_data_home()

        out = capsys.readouterr().out
        assert f"location:    ✅ {os.path.realpath(versioned)}" in out
        assert str(current) not in out


class TestPodSessionBus:
    """`kirocrew doctor` Pods section — the systemd --user session bus.

    Without a per-user systemd instance every pod verb fails with "No medium found".
    Doctor reports the three states but never gates its exit code on them (pods are
    an optional dev feature) and never changes the login-session lifetime itself.
    """

    @staticmethod
    def _linux(monkeypatch, tmp_path: Path, *, bus: bool, template: bool = True) -> Path:
        from kiro_crew.pod import runtime as rt

        monkeypatch.setattr(cli_doctor.sys, "platform", "linux")
        monkeypatch.setattr(cli_doctor.shutil, "which", lambda n: f"/usr/bin/{n}")
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        monkeypatch.setenv("USER", "tester")
        # Pin the per-user manager probe. Without this the outcome depends on
        # whether the RUNNER ships user@.service, which would make every test
        # below environment-dependent: a container without the template would
        # take the not-applicable branch and never reach the case under test.
        # Patched on the runtime module because the doctor imports the name
        # locally at call time, which keeps the pod package out of the CLI's
        # import graph for every other command.
        from kiro_crew.pod import runtime as _rt

        monkeypatch.setattr(
            _rt,
            "user_manager_unit",
            lambda uid=None: "/usr/lib/systemd/system/user@.service" if template else None,
        )
        sock = tmp_path / "bus"
        if bus:
            sock.touch()
        status = rt.USER_BUS_REACHABLE if bus else rt.USER_BUS_NO_SESSION
        detail = "degraded" if bus else "Failed to connect to bus: No medium found"
        monkeypatch.setattr(
            rt,
            "probe_user_bus",
            lambda: rt.UserBusProbe(status=status, socket=sock, detail=detail),
        )
        return sock

    def test_sandboxed_away_bus_names_outer_layer_and_host_shell(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        from kiro_crew.pod import runtime as rt

        sock = self._linux(monkeypatch, tmp_path, bus=True)
        monkeypatch.setattr(
            rt,
            "probe_user_bus",
            lambda: rt.UserBusProbe(
                status=rt.USER_BUS_SANDBOXED_AWAY,
                socket=sock,
                detail="Failed to connect to bus: Permission denied",
            ),
        )
        monkeypatch.setattr(
            cli_doctor,
            "_linger_enabled",
            lambda _user: pytest.fail("linger is irrelevant when the bus is unreachable"),
        )
        issues: list[str] = []

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert "sandboxed away" in out
        assert "outer layer" in out
        assert "host shell" in out
        assert "Failed to connect to bus: Permission denied" in out
        assert issues == []

    def test_missing_bus_is_reported_but_never_blocks(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        # A container / CI runner / headless server has no per-user systemd
        # instance. That is an unavailable optional feature, not a broken
        # install, so it must NOT gate doctor's exit code — otherwise every
        # such host is told its setup is broken (and `kirocrew doctor` starts
        # exiting 1 in CI).
        sock = self._linux(monkeypatch, tmp_path, bus=False)
        issues: list[str] = ["pre-existing"]

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert "Pods" in out
        assert str(sock) in out
        assert "loginctl enable-linger tester" in out
        assert "Everything else works" in out
        assert issues == ["pre-existing"], "the missing bus must not add an issue"

    def test_present_bus_passes_and_stays_quiet_when_lingering(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        sock = self._linux(monkeypatch, tmp_path, bus=True)
        monkeypatch.setattr(cli_doctor, "_linger_enabled", lambda _u: True)
        issues: list[str] = []

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert f"✅ {sock}" in out
        assert "linger" not in out
        assert issues == []

    def test_present_bus_without_linger_warns_but_does_not_block(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        # Pods work right now and die on logout — a warning, not an issue.
        self._linux(monkeypatch, tmp_path, bus=True)
        monkeypatch.setattr(cli_doctor, "_linger_enabled", lambda _u: False)
        issues: list[str] = []

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert "linger:" in out and "⚠️" in out
        assert "loginctl enable-linger tester" in out
        assert issues == []

    def test_unknown_linger_stays_quiet(self, monkeypatch, tmp_path: Path, capsys) -> None:
        # No loginctl / unparseable value → say nothing rather than guess.
        self._linux(monkeypatch, tmp_path, bus=True)
        monkeypatch.setattr(cli_doctor, "_linger_enabled", lambda _u: None)
        issues: list[str] = []

        cli_doctor._doctor_pod_session_bus(issues)

        assert "linger:" not in capsys.readouterr().out
        assert issues == []

    def test_non_linux_is_not_applicable(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(cli_doctor.sys, "platform", "darwin")
        issues: list[str] = []

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert "not applicable" in out
        assert issues == []

    def test_no_systemctl_is_not_applicable(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(cli_doctor.sys, "platform", "linux")
        monkeypatch.setattr(cli_doctor.shutil, "which", lambda _n: None)
        issues: list[str] = []

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert "not applicable" in out and "systemctl" in out
        assert issues == []

    def test_no_per_user_manager_is_not_applicable_not_a_dead_end_fix(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        """An EL7 host can never run a pod, so enable-linger must not be offered.

        With no `user@.service` linger cannot help: it asks logind to instantiate a
        template that is not installed, so nothing starts.
        """
        self._linux(monkeypatch, tmp_path, bus=False, template=False)
        issues: list[str] = ["pre-existing"]

        cli_doctor._doctor_pod_session_bus(issues)

        out = capsys.readouterr().out
        assert "not applicable" in out
        assert "dev-backend.sh" in out
        # The dead-end remedy must NOT be recommended on this host.
        assert "Fix: loginctl enable-linger" not in out
        # Advisory like every other branch: it reports a limit, it never blocks.
        assert issues == ["pre-existing"]

    def test_a_live_socket_does_not_make_a_manager_less_host_look_supported(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        """The socket alone is a false positive, so the doctor outranks it.

        On Amazon Linux 2 a stray `dbus-daemon` can create `/run/user/<uid>/bus` with no
        per-user manager. Stricter than `require_systemd()` on purpose: the doctor only
        prints, so a false ⏹ costs a sentence, while the runtime gate must not refuse.
        """
        self._linux(monkeypatch, tmp_path, bus=True, template=False)

        cli_doctor._doctor_pod_session_bus([])

        out = capsys.readouterr().out
        assert "not applicable" in out
        assert "dev-backend.sh" in out
        assert "✅" not in out
        assert "Fix: loginctl enable-linger" not in out


class TestLingerProbe:
    """`loginctl show-user <u> -p Linger` → tri-state, via the canonical probe."""

    def _run(self, monkeypatch, *, stdout: str, returncode: int = 0):
        import subprocess

        from kiro_crew.service import linux as service_linux

        monkeypatch.setattr(service_linux, "trusted_system_bin", lambda _n: "/usr/bin/loginctl")
        monkeypatch.setattr(
            service_linux.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(
                args=[], returncode=returncode, stdout=stdout, stderr=""
            ),
        )
        return cli_doctor._linger_enabled("tester")

    def test_yes_is_true(self, monkeypatch) -> None:
        assert self._run(monkeypatch, stdout="Linger=yes\n") is True

    def test_no_is_false(self, monkeypatch) -> None:
        assert self._run(monkeypatch, stdout="Linger=no\n") is False

    def test_unparseable_is_unknown(self, monkeypatch) -> None:
        assert self._run(monkeypatch, stdout="Linger=wat\n") is None

    def test_nonzero_exit_is_unknown(self, monkeypatch) -> None:
        assert self._run(monkeypatch, stdout="", returncode=1) is None

    def test_absent_loginctl_is_unknown(self, monkeypatch) -> None:
        from kiro_crew.service import linux as service_linux

        monkeypatch.setattr(service_linux, "trusted_system_bin", lambda _n: None)
        assert cli_doctor._linger_enabled("tester") is None


class TestTrustRoot:
    """`kirocrew doctor` reports whether session identities can be signed.

    Publication reports the same failure, but only once a session is actually
    claimed; doctor answers without waiting for one. It must not, however, cry
    wolf on a fresh install whose key has legitimately never been created.
    """

    def test_healthy_trust_root_prints_the_resolved_path(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        key = tmp_path / "trust" / "sel_hmac.key"
        key.parent.mkdir(parents=True)
        key.write_bytes(b"\x01" * 32)
        monkeypatch.setattr(cli_doctor, "signing_health", lambda: (True, key))
        cli_doctor._doctor_trust_root()
        out = capsys.readouterr().out
        assert "trust root:  ✅" in out
        assert str(key) in out

    def test_broken_trust_root_names_what_stops_working(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        key = tmp_path / "trust" / "sel_hmac.key"
        key.parent.mkdir(parents=True)  # dir exists, key gone → genuinely broken
        monkeypatch.setattr(cli_doctor, "signing_health", lambda: (False, key))
        cli_doctor._doctor_trust_root()
        out = capsys.readouterr().out
        assert "⚠ trust root" in out
        assert "sub-agent" in out and "memory" in out

    def test_fresh_home_is_informational_not_a_warning(
        self, monkeypatch, tmp_path: Path, capsys
    ) -> None:
        """Trust dir and key are created together, so neither present means no
        instance has ever run here — not a broken install."""
        key = tmp_path / "trust" / "sel_hmac.key"
        monkeypatch.setattr(cli_doctor, "signing_health", lambda: (False, key))
        cli_doctor._doctor_trust_root()
        out = capsys.readouterr().out
        assert "not created yet" in out
        assert "⚠" not in out


class TestUnresolvedMcpRefs:
    """`kirocrew doctor` answers "why does my agent have no tools here?" statically.

    The runtime detector in ``acp/mcp_ref_guard`` reports the same thing from inside
    a session; this row reports it before one, per selectable harness. Advisory by
    design -- a harness with no projection yet is a known state of the tree, not a
    broken install, so it must never move doctor's exit code.
    """

    def _arrange(self, monkeypatch, rows, *, spec_found=True, by_design=frozenset()):
        """Fixture the SDK delegations the row asks.

        Patched at ``agent_sdk.drivers.acp``, their defining module, because the row
        imports them lazily, which keeps `doctor_checks/mcp.py` off the
        agent-sdk-boundary baseline. *by_design* is what the shared translation mounts
        of Crew's identity-bound servers, so no row reads this host's real spec.
        """
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        monkeypatch.setattr(acp_driver, "agent_spec_mcp_refs", lambda _agent: (spec_found, rows))
        monkeypatch.setattr(acp_driver, "mirror_withheld_crew_refs", lambda _agent: by_design)

    def test_a_backend_with_no_projection_names_the_unprojected_refs(self, monkeypatch, capsys):
        self._arrange(monkeypatch, [("codex", ["@kirocrew-core"], False)])
        cli_doctor._doctor_unresolved_mcp_refs()
        out = capsys.readouterr().out
        assert "codex has no mirror" in out
        assert "@kirocrew-core" in out

    def test_pi_explains_which_sessions_get_spec_mcp_servers(self, monkeypatch, capsys):
        self._arrange(monkeypatch, [("pi", ["@review"], False)])
        cli_doctor._doctor_unresolved_mcp_refs()
        out = " ".join(capsys.readouterr().out.split())
        assert "pi needs a live session to check: '@review'" in out
        assert (
            "agent spec's own MCP servers directly only in crewmate DMs and crewmate worker "
            "sessions on Pi" in out
        )
        assert "Other Pi sessions get only Kiro Crew's own core and cron servers" in out
        assert "pooled broker stubs and Crew-owned Connections" in out
        assert "A switched-off tool can withhold its entire server" in out
        assert "Pi may load the same name from its own mcp.json" in out

    def test_the_no_mirror_verdict_claims_only_what_the_wire_proves(self, monkeypatch, capsys):
        """The static half hedges exactly as the runtime line does, on every backend.

        The harness may mount a same-named server from its own config, which neither
        half reads, so the row says a ref may still be served, never that tools are
        absent. Called at its home in ``doctor_checks.mcp`` (``cli_doctor`` re-exports it).
        """
        from kiro_crew.doctor_checks import mcp as doctor_mcp

        for backend in ("goose", ""):
            self._arrange(monkeypatch, [(backend, ["@ghost"], False)])
            doctor_mcp._doctor_unresolved_mcp_refs()
            # ``_print_wrapped`` folds the paragraph, so compare on collapsed whitespace.
            out = " ".join(capsys.readouterr().out.split())
            assert "may mount a same-named server from its own configuration" in out
            assert "this row cannot tell which" in out
            assert "absent from its sessions" not in out
            assert "nothing to say so" not in out
            assert "broker stub, which this row does not model" in out
            assert "providers/mirrors/registry.py" in out

    def test_a_healthy_projection_prints_a_clean_row(self, monkeypatch, capsys):
        self._arrange(monkeypatch, [("claude", [], True)])
        cli_doctor._doctor_unresolved_mcp_refs()
        out = capsys.readouterr().out
        assert out.strip() == "mcp tool refs: \u2705 claude \u2014 every @server ref resolves"
        # The whole row, so a clean backend cannot also print a remedy paragraph.
        assert "no mirror" not in out and "still misses" not in out

    def test_kiro_is_labelled_by_its_policy_id_not_the_empty_string(self, monkeypatch, capsys):
        """The kiro backend is spelled ``""``, which would print as a blank row.

        Same translation ``_doctor_agent_auth`` applies: the policy id is the
        readable name for the one backend whose identifier is empty.
        """
        self._arrange(monkeypatch, [("", [], True)])
        cli_doctor._doctor_unresolved_mcp_refs()
        assert "\u2705 kiro" in capsys.readouterr().out

    def test_a_mirrored_backend_that_still_drops_a_ref_is_the_louder_row(self, monkeypatch, capsys):
        # A mirror exists and its projection lost the server anyway, which is a
        # different problem from having no projection at all.
        self._arrange(monkeypatch, [("claude", ["@marked"], True)])
        cli_doctor._doctor_unresolved_mcp_refs()
        out = capsys.readouterr().out
        assert "\u26a0 claude" in out
        assert "@marked" in out
        assert "has no mirror" not in out

    def test_a_mirror_withholding_crews_identity_bound_servers_is_not_a_warning(
        self, monkeypatch, capsys
    ):
        """A mirror leaves Crew's own guide and mate servers out by design (it cannot
        hand them the session's identity), so the stock spec's refs to them are a
        ⏹ note, explained once, and only a ref the mirror really dropped stays ⚠."""
        bound = ["@kirocrew-guide", "@kirocrew-mate"]
        self._arrange(
            monkeypatch,
            [
                ("codex", bound, True),
                ("goose", bound, True),
                ("strands", [*bound, "@marked"], True),
            ],
            by_design=frozenset(bound),
        )
        cli_doctor._doctor_unresolved_mcp_refs()
        out = capsys.readouterr().out
        assert "⏹ codex withholds by design: '@kirocrew-guide', '@kirocrew-mate'" in out
        assert "⏹ goose withholds by design:" in out
        # ``_print_wrapped`` folds the paragraph, so count on collapsed whitespace.
        assert " ".join(out.split()).count("nothing needs fixing") == 1
        assert "⚠ codex" not in out and "⚠ goose" not in out
        assert "⚠ strands projects a spec that still misses: '@marked'" in out

    def test_the_by_design_set_is_what_the_translation_mounts_unnarrowed(self, monkeypatch):
        """Crew's identity-bound servers the shared translation mounts, less a narrowed
        one, never the control plane or a third-party server. A guide ref dropped
        before a mirror sees it (registry mode, an undefined server) is not in the set,
        so claude, which mounts what it is handed, keeps that ref's ⚠."""
        from types import SimpleNamespace

        from kiro_crew.acp import session_mcp
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        names = ["kirocrew-core", "kirocrew-guide", "kirocrew-mate", "github"]
        projection = SimpleNamespace(
            servers=[{"name": n} for n in names], restricted=frozenset({"kirocrew-mate"})
        )
        monkeypatch.setattr(session_mcp, "session_mcp_projection", lambda _agent: projection)

        assert acp_driver.mirror_withheld_crew_refs("kirocrew") == {"@kirocrew-guide"}

    def test_no_spec_on_disk_is_informational(self, monkeypatch, capsys):
        self._arrange(monkeypatch, [], spec_found=False)
        cli_doctor._doctor_unresolved_mcp_refs()
        assert "no default agent spec" in capsys.readouterr().out

    def test_a_ref_carrying_terminal_controls_is_rendered_inert(self, monkeypatch, capsys):
        """Spec-derived text printed to a terminal goes through ``_safe_display``.

        A cloned repository ships its own ``<project>/.kiro/agents/*.json`` and an
        installed app registers a user-level spec, so a ref can carry OSC/ANSI
        sequences that spoof the diagnostic lines around it.
        """
        self._arrange(monkeypatch, [("codex", ["@srv\x1b]0;pwned\x07"], False)])
        cli_doctor._doctor_unresolved_mcp_refs()
        out = capsys.readouterr().out
        assert "\x1b" not in out
        assert "srv" in out

    def test_the_row_never_moves_doctors_exit_code(self):
        """It takes no ``issues`` list, so it structurally cannot append one.

        Same rule as ``_doctor_strict_identity``: making every stock host red for a
        backend nobody selected is how a useful note becomes one people disable.
        """
        import inspect

        assert list(inspect.signature(cli_doctor._doctor_unresolved_mcp_refs).parameters) == []

    def test_the_row_is_reached_from_the_report_itself(self):
        """The check runs, rather than merely existing for its own tests to call.

        Every other test here invokes it directly, so all of them stay green on a
        build where nothing in ``_doctor`` calls it at all -- which is the same
        shape of omission the detector exists to catch, one layer up.
        """
        import inspect

        assert "_doctor_unresolved_mcp_refs()" in inspect.getsource(cli_doctor._doctor)

    def test_the_sdk_probe_models_an_owned_permission_surface(self, monkeypatch):
        """The delegation must pass ``permission_surface_owned=True``.

        The claude mirror withholds its whole array when Crew did not author the
        permission file, a per-session fact. False would flag every ref as unresolved
        on the one backend whose projection works.
        """
        from kiro_crew import acp_backends, providers
        from kiro_crew.acp import session_mcp
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        seen: dict = {}

        class _Mirror:
            def session_params(self, _agent, **kw):
                seen.update(kw)
                return {"mcpServers": [{"name": "kirocrew-core"}]}

        monkeypatch.setattr(
            session_mcp,
            "agent_spec_snapshot",
            lambda _a: {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": {}}},
        )
        monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: ["claude"])
        # The PACKAGE module: the driver imports both names from ``providers.mirrors``.
        monkeypatch.setattr(providers.mirrors, "mirror_for", lambda _b: _Mirror())

        found, rows = acp_driver.agent_spec_mcp_refs("kirocrew")

        assert found is True
        assert seen.get("permission_surface_owned") is True
        assert rows == [("claude", [], True)]

    def test_an_unreadable_registry_does_not_break_triage(self, monkeypatch, capsys):
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        def _boom(*_a, **_k):
            raise RuntimeError("spec unreadable")

        monkeypatch.setattr(acp_driver, "agent_spec_mcp_refs", _boom)
        cli_doctor._doctor_unresolved_mcp_refs()  # must not raise
        assert capsys.readouterr().out == ""


class TestBackendAbilityCardRows:
    """The MCP ability of the harness IN USE, and which others cost a whole server.

    Two lines on a stock run: the in-use harness's card (with the projection kind, which
    the dashboard omits) and where a tool-off can withhold Crew's own servers. The full
    comparison belongs to the dashboard.

    Every assertion reads the SHIPPED declarations: a stub proves formatting, not wiring.
    """

    def _cfg(self, backend: str):
        return SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))

    def test_the_section_reports_the_install_and_the_cross_harness_cost(self, capsys):
        """What the section claims to answer, and nothing wider."""
        from kiro_crew.providers.mirrors import PROJECTIONS, PerToolDeny

        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))
        out = capsys.readouterr().out
        assert "mcp ability:" in out
        assert cli_doctor._backend_policy_label("claude") in out
        for backend, declared in PROJECTIONS.items():
            if declared.per_tool_deny is PerToolDeny.WHOLE_SERVER:
                assert cli_doctor._backend_policy_label(backend) in out, backend

    def test_only_the_harness_in_use_gets_a_row(self, capsys):
        """One card, for the install being diagnosed, and none for the rest."""
        from kiro_crew.acp_backends import selectable_backend_values

        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))
        out = capsys.readouterr().out
        assert f"    {cli_doctor._backend_policy_label('claude')} (in use): " in out
        for backend in selectable_backend_values():
            if backend == "claude":
                continue
            label = cli_doctor._backend_policy_label(backend)
            assert f"    {label} (in use): " not in out, label
            assert f"    {label}: " not in out, label

    def test_the_route_the_card_dropped_is_stated_here(self, capsys):
        """The projection kind lives in this report, because the card does not carry it.

        ``native`` / ``mirror`` / ``external`` costs a reader choosing a harness nothing:
        no feature changes, no risk appears, no setting of theirs stops working. It is
        exactly what a reader DIAGNOSING a session wants, so it prints here, as the
        declaration's own value.
        """
        from kiro_crew.providers.mirrors import PROJECTIONS

        for backend, declared in PROJECTIONS.items():
            if backend not in set(
                __import__("kiro_crew.acp_backends", fromlist=["x"]).selectable_backend_values()
            ):
                continue
            cli_doctor._doctor_backend_ability_cards(self._cfg(backend))
            out = capsys.readouterr().out
            assert f"projection: '{declared.kind.value}'" in out, backend

    def test_the_in_use_row_states_the_declared_reach(self, capsys):
        """The line the maintainer's ruling turned into a row."""
        from kiro_crew.providers.mirrors import PROJECTIONS, PerToolDeny

        declared = sorted(
            backend
            for backend, projection in PROJECTIONS.items()
            if projection.per_tool_deny is PerToolDeny.WHOLE_SERVER
        )
        assert declared, "no harness declares the whole-server reach any more"
        for backend in declared:
            cli_doctor._doctor_backend_ability_cards(self._cfg(backend))
            out = capsys.readouterr().out
            label = cli_doctor._backend_policy_label(backend)
            row = next(
                line for line in out.splitlines() if line.strip().startswith(f"{label} (in use):")
            )
            assert "per-tool deny: 'whole-server'" in row, backend

    def test_the_whole_server_reach_says_what_it_costs_once(self, capsys):
        """The consequence a reader cannot recover from the declared value alone."""
        import re as _re

        from kiro_crew.providers.mirrors import PROJECTIONS, PerToolDeny

        declared = sorted(
            b for b, p in PROJECTIONS.items() if p.per_tool_deny is PerToolDeny.WHOLE_SERVER
        )
        assert declared, "no harness declares the whole-server reach any more"
        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))
        out = capsys.readouterr().out
        flat = " ".join(out.split())
        assert "where that server is kirocrew-core" in flat
        assert flat.count("kirocrew-core") == 1, "one sentence, not one per harness"
        named = _re.search(r"On (.+?), switching a single MCP tool off", flat)
        assert named, flat
        for backend in declared:
            assert cli_doctor._backend_policy_label(backend) in named.group(1), backend

    def test_a_harness_whose_tool_off_costs_one_tool_is_not_named_in_the_caveat(self, capsys):
        """The sentence holds for the reach it describes, and for no other."""
        import re as _re

        from kiro_crew.providers.mirrors import PROJECTIONS, PerToolDeny

        spared = sorted(
            b
            for b, p in PROJECTIONS.items()
            if p.per_tool_deny in (PerToolDeny.SETTINGS_FILE, PerToolDeny.PER_CALL)
        )
        assert spared, "no harness keeps a tool-off per tool any more"
        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))
        out = capsys.readouterr().out
        named = _re.search(r"On (.+?), switching a single MCP tool off", " ".join(out.split()))
        assert named, out
        for backend in spared:
            assert cli_doctor._backend_policy_label(backend) not in named.group(1), backend

    def test_a_withhold_is_named_by_the_key_the_spec_spells(self, capsys):
        """The reader is holding the agent file, so the row names its own keys."""
        cli_doctor._doctor_backend_ability_cards(self._cfg("opencode"))
        out = capsys.readouterr().out
        assert "not sent from your agent file:" in out
        assert "permissions.defaultMode" in out
        # Crew's turn loop runs opencode's spec hooks, so hooks is no gap here.
        assert "no channel yet: hooks" not in out

    def test_a_backend_that_still_drops_hooks_names_the_gap(self, capsys):
        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))
        assert "no channel yet: hooks" in capsys.readouterr().out

    def test_a_harness_in_use_that_loses_nothing_still_gets_its_row(self, capsys):
        """Silence is wrong for the harness in USE, however good its answer is."""
        cli_doctor._doctor_backend_ability_cards(self._cfg(""))
        out = capsys.readouterr().out
        assert "(in use): projection: 'native'" in out

    def test_the_row_never_moves_doctors_exit_code(self):
        """It takes no ``issues`` list, so it structurally cannot append one."""
        import inspect

        params = list(inspect.signature(cli_doctor._doctor_backend_ability_cards).parameters)
        assert params == ["cfg"]

    def test_the_rows_are_reached_from_the_report_itself(self):
        """The section runs, rather than existing for its own tests to call."""
        import inspect

        assert "_doctor_backend_ability_cards(cfg)" in inspect.getsource(cli_doctor._doctor)

    def test_an_unreadable_config_does_not_break_triage(self, capsys):
        """No harness in use, no report: the section is advisory either way."""

        class _Boom:
            @property
            def agent(self):
                raise RuntimeError("config unreadable")

        cli_doctor._doctor_backend_ability_cards(_Boom())  # must not raise
        assert capsys.readouterr().out == ""

    def test_an_unreadable_registry_does_not_break_triage(self, monkeypatch, capsys):
        """Advisory rows, so a broken tree is reported by something else."""
        from kiro_crew.agent_sdk import backend_mcp_ability

        def _boom(*_a, **_k):
            raise RuntimeError("registry unreadable")

        monkeypatch.setattr(backend_mcp_ability, "ability_for", _boom)
        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))  # must not raise
        assert capsys.readouterr().out == ""

    def test_a_kind_this_build_has_no_phrase_for_prints_the_raw_value(self, monkeypatch, capsys):
        """Honest rather than silent, and scrubbed on the way out."""
        from kiro_crew.agent_sdk import backend_mcp_ability
        from kiro_crew.agent_sdk.backend_mcp_ability import McpAbility

        monkeypatch.setattr(
            backend_mcp_ability,
            "ability_for",
            lambda _b: McpAbility(
                projection="teleported\x1b]0;pwned\x07",
                per_tool_deny="",
                withheld=(),
                no_channel=(),
            ),
        )
        cli_doctor._doctor_backend_ability_cards(self._cfg("claude"))
        out = capsys.readouterr().out
        assert "teleported" in out
        assert "\x1b" not in out


class TestSelectedBackendProjectionRow:
    """The row for a harness whose transport carries none of Crew's own tools.

    Unlike the unresolved-refs row, this fires whatever the spec references: a
    ``no-channel`` harness has no transport for Crew's servers at all.

    The per-tool deny reach belongs to ``TestBackendAbilityCardRows``, so it is stated
    once per report.
    """

    def _cfg(self, backend: str):
        return SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))

    def test_a_no_channel_backend_gets_a_row_with_its_channel(self, monkeypatch, capsys):
        """Driven through a stubbed declaration, because no backend ships one now.

        The shipped tables hold no ``no-channel`` entry, but the row must still render
        for a future harness with no channel, so the declaration is supplied here.
        """
        from kiro_crew.agent_sdk import backend_mcp_ability
        from kiro_crew.agent_sdk.backend_mcp_ability import McpAbility

        monkeypatch.setattr(
            backend_mcp_ability,
            "ability_for",
            lambda _b: McpAbility(
                projection="no-channel",
                # A no-channel backend has no mirror, so it declares no reach.
                per_tool_deny="",
                withheld=(),
                no_channel=(),
                channel="an http or sse MCP endpoint the shared gateway serves",
                tracking="docs/request-for-change/rfc-agent-config-mirror.md#5-migration",
            ),
        )
        cli_doctor._doctor_selected_backend_projection(self._cfg("some-harness"))
        out = capsys.readouterr().out
        assert "some-harness" in out
        assert "none of Kiro Crew's own tools" in out
        assert "Would need:" in out
        assert "Tracked at:" in out

    def test_the_deny_reach_is_stated_once_in_the_report(self, capsys):
        """The consequence of a whole-server reach is this report's, not this ROW's.

        ``_doctor_backend_ability_cards`` states the reach; the selected-harness row
        states only its kind's gap, so one field never gets two readings. Driven on the
        shipped goose declaration, which carries `whole-server`.
        """
        cli_doctor._doctor_selected_backend_projection(self._cfg("goose"))
        assert capsys.readouterr().out == ""

        cli_doctor._doctor_backend_ability_cards(self._cfg("goose"))
        out = capsys.readouterr().out
        assert out.count("per-tool deny: 'whole-server'") == 1, out

    def test_the_shipped_tables_hold_exactly_the_declared_no_channel_backends(self):
        """The row's own subject, read off the SHIPPED tables rather than a stub.

        The set is pinned by name, so a new ``no-channel`` backend is a deliberate edit.
        None ships: pi gets Crew's servers through its gate extension and is declared
        ``broker-only`` like deepseek, so its row is silent (next case).
        """
        from kiro_crew.providers.mirrors import PROJECTIONS, ProjectionKind

        gaps = {
            backend
            for backend, declared in PROJECTIONS.items()
            if declared.kind is ProjectionKind.NO_CHANNEL
        }
        assert gaps == set(), f"no-channel backends shipping: {sorted(gaps)}"

    def test_the_real_pi_declaration_prints_no_channel_row(self, capsys):
        """Read off the SHIPPED declaration: pi's servers arrive, so nothing is said."""
        cli_doctor._doctor_selected_backend_projection(self._cfg("pi"))
        assert "carries none of Kiro Crew's own tools" not in capsys.readouterr().out

    def test_a_backend_that_does_receive_its_servers_prints_nothing(self, capsys):
        """Silence is the whole point on a stock install.

        kiro-cli reads the spec itself, so a row there would be a permanent note
        about a state that is correct -- and a report that talks on every install
        is one people stop reading.
        """
        cli_doctor._doctor_selected_backend_projection(self._cfg(""))
        assert capsys.readouterr().out == ""

    def test_an_undeclared_backend_is_silent_rather_than_wrong(self, capsys):
        """The parity test refuses this state; the report must not guess at it."""
        cli_doctor._doctor_selected_backend_projection(self._cfg("a-backend-nobody-declared"))
        assert capsys.readouterr().out == ""

    def test_a_declaration_carrying_terminal_controls_is_rendered_inert(self, monkeypatch, capsys):
        """An edition plugin authors its own declaration, so the text is scrubbed.

        Same rule as the refs row: anything a party other than this file wrote
        goes through ``_safe_display`` before reaching a terminal.
        """
        from kiro_crew.agent_sdk import backend_mcp_ability
        from kiro_crew.agent_sdk.backend_mcp_ability import McpAbility

        monkeypatch.setattr(
            backend_mcp_ability,
            "ability_for",
            lambda _b: McpAbility(
                projection="no-channel",
                per_tool_deny="",
                withheld=(),
                no_channel=(),
                channel="http\x1b]0;pwned\x07",
                tracking="tracked",
            ),
        )
        cli_doctor._doctor_selected_backend_projection(self._cfg("some-harness"))
        out = capsys.readouterr().out
        assert "\x1b" not in out
        assert "http" in out

    def test_the_row_never_moves_doctors_exit_code(self):
        """It takes no ``issues`` list, so it structurally cannot append one.

        Choosing a harness whose transport cannot carry Crew's tools is a
        supported configuration with a declared reason, so it must not make
        ``kirocrew doctor`` exit 1.
        """
        import inspect

        params = list(inspect.signature(cli_doctor._doctor_selected_backend_projection).parameters)
        assert params == ["cfg"]

    def test_the_row_is_reached_from_the_report_itself(self):
        """The check runs, rather than merely existing for its own tests to call."""
        import inspect

        assert "_doctor_selected_backend_projection(cfg)" in inspect.getsource(cli_doctor._doctor)

    def test_an_unreadable_config_does_not_break_triage(self, capsys):
        class _Boom:
            @property
            def agent(self):
                raise RuntimeError("config unreadable")

        cli_doctor._doctor_selected_backend_projection(_Boom())  # must not raise
        assert capsys.readouterr().out == ""


class TestSwapTotalProbe:
    """``SwapTotal`` parsed from /proc/meminfo → KiB, or None when unreadable."""

    def _meminfo(self, monkeypatch, tmp_path: Path, content: str) -> None:
        path = tmp_path / "meminfo"
        path.write_text(content, encoding="ascii")
        monkeypatch.setattr(cli_doctor, "_PROC_MEMINFO", path)

    def test_swap_present(self, monkeypatch, tmp_path: Path) -> None:
        self._meminfo(
            monkeypatch, tmp_path, "MemTotal:       63901234 kB\nSwapTotal:       8388604 kB\n"
        )
        assert cli_doctor._swap_total_kib() == 8388604

    def test_swap_zero(self, monkeypatch, tmp_path: Path) -> None:
        self._meminfo(
            monkeypatch, tmp_path, "MemTotal:       63901234 kB\nSwapTotal:             0 kB\n"
        )
        assert cli_doctor._swap_total_kib() == 0

    def test_missing_file_is_none(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(cli_doctor, "_PROC_MEMINFO", tmp_path / "absent")
        assert cli_doctor._swap_total_kib() is None

    def test_missing_line_is_none(self, monkeypatch, tmp_path: Path) -> None:
        self._meminfo(monkeypatch, tmp_path, "MemTotal:       63901234 kB\n")
        assert cli_doctor._swap_total_kib() is None

    def test_malformed_value_is_none(self, monkeypatch, tmp_path: Path) -> None:
        self._meminfo(monkeypatch, tmp_path, "SwapTotal: banana kB\n")
        assert cli_doctor._swap_total_kib() is None


class TestOomKillerProbe:
    """``systemctl is-active <unit>`` → unit name / False / None (unknown)."""

    def _probe(self, monkeypatch, active: set[str] | None, *, raises: bool = False):
        import subprocess

        monkeypatch.setattr(
            cli_doctor.platform_compat,
            "trusted_system_bin",
            lambda _n: "/usr/bin/systemctl",
        )

        def fake_run(cmd, **_k):
            if raises:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)
            unit = cmd[-1]
            if active is not None and unit in active:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="active\n")
            return subprocess.CompletedProcess(args=cmd, returncode=3, stdout="inactive\n")

        monkeypatch.setattr(cli_doctor.subprocess, "run", fake_run)
        return cli_doctor._detect_userspace_oom_killer()

    def test_systemd_oomd_active(self, monkeypatch) -> None:
        assert self._probe(monkeypatch, {"systemd-oomd"}) == "systemd-oomd"

    def test_earlyoom_active(self, monkeypatch) -> None:
        assert self._probe(monkeypatch, {"earlyoom"}) == "earlyoom"

    def test_none_active_is_false(self, monkeypatch) -> None:
        assert self._probe(monkeypatch, set()) is False

    def test_probe_timeout_is_unknown(self, monkeypatch) -> None:
        # A hung/failed probe must degrade to "unknown", never propagate.
        assert self._probe(monkeypatch, None, raises=True) is None

    def test_absent_systemctl_is_unknown(self, monkeypatch) -> None:
        # Resolution goes through the trusted-bin pin (fixed system dirs), so a
        # PATH-planted shim can never be executed; a miss degrades to unknown.
        monkeypatch.setattr(cli_doctor.platform_compat, "trusted_system_bin", lambda _n: None)
        assert cli_doctor._detect_userspace_oom_killer() is None


class TestMemoryPressure:
    """`kirocrew doctor` Memory Pressure section — freeze-preparedness verdict.

    Zero swap AND no userspace OOM killer livelocks a Linux host before the kernel OOM
    killer fires. Doctor warns only then, reports "unknown" when detection is
    inconclusive, and never gates its exit code (host config is the user's call).
    """

    def _arrange(
        self, monkeypatch, *, swap_kib: int | None, killer: str | bool | None
    ) -> list[str]:
        monkeypatch.setattr(cli_doctor.sys, "platform", "linux")
        monkeypatch.setattr(cli_doctor, "_swap_total_kib", lambda: swap_kib)
        monkeypatch.setattr(cli_doctor, "_detect_userspace_oom_killer", lambda: killer)
        return ["pre-existing"]

    def test_no_swap_no_killer_warns_but_never_blocks(self, monkeypatch, capsys) -> None:
        # The dangerous quadrant: warn with the remediation, but stay advisory —
        # swap sizing and killer policy are host configuration the user owns.
        issues = self._arrange(monkeypatch, swap_kib=0, killer=False)

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "freeze" in out and "⚠️" in out
        assert "add swap" in out and "systemd-oomd" in out and "earlyoom" in out
        assert issues == ["pre-existing"], "the warning must not add an issue"

    def test_swap_present_no_killer_passes(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, swap_kib=8388604, killer=False)

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "swap:        ✅" in out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_no_swap_killer_active_passes(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, swap_kib=0, killer="earlyoom")

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "oom killer:  ✅ earlyoom" in out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_both_protections_pass(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, swap_kib=8388604, killer="systemd-oomd")

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "swap:        ✅" in out and "oom killer:  ✅ systemd-oomd" in out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_no_swap_unknown_killer_is_informational_not_warning(self, monkeypatch, capsys) -> None:
        # Inconclusive detection (no systemctl / probe failure) must not warn —
        # a container or non-systemd host may run a killer doctor cannot see.
        issues = self._arrange(monkeypatch, swap_kib=0, killer=None)

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "unknown" in out and "inconclusive" in out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_unreadable_meminfo_skips_quietly(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, swap_kib=None, killer=False)

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "check skipped" in out
        assert "freeze risk: ⚠️" not in out
        assert issues == ["pre-existing"]

    def test_non_linux_is_not_applicable(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(cli_doctor.sys, "platform", "darwin")
        issues: list[str] = []

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert "not applicable" in out
        assert issues == []

    def test_ceiling_and_rss_print_on_every_platform(self, monkeypatch, capsys) -> None:
        """The Linux-only freeze check must not hide the two readings a Windows
        or macOS operator asking "what bounds a runaway tree?" needs."""
        monkeypatch.setattr(cli_doctor.sys, "platform", "win32")
        monkeypatch.setattr(
            cli_doctor,
            "_gateway_memory_lines",
            lambda: ["  session ceiling: ✅ 1536 MiB", "  gateway rss:     412 MiB (pid 4242)"],
        )
        issues: list[str] = []

        cli_doctor._doctor_memory_pressure(issues)

        out = capsys.readouterr().out
        assert out.index("session ceiling") < out.index("gateway rss") < out.index("not applicable")
        assert issues == []


class TestRuntimeTmpfs:
    """`kirocrew doctor` Runtime tmpfs section — early warning before the
    sandbox's mount-source roots run out of space or inodes and every tool
    spawn degrades to a bare ``rc=1``."""

    @staticmethod
    def _arrange(monkeypatch, usage_by_root: dict) -> list[str]:
        monkeypatch.setattr(cli_doctor.sys, "platform", "linux")
        monkeypatch.setattr(cli_doctor, "_tmpfs_usage", lambda root: usage_by_root[root])
        # Names added after the facade split live on the family module only.
        monkeypatch.setattr(doctor_resources, "_measured_tmp_roots", lambda: list(usage_by_root))
        # The real roots are host directories; never scan them from a test.
        monkeypatch.setattr(
            doctor_resources, "_top_level_dirs_holding", lambda root, *m: (0, False), raising=False
        )
        monkeypatch.setattr(taskq_store, "_linux_mount_type", lambda path: "ext4")
        return ["pre-existing"]

    def test_healthy_roots_pass(self, monkeypatch, capsys) -> None:
        issues = self._arrange(
            monkeypatch,
            {"/run/user/1000": (80.0, 95.0, 50000, 3), "/dev/shm": (99.0, 99.0, 900000, 0)},
        )
        cli_doctor._doctor_runtime_tmpfs(issues)
        out = capsys.readouterr().out
        assert "Runtime tmpfs" in out
        assert "/run/user/1000: ✅" in out and "3 kirocrew_sb_* entries" in out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_low_inodes_warns_with_entry_count_and_fails_doctor(self, monkeypatch, capsys) -> None:
        # The observed incident: plenty of bytes, no inodes, thousands of leaked dirs.
        issues = self._arrange(monkeypatch, {"/run/user/1000": (97.0, 2.0, 400, 18231)})
        cli_doctor._doctor_runtime_tmpfs(issues)
        out = capsys.readouterr().out
        assert "/run/user/1000: ⚠️  low on inodes" in out
        assert "18231 kirocrew_sb_* entries" in out and "rc=1" in out
        assert len(issues) == 2 and "low on inodes" in issues[1]

    def test_inode_floor_warns_even_above_ten_percent(self, monkeypatch, capsys) -> None:
        # A tiny tmpfs at 12% free inodes can be a few hundred dirs from failure.
        issues = self._arrange(monkeypatch, {"/run/user/1000": (90.0, 12.0, 600, 5)})
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert "low on inodes" in capsys.readouterr().out
        assert len(issues) == 2

    def test_low_space_warns(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/dev/shm": (4.0, 90.0, 90000, 0)})
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert "low on space" in capsys.readouterr().out
        assert len(issues) == 2

    def test_both_low_names_both(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/dev/shm": (1.0, 1.0, 10, 0)})
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert "low on space and inodes" in capsys.readouterr().out
        assert len(issues) == 2

    def test_missing_root_is_skipped(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/run/user/1000": None})
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert "not present or unreadable" in capsys.readouterr().out
        assert issues == ["pre-existing"]

    def test_non_linux_is_a_silent_noop(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(cli_doctor.sys, "platform", "win32")
        called: list[str] = []
        monkeypatch.setattr(cli_doctor, "_runtime_tmpfs_roots", lambda: called.append("x") or [])
        issues: list[str] = []
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert capsys.readouterr().out == ""
        assert called == [] and issues == []

    def test_roots_come_from_the_sandbox_chooser(self, monkeypatch) -> None:
        from kiro_crew import sandbox

        monkeypatch.setattr(
            sandbox, "_mount_source_candidate_roots", lambda: ["/run/user/7", "/dev/shm", "/tmp"]
        )
        assert cli_doctor._runtime_tmpfs_roots() == ["/run/user/7", "/dev/shm", "/tmp"]

    def test_roots_append_pull_diagnostic_roots_missing_from_sandbox(self, monkeypatch) -> None:
        from kiro_crew import sandbox

        monkeypatch.setattr(
            sandbox,
            "_mount_source_candidate_roots",
            lambda: ["/run/user/7", "/dev/shm"],
        )
        monkeypatch.setattr(
            doctor_resources,
            "_resource_status_tmp_roots",
            lambda: ["/tmp", "/scratch/run-1"],
        )
        assert doctor_resources._measured_tmp_roots() == [
            "/run/user/7",
            "/dev/shm",
            "/tmp",
            "/scratch/run-1",
        ]

    def test_roots_do_not_repeat_tmp(self, monkeypatch) -> None:
        from kiro_crew import sandbox

        monkeypatch.setattr(sandbox, "_mount_source_candidate_roots", lambda: ["/dev/shm", "/tmp"])
        monkeypatch.setattr(doctor_resources, "_resource_status_tmp_roots", lambda: ["/tmp"])
        assert doctor_resources._measured_tmp_roots() == ["/dev/shm", "/tmp"]

    def test_low_root_names_leftover_test_homes(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (86.0, 2.0, 20000, 0)})
        monkeypatch.setattr(doctor_resources, "_top_level_dirs_holding", lambda r, *m: (47, False))
        cli_doctor._doctor_runtime_tmpfs(issues)
        out = capsys.readouterr().out
        assert "/tmp: ⚠" in out and "low on inodes" in out
        assert "47 top-level dirs here look like leftover test homes" in out
        assert "ENOSPC" in out
        assert len(issues) == 2

    def test_capped_test_home_count_says_at_least(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (86.0, 2.0, 20000, 0)})
        monkeypatch.setattr(doctor_resources, "_top_level_dirs_holding", lambda r, *m: (3, True))
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert "at least 3 top-level dirs" in capsys.readouterr().out

    def test_healthy_root_does_not_scan_for_test_homes(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (80.0, 90.0, 500000, 0)})
        scanned: list[str] = []
        monkeypatch.setattr(
            doctor_resources,
            "_top_level_dirs_holding",
            lambda root, *m: scanned.append(root) or (0, False),
        )
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert scanned == []

    def test_test_homes_counts_dirs_holding_the_cache_marker(self, tmp_path) -> None:
        for name in ("kc-sq-home9", "p14-home"):
            (tmp_path / name / ".cache" / "kirocrew").mkdir(parents=True)
        (tmp_path / "plain-dir" / ".cache").mkdir(parents=True)
        (tmp_path / "a-file").write_text("x")
        assert self._test_homes(str(tmp_path)) == (2, False)

    def test_test_homes_scan_stops_at_the_cap(self, monkeypatch, tmp_path) -> None:
        for i in range(5):
            (tmp_path / f"home{i}" / ".cache" / "kirocrew").mkdir(parents=True)
        monkeypatch.setattr(doctor_resources, "_TEST_HOME_SCAN_CAP", 3)
        count, capped = self._test_homes(str(tmp_path))
        assert capped and count == 3

    def test_test_homes_unreadable_root_counts_zero(self, tmp_path) -> None:
        assert self._test_homes(str(tmp_path / "absent")) == (0, False)

    @staticmethod
    def _test_homes(root: str) -> tuple[int, bool]:
        return doctor_resources._top_level_dirs_holding(root, doctor_resources._TEST_HOME_MARKER)

    def test_tmpfs_root_names_checkouts_and_venvs(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (60.0, 90.0, 500000, 0)})
        monkeypatch.setattr(taskq_store, "_linux_mount_type", lambda path: "tmpfs")
        markers: list[tuple] = []
        monkeypatch.setattr(
            doctor_resources,
            "_top_level_dirs_holding",
            lambda root, *m: markers.append(m) or (2, False),
            raising=False,
        )
        cli_doctor._doctor_runtime_tmpfs(issues)
        out = capsys.readouterr().out
        assert "/tmp: ✅" in out
        assert "2 top-level dirs here look like git checkouts or virtual environments" in out
        assert "held in RAM" in out and "$KIROCREW_SCRATCH" in out
        assert markers == [((".git",), ("pyvenv.cfg",))]
        assert issues == ["pre-existing"]

    def test_low_tmpfs_root_names_checkouts_before_other_entries(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (3.0, 90.0, 500000, 0)})
        monkeypatch.setattr(taskq_store, "_linux_mount_type", lambda path: "tmpfs")
        monkeypatch.setattr(
            doctor_resources, "_top_level_dirs_holding", lambda r, *m: (5, True), raising=False
        )
        cli_doctor._doctor_runtime_tmpfs(issues)
        out = capsys.readouterr().out
        line = "at least 5 top-level dirs here look like git checkouts"
        assert line in out
        assert out.index(line) < out.index("Other entries belong to other applications")
        assert len(issues) == 2

    def test_tmpfs_root_without_checkouts_prints_nothing_more(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (60.0, 90.0, 500000, 0)})
        monkeypatch.setattr(taskq_store, "_linux_mount_type", lambda path: "tmpfs")
        cli_doctor._doctor_runtime_tmpfs(issues)
        out = capsys.readouterr().out
        assert "/tmp: ✅" in out and "git checkouts" not in out
        assert issues == ["pre-existing"]

    def test_disk_backed_root_is_not_scanned_for_checkouts(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, {"/tmp": (60.0, 90.0, 500000, 0)})
        scanned: list[str] = []
        monkeypatch.setattr(
            doctor_resources,
            "_top_level_dirs_holding",
            lambda root, *m: scanned.append(root) or (2, False),
            raising=False,
        )
        cli_doctor._doctor_runtime_tmpfs(issues)
        assert scanned == []
        assert "git checkouts" not in capsys.readouterr().out

    def test_dirs_holding_counts_clones_worktrees_and_venvs(self, tmp_path) -> None:
        (tmp_path / "clone" / ".git").mkdir(parents=True)
        (tmp_path / "worktree").mkdir()
        (tmp_path / "worktree" / ".git").write_text("gitdir: /elsewhere\n")
        (tmp_path / "venv").mkdir()
        (tmp_path / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (tmp_path / "plain-dir").mkdir()
        (tmp_path / "a-file").write_text("x")
        if os.name != "nt":
            # A Windows junction is a directory to DirEntry; the section runs on Linux only.
            os.symlink(tmp_path / "clone", tmp_path / "link-to-clone")
        found = doctor_resources._top_level_dirs_holding(str(tmp_path), (".git",), ("pyvenv.cfg",))
        assert found == (3, False)

    def test_usage_reads_statvfs_and_counts_sandbox_entries(self, monkeypatch, tmp_path) -> None:
        # Only the sandbox launcher's own mount-source dirs count; a foreign
        # ``tmp*`` entry is somebody else's and must not inflate the advice.
        for name in ("kirocrew_sb_41_a", "kirocrew_sb_42_b", "tmpabc", "other"):
            (tmp_path / name).mkdir()
        # A plain namespace rather than ``os.statvfs_result``: neither that type
        # nor ``os.statvfs`` exists on Windows, and the production code only
        # reads the four fields below.
        fake = SimpleNamespace(f_blocks=1000, f_bavail=50, f_files=2000, f_favail=200)
        monkeypatch.setattr(cli_doctor.os, "statvfs", lambda root: fake, raising=False)
        monkeypatch.setattr(
            cli_doctor.resource_status.platform_compat,
            "macos_volume_available_bytes",
            lambda root: None,
        )
        free_space_pct, free_inode_pct, free_inodes, tmp_entries = cli_doctor._tmpfs_usage(
            str(tmp_path)
        )
        assert free_space_pct == 5.0  # f_bavail / f_blocks
        assert free_inode_pct == 10.0  # f_favail / f_files
        assert free_inodes == 200
        assert tmp_entries == 2

    def test_usage_without_inode_accounting_is_not_low(self, monkeypatch, tmp_path) -> None:
        # btrfs-style statvfs: f_files == 0 means the filesystem does not
        # count inodes, so it must read as unconstrained on both axes and never
        # trip the absolute floor.
        fake = SimpleNamespace(f_blocks=1000, f_bavail=900, f_files=0, f_favail=0)
        monkeypatch.setattr(cli_doctor.os, "statvfs", lambda root: fake, raising=False)
        monkeypatch.setattr(
            cli_doctor.resource_status.platform_compat,
            "macos_volume_available_bytes",
            lambda root: None,
        )
        usage = cli_doctor._tmpfs_usage(str(tmp_path))
        assert usage is not None
        _, free_inode_pct, free_inodes, _ = usage
        assert free_inode_pct == 100.0
        assert free_inodes >= cli_doctor._TMPFS_FREE_INODES_FLOOR

    def test_usage_unreadable_root_is_none(self, monkeypatch) -> None:
        def _boom(root):
            raise FileNotFoundError(root)

        monkeypatch.setattr(cli_doctor.os, "statvfs", _boom, raising=False)
        assert cli_doctor._tmpfs_usage("/nope") is None

    def test_usage_without_statvfs_reads_space_only(self, monkeypatch, tmp_path) -> None:
        # The Windows shape: ``os`` has no ``statvfs`` at all, so free space
        # comes from ``shutil.disk_usage`` and inodes read as unconstrained.
        monkeypatch.delattr(cli_doctor.os, "statvfs", raising=False)
        usage = SimpleNamespace(total=1000, used=600, free=400)
        monkeypatch.setattr(shutil, "disk_usage", lambda root: usage)
        free_space_pct, free_inode_pct, _free_inodes, _entries = cli_doctor._tmpfs_usage(
            str(tmp_path)
        )
        assert (free_space_pct, free_inode_pct) == (40.0, 100.0)


class TestTempDirectories:
    """`kirocrew doctor` Temp directories section — the directory this doctor
    run resolves as ``TMPDIR``. Reports its filesystem type and mount source,
    whether swap backs the host, and whether a ``tmpfiles.d`` rule ages it.
    Warns (advisory, never an ``issues`` entry) when it is tmpfs with no swap.
    Space/inodes are NOT measured here — the Runtime tmpfs row owns that for the
    same directory. Linux carries the probe; macOS/Windows are informational.
    """

    def _arrange(
        self,
        monkeypatch,
        *,
        temp_dir: str = "/tmp",
        platform: str = "linux",
        fs_type: str | None = "tmpfs",
        swap_kib: int | None = 8388604,
        aged: bool | None = False,
    ) -> list[str]:
        monkeypatch.setattr(cli_doctor.sys, "platform", platform)
        monkeypatch.setattr(cli_doctor.tempfile, "gettempdir", lambda: temp_dir)
        # The row reads the filesystem type through taskq's resolver.
        from kiro_crew.taskq import store as _store

        monkeypatch.setattr(_store, "_linux_mount_type", lambda _p: fs_type)
        monkeypatch.setattr(cli_doctor, "_swap_total_kib", lambda: swap_kib)
        monkeypatch.setattr(cli_doctor, "_tmpfiles_ages", lambda _p: aged)
        return ["pre-existing"]

    def test_healthy_disk_backed_dir_passes(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, fs_type="ext4")
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "Temp directories" in out
        assert "path: /tmp (resolved by this doctor run)" in out
        assert "filesystem: ext4" in out
        assert "swap" not in out  # swap is not re-printed; Memory Pressure shows it
        assert "⚠️" not in out
        assert issues == ["pre-existing"], "the row is advisory and never adds an issue"

    def test_does_not_measure_space_or_inodes(self, monkeypatch, capsys) -> None:
        # The Runtime tmpfs row owns space/inodes for this dir; this row must
        # not print them (First-Principles de-duplication).
        issues = self._arrange(monkeypatch, fs_type="ext4")
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "space" not in out and "inode" not in out
        assert issues == ["pre-existing"]

    def test_tmpfs_with_no_swap_warns_but_never_blocks(self, monkeypatch, capsys) -> None:
        # The dangerous quadrant: RAM-backed temp dir, no swap to absorb a spike.
        issues = self._arrange(monkeypatch, fs_type="tmpfs", swap_kib=0)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "⚠️" in out and "tmpfs (RAM-backed) with no swap" in out
        assert "Point TMPDIR at a disk-backed path" in out
        assert issues == ["pre-existing"]

    def test_tmpfs_with_swap_does_not_warn(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, fs_type="tmpfs", swap_kib=8388604)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_disk_backed_dir_never_warns_regardless_of_swap(self, monkeypatch, capsys) -> None:
        # A non-tmpfs dir with no swap is not the dangerous quadrant.
        issues = self._arrange(monkeypatch, fs_type="ext4", swap_kib=0)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "⚠️" not in out
        assert issues == ["pre-existing"]

    def test_ageing_rule_is_warned_informationally(self, monkeypatch, capsys) -> None:
        # Ageing alone is informational: it does not trip the tmpfs-no-swap warning.
        issues = self._arrange(monkeypatch, fs_type="ext4", aged=True)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "ageing: ⚠️  a tmpfiles.d rule deletes files here by age" in out
        assert "RAM-backed" not in out
        assert issues == ["pre-existing"]

    def test_fs_type_unreadable_degrades_cleanly(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, fs_type=None, swap_kib=8388604)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "could not read the mount table" in out
        # fs type unknown means the tmpfs-no-swap check cannot fire.
        assert "RAM-backed" not in out
        assert issues == ["pre-existing"]

    def test_unreadable_swap_does_not_warn(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, fs_type="tmpfs", swap_kib=None)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "swap" not in out  # not re-printed
        # swap unknown (not 0) must NOT fire the tmpfs-no-swap warning.
        assert "RAM-backed" not in out
        assert issues == ["pre-existing"]

    def test_tmpfiles_probe_unknown_is_informational(self, monkeypatch, capsys) -> None:
        issues = self._arrange(monkeypatch, fs_type="ext4", aged=None)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "ageing: ⏹ could not determine" in out
        assert issues == ["pre-existing"]

    def test_non_linux_reports_the_path_and_not_applicable(self, monkeypatch, capsys) -> None:
        called: list[str] = []
        issues = self._arrange(monkeypatch, temp_dir="/var/folders/xy/T", platform="darwin")
        # The Linux-only probes must not run on macOS/Windows.
        from kiro_crew.taskq import store as _store

        monkeypatch.setattr(_store, "_linux_mount_type", lambda _p: called.append("fs") or "apfs")
        monkeypatch.setattr(cli_doctor, "_swap_total_kib", lambda: called.append("swap") or 0)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "path: /var/folders/xy/T" in out
        assert "not applicable (darwin" in out
        assert called == [], "no Linux procfs/systemd probe runs off Linux"
        assert issues == ["pre-existing"]

    def test_unresolvable_tempdir_degrades_cleanly(self, monkeypatch, capsys) -> None:
        issues = ["pre-existing"]
        monkeypatch.setattr(cli_doctor.sys, "platform", "linux")

        def _boom() -> str:
            raise FileNotFoundError("no usable temp directory")

        monkeypatch.setattr(cli_doctor.tempfile, "gettempdir", _boom)
        cli_doctor._doctor_temp_directories(issues)
        out = capsys.readouterr().out
        assert "could not resolve the temp directory" in out
        assert issues == ["pre-existing"]


class TestTmpfilesAges:
    """`_tmpfiles_ages`: whether a tmpfiles.d rule ages the temp dir, via
    ``systemd-tmpfiles --cat-config`` resolved through the trusted-bin pin."""

    def _run(self, monkeypatch, *, present: bool, stdout: str = "", rc: int = 0) -> bool | None:
        return self._run_for(monkeypatch, "/tmp", present=present, stdout=stdout, rc=rc)

    def _run_for(
        self, monkeypatch, target: str, *, present: bool, stdout: str = "", rc: int = 0
    ) -> bool | None:
        import subprocess

        monkeypatch.setattr(
            cli_doctor.platform_compat,
            "trusted_system_bin",
            lambda _n: "/usr/bin/systemd-tmpfiles" if present else None,
        )
        monkeypatch.setattr(cli_doctor.os.path, "realpath", lambda p: p)

        def fake_run(cmd, **_k):
            return subprocess.CompletedProcess(args=cmd, returncode=rc, stdout=stdout)

        monkeypatch.setattr(cli_doctor.subprocess, "run", fake_run)
        return cli_doctor._tmpfiles_ages(target)

    def test_age_rule_on_tmp_is_true(self, monkeypatch) -> None:
        # The systemd default: clean /tmp of files older than 10 days.
        assert self._run(monkeypatch, present=True, stdout="q /tmp 1777 root root 10d\n") is True

    def test_rule_on_a_subdir_does_not_age_the_temp_dir(self, monkeypatch) -> None:
        # A rule on /tmp/sub ages that subdirectory, not files written to /tmp.
        assert (
            self._run(monkeypatch, present=True, stdout="d /tmp/sub 0755 root root 1d\n") is False
        )

    def test_rule_on_a_parent_ages_the_temp_dir(self, monkeypatch) -> None:
        # A rule on /var covering /var/tmp (realpath of a resolved temp dir) ages it.
        import subprocess

        monkeypatch.setattr(
            cli_doctor.platform_compat,
            "trusted_system_bin",
            lambda _n: "/usr/bin/systemd-tmpfiles",
        )
        monkeypatch.setattr(cli_doctor.os.path, "realpath", lambda p: p)
        monkeypatch.setattr(
            cli_doctor.subprocess,
            "run",
            lambda cmd, **_k: subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout="d /var 0755 root root 30d\n"
            ),
        )
        assert cli_doctor._tmpfiles_ages("/var/tmp") is True

    def test_no_age_field_is_false(self, monkeypatch) -> None:
        assert self._run(monkeypatch, present=True, stdout="d /tmp 1777 root root -\n") is False

    def test_rule_elsewhere_is_false(self, monkeypatch) -> None:
        assert (
            self._run(monkeypatch, present=True, stdout="d /var/log 0755 root root 30d\n") is False
        )

    def test_comments_and_blanks_ignored(self, monkeypatch) -> None:
        assert (
            self._run(monkeypatch, present=True, stdout="# a comment\n\nq /tmp 1777 - - 10d\n")
            is True
        )

    def test_specifier_in_rule_path_returns_unknown(self, monkeypatch) -> None:
        # systemd expands %T to /tmp and ages it, but this reader cannot expand
        # specifiers, so a literal match would falsely say "not aged" -- unknown.
        assert self._run(monkeypatch, present=True, stdout="q %T 1777 root root 10d\n") is None

    def test_mid_component_wildcard_covering_target_returns_unknown(self, monkeypatch) -> None:
        # `/tmp/crew-*` is anchored at /tmp; for a /tmp/crew-work target it could
        # cover, and a naive first-glob-char prefix (`/tmp/crew-`) would miss it.
        out = "e /tmp/crew-* - - - 10d\n"
        assert self._run_for(monkeypatch, "/tmp/crew-work", present=True, stdout=out) is None

    def test_quoted_rule_path_returns_unknown(self, monkeypatch) -> None:
        # A quoted/escaped path is not resolved here; a literal match would be
        # wrong, so an ageing one is unknown rather than a false negative.
        assert self._run(monkeypatch, present=True, stdout='q "/tmp" 1777 root root 10d\n') is None

    def test_quoted_path_with_spaces_returns_unknown(self, monkeypatch) -> None:
        # A quoted path containing whitespace shifts every positional field, so
        # the age cannot be trusted; the line is unreadable here -> unknown, not
        # a false "no ageing rule" from a mis-aligned age of "-".
        out = 'd "/tmp/crew work" 1777 root root 10d\n'
        assert self._run_for(monkeypatch, "/tmp/crew work", present=True, stdout=out) is None

    def test_quote_only_in_argument_field_does_not_blind_the_probe(self, monkeypatch) -> None:
        # Stock systemd ships f+! /run/nologin ... "System is booting up." -- a
        # quote in the ARGUMENT (field 7) must not force unknown; the plain
        # `q /tmp 10d` ageing rule still wins.
        out = 'f+! /run/nologin 0644 - - - "System is booting up."\n' "q /tmp 1777 root root 10d\n"
        assert self._run(monkeypatch, present=True, stdout=out) is True

    def test_absent_tool_is_unknown(self, monkeypatch) -> None:
        assert self._run(monkeypatch, present=False) is None

    def test_nonzero_exit_is_unknown(self, monkeypatch) -> None:
        assert self._run(monkeypatch, present=True, stdout="q /tmp 1777 - - 10d\n", rc=1) is None

    def test_probe_failure_is_unknown(self, monkeypatch) -> None:
        import subprocess

        monkeypatch.setattr(
            cli_doctor.platform_compat, "trusted_system_bin", lambda _n: "/usr/bin/systemd-tmpfiles"
        )

        def _boom(cmd, **_k):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

        monkeypatch.setattr(cli_doctor.subprocess, "run", _boom)
        assert cli_doctor._tmpfiles_ages("/tmp") is None

    def test_exclusion_rule_on_tmp_returns_unknown(self, monkeypatch) -> None:
        # An x/X exclusion covering /tmp itself means a parent ageing rule may
        # not actually clean it — the honest answer is unknown.
        out = "q /tmp 1777 root root 10d\nx /tmp - - - -\n"
        assert self._run(monkeypatch, present=True, stdout=out) is None

    def test_exclusion_strictly_below_does_not_block_parent_ageing(self, monkeypatch) -> None:
        # Stock systemd ships x /tmp/systemd-private-* etc. under /tmp; an
        # exclusion of a CHILD must not suppress the D /tmp ageing verdict.
        out = (
            "D /tmp 1777 root root 30d\n"
            "x /tmp/systemd-private-%b-* - - - -\n"
            "X /tmp/snap-private-tmp - - - -\n"
        )
        assert self._run(monkeypatch, present=True, stdout=out) is True

    def test_glob_rule_that_could_match_returns_unknown(self, monkeypatch) -> None:
        # A wildcard rule whose literal prefix leads into /tmp cannot be
        # evaluated here (full glob semantics belong to systemd) — report unknown.
        assert self._run(monkeypatch, present=True, stdout="e /tmp/* - - - 10d\n") is None

    def test_glob_rule_elsewhere_does_not_force_unknown(self, monkeypatch) -> None:
        # A glob anchored outside /tmp must not poison the verdict.
        out = "q /tmp 1777 - - 10d\ne /var/*/cache - - - 30d\n"
        assert self._run(monkeypatch, present=True, stdout=out) is True


class TestGatewayMemoryLines:
    """`_gateway_memory_lines`: the configured ceiling plus the live gateway's RSS."""

    @staticmethod
    def _cfg(monkeypatch, ceiling: int) -> None:
        cfg = MagicMock()
        cfg.session.watchdog_rss_max_mb = ceiling
        monkeypatch.setattr(cli_doctor.KiroCrewConfig, "load", lambda: cfg)

    def test_reports_ceiling_and_live_rss(self, monkeypatch) -> None:
        self._cfg(monkeypatch, 1536)
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: 4242)
        monkeypatch.setattr(
            cli_doctor.platform_compat,
            "proc_rss_bytes_for_pid",
            lambda pid: 412 * 1024 * 1024 if pid == 4242 else None,
        )
        ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "1536 MiB" in ceiling and "watchdog_rss_max_mb" in ceiling
        assert "412 MiB" in rss and "4242" in rss

    def test_disabled_ceiling_is_called_out(self, monkeypatch) -> None:
        from kiro_crew.doctor_checks import resources

        self._cfg(monkeypatch, 0)
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: None)
        monkeypatch.setattr(resources, "_gateway_lock_indeterminate", lambda: False)
        ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "disabled" in ceiling and "nothing bounds" in ceiling
        assert "not running" in rss

    def test_indeterminate_lock_probe_is_not_reported_as_not_running(self, monkeypatch) -> None:
        """A serving Windows gateway's lock reads as indeterminate, not absent.

        The same run's Connectivity row says the gateway is running; this row
        must say the probe could not locate it rather than contradict that.
        """
        from kiro_crew import gateway_lock

        self._cfg(monkeypatch, 1536)
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: None)

        def _indeterminate(home):
            raise gateway_lock.LockProbeError(home / "gateway.lock", OSError("locked"))

        monkeypatch.setattr(gateway_lock, "lock_holder", _indeterminate)
        _ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "not running" not in rss
        assert "could not locate the gateway process" in rss
        assert "does not mean it is stopped" in rss

    def test_free_lock_still_reads_as_not_running(self, monkeypatch) -> None:
        from kiro_crew import gateway_lock

        self._cfg(monkeypatch, 1536)
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: None)
        monkeypatch.setattr(
            gateway_lock,
            "lock_holder",
            lambda home: gateway_lock.LockHolder(pid=None, alive=False, source="none"),
        )
        _ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "⏹ not running" in rss

    def test_unreadable_rss_and_config_never_raise(self, monkeypatch) -> None:
        monkeypatch.setattr(cli_doctor.KiroCrewConfig, "load", MagicMock(side_effect=OSError))
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: 7)
        monkeypatch.setattr(cli_doctor.platform_compat, "proc_rss_bytes_for_pid", lambda pid: None)
        monkeypatch.setattr(cli_doctor.platform_compat, "trusted_system_bin", lambda name: None)
        ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "could not read" in ceiling
        assert "unreadable" in rss and "7" in rss

    def test_falls_back_to_trusted_ps_when_the_shim_has_no_route(self, monkeypatch) -> None:
        """macOS: the shim answers None, so the doctor reads ``ps -o rss=`` (KiB)."""
        self._cfg(monkeypatch, 1536)
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: 4242)
        monkeypatch.setattr(cli_doctor.platform_compat, "proc_rss_bytes_for_pid", lambda pid: None)
        monkeypatch.setattr(cli_doctor.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(
            cli_doctor.platform_compat, "darwin_resident_bytes_for_pid", lambda pid: None
        )
        monkeypatch.setattr(
            cli_doctor.platform_compat, "trusted_system_bin", lambda name: "/bin/ps"
        )
        calls: list[list[str]] = []

        def _ps(argv, timeout):
            calls.append(argv)
            return b" 421888\n"

        monkeypatch.setattr(cli_doctor.subprocess, "check_output", _ps)
        _ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "412 MiB" in rss and "4242" in rss
        assert calls == [["/bin/ps", "-o", "rss=", "-p", "4242"]]
