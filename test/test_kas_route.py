"""Choosing KAS runs Kiro Crew's own engine when kiro-cli's relay cannot run.

Pins the route rule in ``acp/kas_route.py`` and the harness's use of it: the
automatic switch to the bundle route (no kiro-cli, or a kiro-cli with no sign-in
Crew's sign-in cannot stand in for), the stored Kiro CLI pick that never leaves
kiro-cli, the switch being logged and published, and the gateway's one-at-a-time
engine install with its sandbox refusal and retry text. The decision is the
``docs/decisions/`` entry "Choosing KAS runs Kiro Crew's own engine and sign-in".
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import lts_sign_in
from kiro_crew.acp import kas_bundle, kas_engine_install, kas_route
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import KAS_BUNDLE_SPAWN_LABEL, KasHarness
from kiro_crew.acp.kas_transport import build_kas_argv, build_kas_bundle_argv
from kiro_crew.acp.kiro_cli_missing import AcpKiroCliMissing
from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.kiro_cli import find_kiro_cli_candidates
from kiro_crew.testing.links import make_dir_link

#: The real rule-2 predicate, read at import: the conftest floor replaces the
#: module attribute for every test, so a test of the rule itself calls this.
_REAL_SWITCH_ALLOWED = kas_route.automatic_switch_allowed


def _ctx(
    tmp_path: Path, environ: dict[str, str] | None = None, *, harness_pin: str = ""
) -> SpawnContext:
    return SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=None,
        environ=environ or {},
        home=tmp_path,
        harness_pin=harness_pin,
    )


def _executable_file(path: Path) -> Path:
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _installed(tmp_path: Path) -> kas_bundle.InstalledKasBundle:
    return kas_bundle.InstalledKasBundle(
        version=kas_bundle.KAS_PIN_VERSION,
        node_version="22.23.3",
        root=tmp_path,
        node_bin=tmp_path / "node" / "bin" / "node",
        acp_server=tmp_path / "bundle" / "acp-server.js",
    )


@pytest.fixture
def switch_open(monkeypatch):
    """Open the automatic switch the conftest floor keeps closed."""
    monkeypatch.setattr(kas_route, "automatic_switch_allowed", lambda pin="": True)


# ── the rule ───────────────────────────────────────────────────────────────────


class TestRelayUnusableReason:
    def test_no_kiro_cli_is_the_bundle_route(self, tmp_path):
        reason = kas_route.relay_unusable_reason(
            kiro_bin=None,
            environ={},
            home=tmp_path,
            vault_identity=True,
            crew_entry_skips_launcher=True,
        )
        assert reason == kas_route.REASON_NO_KIRO_CLI

    def test_a_vault_identity_through_kiro_cli_chat_keeps_the_relay(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            kas_route,
            "kiro_cli_signed_out",
            lambda **k: pytest.fail("kiro-cli's own sign-in is irrelevant here"),
        )
        reason = kas_route.relay_unusable_reason(
            kiro_bin="/opt/kiro/kiro-cli",
            environ={},
            home=tmp_path,
            vault_identity=True,
            crew_entry_skips_launcher=True,
        )
        assert reason == ""

    @pytest.mark.parametrize(
        ("vault_identity", "skips"),
        [(False, True), (False, False), (True, False)],
        ids=["no-vault", "no-vault-launcher", "vault-but-launcher"],
    )
    def test_a_proven_signed_out_kiro_cli_is_the_bundle_route(
        self, tmp_path, monkeypatch, vault_identity, skips
    ):
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        reason = kas_route.relay_unusable_reason(
            kiro_bin="/opt/kiro/kiro-cli",
            environ={},
            home=tmp_path,
            vault_identity=vault_identity,
            crew_entry_skips_launcher=skips,
        )
        assert reason == kas_route.REASON_KIRO_CLI_SIGNED_OUT

    def test_an_operator_kiro_bin_is_never_second_guessed(self, tmp_path, monkeypatch):
        """``KIROCREW_KIRO_BIN`` names a binary that may sign in some other way (a
        wrapper, the E2E fake backend), so an empty kiro-cli store moves nothing."""
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        reason = kas_route.relay_unusable_reason(
            kiro_bin="/opt/fake/acp-backend",
            environ={"KIROCREW_KIRO_BIN": "/opt/fake/acp-backend"},
            home=tmp_path,
            vault_identity=False,
            crew_entry_skips_launcher=False,
        )
        assert reason == ""

    def test_a_windows_override_through_a_short_name_is_still_the_operators(
        self, tmp_path, monkeypatch
    ):
        """Windows hands every candidate through ``realpath``, so an override set
        under an 8.3 short name (``C:\\Users\\RUNNER~1\\...`` on a GitHub-hosted
        runner) resolves spelled long. A directory link stands in for the short name;
        it is not named ``RUNNER~1`` because NTFS may already give ``runneradmin``
        that very alias."""
        long_dir = tmp_path / "runneradmin"
        long_dir.mkdir()
        (long_dir / "fake-acp-backend.cmd").write_text("@echo off\n")
        make_dir_link(tmp_path / "short-alias", long_dir)
        override = str(tmp_path / "short-alias" / "fake-acp-backend.cmd")
        environ = {"KIROCREW_KIRO_BIN": override, "PATH": ""}
        resolved = find_kiro_cli_candidates("win32", tmp_path, environ)[0]
        assert resolved != override, "the resolver no longer canonicalises on Windows"

        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        monkeypatch.setattr(kas_route.sys, "platform", "win32")
        assert kas_route.is_operator_override(resolved, environ) is True
        reason = kas_route.relay_unusable_reason(
            kiro_bin=resolved,
            environ=environ,
            home=tmp_path,
            vault_identity=False,
            crew_entry_skips_launcher=False,
        )
        assert reason == ""

    def test_on_posix_another_path_to_the_same_file_is_not_the_override(
        self, tmp_path, monkeypatch
    ):
        """POSIX keeps the operator's spelling, so only that path is theirs."""
        real_dir = tmp_path / "install"
        real_dir.mkdir()
        target = real_dir / "kiro-cli"
        target.write_text("#!/bin/sh\n")
        make_dir_link(tmp_path / "named", real_dir)
        link = tmp_path / "named" / "kiro-cli"
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        environ = {"KIROCREW_KIRO_BIN": str(link)}
        assert kas_route.is_operator_override(str(link), environ) is True
        assert kas_route.is_operator_override(str(target), environ) is False

    def test_an_unproven_sign_out_keeps_the_relay(self, tmp_path, monkeypatch):
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: False)
        reason = kas_route.relay_unusable_reason(
            kiro_bin="/opt/kiro/kiro-cli",
            environ={},
            home=tmp_path,
            vault_identity=False,
            crew_entry_skips_launcher=False,
        )
        assert reason == ""


