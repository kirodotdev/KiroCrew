"""A KAS spawn never takes kiro-cli's relay: it always runs Kiro Crew's own engine.

Pins the decision "Kiro Crew runs only its own KAS engine and drops kiro-cli"
(``docs/decisions/``): whatever kiro-cli is installed, signed in, named by
``KIROCREW_KIRO_BIN`` or stored as the Kiro CLI pick, and whatever
``agent.kas_bundle`` says, the route is ``kas_route.OWN_ENGINE`` and the harness
spawns the installed engine. A saved ``agent.kas_bundle`` loads, changes nothing, is
logged once and is never rewritten. The offline test seam
(``kiro_crew.testing.fake_kas_engine``) is an engine root the existing
``KIROCREW_BUNDLED_KAS_DIR`` variable names.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.acp import kas_bundle, kas_route
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import KAS_BUNDLE_SPAWN_LABEL, KasHarness
from kiro_crew.acp.kas_transport import build_kas_bundle_argv
from kiro_crew.config.loader_locations import config_path


def _installed(tmp_path: Path) -> kas_bundle.InstalledKasBundle:
    home = tmp_path / "engine"
    (home / "bin").mkdir(parents=True)
    node = home / "bin" / "node"
    node.write_text("#!/bin/sh\n", encoding="utf-8")
    server = home / "acp-server.js"
    server.write_text("// engine\n", encoding="utf-8")
    return kas_bundle.InstalledKasBundle(
        version="0.0.0-test",
        node_version="22.0.0",
        root=home,
        node_bin=node,
        acp_server=server,
        bundled=False,
    )


def _no_kiro_cli_lookup(*_args, **_kwargs):
    raise AssertionError("a KAS route decision must not look kiro-cli up")


class TestTheRouteIsAlwaysCrewsEngine:
    def test_every_input_answers_the_one_route(self, monkeypatch, tmp_path):
        """No environment, home or Bot pin moves the route, and no kiro-cli is read."""
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", _no_kiro_cli_lookup)
        for environ, pin in (
            ({}, ""),
            ({"KIROCREW_KIRO_BIN": "/opt/kiro/kiro-cli"}, ""),
            ({}, "kiro"),
            ({"KIRO_API_KEY": "k"}, "kas"),
        ):
            route = kas_route.resolve_kas_route(environ=environ, home=tmp_path, pin=pin)
            assert route is kas_route.OWN_ENGINE
        assert kas_route.OWN_ENGINE.bundle is True
        assert kas_route.OWN_ENGINE.automatic is False
        assert kas_route.OWN_ENGINE.as_dict() == {
            "route": "bundle",
            "automatic": False,
            "reason": "",
            "summary": "KAS runs on Kiro Crew's own engine",
        }

    def test_the_relay_symbols_are_gone(self):
        for name in (
            "RELAY",
            "automatic_switch_allowed",
            "relay_unusable_reason",
            "crew_entry_skips_launcher",
            "is_operator_override",
            "sharing_preview_selects_bundle",
            "build_default_selects_bundle",
        ):
            assert not hasattr(kas_route, name), name


class TestTheHarnessSpawnsTheEngine:
    @pytest.mark.asyncio
    async def test_kiro_cli_named_and_signed_in_still_spawns_the_engine(
        self, monkeypatch, tmp_path
    ):
        """The operator's ``KIROCREW_KIRO_BIN`` and a stored Kiro CLI pick never move a
        KAS spawn onto kiro-cli: the argv is the engine's, and kiro-cli is never resolved."""
        installed = _installed(tmp_path)
        monkeypatch.setattr("kiro_crew.acp.client._resolve_kiro_bin", _no_kiro_cli_lookup)
        ctx = SpawnContext(
            agent="kirocrew",
            work_dir=tmp_path,
            model=None,
            environ={"KIROCREW_KIRO_BIN": "/opt/kiro/kiro-cli"},
            home=tmp_path,
            harness_pin="kiro",
        )
        with patch.object(kas_bundle, "installed_bundle", return_value=installed):
            harness = KasHarness()
            plan = await harness.resolve_spawn(ctx)
        engine = build_kas_bundle_argv(
            str(installed.node_bin), str(installed.acp_server), environ={}
        )
        assert plan.argv[0] == engine[0]
        assert plan.argv[3:5] == engine[1:3]  # after the output preload
        assert "kiro-cli" not in " ".join(plan.argv)
        assert plan.engine_bundle is True
        assert plan.spawn_label == KAS_BUNDLE_SPAWN_LABEL
        assert harness.spawn_route is kas_route.OWN_ENGINE
        assert kas_route.last_spawn_route() is kas_route.OWN_ENGINE

    @pytest.mark.asyncio
    async def test_a_policy_that_denies_every_harness_refuses_the_spawn(
        self, monkeypatch, tmp_path
    ):
        """KAS kept listed only because the policy left nothing else still starts nothing."""
        from kiro_crew.acp.session_handle import AcpRuntimeError
        from kiro_crew.agent_sdk import backends

        monkeypatch.setattr(backends, "_floor_denied_by_policy", True)
        ctx = SpawnContext(
            agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path
        )
        with patch.object(kas_bundle, "installed_bundle", return_value=_installed(tmp_path)):
            with pytest.raises(AcpRuntimeError, match="policy_denies_every_harness"):
                await KasHarness().resolve_spawn(ctx)

    @pytest.mark.asyncio
    async def test_a_missing_engine_is_installed_by_the_spawn(self, monkeypatch, tmp_path):
        """A host with no engine yet gets the pinned engine through the gateway's one
        installer, the path ``kirocrew kas install`` and the start-time install use."""
        installed = _installed(tmp_path)
        calls: list[str] = []

        def fake_install(base_url, *, caller, on_progress=None):
            calls.append(caller)
            return installed

        with (
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch(
                "kiro_crew.acp.kas_engine_install.install_pinned_engine",
                side_effect=fake_install,
            ),
        ):
            plan = await KasHarness().resolve_spawn(
                SpawnContext(
                    agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path
                )
            )
        assert calls == ["spawn"]
        assert plan.argv[0] == str(installed.node_bin)

    @pytest.mark.asyncio
    async def test_a_host_below_the_glibc_floor_is_told_why_and_the_way_out(
        self, monkeypatch, tmp_path
    ):
        """A saved ``"kiro"`` runs KAS, so a host the engine cannot run on gets the
        unsupported-engine refusal in place of Kiro CLI (the decision that drops it). The
        chat's text names the cause and says to pick another harness, with no retry."""
        from kiro_crew.acp import kas_engine_install
        from kiro_crew.acp.kas_host_unsupported import AcpKasHostUnsupported

        def glibc_too_old(base_url, *, on_progress=None):
            raise kas_bundle.KasHostUnsupported(
                "this host's glibc (2.26) is older than KAS requires (glibc 2.28+). "
                "Nothing was installed."
            )

        monkeypatch.setattr(kas_engine_install, "_inside_agent_sandbox", lambda: False)
        monkeypatch.setattr(kas_engine_install, "record_engine_install", lambda **_k: None)
        with (
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=glibc_too_old),
            pytest.raises(AcpKasHostUnsupported) as exc,
        ):
            await KasHarness().resolve_spawn(
                SpawnContext(
                    agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path
                )
            )
        text = str(exc.value)
        assert "glibc (2.26)" in text
        assert "pick another agent harness in Settings > Agent Harness" in text
        assert "retry" not in text.lower()


