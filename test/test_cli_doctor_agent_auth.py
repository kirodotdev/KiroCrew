"""``kirocrew doctor``'s sign-in rows and its KAS section.

One sign-in row per selectable harness, the KAS section on the bundle route
and on kiro-cli, and the KAS block's withheld-permissions and tool-vocabulary
reports.
"""

from __future__ import annotations

import errno
import sys

import pytest

from kiro_crew import cli_doctor
from kiro_crew.auth import bridge
from kiro_crew.doctor_checks import confinement

#: The real vault probes, kept before any test patches them.
_VAULT_HOLDS_IDENTITY = bridge.vault_holds_identity
_DESCRIBE_VAULT_IDENTITY = bridge.describe_vault_identity


def _refuse_the_vault(monkeypatch, tmp_path, *, confined: bool) -> str:
    """Make the vault refuse its read, as the macOS agent sandbox does: the real probes
    then report a sign-in that may not be usable. Returns the refused path."""
    denied = str(tmp_path / "kas" / ".vault" / "secrets.enc")

    class _RefusedStore:
        def resolve(self) -> None:
            return None

        def holds_no_identity(self) -> bool:
            raise PermissionError(errno.EPERM, "Operation not permitted", denied)

    monkeypatch.setattr(bridge, "default_token_store", _RefusedStore)
    monkeypatch.setattr(bridge, "vault_holds_identity", _VAULT_HOLDS_IDENTITY)
    monkeypatch.setattr(bridge, "describe_vault_identity", _DESCRIBE_VAULT_IDENTITY)
    monkeypatch.setattr(confinement, "_doctor_vantage_confined", lambda: confined)
    return denied


#: The row a refused read prints from an agent's shell.
_HIDDEN_VAULT = "⏭  skipped — {denied} is not readable from this shell"