class TestKiroCliSignedOut:
    def test_an_api_key_is_a_kiro_cli_sign_in(self, tmp_path):
        assert kas_route.kiro_cli_signed_out(environ={"KIRO_API_KEY": "k"}, home=tmp_path) is False

    @pytest.mark.parametrize(
        ("fingerprint", "definitive", "expected"),
        [("", True, True), ("", False, False), ("abc", True, False)],
        ids=["proven-empty", "unreadable", "signed-in"],
    )
    def test_only_a_definitive_empty_store_is_signed_out(
        self, tmp_path, monkeypatch, fingerprint, definitive, expected
    ):
        def fake_fingerprint(path, *, definitive=None):
            definitive.append(definitive_value)
            return fingerprint

        definitive_value = definitive
        monkeypatch.setattr(
            "kiro_crew.config.loader.read_env_file_credential", lambda *a, **k: None
        )
        monkeypatch.setattr("kiro_crew.kiro_prerequisite.identity_fingerprint", fake_fingerprint)
        assert kas_route.kiro_cli_signed_out(environ={}, home=tmp_path) is expected

    def test_a_relocated_store_proves_nothing(self, tmp_path, monkeypatch):
        """The fixed anchor is not the store a relocated kiro-cli signs in to."""
        monkeypatch.setattr(
            "kiro_crew.config.loader.read_env_file_credential", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_prerequisite.identity_store_is_relocated", lambda *a: True
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_prerequisite.identity_fingerprint",
            lambda *a, **k: pytest.fail("read the fixed anchor of a relocated store"),
        )
        assert kas_route.kiro_cli_signed_out(environ={}, home=tmp_path) is False

    def test_a_failed_read_proves_nothing(self, tmp_path, monkeypatch):
        def boom(*a, **k):
            raise OSError("store unreadable")

        monkeypatch.setattr(
            "kiro_crew.config.loader.read_env_file_credential", lambda *a, **k: None
        )
        monkeypatch.setattr("kiro_crew.kiro_prerequisite.identity_fingerprint", boom)
        assert kas_route.kiro_cli_signed_out(environ={}, home=tmp_path) is False


class TestRuleTwoReadsTheSessionsPin:
    """Rule 2 reads the session's own Bot pin when it has one, else the
    installation's ``agent.acp_backend``."""

    def test_no_pin_follows_the_stored_global_pick(self, monkeypatch):
        monkeypatch.setattr(kas_route, "_stored_as_kiro_pick", lambda: True)
        assert _REAL_SWITCH_ALLOWED() is False
        monkeypatch.setattr(kas_route, "_stored_as_kiro_pick", lambda: False)
        assert _REAL_SWITCH_ALLOWED() is True

    def test_the_route_resolver_judges_the_pin_it_is_given(self, tmp_path, monkeypatch):
        monkeypatch.setattr(kas_route, "automatic_switch_allowed", _REAL_SWITCH_ALLOWED)
        monkeypatch.setattr(kas_route, "_stored_as_kiro_pick", lambda: False)
        assert kas_route.resolve_kas_route(environ={}, home=tmp_path, pin="kiro") == kas_route.RELAY

    @pytest.mark.asyncio
    async def test_a_kiro_cli_pin_stays_on_kiro_cli_under_a_global_kas(self, tmp_path, monkeypatch):
        monkeypatch.setattr(kas_route, "automatic_switch_allowed", _REAL_SWITCH_ALLOWED)
        monkeypatch.setattr(kas_route, "_stored_as_kiro_pick", lambda: False)
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(
                kas_bundle,
                "installed_bundle",
                side_effect=AssertionError("a Kiro CLI pin never takes the bundle"),
            ),
        ):
            with pytest.raises(AcpKiroCliMissing):
                await KasHarness().resolve_spawn(_ctx(tmp_path, harness_pin="kiro"))

    @pytest.mark.asyncio
    async def test_a_kas_pin_takes_crews_engine_under_a_global_kiro_cli_pick(
        self, tmp_path, monkeypatch
    ):
        installed = _installed(tmp_path)
        monkeypatch.setattr(kas_route, "automatic_switch_allowed", _REAL_SWITCH_ALLOWED)
        monkeypatch.setattr(kas_route, "_stored_as_kiro_pick", lambda: True)
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path, harness_pin="kas"))
        assert plan.argv[0] == str(installed.node_bin)


