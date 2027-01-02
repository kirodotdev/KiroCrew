"""Choosing KAS runs Kiro Crew's own engine, on Kiro Crew's own sign-in.

Pins what ``acp/kas_route.py`` still answers now that no KAS spawn runs kiro-cli's
relay: the kiro-cli store reader kept for the surfaces that describe kiro-cli
itself, whether a KAS spawn has a usable Crew sign-in to start on, the spawn's
route being logged and published, the harness's engine install with its refusal
text, the Bot pin's plumbing to the spawn, and the gateway's one-at-a-time engine
install with its sandbox refusal. The route itself (always ``OWN_ENGINE``) is
pinned in ``test_kas_own_engine_only.py``. The decision is the ``docs/decisions/``
entry "Kiro Crew runs only its own KAS engine and drops kiro-cli".
"""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import lts_sign_in
from kiro_crew.acp import kas_bundle, kas_engine_install, kas_engine_output, kas_route
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import KAS_BUNDLE_SPAWN_LABEL, KasHarness
from kiro_crew.acp.kas_key_preload import with_preload
from kiro_crew.acp.kas_transport import build_kas_bundle_argv
from kiro_crew.acp.session_handle import AcpRuntimeError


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


def _installed(tmp_path: Path) -> kas_bundle.InstalledKasBundle:
    return kas_bundle.InstalledKasBundle(
        version=kas_bundle.KAS_PIN_VERSION,
        node_version="22.23.3",
        root=tmp_path,
        node_bin=tmp_path / "node" / "bin" / "node",
        acp_server=tmp_path / "bundle" / "acp-server.js",
    )


def _engine_argv(installed: kas_bundle.InstalledKasBundle) -> list[str]:
    """The whole argv of a start of *installed*, its output preload included."""
    argv = build_kas_bundle_argv(str(installed.node_bin), str(installed.acp_server), environ={})
    return with_preload(argv, str(kas_engine_output.preload_path()))


async def _no_kiro_cli_lookup(*_args, **_kwargs):
    raise AssertionError("a KAS spawn must not look kiro-cli up")


# ── kiro-cli's own sign-in, for the surfaces that describe kiro-cli ───────────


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


# ── Crew's own sign-in, the only one a KAS spawn starts on ────────────────────


class TestCrewSignInStartsSpawn:
    def test_a_usable_crew_sign_in_starts_the_spawn(self, tmp_path, monkeypatch):
        selection = lts_sign_in.Selection(lts_sign_in.Source.VAULT, "arn")
        monkeypatch.setattr(lts_sign_in, "resolve", lambda **k: selection)
        assert kas_route.crew_sign_in_starts_spawn(environ={}, home=tmp_path) is True

    def test_no_usable_crew_sign_in_does_not(self, tmp_path, monkeypatch):
        def _lapsed(**kwargs):
            raise lts_sign_in.SignInError(
                "signed out",
                lts_sign_in.CAUSE_SIGN_IN_UNUSABLE,
                lts_sign_in.Source.VAULT,
            )

        monkeypatch.setattr(lts_sign_in, "resolve", _lapsed)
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
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path) is False

    def test_signed_out_it_asks_whatever_kiro_cli_holds(self, tmp_path, monkeypatch):
        """The engine runs no kiro-cli, so kiro-cli's own sign-in cannot start the chat."""
        monkeypatch.setattr(lts_sign_in, "resolve", self._signed_out)
        monkeypatch.setattr(
            kas_route, "kiro_cli_signed_out", lambda **k: pytest.fail("read kiro-cli's sign-in")
        )
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ, *, warn=True: False
        )
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path) is True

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
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_sign_in_applies",
            lambda environ, *, warn=True: asked.append((dict(environ), warn)) or key_signs_in,
        )
        environ = {"KIRO_API_KEY": "fake-key-for-tests-only"}
        assert kas_route.bundle_route_lacks_sign_in(environ=environ, home=tmp_path) is expected
        assert asked == [(environ, False)]

    @pytest.mark.parametrize("pin", ["", "kas", "kiro"])
    def test_a_bot_pin_changes_nothing(self, tmp_path, monkeypatch, pin):
        """Every KAS spawn takes Crew's sign-in, so a Bot's pin gets the same answer."""
        monkeypatch.setattr(lts_sign_in, "resolve", self._signed_out)
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ, *, warn=True: False
        )
        assert kas_route.bundle_route_lacks_sign_in(environ={}, home=tmp_path, pin=pin) is True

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

    def test_a_key_put_first_takes_no_stored_sign_in(self, monkeypatch):
        """Every KAS spawn runs Crew's own engine, so the key put first signs it in."""
        monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda **k: True)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda *a, **k: True)

        def _lapsed(**kwargs):
            raise lts_sign_in.SignInError(
                "expired", lts_sign_in.CAUSE_SIGN_IN_UNUSABLE, lts_sign_in.Source.VAULT
            )

        monkeypatch.setattr(lts_sign_in, "resolve", _lapsed)
        assert kas_route.crew_sign_in_lapsed() is False

    @pytest.mark.parametrize("pins", [{""}, {"kiro"}, {"", "kiro"}])
    def test_a_bot_pinned_to_kiro_runs_the_engine_on_the_key_too(self, monkeypatch, pins):
        """A Bot pin to the removed Kiro CLI harness runs Crew's own engine, so the key
        that signs the engine in covers it as well: no Bot needs a sign-in."""
        from kiro_crew.dashboard.handlers.acp_backend_status import _crewmate_harness

        monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
        monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda **k: True)
        monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda *a, **k: True)
        monkeypatch.setattr(kas_route, "_crew_holds_usable_sign_in", lambda: False)
        monkeypatch.setattr(
            "kiro_crew.crewmate_harness.inherited_harness_source",
            lambda config: SimpleNamespace(as_dict=lambda: {}),
        )
        monkeypatch.setattr("kiro_crew.crewmate_harness.bots_kept_on_kas", lambda config: [])
        monkeypatch.setattr("kiro_crew.crewmate_harness.kas_bot_route_pins", lambda config: pins)
        assert kas_route.crew_sign_in_lapsed() is False
        readout = _crewmate_harness()
        assert readout is not None
        assert readout["bots_need_sign_in"] is False