class TestDoctorAgentAuth:
    """One sign-in row per selectable harness, from its declaration."""

    def _run(
        self,
        monkeypatch,
        capsys,
        backends,
        signed_in,
        *,
        vault_holds=False,
        vault_detail=None,
        vault_import_fails=False,
        kiro_cli="/opt/kiro/bin/kiro-cli",
    ):
        from kiro_crew import acp_backends, crewmate_harness

        probes: list[int] = []

        def probe():
            probes.append(1)
            return signed_in

        monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: backends)
        # A role on the Kiro CLI harness, so kiro-cli's own store is a row's answer:
        # KAS runs Crew's own engine and never reads it.
        monkeypatch.setattr(
            crewmate_harness, "kiro_cli_outside_installation", lambda *_a, **_kw: False
        )
        monkeypatch.setattr(cli_doctor, "_kiro_cli_signed_in", probe)
        # Patched so no row depends on whether this host has kiro-cli installed.
        monkeypatch.setattr(cli_doctor, "resolve_kiro_cli", lambda: kiro_cli)
        # The vault is always patched so no test reads the developer's real
        # sign-in vault -- the host-auth-callback row probes it via a deferred
        # import, and an unpatched probe would make these tests host-dependent.
        if vault_import_fails:
            monkeypatch.setitem(sys.modules, "kiro_crew.auth.bridge", None)
        else:
            monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: vault_holds)
            monkeypatch.setattr(
                "kiro_crew.auth.bridge.describe_vault_identity", lambda: vault_detail
            )
        cli_doctor._doctor_agent_auth()
        return capsys.readouterr().out, len(probes)

    def test_a_separate_sign_in_harness_is_not_probed(self, monkeypatch, capsys) -> None:
        """Reading another harness's token is what the credential floor forbids, so
        the row names the store and prints the declared ACTION, unprobed, and says
        so -- the marker tells the operator this is absence of evidence, not a
        verdict."""
        from kiro_crew.agent_sdk import host_auth

        out, probes = self._run(monkeypatch, capsys, ["codex"], signed_in=True)
        assert probes == 0
        assert host_auth.entitlement_label("codex") in out
        assert "not checked here" in out
        # Wrapped, not reworded: every word of the remedy reaches the row.
        for word in host_auth.declaration_for("codex").sign_in_remedy.split():
            assert word in out, word
        assert host_auth.ENTITLEMENT_OWN_CREDENTIAL_FILE not in out

    def test_host_store_harnesses_share_one_probe(self, monkeypatch, capsys) -> None:
        """The host store is probed once, for the kiro row; KAS runs Crew's own engine
        and its row answers from the vault. A signed-out answer prints the signed-out
        STATEMENT on the kiro row -- the one row with evidence behind it."""
        from kiro_crew.agent_sdk import host_auth

        out, probes = self._run(monkeypatch, capsys, ["", "kas"], signed_in=False)
        assert probes == 1
        assert out.count("not signed in") == 2
        assert "Kiro Crew vault; not signed in" in out
        for word in host_auth.signed_out_message("").split():
            assert word in out, word

    def test_an_unknown_probe_is_not_reported_as_signed_out(self, monkeypatch, capsys) -> None:
        """A spawn that failed says nothing about the store; reporting it as signed
        out would send an operator to re-run a login they already completed."""
        out, probes = self._run(monkeypatch, capsys, [""], signed_in=None)
        assert probes == 1
        assert "could not check" in out
        assert "not signed in" not in out

    def test_no_kiro_cli_is_not_a_failed_check(self, monkeypatch, capsys) -> None:
        """With no kiro-cli there is nothing to ask, so the kiro row says so without a
        warning or a sign-in remedy: the kiro-cli row above already reports the install."""
        out, _probes = self._run(monkeypatch, capsys, [""], signed_in=None, kiro_cli=None)
        assert "kiro auth:   ⏭  kiro-cli's own sign-in; kiro-cli not installed" in out
        assert "could not check" not in out
        assert "⚠" not in out
        assert "kiro-cli login" not in out

    def test_a_vault_owned_kas_row_names_the_vault(self, monkeypatch, capsys) -> None:
        """When Crew's vault holds a usable identity the KAS spawn is vault-owned,
        so the row names the vault and carries the vault's own detail line -- and
        the verdict comes from the vault probe, not from the shared kiro-cli
        probe, which the kiro row still consumes exactly once for itself."""
        detail = "social/Google, expires in 42m, refresh token present -> usable"
        out, probes = self._run(
            monkeypatch,
            capsys,
            ["", "kas"],
            signed_in=True,
            vault_holds=True,
            vault_detail=detail,
        )
        assert probes == 1
        assert "✅ Kiro Crew vault (signed in through Kiro Crew)" in out
        assert detail in out
        # The kiro row is untouched: it still reports the host store's own state.
        assert "✅ kiro-cli's own sign-in" in out

    def test_a_vault_owned_row_alone_consumes_no_kiro_cli_probe(self, monkeypatch, capsys) -> None:
        """The vault verdict is the row's whole answer, so with no other host-store
        row on the board the kiro-cli probe never runs at all -- and a store that
        was never measured must not be claimed present, so the secondary-detail
        line stays absent too. With no detail line to affirm health the glyph is
        the row's "could not check" marker, never a green asserted from silence."""
        out, probes = self._run(monkeypatch, capsys, ["kas"], signed_in=True, vault_holds=True)
        assert probes == 0
        assert "⚠️  Kiro Crew vault (signed in through Kiro Crew)" in out
        assert "✅ Kiro Crew vault" not in out
        # The guard on the secondary line is load-bearing: nothing probed
        # kiro-cli's store here, so nothing may be asserted about it.
        assert "also present" not in out

    def test_a_rejected_refresh_vault_owner_is_not_a_green_row(self, monkeypatch, capsys) -> None:
        """The vault still OWNS the spawn when the issuer has rejected its refresh
        token (``is_usable`` cannot know that without a network call), but the
        glyph column is what an operator scans -- a ✅ above a detail line whose
        verdict says the sign-in is expired would bury the remedy. Ownership
        keeps the vault text; health downgrades the glyph."""
        detail = (
            "social/Google, expires in 42m, refresh token present, refresh REJECTED "
            "by issuer at 2026-09-18T01:00 -> sign-in expired -- sign in again from "
            "the dashboard or sign out"
        )
        out, probes = self._run(
            monkeypatch,
            capsys,
            ["kas"],
            signed_in=True,
            vault_holds=True,
            vault_detail=detail,
        )
        assert probes == 0
        assert "⚠️  Kiro Crew vault (signed in through Kiro Crew)" in out
        assert "✅ Kiro Crew vault" not in out
        # Wrapped, not reworded: the remedy reaches the row.
        for word in detail.split():
            assert word in out, word

    def test_both_stores_holding_names_no_second_store_on_the_kas_row(
        self, monkeypatch, capsys
    ) -> None:
        """Both stores hold a sign-in, but KAS runs Crew's own engine, which never
        reads kiro-cli's store: the KAS row names the vault alone, and the kiro row
        reports kiro-cli's own sign-in."""
        out, probes = self._run(
            monkeypatch,
            capsys,
            ["", "kas"],
            signed_in=True,
            vault_holds=True,
            vault_detail="social/Google, expires in 42m, refresh token present -> usable",
        )
        assert probes == 1
        assert "✅ Kiro Crew vault (signed in through Kiro Crew)" in out
        assert "✅ kiro-cli's own sign-in" in out
        assert "also present" not in out
        assert "relay" not in out

    def test_an_empty_vault_never_falls_back_to_the_kiro_cli_row(self, monkeypatch, capsys) -> None:
        """An empty vault is the KAS row's own signed-out row: kiro-cli's store is
        no owner of a KAS spawn, so it is not probed for that row."""
        out, probes = self._run(monkeypatch, capsys, ["kas"], signed_in=True, vault_holds=False)
        assert probes == 0
        assert "Kiro Crew vault; not signed in" in out
        assert "kiro-cli's own sign-in" not in out

    def test_a_stored_but_unusable_vault_identity_is_still_reported(
        self, monkeypatch, capsys
    ) -> None:
        """A lapsed vault identity is exactly why a spawn is failing for an operator
        who signed in through Crew -- so the detail line (with its remedy) prints
        beneath the signed-out row rather than vanishing."""
        detail = (
            "social/Google, access token expired, no refresh token "
            "-> NOT usable -- sign in again or sign out"
        )
        out, probes = self._run(
            monkeypatch,
            capsys,
            ["kas"],
            signed_in=True,
            vault_holds=False,
            vault_detail=detail,
        )
        assert probes == 0
        assert "Kiro Crew vault; not signed in" in out
        # Wrapped, not reworded: every word of the detail reaches the row.
        for word in detail.split():
            assert word in out, word

    def test_a_vault_import_failure_degrades_to_the_signed_out_row(
        self, monkeypatch, capsys
    ) -> None:
        """kiro_crew.auth brings the cryptography wheel with it; a broken install
        must degrade this advisory row to the signed-out row, never lose it, and
        never answer it from kiro-cli's store."""
        out, probes = self._run(
            monkeypatch, capsys, ["kas"], signed_in=True, vault_import_fails=True
        )
        assert probes == 0
        assert "kas auth:" in out
        assert "Kiro Crew vault; not signed in" in out
        assert "kiro-cli's own sign-in" not in out

    @pytest.mark.parametrize(
        ("confined", "printed", "absent"),
        [
            (True, "kas auth: " + _HIDDEN_VAULT, ("sign out", "Kiro Crew vault (signed in")),
            (False, "⚠️  Kiro Crew vault (signed in through Kiro Crew)", ("skipped",)),
        ],
        ids=["agent-shell", "own-terminal"],
    )
    def test_a_vault_the_sandbox_hides_is_a_skip_from_its_shell(
        self, monkeypatch, capsys, tmp_path, confined, printed, absent
    ) -> None:
        """From an agent's shell a refused vault read is the sandbox's, so the row
        names no verdict and no remedy; from the user's own terminal it is a fault."""
        from kiro_crew import acp_backends

        monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: ["kas"])
        monkeypatch.setattr(cli_doctor, "_kiro_cli_signed_in", lambda: True)
        monkeypatch.setattr(cli_doctor, "resolve_kiro_cli", lambda: "/opt/kiro/bin/kiro-cli")
        denied = _refuse_the_vault(monkeypatch, tmp_path, confined=confined)
        cli_doctor._doctor_agent_auth()
        out = capsys.readouterr().out
        assert printed.format(denied=repr(denied)) in out
        for text in absent:
            assert text not in out, text