class TestCrewEntrySkipsLauncher:
    def test_the_bundled_chat_entry_already_skips_the_launcher(self, monkeypatch):
        """The desktop runs ``kiro-cli-chat`` itself, which has no sibling to swap
        in; a vault sign-in still reaches the engine through it."""
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: pytest.fail("no swap needed")
        )
        assert kas_route.crew_entry_skips_launcher("/app/kiro-cli/kiro-cli-chat", {}) is True

    def test_a_launcher_without_a_sibling_does_not(self, monkeypatch):
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.kiro_cli.resolved_kiro_cli_version", lambda b: (2, 35, 2))
        assert kas_route.crew_entry_skips_launcher("/opt/kiro/kiro-cli", {}) is False

    def test_a_launcher_with_a_sibling_skips_it_without_a_version_probe(self, monkeypatch):
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: "/opt/kiro/kiro-cli-chat"
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.resolved_kiro_cli_version",
            lambda b: pytest.fail("the sibling already answers"),
        )
        assert kas_route.crew_entry_skips_launcher("/opt/kiro/kiro-cli", {}) is True

    @pytest.mark.parametrize(
        ("version", "expected"),
        [((3, 0, 0), True), ((3, 1, 4), True), (None, False)],
        ids=["3.0.0", "3.1.4", "unknown"],
    )
    def test_a_standalone_kiro_cli_is_the_chat_binary_itself(self, monkeypatch, version, expected):
        """From 3.0.0 ``kiro-cli`` has no launcher in front of it; an unread version
        keeps today's answer."""
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.kiro_cli.resolved_kiro_cli_version", lambda b: version)
        assert kas_route.crew_entry_skips_launcher("/opt/kiro/kiro-cli", {}) is expected

    def test_a_path_only_kiro_cli_is_read_inside_the_sandbox_not_by_the_pins_probe(
        self, monkeypatch
    ):
        """A ``kiro-cli`` that is not the pin can be a file the agent planted in a
        ``PATH`` directory, so its version comes only from the sandboxed probe."""
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.kiro_cli.pin_kiro_cli", lambda: (None, True))
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.kiro_cli_version_at",
            lambda b: pytest.fail("the pin's own read never runs a PATH-only file"),
        )
        seen: list[str] = []

        def _sandboxed(binary: str) -> tuple[int, int, int]:
            seen.append(binary)
            return (3, 0, 0)

        monkeypatch.setattr("kiro_crew.kiro_cli_path_probe.version_if_known", _sandboxed)
        venv_bin = "/work/.venv/bin/kiro-cli"
        assert kas_route.crew_entry_skips_launcher(venv_bin, {}) is True
        assert seen == [venv_bin]

    def test_the_pinned_kiro_cli_keeps_the_pins_own_read(self, tmp_path, monkeypatch):
        pinned = _executable_file(tmp_path / "kiro-cli")
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.kiro_cli.pin_kiro_cli", lambda: (str(pinned), False))
        monkeypatch.setattr("kiro_crew.kiro_cli.kiro_cli_version_at", lambda b: (3, 0, 0))
        monkeypatch.setattr(
            "kiro_crew.kiro_cli_path_probe.version_if_known",
            lambda b: pytest.fail("the pin is read by its own probe"),
        )
        assert kas_route.crew_entry_skips_launcher(str(pinned), {}) is True

    def test_a_wrapper_with_another_name_is_never_probed(self, monkeypatch):
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.resolved_kiro_cli_version",
            lambda b: pytest.fail("only kiro-cli is read for its version"),
        )
        assert kas_route.crew_entry_skips_launcher("/opt/kiro/my-kiro", {}) is False


class TestResolveCrewAuth:
    """``resolve_kas_route`` marks the relay ``crew_auth`` only where Crew's sign-in alone starts it."""

    @pytest.fixture
    def host(self, monkeypatch):
        """A kiro-cli at /opt/kiro, the vault and its chat sibling set per test."""
        state = {"bin": "/opt/kiro/kiro-cli", "vault": True, "sibling": True, "signed_out": False}
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", lambda **k: state["bin"])
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.vault_holds_identity", lambda *a, **k: state["vault"]
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.chat_sibling",
            lambda *a, **k: "/opt/kiro/kiro-cli-chat" if state["sibling"] else None,
        )
        monkeypatch.setattr("kiro_crew.kiro_cli.resolved_kiro_cli_version", lambda b: (2, 35, 2))
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: state["signed_out"])
        monkeypatch.setattr(kas_route, "sharing_preview_selects_bundle", lambda **k: False)
        monkeypatch.setattr(
            kas_route,
            "automatic_switch_allowed",
            lambda pin="": pin != kas_route.STORED_BACKEND_KIRO,
        )
        return state

    def test_a_vault_spawn_through_kiro_cli_chat_is_crew_auth(self, tmp_path, host):
        route = kas_route.resolve_kas_route(environ={}, home=tmp_path)
        assert route == kas_route.KasRoute(bundle=False, crew_auth=True)
        assert route.name == "relay" and route.as_dict()["reason"] == ""

    @pytest.mark.parametrize(
        ("change", "environ", "pin"),
        [
            ({"sibling": False}, {}, ""),
            ({"vault": False}, {}, ""),
            ({}, {"KIROCREW_KIRO_BIN": "/opt/kiro/kiro-cli"}, ""),
            ({}, {}, "kiro"),
        ],
        ids=["launcher", "no-vault", "operator-override", "kiro-cli-pin"],
    )
    def test_every_other_relay_is_not(self, tmp_path, host, change, environ, pin):
        host.update(change)
        assert kas_route.resolve_kas_route(environ=environ, home=tmp_path, pin=pin) == (
            kas_route.RELAY
        )