class TestASavedKasBundleIsIgnored:
    def test_a_saved_value_loads_is_logged_once_and_is_never_rewritten(
        self, monkeypatch, tmp_path, caplog
    ):
        from kiro_crew.config import loader_builders
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(loader_builders, "_kas_bundle_ignored_logged", False)
        config = config_path()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"agent": {"kas_bundle": False}}), encoding="utf-8")
        with caplog.at_level(logging.INFO, logger="kiro_crew.config.loader"):
            cfg = KiroCrewConfig.load()
            KiroCrewConfig.load()
        ignored = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.config.loader" and "agent.kas_bundle" in r.getMessage()
        ]
        assert len(ignored) == 1
        assert "ignored" in ignored[0].getMessage()
        assert cfg.agent.kas_bundle is False
        # The route does not read it either way.
        assert kas_route.resolve_kas_route() is kas_route.OWN_ENGINE
        cfg.save()
        assert json.loads(config.read_text(encoding="utf-8"))["agent"]["kas_bundle"] is False

    def test_an_unsaved_key_stays_off_disk(self, monkeypatch, tmp_path, caplog):
        from kiro_crew.config import loader_builders
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(loader_builders, "_kas_bundle_ignored_logged", False)
        config = config_path()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"agent": {}}), encoding="utf-8")
        with caplog.at_level(logging.INFO, logger="kiro_crew.config.loader"):
            cfg = KiroCrewConfig.load()
        assert not [
            r
            for r in caplog.records
            if r.name == "kiro_crew.config.loader" and "agent.kas_bundle" in r.getMessage()
        ]
        cfg.save()
        assert "kas_bundle" not in json.loads(config.read_text(encoding="utf-8")).get("agent", {})


class TestTheFakeEngineSeam:
    def test_the_fake_engine_root_is_found_through_the_existing_variable(
        self, monkeypatch, tmp_path
    ):
        from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env

        env = fake_kas_engine_env(tmp_path / "fake")
        assert set(env) == {"KIROCREW_BUNDLED_KAS_DIR"}
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        found = kas_bundle.installed_bundle()
        assert found is not None
        assert found.bundled is True
        assert found.root.parent == tmp_path / "fake"

    @pytest.mark.parametrize("fake", [True, False])
    def test_the_harness_plants_the_fake_engine_only_when_asked(self, monkeypatch, fake):
        """An offline harness gateway gets the fake engine root; a real-service run does not."""
        from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
        from kiro_crew.testing.harness import spawn_feature_gateway

        monkeypatch.delenv(BUNDLED_KAS_DIR_ENV, raising=False)
        captured: dict[str, str] = {}

        class _Captured(Exception):
            pass

        def _popen(_cmd, **kwargs):
            captured.update(kwargs["env"])
            raise _Captured

        with patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=_popen):
            with pytest.raises(_Captured):
                with spawn_feature_gateway(fixture="empty", fake_kas_engine=fake):
                    pytest.fail("the spawn was stopped before READY")
        assert captured, "the gateway was never spawned"
        assert (BUNDLED_KAS_DIR_ENV in captured) is fake