class TestDoctorKasBundle:
    """The KAS section on the bundle route: Crew's own engine, no kiro-cli row.

    kiro-cli is never consulted here because the route never runs it. A missing
    kiro-cli on this route is not a problem, and reporting one would send the
    operator to install a binary nothing will use.
    """

    class _Cfg:
        def __init__(self) -> None:
            self.agent = type("A", (), {"acp_backend": "kas", "kas_bundle": True})()

    @pytest.fixture(autouse=True)
    def _cfg(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            cli_doctor.KiroCrewConfig, "load", classmethod(lambda cls: self._Cfg())
        )
        # No kiro-cli on the host, the route's point. Only the auto-approve row
        # looks one up, through the writer's predicate (an installed kiro-cli
        # reads the same specs); the doctor's own resolver must not be asked.
        _floor_monkeypatch.setattr("kiro_crew.kiro_cli.resolve_kiro_cli", lambda: None)
        _floor_monkeypatch.setattr(
            cli_doctor,
            "resolve_kiro_cli",
            lambda: pytest.fail("kiro-cli resolved by the doctor on the bundle route"),
        )
        _floor_monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
        _floor_monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: None)
        # The not-installed rows ask whether this host can run the engine at all;
        # an unreadable glibc answers yes, so the runner's own libc never decides.
        _floor_monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: None)

    def test_a_host_below_the_glibc_floor_is_told_so_not_to_install(self, monkeypatch, capsys):
        """A glibc 2.17 host (below every floor): the engine cannot run here, so the row
        names glibc instead of a first-chat download or an install that is refused
        every time."""
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr("platform.system", lambda: "Linux")
        monkeypatch.setattr("platform.machine", lambda: "x86_64")
        monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: (2, 17))
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ❌" in out
        assert "glibc (2.17)" in out
        assert "first chat" not in out
        assert "kirocrew kas install" not in out
        assert len(issues) == 1
        assert "glibc (2.17)" in issues[0]

    def test_a_host_with_no_engine_build_is_told_so_not_to_install(self, monkeypatch, capsys):
        """A Linux host on an architecture the engine publishes no build for: every
        install refuses it, so the row names the architecture, as the install does."""
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr("platform.system", lambda: "Linux")
        monkeypatch.setattr("platform.machine", lambda: "riscv64")
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ❌" in out
        assert "architecture (riscv64)" in out
        assert "first chat" not in out
        assert "kirocrew kas install" not in out
        assert len(issues) == 1
        assert "architecture (riscv64)" in issues[0]

    def test_nothing_installed_is_an_issue_naming_the_install(self, monkeypatch, capsys):
        """A missing engine is an error (the engine guarantee): the gateway installs
        it when it starts, so missing means that failed; the row names the command."""
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "route:       bundle" in out
        assert "bundle:      ❌ not installed under" in out
        assert "installs it when it starts" in out
        assert "kirocrew kas install" in out
        assert issues == ["the KAS engine this release needs is not installed"]
        assert "relay:" not in out

    @pytest.mark.parametrize("pin_accepts", [True, False], ids=["pin-accepts", "pin-refuses"])
    def test_nothing_installed_reports_the_writers_verdict_without_a_second_issue(
        self, monkeypatch, capsys, pin_accepts
    ):
        """No engine yet: the writer reads the pinned engine's version, so the row
        reports that verdict, and the bundle row already names the fix."""
        from kiro_crew.agent_materialization import auto_approve
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr(
            kas_bundle, "engine_spec_permissions_supported", lambda version: pin_accepts
        )
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        pinned = kas_bundle.pinned_version()
        if pin_accepts:
            assert (
                "auto-approve: ✅ spec `permissions` block written"
                f" (no engine installed yet; the pinned engine KAS {pinned} reads it)" in out
            )
        else:
            assert "auto-approve: ⚠  spec `permissions` block withheld: no engine installed" in out
        assert auto_approve._spec_permissions_accepted() is pin_accepts
        assert "kiro-cli" not in out
        assert len(issues) == 1

    @staticmethod
    def _route_without_the_pin(monkeypatch, on_disk, *, installable):
        from kiro_crew.agent_sdk import backend_install, kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: on_disk)
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.66.40")
        monkeypatch.setattr(backend_install, "_engine_installable_here", lambda: installable)

    @pytest.mark.parametrize("on_disk", [[], ["0.66.33"]])
    def test_a_pin_the_gateway_can_download_is_still_an_issue(self, monkeypatch, capsys, on_disk):
        """The gateway installs the engine when it starts, so a missing pin means that
        install failed: the summary is red, and the row names the retry."""
        self._route_without_the_pin(monkeypatch, on_disk, installable=True)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ❌ " in out
        assert "installs it when it starts" in out
        assert len(issues) == 1

    @pytest.mark.parametrize("on_disk", [[], ["0.66.33"]])
    def test_a_pin_this_host_cannot_download_stays_an_issue(self, monkeypatch, capsys, on_disk):
        """A host the engine cannot run on, or a version override the gateway does
        not install unattended, fails at the first chat, so the summary says so."""
        self._route_without_the_pin(monkeypatch, on_disk, installable=False)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "The gateway will not install it on this host" in out
        assert "installs it when it starts" not in out
        assert len(issues) == 1
        assert "the gateway will not install it on this host" in issues[0]

    def test_another_version_on_disk_names_what_is_installed_and_what_is_needed(
        self, monkeypatch, capsys
    ):
        """A release whose pin moved finds the old engine, not nothing: say both versions.

        An error like nothing-installed, because the gateway's start installs the pin."""
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: ["0.66.33"])
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.66.40")
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ❌ KAS 0.66.33 installed, but this release needs KAS 0.66.40" in out
        assert "installs it when it starts" in out
        assert "not installed yet under" not in out
        assert "kirocrew kas install" in out
        assert issues == [
            "the KAS engine this release needs (0.66.40) is not installed; on disk: 0.66.33"
        ]

    def test_an_incomplete_pinned_directory_names_the_force_install(self, monkeypatch, capsys):
        """The pin's directory is there but does not read back: not "X installed, needs X"."""
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: ["0.66.40"])
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.66.40")
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ❌ KAS 0.66.40 is on disk but incomplete" in out
        assert "kirocrew kas install --force" in out
        assert "but this release needs" not in out
        assert "downloads it at the first chat" not in out
        assert issues == ["the KAS engine directory for 0.66.40 is incomplete"]

    def test_an_unreadable_engine_directory_is_an_issue_not_a_crash(self, monkeypatch, capsys):
        from kiro_crew.agent_sdk import kas_bundle

        def unreadable():
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
        monkeypatch.setattr(kas_bundle, "installed_versions", unreadable)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ❌ cannot read" in out
        assert "Permission denied" in out
        assert len(issues) == 1
        assert issues[0].startswith("the KAS engine directory cannot be read")

    @staticmethod
    def _installed(tmp_path, version: str):
        from kiro_crew.agent_sdk import kas_bundle

        return kas_bundle.InstalledKasBundle(
            version=version,
            node_version="22.23.3",
            root=tmp_path,
            node_bin=tmp_path / "node" / "bin" / "node",
            acp_server=tmp_path / "bundle" / "acp-server.js",
        )

    def test_an_installed_engine_prints_the_exact_spawn_argv(self, monkeypatch, capsys, tmp_path):
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, "0.66.33")
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "bundle:      ✅ KAS 0.66.33, Node 22.23.3" in out
        argv = " ".join(kas_bundle.bundle_spawn_argv(installed))
        assert argv in out
        assert "auth owner:  Kiro Crew vault" in out
        assert "not signed in" in out
        assert issues == []

    def test_the_api_key_opt_in_names_the_key_as_the_auth_owner(
        self, monkeypatch, capsys, tmp_path
    ):
        """``agent.kas_api_key_sign_in`` with an empty vault: the engine signs in with
        the key, so the vault's "not signed in" warning would send a headless host
        to a sign-in it does not need."""
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, "0.66.33")
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: True)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "auth owner:  KIRO_API_KEY (agent.kas_api_key_sign_in; no Kiro Crew sign-in)" in out
        assert "  preload:     --require " in out  # the key-signed launch's extra flag
        assert "kept but unused" not in out
        assert "Kiro Crew vault" not in out
        assert "not signed in" not in out
        assert issues == []

    def test_the_key_first_over_a_stored_sign_in_says_the_sign_in_is_kept(
        self, monkeypatch, capsys, tmp_path
    ):
        """``agent.kas_api_key_first`` with a sign-in stored: the key still signs the
        engine in, and the row must not claim there is no Kiro Crew sign-in."""
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, "0.66.33")
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: True)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: True)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert (
            "auth owner:  KIRO_API_KEY (agent.kas_api_key_first; the stored Kiro Crew"
            " sign-in is kept but unused)" in out
        )
        assert "no Kiro Crew sign-in" not in out
        assert "not signed in" not in out
        assert issues == []

    def test_the_pinned_engine_reports_the_block_written_from_the_engine_gate(
        self, monkeypatch, capsys, tmp_path
    ):
        """The row is the writer's own rule (``engine_spec_permissions_supported`` on
        the installed engine's version), and with no kiro-cli installed its version
        is never asked."""
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(
            cli_doctor,
            "installed_kiro_cli_version",
            lambda: pytest.fail("kiro-cli version asked on the bundle route"),
        )
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert (
            "auto-approve: ✅ spec `permissions` block written"
            f" (the bundled engine KAS {kas_bundle.KAS_PIN_VERSION} reads it)"
        ) in out
        # The vault remedy names kiro-cli only to say the route never runs it.
        assert "kiro-cli" not in out.replace(kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY, "")
        assert issues == []

    def test_an_engine_below_the_floor_reports_the_block_withheld(
        self, monkeypatch, capsys, tmp_path
    ):
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, "0.66.32")
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        floor = ".".join(str(p) for p in kas_bundle.KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION)
        assert f"auto-approve: ❌ withheld: the bundled engine KAS 0.66.32 is below {floor}" in out
        assert kas_bundle.KAS_VERSION_OVERRIDE_ENV in out
        assert issues == ["the bundled KAS engine is too old to carry the KAS `permissions` block"]

    @pytest.mark.parametrize("cli_version", [None, (2, 10, 0), (2, 23, 0)])
    @pytest.mark.parametrize("cli_present", [False, True])
    def test_the_row_agrees_with_the_writer_on_every_version(
        self, monkeypatch, tmp_path, cli_present, cli_version
    ):
        """Doctor and writer share the same predicates, so they cannot drift apart.
        The doctor reads the installed kiro-cli's version through its own import
        only to print it, so both names are pinned to the same answer."""
        from kiro_crew.agent_materialization import auto_approve
        from kiro_crew.agent_sdk import kas_bundle

        monkeypatch.setattr("kiro_crew.agent_sdk.backend_install._kas_bundle_route", lambda: True)
        binary = "/opt/kiro/bin/kiro-cli" if cli_present else None
        monkeypatch.setattr("kiro_crew.kiro_cli.resolve_kiro_cli", lambda: binary)
        for owner in ("kiro_crew.cli_doctor", "kiro_crew.kiro_cli"):
            monkeypatch.setattr(f"{owner}.installed_kiro_cli_version", lambda: cli_version)
        for version in (None, "0.66.32", kas_bundle.KAS_PIN_VERSION, "1.2.3"):
            installed = None if version is None else self._installed(tmp_path, version)
            monkeypatch.setattr(kas_bundle, "installed_bundle", lambda i=installed: i)
            issues: list[str] = []
            cli_doctor._report_kas_bundle_spec_permissions(version, issues)
            written = auto_approve._spec_permissions_accepted()
            assert (issues == []) is (written or version is None)

    def test_the_engine_rows_name_the_pin_and_the_install_record(
        self, monkeypatch, capsys, tmp_path
    ):
        """The rows a bundle host gets where the relay host gets kiro-cli's: the
        installed version against this release's pin, the ``install.json`` path and
        the two entry points it records, and the vault remedy that never names
        ``kiro-cli login``."""
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert f"pin:         ✅ KAS {kas_bundle.KAS_PIN_VERSION} is this release's pin" in out
        assert str(installed.root / kas_bundle.KAS_BUNDLE_INSTALL_RECORD_NAME) in out
        assert f"engine:      {installed.acp_server}" in out
        assert f"node:        {installed.node_bin}" in out
        assert kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY in out
        assert "kiro-cli login" not in out
        assert "also installed" not in out
        assert issues == []

    def test_an_al2_host_reads_the_al2_pin_as_its_pin(self, monkeypatch, capsys, tmp_path):
        """On a host whose pin is the AL2 one, that install is the pin (no ⚠), and
        the normal pin left from before is listed as kept, not judged."""
        from kiro_crew.agent_sdk import kas_bundle

        al2 = kas_bundle.KAS_PIN_AL2_VERSION
        installed = self._installed(tmp_path, al2)
        monkeypatch.setattr(kas_bundle, "host_pin_version", lambda: al2)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(
            kas_bundle, "installed_versions", lambda: [kas_bundle.KAS_PIN_VERSION, al2]
        )
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert f"pin:         ✅ KAS {al2} is this release's pin" in out
        assert f"also installed: {kas_bundle.KAS_PIN_VERSION}" in out
        assert issues == []

    def test_an_overridden_engine_is_a_warning_naming_the_variable(
        self, monkeypatch, capsys, tmp_path
    ):
        """``installed_bundle()`` resolves the version ``pinned_version()`` names, so a
        version other than the pin can only come from ``KIROCREW_KAS_VERSION``: the
        row says so, and lists the other engines kept on disk without judging them."""
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, "0.99.0-other")
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(
            kas_bundle,
            "installed_versions",
            lambda: ["0.99.0-other", kas_bundle.KAS_PIN_VERSION],
        )
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert f"running KAS 0.99.0-other; this release pins {kas_bundle.KAS_PIN_VERSION}" in out
        assert kas_bundle.KAS_VERSION_OVERRIDE_ENV in out
        assert f"also installed: {kas_bundle.KAS_PIN_VERSION}" in out
        # Advisory: a developer's override is not a broken installation.
        assert issues == []

    def test_a_signed_in_vault_is_the_green_row(self, monkeypatch, capsys, tmp_path):
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: True)
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.describe_vault_identity", lambda: "builder-id -> usable"
        )
        cli_doctor._doctor_kas([])
        out = capsys.readouterr().out
        assert "crew vault:  builder-id -> usable" in out
        assert "crew vault:  ✅ signed in through Kiro Crew" in out
        assert "not signed in" not in out

    def test_a_rejected_refresh_vault_is_not_a_green_row(self, monkeypatch, capsys, tmp_path):
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: True)
        detail = "social/Google, expired, refresh token rejected -> not usable"
        monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: detail)
        cli_doctor._doctor_kas([])
        out = capsys.readouterr().out
        assert "✅ signed in through Kiro Crew" not in out
        assert "may not be usable" in out
        assert f"crew vault:  {detail}" in out
        assert kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY in out
        assert "auth owner:  Kiro Crew vault" in out
        assert "kirocrew kas logout" not in out

    @pytest.mark.parametrize(
        ("confined", "printed", "absent"),
        [
            (True, "crew vault: " + _HIDDEN_VAULT, ("may not be usable", "kas login", "sign out")),
            (False, "crew vault:  ⚠️  signed in through Kiro Crew, but", ("skipped",)),
        ],
        ids=["agent-shell", "own-terminal"],
    )
    def test_a_vault_the_sandbox_hides_names_no_sign_in(
        self, monkeypatch, capsys, tmp_path, confined, printed, absent
    ):
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        denied = _refuse_the_vault(monkeypatch, tmp_path, confined=confined)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "auth owner:  Kiro Crew vault" in out
        assert printed.format(denied=repr(denied)) in out
        for text in absent:
            assert text not in out, text
        assert issues == []

    def test_a_stored_sign_in_that_keeps_the_key_out_names_the_sign_out(
        self, monkeypatch, capsys, tmp_path
    ):
        """``agent.kas_api_key_sign_in`` is on and the key is set, but a stored
        sign-in owns the route: the row says how to let the key in."""
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: True)
        detail = "social/Google, expired, refresh token rejected -> not usable"
        monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: detail)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_waits_on_sign_out", lambda environ: True)
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        cli_doctor._doctor_kas([])
        out = capsys.readouterr().out
        assert "auth owner:  Kiro Crew vault" in out
        assert "run `kirocrew kas logout`, then `kirocrew restart`." in out

    def test_a_key_kept_off_by_unread_settings_names_the_settings_file(
        self, monkeypatch, capsys, tmp_path
    ):
        from kiro_crew.agent_sdk import kas_bundle

        installed = self._installed(tmp_path, kas_bundle.KAS_PIN_VERSION)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
        monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: None)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: False)
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_waits_on_sign_out", lambda environ: False
        )
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_off_for_unread_config", lambda environ: True
        )
        cli_doctor._doctor_kas([])
        out = capsys.readouterr().out
        assert "auth owner:  Kiro Crew vault" in out
        assert "cannot read its settings (config.json or config.local.json)" in out