class TestCrewSignInStartsSpawn:
    @pytest.fixture
    def vault(self, monkeypatch):
        selection = lts_sign_in.Selection(lts_sign_in.Source.VAULT, "arn")
        monkeypatch.setattr(lts_sign_in, "resolve", lambda **k: selection)

    @pytest.mark.parametrize("sibling", [True, False], ids=["kiro-cli-chat", "launcher"])
    def test_on_the_relay_only_the_chat_entry_starts_on_crew_sign_in_alone(
        self, tmp_path, monkeypatch, vault, sibling
    ):
        """The launcher checks kiro-cli's own sign-in before it starts the relay."""
        monkeypatch.setattr(kas_route, "resolve_kas_route", lambda **k: kas_route.RELAY)
        monkeypatch.setattr(
            "kiro_crew.acp.client._resolve_kiro_bin", lambda **k: "/opt/kiro/kiro-cli"
        )
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.chat_sibling",
            lambda *a, **k: "/opt/kiro/kiro-cli-chat" if sibling else None,
        )
        assert kas_route.crew_sign_in_starts_spawn(environ={}, home=tmp_path) is sibling

    def test_the_bundle_route_starts_on_crew_sign_in_alone(self, tmp_path, monkeypatch, vault):
        bundle = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_NO_KIRO_CLI)
        monkeypatch.setattr(kas_route, "resolve_kas_route", lambda **k: bundle)
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", lambda **k: None)
        assert kas_route.crew_sign_in_starts_spawn(environ={}, home=tmp_path) is True

    def test_no_usable_crew_sign_in_does_not(self, tmp_path, monkeypatch):
        def _lapsed(**kwargs):
            raise lts_sign_in.SignInError(
                "signed out",
                lts_sign_in.CAUSE_SIGN_IN_UNUSABLE,
                lts_sign_in.Source.VAULT,
            )

        monkeypatch.setattr(lts_sign_in, "resolve", _lapsed)
        monkeypatch.setattr(
            kas_route, "resolve_kas_route", lambda **k: pytest.fail("route read without a sign-in")
        )
        assert kas_route.crew_sign_in_starts_spawn(environ={}, home=tmp_path) is False


class TestBundleRouteLacksSignIn:
    """The gateway's answer to "would a new chat fail for lack of Crew's sign-in"."""

    @staticmethod
    def _signed_out(**kwargs):
        raise lts_sign_in.SignInError(
            "signed out", lts_sign_in.CAUSE_SIGN_IN_UNUSABLE, lts_sign_in.Source.VAULT
        )

    def test_a_usable_crew_sign_in_never_asks(self, tmp_path, monkeypatch):
        selection = lts_sign_in.Selection(lts_sign_in.Source.VAULT, "arn")
        monkeypatch.setattr(lts_sign_in, "resolve", lambda **k: selection)
        monkeypatch.setattr(
            kas_route, "resolve_kas_route", lambda **k: pytest.fail("route read while signed in")
        )
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path) is False

    @pytest.mark.parametrize(
        ("route", "expected"),
        [
            (kas_route.KasRoute(bundle=True, reason=kas_route.REASON_NO_KIRO_CLI), True),
            (kas_route.RELAY, False),
        ],
        ids=["bundle", "relay"],
    )
    def test_signed_out_it_follows_the_route(self, tmp_path, monkeypatch, route, expected):
        """On the relay kiro-cli's own sign-in can still start the chat."""
        monkeypatch.setattr(lts_sign_in, "resolve", self._signed_out)
        monkeypatch.setattr(kas_route, "resolve_kas_route", lambda **k: route)
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path) is expected

    @pytest.mark.parametrize(
        ("key_signs_in", "expected"),
        [(True, False), (False, True)],
        ids=["key-signs-in", "key-not-used"],
    )
    def test_a_key_the_engine_signs_in_with_never_asks(
        self, tmp_path, monkeypatch, key_signs_in, expected
    ):
        """``agent.kas_api_key_sign_in``: the engine starts on ``KIRO_API_KEY``, so
        neither the chat nor a Bot is asked to sign in. The dashboard asks on a
        timer, so the check is told not to log at WARNING."""
        asked: list[tuple[dict[str, str], bool]] = []
        monkeypatch.setattr(lts_sign_in, "resolve", self._signed_out)
        route = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_CONFIGURED)
        monkeypatch.setattr(kas_route, "resolve_kas_route", lambda **k: route)
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_sign_in_applies",
            lambda environ, *, warn=True: asked.append((dict(environ), warn)) or key_signs_in,
        )
        environ = {"KIRO_API_KEY": "fake-key-for-tests-only"}
        assert kas_route.bundle_route_lacks_sign_in(environ=environ, home=tmp_path) is expected
        assert asked == [(environ, False)]

    @pytest.mark.parametrize("pin", ["", "kas"])
    def test_a_bot_pin_is_judged_as_its_start_judges_it(self, tmp_path, monkeypatch, pin):
        """Rule 2 routes a Bot's start by its own pin, so the same pin is asked."""
        asked: list[str] = []
        monkeypatch.setattr(lts_sign_in, "resolve", self._signed_out)
        monkeypatch.setattr(
            kas_route, "resolve_kas_route", lambda **k: asked.append(k["pin"]) or kas_route.RELAY
        )
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path, pin=pin) is False
        assert asked == [pin]

    def test_an_unreadable_store_answers_false(self, tmp_path, monkeypatch):
        def _broken(**kwargs):
            raise OSError("store unreadable")

        monkeypatch.setattr(lts_sign_in, "resolve", _broken)
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path) is False

    def test_machine_mode_never_asks(self, tmp_path, monkeypatch):
        """In KAS machine mode the host's token file is the engine's sign-in."""
        monkeypatch.setattr(
            "kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: object()
        )
        monkeypatch.setattr(lts_sign_in, "resolve", lambda **k: pytest.fail("vault read"))
        monkeypatch.setattr(
            kas_route, "resolve_kas_route", lambda **k: pytest.fail("route read in machine mode")
        )
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path) is False