class TestTheRouteIsLogged:
    def test_each_change_of_route_is_logged_once(self, caplog):
        waits = replace(kas_route.OWN_ENGINE, key_waits=True)
        with caplog.at_level(logging.INFO, logger=kas_route.__name__):
            kas_route.note_spawn_route(kas_route.OWN_ENGINE)
            kas_route.note_spawn_route(kas_route.OWN_ENGINE)
            kas_route.note_spawn_route(waits)
        records = [r for r in caplog.records if r.name == kas_route.__name__]
        assert [r.levelno for r in records] == [logging.INFO, logging.INFO]
        assert "KAS runs on Kiro Crew's own engine" in records[0].getMessage()
        assert kas_route.last_spawn_route() == waits


# ── the harness ────────────────────────────────────────────────────────────────


class TestHarnessRoute:
    @pytest.mark.asyncio
    async def test_a_kas_spawn_runs_crews_own_engine(self, tmp_path, monkeypatch):
        installed = _installed(tmp_path)
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin_for_spawn", _no_kiro_cli_lookup)
        with patch.object(kas_bundle, "installed_bundle", return_value=installed):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert plan.argv == _engine_argv(installed)
        assert plan.host_auth is True
        assert plan.engine_is_child is False
        assert plan.spawn_label == KAS_BUNDLE_SPAWN_LABEL
        assert kas_route.last_spawn_route() == kas_route.OWN_ENGINE

    @pytest.mark.asyncio
    async def test_a_runtime_keeps_its_own_route_after_another_chat_spawns(self, tmp_path):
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
        with patch.object(kas_bundle, "installed_bundle", return_value=installed):
            await harness.resolve_spawn(_ctx(tmp_path))
        own = kas_route.OWN_ENGINE
        # Another chat's engine spawns with a key waiting on the sign-out after this one.
        other = replace(kas_route.OWN_ENGINE, key_waits=True)
        kas_route.note_spawn_route(other)
        assert kas_route.last_spawn_route() == other
        assert harness.spawn_route == own
        assert runtime.kas_spawn_route == own

    @pytest.mark.asyncio
    async def test_a_missing_engine_is_installed(self, tmp_path):
        installed = _installed(tmp_path)
        calls = []

        def fake_install(base_url, *, on_progress=None, root=None):
            calls.append(base_url)
            on_progress("KAS engine", 5, 10)
            return installed

        with (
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
    async def test_an_offline_install_names_the_route_and_the_retry(self, tmp_path):
        def offline(*a, **k):
            raise kas_bundle.KasBundleError("could not fetch https://h.test: network unreachable")

        with (
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=offline),
        ):
            with pytest.raises(AcpRuntimeError) as caught:
                await KasHarness().resolve_spawn(_ctx(tmp_path))
        text = str(caught.value)
        assert text.startswith("KAS runs on Kiro Crew's own engine.")
        assert "network unreachable" in text
        assert "`kirocrew kas install`" in text
        assert "kiro-cli login" not in text
        assert kas_engine_install.install_snapshot()["error"]

    @pytest.mark.asyncio
    async def test_a_host_that_cannot_run_the_engine_is_not_told_to_retry(self, tmp_path):
        """Amazon Linux 2: the host's glibc is below the engine's floor. No reconnect
        or retry changes that, so the refusal carries no retry advice and the retry
        layer reads it as final."""
        from kiro_crew.llm_helpers import acp_error_is_transient

        def unsupported(*a, **k):
            raise kas_bundle.KasHostUnsupported(
                "this host's glibc (2.26) is older than KAS requires (glibc 2.28+). "
                "Nothing was installed."
            )

        with (
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=unsupported),
        ):
            with pytest.raises(AcpRuntimeError) as caught:
                await KasHarness().resolve_spawn(_ctx(tmp_path))
        text = str(caught.value)
        assert text.startswith("KAS runs on Kiro Crew's own engine.")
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
    """The Bot pin the factory's selection used is carried by the provider into its
    runtimes (and a companion's, from the parent provider) to ``SpawnContext``."""

    def test_the_factory_carries_the_pin_its_selection_used(self, monkeypatch):
        """A Bot pinned ``"kiro"`` carries its pin to the runtime; ``spawn_run(backend="kas")``
        for it does not: the override chose the harness, not the pin."""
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
    def test_every_reader_sees_the_one_route(self, monkeypatch):
        """doctor, diagnostics and the install probe read one predicate: KAS is
        Crew's own engine, whatever ``agent.kas_bundle`` or kiro-cli say."""
        from kiro_crew.agent_sdk import kas_bundle as facade

        agent = SimpleNamespace(acp_backend="kas", kas_bundle=False)
        monkeypatch.setattr(
            "kiro_crew.config.loader.KiroCrewConfig.load",
            classmethod(lambda cls: SimpleNamespace(agent=agent)),
        )
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", lambda **k: None)
        assert facade.kas_route() == kas_route.OWN_ENGINE
        assert facade.kas_bundle_route() is True
        agent.acp_backend = "claude"
        assert facade.kas_bundle_route() is False