class TestDoctorAgentAuthOnTheBundleRoute:
    """The ``kas auth:`` row when KAS runs Crew's own engine.

    The vault is the route's only owner, so the row never falls through to the
    kiro-cli store: on a host with no kiro-cli that fallback printed ``could not
    check`` for a store the route never reads, and its remedy named ``kiro-cli
    login`` for a binary nothing would spawn.
    """

    class _Cfg:
        def __init__(self, backend: str, kas_bundle: bool) -> None:
            self.agent = type("A", (), {"acp_backend": backend, "kas_bundle": kas_bundle})()

    def _run(self, monkeypatch, capsys, *, backend="kas", bundle=True, vault_holds, detail=None):
        from kiro_crew import acp_backends

        cfg = self._Cfg(backend, bundle)
        monkeypatch.setattr(cli_doctor.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: ["kas"])
        monkeypatch.setattr(
            cli_doctor,
            "_kiro_cli_signed_in",
            lambda: pytest.fail("kiro-cli store probed on the bundle route"),
        )
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: vault_holds)
        monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: detail)
        cli_doctor._doctor_agent_auth()
        return capsys.readouterr().out

    def test_an_empty_vault_is_the_signed_out_row_with_crews_remedy(self, monkeypatch, capsys):
        from kiro_crew.agent_sdk import kas_bundle

        out = self._run(monkeypatch, capsys, vault_holds=False)
        assert "kas auth:" in out
        assert "Kiro Crew vault; not signed in" in out
        for word in kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY.split():
            assert word in out, word
        assert "Sign in with `kirocrew kas login`" in out
        assert "could not check" not in out
        assert "kiro-cli login" not in out

    def test_the_api_key_opt_in_is_the_signed_in_row(self, monkeypatch, capsys):
        """``agent.kas_api_key_sign_in`` with an empty vault: no browser sign-in remedy."""
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: True)
        out = self._run(monkeypatch, capsys, vault_holds=False)
        assert "✅ KIRO_API_KEY (agent.kas_api_key_sign_in)" in out
        assert "not signed in" not in out
        assert "kirocrew kas login" not in out

    def test_a_key_put_first_owns_the_row_over_a_stored_sign_in(self, monkeypatch, capsys):
        """``agent.kas_api_key_first``: the engine takes the key, not the lapsed vault."""
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: True)
        detail = "social/Google, expired, refresh token rejected -> not usable"
        out = self._run(monkeypatch, capsys, vault_holds=True, detail=detail)
        assert "✅ KIRO_API_KEY (agent.kas_api_key_sign_in)" in out
        assert "Kiro Crew vault" not in out

    def test_a_signed_in_vault_mentions_no_second_store(self, monkeypatch, capsys):
        detail = "social/Google, expires in 42m, refresh token present -> usable"
        out = self._run(monkeypatch, capsys, vault_holds=True, detail=detail)
        assert "✅ Kiro Crew vault (signed in through Kiro Crew)" in out
        assert detail in out
        assert "also present" not in out

    def test_a_stored_but_unusable_identity_is_still_printed(self, monkeypatch, capsys):
        """The one line that explains a failing first prompt on a host the operator
        signed into through Crew: the vault holds an entry the probe rejected."""
        detail = "social/Google, expired, refresh token rejected -> not usable"
        out = self._run(monkeypatch, capsys, vault_holds=False, detail=detail)
        assert "Kiro Crew vault; not signed in" in out
        assert detail in out

    def test_a_saved_kas_bundle_off_changes_nothing(self, monkeypatch, capsys):
        """``agent.kas_bundle`` is ignored: saved off, the row is still the vault's,
        and kiro-cli's store is never probed for it."""
        out = self._run(monkeypatch, capsys, bundle=False, vault_holds=False)
        assert "kas auth:" in out
        assert "Kiro Crew vault; not signed in" in out
        assert "kiro-cli's own sign-in" not in out
        assert "relay" not in out


