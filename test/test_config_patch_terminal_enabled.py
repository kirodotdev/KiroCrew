"""PATCH /api/config/kirocrew for the Terminal panel switch (``dashboard.terminal.enabled``).

A sibling of ``test_config_patch.py`` (which is at the file line cap): the owner-only
Settings → Display → Terminal switch writes the same key the config file holds, and
its teardown is the live config watcher's ``apply_terminal_enabled``.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_config_patch import _make_app_with_state, _patch, _seed_config
from test_shared_crew_teammate_owner_access import OWNER, _publish


@pytest.fixture
def tmp_config(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(_seed_config()), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
        yield cfg_path


async def _patch_as_teammate(monkeypatch, key: str, value) -> tuple[int, dict]:
    """PATCH as a real SSM Shared Crew teammate: past the owner gate, not the host owner."""
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch
    from kiro_crew.dashboard.handlers.source_providers import (
        is_host_owner_dashboard_request,
        is_owner_dashboard_request,
    )

    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    gates: list[tuple[bool, bool]] = []

    @web.middleware
    async def as_teammate(request, handler):
        _publish(request, "ssm")
        gates.append(
            (is_owner_dashboard_request(request), is_host_owner_dashboard_request(request))
        )
        return await handler(request)

    app = web.Application(middlewares=[as_teammate])
    app["state"] = SimpleNamespace(owner_id=OWNER)
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    async with TestClient(TestServer(app)) as client:
        resp = await _patch(client, key, value)
        body = await resp.json()
    assert gates == [(True, False)], "the caller is a teammate the owner gate admits"
    return resp.status, body


class TestTerminalEnabled:
    """The Settings → Display → Terminal panel switch, owner-only."""

    @pytest.mark.asyncio
    async def test_owner_false_written(self, tmp_config) -> None:
        app, _ = _make_app_with_state()
        async with TestClient(TestServer(app)) as client:
            resp = await _patch(client, "dashboard.terminal.enabled", False)
            assert resp.status == 200
        data = json.loads(tmp_config.read_text())
        assert data["dashboard"]["terminal"]["enabled"] is False

    @pytest.mark.asyncio
    async def test_non_boolean_rejected(self, tmp_config) -> None:
        app, _ = _make_app_with_state()
        async with TestClient(TestServer(app)) as client:
            resp = await _patch(client, "dashboard.terminal.enabled", "false")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_non_owner_refused_without_a_write(self, tmp_config) -> None:
        before = tmp_config.read_bytes()
        with patch(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            return_value=False,
        ):
            app, _ = _make_app_with_state()
            async with TestClient(TestServer(app)) as client:
                resp = await _patch(client, "dashboard.terminal.enabled", False)
                assert resp.status == 403
        assert tmp_config.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_teammate_past_the_owner_gate_is_refused_without_a_write(
        self, tmp_config, monkeypatch
    ) -> None:
        before = tmp_config.read_bytes()
        status, body = await _patch_as_teammate(monkeypatch, "dashboard.terminal.enabled", False)
        assert status == 403, body
        assert body["code"] == "owner_only"
        assert tmp_config.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_teammate_cannot_choose_the_owners_shell(
        self, tmp_config, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core_config_patch

        # A shell the executable check accepts, so the PATCH reaches the owner gate.
        shell = str(tmp_path / "fixture-shell")
        monkeypatch.setattr(
            core_config_patch.shutil, "which", lambda value: shell if value == shell else None
        )
        before = tmp_config.read_bytes()
        status, body = await _patch_as_teammate(monkeypatch, "dashboard.terminal.shell", shell)
        assert status == 403, body
        assert body["code"] == "owner_only"
        assert tmp_config.read_bytes() == before

    @pytest.mark.asyncio
    async def test_a_teammate_cannot_choose_the_owners_external_terminal_app(
        self, tmp_config, monkeypatch
    ) -> None:
        from kiro_crew.config.sections_dashboard import EXTERNAL_TERMINAL_APPS

        before = tmp_config.read_bytes()
        status, body = await _patch_as_teammate(
            monkeypatch, "dashboard.terminal.external_app", EXTERNAL_TERMINAL_APPS[0]
        )
        assert status == 403, body
        assert body["code"] == "owner_only"
        assert tmp_config.read_bytes() == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key", ["dashboard.terminal.enabled", "dashboard.terminal.external_app"]
    )
    async def test_the_owner_only_terminal_keys_are_the_rule_tables_alone(
        self, tmp_config, monkeypatch, key
    ) -> None:
        import dataclasses

        from kiro_crew.config.sections_dashboard import EXTERNAL_TERMINAL_APPS
        from kiro_crew.shared_crew import teammate_rules

        # Without the table's row the handler refuses nothing of its own.
        monkeypatch.setattr(
            teammate_rules,
            "OWNER_RULES",
            tuple(
                (
                    dataclasses.replace(
                        rule, config_roots=tuple(r for r in rule.config_roots if r != key)
                    )
                    if rule.action == "config.security"
                    else rule
                )
                for rule in teammate_rules.OWNER_RULES
            ),
        )
        value = {"dashboard.terminal.enabled": True}.get(key, EXTERNAL_TERMINAL_APPS[0])
        status, body = await _patch_as_teammate(monkeypatch, key, value)
        assert status == 200, body

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("dashboard.terminal.max_sessions", 6),
            ("dashboard.terminal.orphan_timeout_s", 3600),
            ("dashboard.terminal.completion.enabled", False),
            ("dashboard.terminal.reuse_current", True),
        ],
    )
    async def test_a_teammate_still_writes_the_terminal_keys_that_launch_nothing(
        self, tmp_config, monkeypatch, key, value
    ) -> None:
        status, body = await _patch_as_teammate(monkeypatch, key, value)
        assert status == 200, body
        *parents, leaf = key.removeprefix("dashboard.terminal.").split(".")
        stored = json.loads(tmp_config.read_text(encoding="utf-8"))["dashboard"]["terminal"]
        for part in parents:
            stored = stored[part]
        assert stored[leaf] == value

    @pytest.mark.asyncio
    async def test_a_teammate_enable_under_a_policy_lock_gets_owner_only(
        self, tmp_config, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core_config_patch

        before = tmp_config.read_bytes()
        with patch.object(core_config_patch, "_policy_refuses_terminal", return_value=True):
            status, body = await _patch_as_teammate(monkeypatch, "dashboard.terminal.enabled", True)
        assert status == 403, body
        assert body["code"] == "owner_only"
        assert tmp_config.read_bytes() == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key",
        [
            "dashboard.terminal.enabled",
            "dashboard.terminal.shell",
            "dashboard.terminal.external_app",
        ],
    )
    async def test_a_request_relayed_by_a_remote_crew_pane_is_refused_without_a_write(
        self, tmp_config, tmp_path, monkeypatch, key
    ) -> None:
        from kiro_crew.config.sections_dashboard import EXTERNAL_TERMINAL_APPS
        from kiro_crew.dashboard.handlers import core_config_patch
        from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

        shell = str(tmp_path / "fixture-shell")
        monkeypatch.setattr(core_config_patch.shutil, "which", lambda value: shell)
        value = {
            "dashboard.terminal.enabled": False,
            "dashboard.terminal.shell": shell,
            "dashboard.terminal.external_app": EXTERNAL_TERMINAL_APPS[0],
        }[key]
        before = tmp_config.read_bytes()
        app, _ = _make_app_with_state()
        async with TestClient(TestServer(app)) as client:
            resp = await client.patch(
                "/api/config/kirocrew",
                json={"path": key, "value": value},
                headers={PANE_RELAY_MARKER: "1"},
            )
            body = await resp.json()
        assert resp.status == 403, body
        assert body["code"] == "owner_only"
        assert tmp_config.read_bytes() == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", [False, True])
    async def test_an_accepted_write_is_what_the_next_gate_read_answers(
        self, tmp_config, monkeypatch, value
    ) -> None:
        from kiro_crew.dashboard.handlers import terminal, terminal_session

        # Through the facade, which re-points every module that holds the name.
        monkeypatch.setattr(
            terminal,
            "_get_config",
            lambda _request: json.loads(tmp_config.read_text(encoding="utf-8"))["dashboard"][
                "terminal"
            ],
        )
        # A fresh pre-write answer, as a list read just before the PATCH leaves it.
        monkeypatch.setattr(terminal, "_enabled_cache", [not value, time.monotonic()])
        app, _ = _make_app_with_state()
        async with TestClient(TestServer(app)) as client:
            resp = await _patch(client, "dashboard.terminal.enabled", value)
            assert resp.status == 200
        assert terminal_session._is_enabled(None) is value

    @pytest.mark.asyncio
    async def test_overlay_pinned_key_refused(self, tmp_config) -> None:
        from kiro_crew.config.loader import config_dir

        local = config_dir() / "config.local.json"
        local.write_text(
            json.dumps({"dashboard": {"terminal": {"enabled": False}}}), encoding="utf-8"
        )
        before = tmp_config.read_bytes()
        app, _ = _make_app_with_state()
        async with TestClient(TestServer(app)) as client:
            resp = await _patch(client, "dashboard.terminal.enabled", True)
            assert resp.status == 409
            assert (await resp.json())["code"] == "config_overlay_owned"
        assert tmp_config.read_bytes() == before

    def test_spec_is_a_plain_bool(self) -> None:
        from kiro_crew.dashboard.core_config_schema import _editable_config_spec

        assert _editable_config_spec("dashboard.terminal.enabled") == {"type": "bool"}

    def test_the_live_applier_the_switch_relies_on_exists(self) -> None:
        # An off-flip from Settings ends every shell through the live config
        # watcher's applier; without it the switch would only refuse new shells
        # after the 30 s gate cache and leave running ones for hours.
        from kiro_crew.dashboard.handlers.terminal_lifecycle import apply_terminal_enabled

        assert callable(apply_terminal_enabled)

    @pytest.mark.asyncio
    async def test_a_policy_lock_refuses_the_enable_with_its_own_code(self, tmp_config) -> None:
        from kiro_crew.dashboard.handlers import core_config_patch

        before = tmp_config.read_bytes()
        with patch.object(core_config_patch, "_policy_refuses_terminal", return_value=True):
            app, _ = _make_app_with_state()
            async with TestClient(TestServer(app)) as client:
                resp = await _patch(client, "dashboard.terminal.enabled", True)
                assert resp.status == 403
                assert (await resp.json())["code"] == "terminal_locked_by_policy"
                assert tmp_config.read_bytes() == before
                # A narrower local choice composes with the policy.
                resp = await _patch(client, "dashboard.terminal.enabled", False)
                assert resp.status == 200
        assert json.loads(tmp_config.read_text())["dashboard"]["terminal"]["enabled"] is False

    def test_no_change_card_can_target_the_switch(self) -> None:
        from kiro_crew import change_card_catalog as catalog
        from kiro_crew.dashboard import change_cards_settings as cards

        for params in (
            {"path": "dashboard.terminal.enabled"},
            {"setting_id": "display.terminal-panel"},
        ):
            with pytest.raises(catalog.CardCatalogError) as exc:
                cards.resolve_setting(params)
            assert exc.value.code == "no_write_path", params
            assert "settings.show" in exc.value.message