class TestCrewSignInLapsed:
    """Whether the stored Kiro Crew sign-in a KAS spawn takes has lapsed."""

    @pytest.mark.parametrize(
        ("machine", "stored", "workload", "vault", "expected"),
        [
            (False, True, False, "lapsed", True),
            (False, False, False, "lapsed", False),
            (False, True, False, "usable", False),
            (True, True, False, "lapsed", False),
            (False, True, True, "lapsed", False),
            (False, True, False, "unreadable", True),
        ],
        ids=[
            "lapsed",
            "nothing-stored",
            "usable",
            "machine-mode",
            "workload-identity",
            "unreadable",
        ],
    )
    def test_only_a_stored_sign_in_the_spawn_takes_can_lapse(
        self, monkeypatch, machine, stored, workload, vault, expected
    ):
        def _resolve(**kwargs):
            if vault == "usable":
                return lts_sign_in.Selection(lts_sign_in.Source.VAULT, "arn")
            raise lts_sign_in.SignInError(
                "could not be read" if vault == "unreadable" else "expired",
                lts_sign_in.CAUSE_SIGN_IN_UNUSABLE,
                lts_sign_in.Source.VAULT,
            )

        monkeypatch.setattr(
            "kiro_crew.agent_sdk.kas_machine.configured_machine_auth",
            lambda: object() if machine else None,
        )
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda **k: stored)
        monkeypatch.setattr("kiro_crew.workload_identity.active", lambda env=None: workload)
        monkeypatch.setattr(lts_sign_in, "resolve", _resolve)
        assert kas_route.crew_sign_in_lapsed() is expected

    @pytest.mark.parametrize("bundle", [True, False], ids=["bundle", "relay"])
    def test_a_key_put_first_on_the_bundle_takes_no_stored_sign_in(self, monkeypatch, bundle):
        monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda **k: True)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda *a, **k: True)
        monkeypatch.setattr(
            kas_route, "resolve_kas_route", lambda **k: kas_route.KasRoute(bundle=bundle)
        )

        def _lapsed(**kwargs):
            raise lts_sign_in.SignInError(
                "expired", lts_sign_in.CAUSE_SIGN_IN_UNUSABLE, lts_sign_in.Source.VAULT
            )

        monkeypatch.setattr(lts_sign_in, "resolve", _lapsed)
        assert kas_route.crew_sign_in_lapsed() is (not bundle)

    @pytest.mark.parametrize(
        "pins,needs_sign_in", [({""}, False), ({"kiro"}, True), ({"", "kiro"}, True)]
    )
    def test_a_relay_bots_lapsed_sign_in_is_not_hidden_by_the_default_key(
        self, monkeypatch, pins, needs_sign_in
    ):
        from kiro_crew.dashboard.handlers.acp_backend_status import _crewmate_harness

        monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda **k: True)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda *a, **k: True)
        monkeypatch.setattr(kas_route, "_crew_holds_usable_sign_in", lambda: False)
        monkeypatch.setattr(
            kas_route,
            "resolve_kas_route",
            lambda *, pin="", **k: kas_route.KasRoute(bundle=not pin),
        )
        monkeypatch.setattr(
            "kiro_crew.crewmate_harness.inherited_harness_source",
            lambda config: SimpleNamespace(as_dict=lambda: {}),
        )
        monkeypatch.setattr("kiro_crew.crewmate_harness.bots_kept_on_kas", lambda config: [])
        monkeypatch.setattr("kiro_crew.crewmate_harness.kas_bot_route_pins", lambda config: pins)
        assert kas_route.crew_sign_in_lapsed() is False
        readout = _crewmate_harness()
        assert readout is not None
        assert readout["bots_need_sign_in"] is needs_sign_in


class TestRouteText:
    def test_the_automatic_route_says_why(self):
        route = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_KIRO_CLI_SIGNED_OUT)
        assert route.automatic is True
        assert route.describe() == (
            "KAS runs on Kiro Crew's own engine because kiro-cli is not signed in"
        )

    def test_the_configured_route_is_not_automatic(self):
        route = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_CONFIGURED)
        assert route.automatic is False
        assert "agent.kas_bundle is on" in route.describe()

    def test_the_sharing_preview_route_is_automatic(self):
        """The preview picks the bundle with agent.kas_bundle off: not the setting."""
        route = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_SHARING_PREVIEW)
        assert route.automatic is True
        assert route.as_dict()["automatic"] is True
        assert route.describe() == (
            "KAS runs on Kiro Crew's own engine because the ACP runtime sharing preview is on"
        )

    def test_the_relay(self):
        assert kas_route.RELAY.name == "relay"
        assert kas_route.RELAY.describe() == "KAS runs through kiro-cli's relay"


class TestTheSwitchIsLogged:
    def test_each_change_of_route_is_logged_once(self, caplog):
        auto = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_NO_KIRO_CLI)
        with caplog.at_level(logging.INFO, logger=kas_route.__name__):
            kas_route.note_spawn_route(auto)
            kas_route.note_spawn_route(auto)
            kas_route.note_spawn_route(kas_route.RELAY)
        records = [r for r in caplog.records if r.name == kas_route.__name__]
        assert [r.levelno for r in records] == [logging.WARNING, logging.INFO]
        assert "kiro-cli is not installed" in records[0].getMessage()
        assert kas_route.last_spawn_route() == kas_route.RELAY


# ── the harness ────────────────────────────────────────────────────────────────


async def _no_bin(*, environ=None, home=None):
    return None


async def _a_bin(*, environ=None, home=None):
    return "/opt/kiro/kiro-cli"