class TestDoctorKas:
    """`kirocrew doctor` KAS backend section -- gated on acp_backend == kas.

    KAS runs Kiro Crew's own engine, so the section reports that engine and asks
    kiro-cli nothing: no relay argv, no ``acp --help`` probe, no v3 start.
    """

    class _Cfg:
        def __init__(self, backend: str, kas_bundle: bool = False) -> None:
            self.agent = type("A", (), {"acp_backend": backend, "kas_bundle": kas_bundle})()

    def _patch_cfg(self, monkeypatch, backend: str, kas_bundle: bool = False) -> None:
        monkeypatch.setattr(
            cli_doctor.KiroCrewConfig,
            "load",
            classmethod(lambda cls: self._Cfg(backend, kas_bundle)),
        )

    @pytest.fixture(autouse=True)
    def _accepting_cli(self, _floor_monkeypatch):
        """Pin an installed kiro-cli that accepts the spec ``permissions`` field.

        The auto-approve row still asks an installed kiro-cli (it reads the same
        spec files); unpinned it would read the test host's own install.
        """
        _floor_monkeypatch.setattr(
            cli_doctor,
            "installed_kiro_cli_version",
            lambda: cli_doctor.SPEC_PERMISSIONS_MIN_VERSION,
        )

    @staticmethod
    def _engine(monkeypatch, tmp_path):
        from kiro_crew.agent_sdk import kas_bundle

        installed = kas_bundle.InstalledKasBundle(
            version=kas_bundle.KAS_PIN_VERSION,
            node_version="22.23.3",
            root=tmp_path,
            node_bin=tmp_path / "node" / "bin" / "node",
            acp_server=tmp_path / "bundle" / "acp-server.js",
        )
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda: [installed.version])
        return installed

    @staticmethod
    def _no_relay_probe(monkeypatch):
        """Every kiro-cli relay probe fails the test if the section asks it."""

        def _asked(*_a, **_kw):
            pytest.fail("the KAS section asked kiro-cli's relay")

        monkeypatch.setattr(cli_doctor, "_kas_relay_help", _asked)
        monkeypatch.setattr("kiro_crew.agent_sdk.kas_engine_verdict", _asked)
        monkeypatch.setattr("kiro_crew.agent_sdk.kas_engine_start_verdict", _asked)

    def test_silent_when_backend_not_kas(self, monkeypatch, capsys) -> None:
        self._patch_cfg(monkeypatch, "")
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        assert "KAS backend" not in capsys.readouterr().out
        assert issues == []

    @pytest.mark.parametrize("kas_bundle", [False, True])
    def test_a_kas_pick_with_no_kiro_cli_files_no_kiro_cli_issue(
        self, monkeypatch, capsys, tmp_path, kas_bundle
    ) -> None:
        """KAS never runs kiro-cli, so a host without it is not a broken KAS host,
        whatever a saved ``agent.kas_bundle`` says."""
        self._patch_cfg(monkeypatch, "kas", kas_bundle)
        self._engine(monkeypatch, tmp_path)
        self._no_relay_probe(monkeypatch)
        monkeypatch.setattr("kiro_crew.kiro_cli.resolve_kiro_cli", lambda: None)
        monkeypatch.setattr(cli_doctor, "resolve_kiro_cli", lambda: None)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
        monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: None)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "KAS backend" in out
        assert "route:       bundle -- KAS runs on Kiro Crew's own engine" in out
        assert not any("kiro-cli" in issue for issue in issues)
        assert "--agent-engine" not in out
        assert issues == []

    @pytest.mark.parametrize("kiro_cli_pick", [False, True])
    def test_the_kas_section_asks_kiro_cli_nothing(
        self, monkeypatch, capsys, tmp_path, kiro_cli_pick
    ) -> None:
        """An installed kiro-cli, and a stored Kiro CLI pick that loads as KAS, still
        get Crew's engine rows: no relay argv, engine verdict or kiro-cli remedy."""
        self._patch_cfg(monkeypatch, "kas")
        installed = self._engine(monkeypatch, tmp_path)
        self._no_relay_probe(monkeypatch)
        monkeypatch.setattr("kiro_crew.kiro_cli.resolve_kiro_cli", lambda: "/x/kiro-cli")
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
        monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: None)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        from kiro_crew.agent_sdk import kas_bundle

        assert f"bundle:      ✅ KAS {installed.version}" in out
        assert " ".join(kas_bundle.bundle_spawn_argv(installed)) in out
        assert "auth owner:  Kiro Crew vault" in out
        assert "--agent-engine" not in out
        assert "kiro-cli update" not in out
        assert "switch agent.acp_backend to kiro" not in out
        assert "Kiro CLI selection" not in out
        assert issues == []

    def test_a_vault_import_failure_cannot_abort_the_kas_section(
        self, monkeypatch, capsys, tmp_path
    ) -> None:
        """A broken auth install reads as no sign-in; the section still prints."""
        self._patch_cfg(monkeypatch, "kas")
        self._engine(monkeypatch, tmp_path)
        self._no_relay_probe(monkeypatch)
        monkeypatch.setattr("kiro_crew.kiro_cli.resolve_kiro_cli", lambda: None)
        monkeypatch.setitem(sys.modules, "kiro_crew.auth.bridge", None)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        out = capsys.readouterr().out
        assert "auth owner:  Kiro Crew vault" in out
        assert "not signed in; the first prompt will ask for a sign-in" in out
        assert "kiro-cli credential store" not in out
        assert issues == []

    def test_probe_returns_help_text_even_without_the_flag(self, monkeypatch, tmp_path) -> None:
        """The probe must not swallow ran-but-lacks-the-flag into None.

        Pins the split directly: the previous implementation returned None for
        both a failed spawn and help text missing the selector, which is what
        let an unsupported kiro-cli pass.
        """

        from kiro_crew import kiro_prerequisite
        from kiro_crew.kiro_prerequisite_process import ProcessResult

        async def _ran(*_a, **_k):
            return ProcessResult(ok=True, output="Usage: kiro-cli acp [OPTIONS]", returncode=0)

        binary = tmp_path / "kiro-cli"
        binary.write_bytes(b"")
        binary.chmod(0o755)
        monkeypatch.setattr(kiro_prerequisite, "_run_process", _ran)
        got = cli_doctor._kas_relay_help(str(binary))
        assert got is not None
        assert "--agent-engine" not in got

    def test_probe_returns_none_when_the_spawn_fails(self, monkeypatch, tmp_path) -> None:
        from kiro_crew import kiro_prerequisite
        from kiro_crew.kiro_prerequisite_process import ProcessResult

        async def _failed(*_a, **_k):
            return ProcessResult(ok=False, error="no such binary")

        binary = tmp_path / "kiro-cli"
        binary.write_bytes(b"")
        binary.chmod(0o755)
        monkeypatch.setattr(kiro_prerequisite, "_run_process", _failed)
        assert cli_doctor._kas_relay_help(str(binary)) is None
        # An absent binary is not probed at all.
        assert cli_doctor._kas_relay_help(str(tmp_path / "absent")) is None

    def test_the_auto_approve_row_is_silent_when_kas_is_not_the_backend(
        self, monkeypatch, capsys
    ) -> None:
        """A kiro-cli or Claude Code install loses nothing, so it hears nothing."""
        monkeypatch.setattr(
            cli_doctor.KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: type("C", (), {"agent": type("A", (), {"acp_backend": ""})()})()
            ),
        )
        monkeypatch.setattr(cli_doctor, "installed_kiro_cli_version", lambda: None)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        assert "auto-approve:" not in capsys.readouterr().out
        assert issues == []

    @pytest.mark.parametrize("kas_bundle", [False, True])
    def test_a_kiro_cli_pick_kept_on_kiro_cli_gets_no_kas_block(
        self, monkeypatch, capsys, kas_bundle
    ):
        """A Kiro CLI pick that loads as Kiro CLI runs no KAS, so no KAS rows print,
        whatever a saved ``agent.kas_bundle`` says."""
        self._patch_cfg(monkeypatch, "", kas_bundle)
        issues: list[str] = []
        cli_doctor._doctor_kas(issues)
        assert "KAS backend" not in capsys.readouterr().out
        assert issues == []
