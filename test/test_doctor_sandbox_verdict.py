"""`kirocrew doctor` Sandbox section — honest verdicts from an unconfined shell.

The probe (`sandbox.detect_backend`) answers for the PROBING process, not for
the gateway service. On a host that restricts unprivileged user namespaces the
kirocrew-userns AppArmor profile is ATTACHED to the resolved kirocrew launcher
script, not via a systemd `AppArmorProfile=` unit directive, which does not
confine the gateway's sandbox probe. A `kirocrew doctor` invocation that did
not go through that exact attached path is unconfined regardless of how
healthy the service's own sandbox is.

These tests pin the line the fix must hold: stop the false negative WITHOUT
starting a false positive.

* profile installed + attached to the CURRENT launcher resolution + shell
  unconfined → "cannot be verified from this shell" (never "works"), and NOT
  an issue;
* the probe failing while THIS process is confined by the profile → broken;
* profile absent → broken, naming the install command;
* profile installed but attached to a STALE or different path than the one
  this host currently resolves → broken, same as "not attached at all".
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, platform_compat, sandbox
from kiro_crew.service import apparmor
from kiro_crew.service import linux as service_linux


def _arm_apparmor_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the probe signals read as the Ubuntu userns-restriction denial."""
    monkeypatch.setattr(sandbox, "detect_backend", lambda config_mode="auto": "none")
    monkeypatch.setattr(sandbox, "unavailable_kind", lambda: "no_backend")
    monkeypatch.setattr(
        sandbox,
        "unavailable_reason",
        lambda: "unshare(CLONE_NEWNS) failed with errno 1 (EPERM)",
    )
    monkeypatch.setattr(
        sandbox, "unavailable_remedy", lambda: sandbox.REMEDY_APPARMOR_USERNS
    )