class TestHarnessRoute:
    @pytest.mark.asyncio
    async def test_no_kiro_cli_spawns_crews_own_engine(self, tmp_path, switch_open):
        installed = _installed(tmp_path)
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert plan.argv == build_kas_bundle_argv(
            str(installed.node_bin), str(installed.acp_server), environ={}
        )
        assert plan.host_auth is True
        assert plan.engine_is_child is False
        assert plan.spawn_label == KAS_BUNDLE_SPAWN_LABEL
        assert kas_route.last_spawn_route() == kas_route.KasRoute(
            bundle=True, reason=kas_route.REASON_NO_KIRO_CLI
        )

    @pytest.mark.asyncio
    async def test_a_runtime_keeps_its_own_route_after_another_chat_spawns(
        self, tmp_path, switch_open
    ):
        """The route a runtime's sign-in message names is the one ITS spawn
        took, not the process-wide last spawn, which a second chat moves."""
        from kiro_crew.acp.runtime_class import AcpRuntime

        installed = _installed(tmp_path)
        harness = KasHarness()
        runtime = object.__new__(AcpRuntime)
        # Before any spawn, and before the runtime resolved a harness: no route.
        assert runtime.kas_spawn_route is None
        runtime._harness_resolved = harness
        assert runtime.kas_spawn_route is None
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
        ):
            await harness.resolve_spawn(_ctx(tmp_path))
        own = kas_route.KasRoute(bundle=True, reason=kas_route.REASON_NO_KIRO_CLI)
        # Another chat's engine spawns on the relay after this one.
        kas_route.note_spawn_route(kas_route.RELAY)
        assert kas_route.last_spawn_route() == kas_route.RELAY
        assert harness.spawn_route == own
        assert runtime.kas_spawn_route == own

    @pytest.mark.asyncio
    async def test_a_signed_out_launcher_with_a_vault_sign_in_spawns_crews_own_engine(
        self, tmp_path, switch_open, monkeypatch
    ):
        """The toolbox layout: kiro-cli with no ``kiro-cli-chat`` beside it, signed out,
        and the user signed in through Kiro Crew. The launcher would refuse."""
        installed = _installed(tmp_path)
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        monkeypatch.setattr(kas_route, "crew_entry_skips_launcher", lambda *a: False)
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _a_bin),
            patch("kiro_crew.acp.harness.kas.vault_holds_identity_off_loop", return_value=True),
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert plan.argv[0] == str(installed.node_bin)
        assert kas_route.last_spawn_route().reason == kas_route.REASON_KIRO_CLI_SIGNED_OUT

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("version", "sibling", "relay_entry"),
        [
            ((3, 0, 0), None, "/opt/kiro/kiro-cli"),
            ((2, 35, 2), "/opt/kiro/kiro-cli-chat", "/opt/kiro/kiro-cli-chat"),
            ((2, 35, 2), None, None),
        ],
        ids=["3.x-standalone", "2.x-with-sibling", "2.x-launcher-alone"],
    )
    async def test_a_signed_out_kiro_cli_keeps_the_relay_where_crews_sign_in_reaches_it(
        self, tmp_path, switch_open, monkeypatch, version, sibling, relay_entry
    ):
        """kiro-cli signed out, the user signed in through Kiro Crew. From 3.0.0
        ``kiro-cli`` is the chat binary itself, so the relay asks Crew for the
        credential as a ``kiro-cli-chat`` sibling does on 2.x; a 2.x launcher with no
        sibling would refuse, so that host takes Crew's own engine."""
        installed = _installed(tmp_path)
        monkeypatch.setattr(kas_route.sys, "platform", "linux")
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        monkeypatch.setattr("kiro_crew.kiro_cli.chat_sibling", lambda *a, **k: sibling)
        monkeypatch.setattr("kiro_crew.acp.harness.kas.chat_sibling", lambda *a, **k: sibling)
        monkeypatch.setattr("kiro_crew.kiro_cli.resolved_kiro_cli_version", lambda b: version)
        monkeypatch.setattr(
            "kiro_crew.acp.harness.kas.resolved_kiro_cli_version", lambda b: version
        )
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _a_bin),
            patch("kiro_crew.acp.harness.kas.vault_holds_identity_off_loop", return_value=True),
            patch("kiro_crew.acp.harness.kas.installed_kiro_cli_version", return_value=version),
            patch("kiro_crew.acp.harness.kas._kiro_cli_sandbox_owns_relay", return_value=False),
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        if relay_entry is None:
            assert plan.argv[0] == str(installed.node_bin)
            assert kas_route.last_spawn_route().reason == kas_route.REASON_KIRO_CLI_SIGNED_OUT
        else:
            assert plan.argv == build_kas_argv(relay_entry, host_auth=True, client_flag=True)
            assert kas_route.last_spawn_route() == kas_route.RELAY
        # The predictor agrees: a Crew-owned relay is ``crew_auth``, the launcher is the bundle.
        monkeypatch.setattr(
            "kiro_crew.acp.client._resolve_kiro_bin", lambda **k: "/opt/kiro/kiro-cli"
        )
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda *a, **k: True)
        predicted = kas_route.resolve_kas_route(environ={}, home=tmp_path)
        assert predicted.bundle is (relay_entry is None)
        assert predicted.crew_auth is (relay_entry is not None)

    @pytest.mark.asyncio
    async def test_a_working_kiro_cli_keeps_the_relay(self, tmp_path, switch_open, monkeypatch):
        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: False)
        monkeypatch.setattr(kas_route, "crew_entry_skips_launcher", lambda *a: False)
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _a_bin),
            patch("kiro_crew.acp.harness.kas.vault_holds_identity_off_loop", return_value=False),
            patch("kiro_crew.acp.harness.kas.installed_kiro_cli_version", return_value=None),
            patch.object(
                kas_bundle,
                "installed_bundle",
                side_effect=AssertionError("the bundle is not consulted on the relay"),
            ),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert plan.argv == build_kas_argv("/opt/kiro/kiro-cli")
        assert plan.engine_is_child is True
        assert kas_route.last_spawn_route() == kas_route.RELAY

    @pytest.mark.asyncio
    async def test_a_stored_kiro_cli_pick_never_leaves_kiro_cli(self, tmp_path, monkeypatch):
        """Rule 2: a Kiro CLI pick runs on KAS only because kiro-cli offers v3, so a
        missing kiro-cli stays kiro-cli's own error, not a download."""
        monkeypatch.setattr(kas_route, "_stored_as_kiro_pick", lambda: True)
        monkeypatch.setattr(kas_route, "automatic_switch_allowed", _REAL_SWITCH_ALLOWED)
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(
                kas_bundle,
                "installed_bundle",
                side_effect=AssertionError("a Kiro CLI pick never takes the bundle"),
            ),
        ):
            with pytest.raises(AcpKiroCliMissing):
                await KasHarness().resolve_spawn(_ctx(tmp_path))

    @pytest.mark.asyncio
    async def test_an_operator_launcher_names_kiro_cli_login(
        self, tmp_path, switch_open, monkeypatch
    ):
        """``KIROCREW_KIRO_BIN`` keeps the relay through the launcher, which only
        kiro-cli's own sign-in starts, so the messages name ``kiro-cli login``."""
        from kiro_crew.agent_sdk import host_auth

        environ = {"KIROCREW_KIRO_BIN": "/opt/kiro/kiro-cli", "PATH": "/usr/bin"}
        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _a_bin),
            patch("kiro_crew.acp.harness.kas.vault_holds_identity_off_loop", return_value=False),
            patch("kiro_crew.acp.harness.kas.installed_kiro_cli_version", return_value=None),
        ):
            harness = KasHarness()
            plan = await harness.resolve_spawn(_ctx(tmp_path, environ))
        assert plan.argv[0] == "/opt/kiro/kiro-cli"
        assert kas_route.last_spawn_route().reason == kas_route.REASON_KIRO_CLI_LAUNCHER
        # The relay arm records the same route on the harness that spawned it.
        assert harness.spawn_route == kas_route.last_spawn_route()
        text = host_auth.signed_out_message("kas", {"PATH": "/usr/bin"}, "linux")
        assert "`kiro-cli login`" in text
        assert "Kiro sign-in" not in text

    @pytest.mark.asyncio
    async def test_an_automatic_route_installs_the_missing_engine(self, tmp_path, switch_open):
        installed = _installed(tmp_path)
        calls = []

        def fake_install(base_url, *, on_progress=None, root=None):
            calls.append(base_url)
            on_progress("KAS engine", 5, 10)
            return installed

        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=fake_install),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert len(calls) == 1
        assert plan.argv[0] == str(installed.node_bin)
        snapshot = kas_engine_install.install_snapshot()
        assert snapshot["running"] is False
        assert (snapshot["done"], snapshot["total"]) == (5, 10)
        assert snapshot["error"] == ""

    @pytest.mark.asyncio
    async def test_an_offline_install_names_the_route_and_the_retry(self, tmp_path, switch_open):
        def offline(*a, **k):
            raise kas_bundle.KasBundleError("could not fetch https://h.test: network unreachable")

        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_bin),
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=offline),
        ):
            with pytest.raises(AcpRuntimeError) as caught:
                await KasHarness().resolve_spawn(_ctx(tmp_path))
        text = str(caught.value)
        assert text.startswith(
            "KAS runs on Kiro Crew's own engine because kiro-cli is not installed."
        )
        assert "network unreachable" in text
        assert "`kirocrew kas install`" in text
        assert "kiro-cli login" not in text
        assert kas_engine_install.install_snapshot()["error"]

    @pytest.mark.asyncio
    async def test_a_host_that_cannot_run_the_engine_is_not_told_to_retry(
        self, tmp_path, switch_open, monkeypatch
    ):
        """Amazon Linux 2 with kiro-cli signed out: the bundle route is taken, and the
        host's glibc is below the engine's floor. No reconnect or retry changes that,
        so the refusal carries no retry advice and the retry layer reads it as final."""
        from kiro_crew.llm_helpers import acp_error_is_transient

        monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: True)
        monkeypatch.setattr(kas_route, "crew_entry_skips_launcher", lambda *a: False)

        def unsupported(*a, **k):
            raise kas_bundle.KasHostUnsupported(
                "this host's glibc (2.26) is older than KAS requires (glibc 2.28+). "
                "Nothing was installed."
            )

        with (
            patch("kiro_crew.acp.harness.kas._bundle_route_selected", return_value=False),
            patch("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _a_bin),
            patch("kiro_crew.acp.harness.kas.vault_holds_identity_off_loop", return_value=False),
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=unsupported),
        ):
            with pytest.raises(AcpRuntimeError) as caught:
                await KasHarness().resolve_spawn(_ctx(tmp_path))
        text = str(caught.value)
        assert text.startswith(
            "KAS runs on Kiro Crew's own engine because kiro-cli is not signed in."
        )
        assert "glibc (2.26)" in text
        error = kas_engine_install.install_snapshot()["error"]
        assert "glibc (2.26)" in error
        for shown in (text, error):
            assert "retry" not in shown.lower()
            assert "connect it first" not in shown
            assert "kirocrew kas install" not in shown
        # On the type, not read from the prose: a reworded cause cannot turn it retryable.
        assert getattr(caught.value, "transient", None) is False
        assert acp_error_is_transient(caught.value) is False