def _arm_userns_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the probe signals read as a NEWUSER denial from nested seccomp."""
    monkeypatch.setattr(sandbox, "detect_backend", lambda config_mode="auto": "none")
    monkeypatch.setattr(sandbox, "unavailable_kind", lambda: "no_backend")
    monkeypatch.setattr(
        sandbox,
        "unavailable_reason",
        lambda: "unshare(CLONE_NEWUSER) failed with errno 1 (EPERM)",
    )
    monkeypatch.setattr(
        sandbox, "unavailable_remedy", lambda: sandbox.REMEDY_USERNS_DENIED
    )
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(cli_doctor.sys, "platform", "linux")


def _proc_self_reader(*, uid_map: str, status: str):
    values = {"uid_map": uid_map, "status": status}
    return lambda name: values[name]


class TestUserNamespaceVantage:
    """Only Kiro Crew's own agent-shell shape changes the host verdict."""

    def test_confined_shell_reports_unverifiable_and_not_an_issue(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        _arm_userns_denial(monkeypatch)
        monkeypatch.setattr(
            cli_doctor,
            "_read_linux_proc_self",
            _proc_self_reader(
                uid_map="  21646370   21646370          1\n",
                status="CapEff:\t0000000000000000\nSeccomp:\t2\nSeccomp_filters:\t2\n",
            ),
            raising=False,
        )

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "backend:     ⏭  cannot be verified from this shell" in out
        assert "This shell is already confined" in out
        assert "run `kirocrew doctor` from an unconfined shell" in out
        assert "❌" not in out
        assert issues == []

    @pytest.mark.parametrize(
        ("uid_map", "seccomp"),
        [
            pytest.param("         0          0 4294967295\n", 2, id="init-map"),
            pytest.param("         0     100000      65536\n", 2, id="rootless-map"),
            pytest.param(
                "         0     100000      65536\n"
                "     65536     200000      65536\n",
                2,
                id="multi-range-map",
            ),
            pytest.param(
                "  21646370   21646370          1\n",
                0,
                id="identity-map-without-seccomp",
            ),
        ],
    )
    def test_other_kernel_shapes_keep_the_host_level_failure(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys,
        uid_map: str,
        seccomp: int,
    ) -> None:
        _arm_userns_denial(monkeypatch)
        monkeypatch.setattr(
            cli_doctor,
            "_read_linux_proc_self",
            _proc_self_reader(uid_map=uid_map, status=f"Seccomp:\t{seccomp}\n"),
        )

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "backend:     ❌ none — unshare(CLONE_NEWUSER)" in out
        assert "cannot be verified from this shell" not in out
        assert issues == ["sandbox backend"]

    def test_unconfined_shell_keeps_the_host_level_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        _arm_userns_denial(monkeypatch)
        monkeypatch.setattr(
            cli_doctor,
            "_read_linux_proc_self",
            _proc_self_reader(
                uid_map="         0          0 4294967295\n",
                status="CapEff:\t0000000000000000\nSeccomp:\t0\nSeccomp_filters:\t0\n",
            ),
        )

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "backend:     ❌ none — unshare(CLONE_NEWUSER)" in out
        assert "cannot be verified from this shell" not in out
        assert issues == ["sandbox backend"]

    def test_non_linux_vantage_does_not_read_procfs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_LINUX", False)

        def unexpected_read(_name: str) -> str:
            pytest.fail("non-Linux doctor must not read /proc")

        monkeypatch.setattr(cli_doctor, "_read_linux_proc_self", unexpected_read)

        assert cli_doctor._process_userns_vantage_confined() is None


def _install_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, attached_to: Path | None
) -> None:
    """Write the service profile, optionally ATTACHED to *attached_to*."""
    profile = tmp_path / apparmor.PROFILE_NAME
    attachment = f' "{attached_to}"' if attached_to is not None else ""
    profile.write_text(
        f"profile {apparmor.PROFILE_NAME}{attachment} flags=(unconfined) {{}}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(apparmor, "PROFILE_PATH", profile)


def _resolve_launcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Make ``kirocrew_bin()`` resolve to a real file under *tmp_path* and
    return its resolved path, for both attaching the profile to and comparing
    against in ``_service_profile_applies``.

    Also points ``service_linux.UNIT_PATH`` at a (by default absent) unit file
    under *tmp_path*: the directive check reads the REAL
    ``/etc/systemd/system`` unit otherwise, and a developer host with an
    installed kirocrew service would leak its own unit contents into these
    verdicts. Absent file = best-effort read finds nothing = attachment verdict
    stands, which is the CI baseline too. A test that wants a directive
    present writes the file. The host's systemd does not answer either."""
    launcher = tmp_path / "kirocrew"
    launcher.write_text("#!/bin/sh\n")
    monkeypatch.setattr(service_linux, "kirocrew_bin", lambda: str(launcher))
    monkeypatch.setattr(service_linux, "UNIT_PATH", tmp_path / "kirocrew.service")
    silent = service_linux._UnitState("system", None)
    monkeypatch.setattr(service_linux, "_unit_state", lambda *, user: silent)
    return launcher.resolve()


class TestUnverifiableFromShell:
    """Profile installed, attached to the current launcher, shell unconfined →
    no false negative."""

    def test_reports_unverifiable_not_broken_and_not_an_issue(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        _arm_apparmor_denial(monkeypatch)
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        _install_profile(monkeypatch, tmp_path, attached_to=launcher)
        monkeypatch.setattr(cli_doctor, "_process_apparmor_confinement", lambda: "unconfined")

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "cannot be verified from this shell" in out
        assert "❌" not in out
        assert issues == []

    def test_does_not_claim_the_sandbox_works(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        # The no-false-positive half of the line: unverifiable must never render
        # as the success verdict a working probe gets.
        _arm_apparmor_denial(monkeypatch)
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        _install_profile(monkeypatch, tmp_path, attached_to=launcher)
        monkeypatch.setattr(cli_doctor, "_process_apparmor_confinement", lambda: "unconfined")

        cli_doctor._doctor_sandbox([])

        out = capsys.readouterr().out
        assert "✅" not in out

    def test_names_the_attached_launcher_verification_recipe(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        """The paste-to-verify recipe must exec the ATTACHED LAUNCHER PATH —
        the one context the path attachment confines. The retired
        ``systemd-run --property=AppArmorProfile=`` form labels only the unit's
        top-level process, so the forked probe under it stays unconfined and
        the recipe would reproduce the very bug the attachment fixed.
        """
        _arm_apparmor_denial(monkeypatch)
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        _install_profile(monkeypatch, tmp_path, attached_to=launcher)
        monkeypatch.setattr(cli_doctor, "_process_apparmor_confinement", lambda: "unconfined")

        cli_doctor._doctor_sandbox([])

        out = capsys.readouterr().out
        # The recipe shell-quotes the path (shlex.quote); on POSIX tmp paths
        # that is a no-op, on Windows the backslashed path gets single-quoted —
        # assert the exact pasteable form either way.
        assert f"{shlex.quote(str(launcher))} doctor" in out
        assert "AppArmorProfile=" not in out, "retired directive must not be recommended"
        assert "systemd-run" not in out


class TestGenuinelyBroken:
    """A real fault must still read as broken — no swing to false positives."""

    def test_probe_failure_while_confined_by_the_profile_is_broken(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        # The confined context is the one place the probe SHOULD succeed; a
        # failure there is a verdict about the sandbox, not the vantage point.
        _arm_apparmor_denial(monkeypatch)
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        _install_profile(monkeypatch, tmp_path, attached_to=launcher)
        monkeypatch.setattr(
            cli_doctor,
            "_process_apparmor_confinement",
            lambda: f"{apparmor.PROFILE_NAME} (enforce)",
        )

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "❌" in out
        assert "cannot be verified" not in out
        assert issues, "a genuine fault must be counted as an issue"

    def test_profile_installed_but_unattached_is_broken(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        # An inert (unattached) profile is not a confined service: claiming
        # "unverifiable" here would be the false positive the fix must not
        # introduce.
        _arm_apparmor_denial(monkeypatch)
        _resolve_launcher(monkeypatch, tmp_path)
        _install_profile(monkeypatch, tmp_path, attached_to=None)
        monkeypatch.setattr(cli_doctor, "_process_apparmor_confinement", lambda: "unconfined")

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "❌" in out
        assert "cannot be verified from this shell" not in out
        assert issues

    def test_profile_attached_to_a_stale_path_is_broken(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        """A moved/rebuilt venv silently stops the attachment matching —
        the kernel reports no error, so this must be caught by comparing
        against the CURRENTLY resolved path, not just "is there an attachment
        clause at all"."""
        _arm_apparmor_denial(monkeypatch)
        _resolve_launcher(monkeypatch, tmp_path)
        stale = tmp_path / "old-launcher-location"
        stale.write_text("#!/bin/sh\n")
        _install_profile(monkeypatch, tmp_path, attached_to=stale.resolve())
        monkeypatch.setattr(cli_doctor, "_process_apparmor_confinement", lambda: "unconfined")

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "❌" in out
        assert "cannot be verified from this shell" not in out
        assert issues


class TestProfileAbsent:
    """A host with no profile installed at all must still be told so."""

    def test_reports_broken_and_names_the_install_command(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        _arm_apparmor_denial(monkeypatch)
        monkeypatch.setattr(apparmor, "PROFILE_PATH", tmp_path / "absent-profile")
        monkeypatch.setattr(cli_doctor, "_process_apparmor_confinement", lambda: "unconfined")

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "❌" in out
        assert "not installed" in out
        assert "kirocrew service install" in out
        assert "If something has to stop first, the command says" in " ".join(out.split())
        assert "cannot be verified from this shell" not in out
        assert issues


class TestNonFaultStates:
    """States that are not a fault of this install stay out of the issue list."""

    def test_working_backend_is_a_plain_success(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.setattr(sandbox, "detect_backend", lambda config_mode="auto": "namespace")

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "✅ namespace" in out
        assert issues == []

    def test_transient_failure_is_not_an_issue(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.setattr(sandbox, "detect_backend", lambda config_mode="auto": "none")
        monkeypatch.setattr(sandbox, "unavailable_kind", lambda: "transient")
        monkeypatch.setattr(sandbox, "unavailable_reason", lambda: "fork failed with EAGAIN")

        issues: list[str] = []
        cli_doctor._doctor_sandbox(issues)

        out = capsys.readouterr().out
        assert "transiently" in out
        assert "❌" not in out
        assert issues == []


class TestServiceProfileApplies:
    """`_service_profile_applies` reads the profile's own attachment clause and
    compares it against the CURRENTLY resolved launcher path, and then
    checks the unit does not still carry the retired `AppArmorProfile=`
    directive — a leftover directive silently WINS over the path attachment,
    which is the very failure this guards against."""

    def test_matching_attachment_applies(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "{launcher}" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        assert cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)

    def test_leftover_unit_directive_defeats_a_matching_attachment(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A hand-edited unit (or an install predating the path attachment) that still says
        `AppArmorProfile=` overrides the attachment for the SERVICE, so a
        matching attachment alone must not read as healthy."""
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "{launcher}" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        (tmp_path / "kirocrew.service").write_text(
            "[Service]\nAppArmorProfile=kirocrew-userns\n", encoding="utf-8"
        )
        assert not cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)

    def test_unit_without_directive_leaves_the_attachment_verdict(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A readable unit with no directive — the current rendering — must
        not disturb a matching-attachment verdict."""
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "{launcher}" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        (tmp_path / "kirocrew.service").write_text(
            "[Service]\nExecStart=/opt/kirocrew-venv/bin/kirocrew gateway\n",
            encoding="utf-8",
        )
        assert cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)

    @pytest.mark.parametrize(
        ("in_the_file", "load", "unit_id", "loaded", "applies"),
        [
            pytest.param("", "loaded", "kirocrew", "kirocrew-userns", False, id="set"),
            pytest.param("AppArmorProfile=x\n", "loaded", "kirocrew", "", True, id="reset"),
            pytest.param("AppArmorProfile=x\n", "loaded", "kirocrew", None, False, id="no-answer"),
            pytest.param("AppArmorProfile=x\n", "not-found", "kirocrew", "", False, id="unloaded"),
            pytest.param("AppArmorProfile=x\n", "loaded", "other", "", False, id="another-unit"),
        ],
    )
    def test_a_drop_in_counts_as_systemd_has_loaded_it(
        self, monkeypatch, tmp_path, in_the_file, load, unit_id, loaded, applies
    ) -> None:
        """systemd merges the drop-ins, so its loaded value outranks the unit file. The
        file decides where systemd gives no value for our unit."""
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "{launcher}" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        (tmp_path / "kirocrew.service").write_text(f"[Service]\n{in_the_file}", encoding="utf-8")
        state = service_linux._UnitState("system", load, unit_id=f"{unit_id}.service")
        monkeypatch.setattr(service_linux, "_unit_state", lambda *, user: state)
        monkeypatch.setattr(service_linux, "_loaded_property", lambda name, *, user: loaded)
        assert cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME) is applies

    def test_undecodable_unit_bytes_do_not_crash_the_verdict(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """UnicodeDecodeError is a ValueError, so
        an OSError guard alone lets a non-UTF unit crash doctor. The read must
        decode non-throwingly and the verdict must fall out of the (replaced)
        text as usual."""
        launcher = _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "{launcher}" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        (tmp_path / "kirocrew.service").write_bytes(
            b"[Service]\n\xff\xfe garbage \xff\nExecStart=/x\n"
        )
        assert cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)
        (tmp_path / "kirocrew.service").write_bytes(
            b"[Service]\n\xff\xfe\nAppArmorProfile=kirocrew-userns\n"
        )
        assert not cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)

    def test_stale_attachment_does_not_apply(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "/old/stale/path" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        assert not cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)

    def test_unattached_profile_does_not_apply(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _resolve_launcher(monkeypatch, tmp_path)
        profile = tmp_path / "profile"
        profile.write_text(
            f"profile {apparmor.PROFILE_NAME} flags=(unconfined) {{}}\n", encoding="utf-8"
        )
        assert not cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)

    def test_missing_profile_does_not_apply(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _resolve_launcher(monkeypatch, tmp_path)
        assert not cli_doctor._service_profile_applies(
            tmp_path / "missing-profile", apparmor.PROFILE_NAME
        )

    def test_an_unresolvable_kirocrew_bin_does_not_apply(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """``kirocrew_bin()`` can point at a path that does not exist (an
        uninstalled or moved venv); that must read as "not applied", not raise."""
        monkeypatch.setattr(service_linux, "kirocrew_bin", lambda: "/nonexistent/kirocrew")
        profile = tmp_path / "profile"
        profile.write_text(
            f'profile {apparmor.PROFILE_NAME} "/nonexistent/kirocrew" flags=(unconfined) {{}}\n',
            encoding="utf-8",
        )
        assert not cli_doctor._service_profile_applies(profile, apparmor.PROFILE_NAME)