# ── the pin reaches the spawn ──────────────────────────────────────────────────


class _Stop(Exception):
    pass


class TestThePinReachesTheSpawn:
    """The pin rule 2 reads is the one the factory's selection used, carried by the
    provider into its runtimes (and a companion's, from the parent provider) to
    ``SpawnContext``."""

    def test_the_factory_carries_the_pin_its_selection_used(self, monkeypatch):
        """A Bot pinned ``"kiro"`` carries its pin to the runtime; ``spawn_run(backend="kas")``
        for it does not: the override chose the harness, so rule 2 reads the
        installation's pick, not the pin."""
        from kiro_crew.agent_sdk import backends
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

        member_id = "atlas-0123456789ab"
        key = f"dashboard:member-{member_id}"
        cfg = KiroCrewConfig()
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            member_id=member_id, kiro_agent="atlas", acp_backend="kiro"
        )
        monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"", "kas"}))
        monkeypatch.setattr("kiro_crew.providers.acp.AcpProvider", lambda **kwargs: kwargs)
        factory = cfg.create_provider_factory()
        assert factory(session_key=key, agent="atlas")["harness_pin"] == "kiro"
        assert factory(session_key=key, agent="atlas", backend_override="kas")["harness_pin"] == ""

    @pytest.mark.asyncio
    async def test_the_provider_builds_its_runtime_with_the_sessions_pin(self, monkeypatch):
        from kiro_crew.providers.acp import AcpProvider

        captured: dict = {}

        def runtime(**kwargs):
            captured.update(kwargs)
            raise _Stop

        monkeypatch.setattr("kiro_crew.providers.acp.AcpRuntime", runtime)
        with patch("kiro_crew.providers.acp.AcpClient"):
            provider = AcpProvider(acp_backend="kas", harness_pin="kas")
        provider._client = MagicMock(backend="kas", _session_key="k", _resume_session_id="")
        assert provider.harness_pin == "kas"
        with pytest.raises(_Stop):
            await provider._start_kiro_runtime_impl({}, {})
        assert captured["harness_pin"] == "kas"

    @pytest.mark.asyncio
    async def test_the_runtime_hands_its_pin_to_the_harness(self, monkeypatch):
        from kiro_crew.acp.runtime import AcpRuntime

        seen: list[SpawnContext] = []

        async def resolve_spawn(self, ctx):
            seen.append(ctx)
            raise _Stop

        monkeypatch.setattr(KasHarness, "resolve_spawn", resolve_spawn)
        with pytest.raises(_Stop):
            await AcpRuntime(acp_backend="kas", harness_pin="kiro")._resolve_spawn_plan()
        assert seen[0].harness_pin == "kiro"

    def test_a_companion_runtime_takes_its_parents_pin(self):
        from kiro_crew.session_allocation_parts import companions

        providers = {
            key: SimpleNamespace(
                client=SimpleNamespace(backend="kas"),
                tool_search_settings=None,
                work_scratch_dir=None,
                harness_pin=pin,
            )
            for key, pin in (("p", "kiro"), ("q", ""))
        }
        owner = SimpleNamespace(get_provider=providers.get)
        assert companions._collect_parent_runtime_kwargs(owner, "p")["harness_pin"] == "kiro"
        assert "harness_pin" not in companions._collect_parent_runtime_kwargs(owner, "q")


# ── the installer ──────────────────────────────────────────────────────────────


class TestEngineInstaller:
    def test_two_callers_share_one_install(self, tmp_path, monkeypatch):
        installed = _installed(tmp_path)
        state = {"present": None}
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_install(base_url, *, on_progress=None, root=None):
            calls.append(base_url)
            started.set()
            assert release.wait(5)
            state["present"] = installed
            return installed

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: state["present"])
        monkeypatch.setattr(kas_bundle, "install_pinned", fake_install)
        results = []

        def run(caller):
            results.append(
                kas_engine_install.install_pinned_engine("https://h.test", caller=caller)
            )

        first = threading.Thread(target=run, args=("spawn",))
        first.start()
        assert started.wait(5)
        assert kas_engine_install.install_snapshot()["running"] is True
        second = threading.Thread(target=run, args=("dashboard",))
        second.start()
        release.set()
        first.join(5)
        second.join(5)
        assert not first.is_alive() and not second.is_alive()
        assert calls == ["https://h.test"]
        assert results == [installed, installed]

    def test_inside_an_agent_sandbox_it_refuses_with_the_command(self, monkeypatch):
        from kiro_crew.sandbox_launch_mark import SANDBOX_MARKER

        monkeypatch.setenv(SANDBOX_MARKER, "1")
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
        monkeypatch.setattr(
            kas_bundle, "install_pinned", lambda *a, **k: pytest.fail("installed in a sandbox")
        )
        with pytest.raises(kas_bundle.KasBundleError, match="kirocrew kas install"):
            kas_engine_install.install_pinned_engine("https://h.test", caller="spawn")

    def test_an_overridden_version_is_never_swapped_for_the_pin(self, monkeypatch):
        """Only the release's pin installs unattended; a version picked with the
        override that is not on disk is refused with its own install command."""
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.99.0")
        monkeypatch.setattr(
            kas_bundle, "install_pinned", lambda *a, **k: pytest.fail("installed the pin instead")
        )
        with pytest.raises(kas_bundle.KasBundleError, match="--version 0.99.0 --unpinned"):
            kas_engine_install.install_pinned_engine("https://h.test", caller="spawn")

    def test_a_host_that_cannot_run_the_engine_keeps_its_type(self, monkeypatch):
        """The dashboard's Install and a spawn both see ``KasHostUnsupported``, not a
        transfer failure, with the cause and no offline or retry advice."""
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)

        def unsupported(*a, **k):
            raise kas_bundle.KasHostUnsupported(
                "KAS bundles are not published for this operating system (plan9)"
            )

        monkeypatch.setattr(kas_bundle, "install_pinned", unsupported)
        with pytest.raises(kas_bundle.KasHostUnsupported) as caught:
            kas_engine_install.install_pinned_engine("https://h.test", caller="dashboard")
        assert "(plan9)" in str(caught.value)
        assert "connect it first" not in str(caught.value)
        snapshot = kas_engine_install.install_snapshot()
        assert snapshot["running"] is False
        assert "(plan9)" in snapshot["error"]
        assert "retry" not in snapshot["error"].lower()

    def test_an_installed_engine_installs_nothing(self, tmp_path, monkeypatch):
        installed = _installed(tmp_path)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: installed)
        monkeypatch.setattr(
            kas_bundle, "install_pinned", lambda *a, **k: pytest.fail("reinstalled")
        )
        assert (
            kas_engine_install.install_pinned_engine("https://h.test", caller="spawn") == installed
        )


# ── the shared predicate ───────────────────────────────────────────────────────


class TestSharedPredicate:
    def test_the_automatic_route_is_the_bundle_route_for_every_reader(
        self, monkeypatch, switch_open
    ):
        """doctor, diagnostics and the install probe read one predicate, so they all
        see the switch."""
        from kiro_crew.agent_sdk import kas_bundle as facade

        agent = SimpleNamespace(acp_backend="kas", kas_bundle=False)
        monkeypatch.setattr(
            "kiro_crew.config.loader.KiroCrewConfig.load",
            classmethod(lambda cls: SimpleNamespace(agent=agent)),
        )
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", lambda **k: None)
        assert facade.kas_route() == kas_route.KasRoute(
            bundle=True, reason=kas_route.REASON_NO_KIRO_CLI
        )
        assert facade.kas_bundle_route() is True
        agent.acp_backend = "claude"
        assert facade.kas_bundle_route() is False
