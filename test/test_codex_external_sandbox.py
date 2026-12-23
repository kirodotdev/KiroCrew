"""Codex runs inside Crew's sandbox without nesting its own.

codex-acp's ``read-only`` mode makes Codex build a second OS sandbox inside Crew's,
which cannot start there. With ``CODEX_ACP_EXTERNAL_SANDBOX=true`` codex-acp 2.17.0
offers ``external-sandbox``; Crew writes that value only when it is offered AND
``agent.codex_external_sandbox`` is on, and keeps ``read-only`` otherwise, on both
drivers. Text typed into a terminal does not ask in that mode, so a spawn is offered it
only together with Codex's switch that turns terminals off.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import acp_tool_gate, platform_compat
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import codex as harness_mod
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.codex import CodexHarness
from kiro_crew.acp.types import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk import backends_routing
from kiro_crew.agent_sdk.backends import permission_value_for
from kiro_crew.config import live, loader
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_builders import _agent_section_fields


def _options(*values: str) -> list[dict]:
    return [{"id": "mode", "options": [{"value": v} for v in values]}]


_NEW_ADAPTER = _options("read-only", "agent", "external-sandbox")
_OLD_ADAPTER = _options("read-only", "agent")


_FLAG = "CODEX_ACP_EXTERNAL_SANDBOX"


def _install(root: Path, version: object, name: str = "@agentclientprotocol/codex-acp") -> str:
    """A codex-acp package under *root*; the npm bin link that starts it."""
    package = root / "node_modules" / "@agentclientprotocol" / "codex-acp"
    (package / "dist").mkdir(parents=True)
    (package / "dist" / "index.js").write_text("", encoding="utf-8")
    manifest = json.dumps({"name": name, "version": version})
    (package / "package.json").write_text(manifest, encoding="utf-8")
    link = root / "codex-acp"
    link.symlink_to(package / "dist" / "index.js")
    return str(link)


async def _spawn_env(
    monkeypatch,
    adapter: str,
    env: dict[str, str],
    *,
    enabled: bool = True,
    windows: bool = False,
    keyed: bool | None = None,
) -> dict[str, str]:
    """The child's environment for one spawn of the codex-acp at *adapter*."""

    async def _masks(mode):
        return (), ()

    async def _no_host_codex(self, ctx, argv, **_masks):
        return None

    monkeypatch.setattr(
        "kiro_crew.acp.client._resolve_codex_acp_bin", lambda: (["node", adapter], "/s")
    )
    monkeypatch.setattr(harness_mod, "resolve_spawn_masks", _masks)
    monkeypatch.setattr(harness_mod, "_sandbox_wrapper_generations", lambda mode: 0)
    monkeypatch.setattr(harness_mod, "codex_external_sandbox_enabled", lambda: enabled)
    monkeypatch.setattr(CodexHarness, "_decide_host_codex", _no_host_codex)
    harness = CodexHarness()
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=None,
        model=None,
        environ={},
        home=Path(adapter).parent,
        sandbox_mode="auto",
        codex_external_sandbox=keyed,
    )
    await harness.resolve_spawn(ctx)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    harness.apply_spawn_env(env)
    return env


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="the mode is offered on POSIX only")
class TestTheOfferAndTheTerminalSwitch:
    """Each comes only with the other, so the mode is never chosen without the switch."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["2.17.0", "2.17.1", "3.0.0"])
    async def test_a_new_enough_adapter_gets_both(self, tmp_path, monkeypatch, version):
        env = await _spawn_env(monkeypatch, _install(tmp_path, version), {})
        assert env[_FLAG] == "true"
        config = json.loads(env["CODEX_CONFIG"])
        assert config["features"] == {"unified_exec_tty": False}
        assert config["tools"] == {"update_plan": {"enabled": True}}

    @pytest.mark.asyncio
    async def test_a_volta_install_gets_both(self, tmp_path, monkeypatch):
        """Volta's shim links to its own program; the package sits elsewhere."""
        name = "@agentclientprotocol/codex-acp"
        _install(tmp_path / f"volta/tools/image/packages/{name}/lib", "2.17.0")
        (tmp_path / "volta-shim").write_text("", encoding="utf-8")
        shim = tmp_path / "volta" / "bin" / "codex-acp"
        shim.parent.mkdir()
        shim.symlink_to(tmp_path / "volta-shim")
        env = await _spawn_env(monkeypatch, str(shim), {})
        assert env[_FLAG] == "true"
        assert json.loads(env["CODEX_CONFIG"])["features"] == {"unified_exec_tty": False}

    @pytest.mark.asyncio
    async def test_a_script_that_starts_the_adapter_gets_neither(self, tmp_path, monkeypatch):
        """pnpm's global command: no version is guessed, and the entry itself gets both."""
        _install(tmp_path / "global" / "5", "2.17.0")
        entry = "global/5/node_modules/@agentclientprotocol/codex-acp/dist/index.js"
        script = tmp_path / "codex-acp"
        script.write_text(f'#!/bin/sh\nexec node "$(dirname "$0")/{entry}" "$@"\n', "utf-8")
        env = await _spawn_env(monkeypatch, str(script), {_FLAG: "true"})
        assert _FLAG not in env
        assert "features" not in json.loads(env["CODEX_CONFIG"])

        env = await _spawn_env(monkeypatch, str(tmp_path / entry), {})
        assert env[_FLAG] == "true"
        assert json.loads(env["CODEX_CONFIG"])["features"] == {"unified_exec_tty": False}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["2.16.1", "2.17.0-preview.1", "", None])
    async def test_an_older_or_unknown_adapter_gets_neither(self, tmp_path, monkeypatch, version):
        env = await _spawn_env(monkeypatch, _install(tmp_path, version), {})
        assert _FLAG not in env
        assert "features" not in json.loads(env["CODEX_CONFIG"])

    @pytest.mark.asyncio
    async def test_a_program_that_is_not_codex_acp_gets_neither(self, tmp_path, monkeypatch):
        env = await _spawn_env(monkeypatch, _install(tmp_path, "9.0.0", name="other"), {})
        assert _FLAG not in env
        assert "features" not in json.loads(env["CODEX_CONFIG"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("why", [{"enabled": False}, {"windows": True}])
    async def test_off_and_windows_get_neither(self, tmp_path, monkeypatch, why):
        """Not even when the operator's own environment asks for the mode."""
        env = await _spawn_env(monkeypatch, _install(tmp_path, "2.17.0"), {_FLAG: "true"}, **why)
        assert _FLAG not in env
        assert "features" not in json.loads(env["CODEX_CONFIG"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("keyed", [True, False])
    async def test_a_shared_process_starts_with_the_value_it_is_keyed_on(
        self, tmp_path, monkeypatch, keyed
    ):
        adapter = _install(tmp_path, "2.17.0")
        env = await _spawn_env(monkeypatch, adapter, {}, enabled=not keyed, keyed=keyed)
        assert (_FLAG in env) is keyed
        assert ("features" in json.loads(env["CODEX_CONFIG"])) is keyed

    @pytest.mark.asyncio
    async def test_an_operators_own_codex_config_keeps_read_only(self, tmp_path, monkeypatch):
        own = '{"features": {"unified_exec_tty": true}}'
        env = await _spawn_env(
            monkeypatch, _install(tmp_path, "2.17.0"), {_FLAG: "true", "CODEX_CONFIG": own}
        )
        assert _FLAG not in env
        assert env["CODEX_CONFIG"] == own

    @pytest.mark.asyncio
    async def test_an_operators_own_codex_keeps_read_only(self, tmp_path, monkeypatch):
        """It may be too old to know the switch, and would then open terminals."""
        env = await _spawn_env(
            monkeypatch, _install(tmp_path, "2.17.0"), {_FLAG: "true", "CODEX_PATH": "/own/codex"}
        )
        assert _FLAG not in env
        assert env["CODEX_PATH"] == "/own/codex"
        assert "features" not in json.loads(env["CODEX_CONFIG"])

    @pytest.mark.asyncio
    async def test_an_empty_codex_path_is_the_adapters_own_codex(self, tmp_path, monkeypatch):
        env = await _spawn_env(monkeypatch, _install(tmp_path, "2.17.0"), {"CODEX_PATH": ""})
        assert env[_FLAG] == "true"


@pytest.fixture
def opted_in(monkeypatch):
    monkeypatch.setattr(backends_routing, "codex_external_sandbox_enabled", lambda: True)


@pytest.fixture
def opted_out(monkeypatch):
    monkeypatch.setattr(backends_routing, "codex_external_sandbox_enabled", lambda: False)


class TestTheOperatorSetting:
    def test_it_is_off_by_default(self):
        assert _agent_section_fields({}).codex_external_sandbox is False

    def test_only_a_json_true_turns_it_on(self):
        assert _agent_section_fields({"codex_external_sandbox": True}).codex_external_sandbox
        for stored in (False, "true", "yes", "on", "false", 1, None, {}):
            fields = _agent_section_fields({"codex_external_sandbox": stored})
            assert fields.codex_external_sandbox is False, stored

    @pytest.mark.parametrize("value", [True, False])
    def test_the_live_config_is_read(self, monkeypatch, value):
        config = KiroCrewConfig()
        config.agent.codex_external_sandbox = value
        monkeypatch.setattr(live, "snapshot", lambda: config)
        assert backends_routing.codex_external_sandbox_enabled() is value

    @pytest.mark.parametrize(
        ("layer", "text"),
        [
            ("config.json", '{"agent": {"codex_ext'),
            ("config.json", "[]"),
            ("config.local.json", '{"agent": {"codex_ext'),
            ("config.local.json", "[]"),
            ("config.local.json", '{"agent": []}'),
        ],
    )
    def test_a_layer_that_was_not_read_counts_as_off(self, tmp_path, monkeypatch, layer, text):
        """It may hold the owner's false, and the rest of the config may say true."""
        on = '{"agent": {"codex_external_sandbox": true}}'
        other = {"config.json": "config.local.json", "config.local.json": "config.json"}[layer]
        monkeypatch.setattr(loader, "config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(loader, "config_local_path", lambda: tmp_path / "config.local.json")
        monkeypatch.setattr(live, "snapshot", lambda: None)
        (tmp_path / "config.json").write_text("{}", encoding="utf-8")
        (tmp_path / other).write_text(on, encoding="utf-8")
        loader._invalidate_config_cache()
        assert backends_routing.codex_external_sandbox_enabled() is True
        (tmp_path / layer).write_text(text, encoding="utf-8")
        loader._invalidate_config_cache()
        assert backends_routing.codex_external_sandbox_enabled() is False

    @pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="symlinks need a privilege on Windows")
    def test_a_layer_whose_link_target_is_gone_counts_as_off(self, tmp_path, monkeypatch):
        monkeypatch.setattr(loader, "config_path", lambda: tmp_path / "config.json")
        monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(loader, "config_local_path", lambda: tmp_path / "config.local.json")
        monkeypatch.setattr(live, "snapshot", lambda: None)
        on = '{"agent": {"codex_external_sandbox": true}}'
        (tmp_path / "config.json").write_text(on, encoding="utf-8")
        (tmp_path / "config.local.json").symlink_to(tmp_path / "gone.json")
        loader._invalidate_config_cache()
        assert backends_routing.codex_external_sandbox_enabled() is False

    def test_an_unreadable_config_keeps_it_off(self, monkeypatch):
        def _boom():
            raise OSError("unreadable")

        monkeypatch.setattr(live, "snapshot", _boom)
        assert backends_routing.codex_external_sandbox_enabled() is False


class TestTheValueWritten:
    def test_default_off_writes_read_only_even_when_offered(self, opted_out):
        assert permission_value_for(ACP_BACKEND_CODEX, _NEW_ADAPTER) == "read-only"

    def test_on_and_offered_writes_external_sandbox(self, opted_in):
        assert permission_value_for(ACP_BACKEND_CODEX, _NEW_ADAPTER) == "external-sandbox"

    def test_on_without_the_offer_keeps_read_only(self, opted_in):
        assert permission_value_for(ACP_BACKEND_CODEX, _OLD_ADAPTER) == "read-only"

    def test_an_older_adapter_keeps_read_only(self):
        assert permission_value_for(ACP_BACKEND_CODEX, _OLD_ADAPTER) == "read-only"

    def test_unreadable_options_keep_read_only(self):
        assert permission_value_for(ACP_BACKEND_CODEX, None) == "read-only"
        assert permission_value_for(ACP_BACKEND_CODEX, [{"id": "other"}]) == "read-only"

    def test_the_preferred_value_on_another_option_is_ignored(self):
        options = [{"id": "model", "options": [{"value": "external-sandbox"}]}]
        assert permission_value_for(ACP_BACKEND_CODEX, options) == "read-only"

    def test_a_backend_without_a_preference_gets_its_required_value(self):
        options = [{"id": "allow_all", "options": [{"value": "off"}, {"value": "on"}]}]
        assert permission_value_for("copilot", options) == "off"

    def test_an_older_adapter_is_still_routed(self):
        """The fallback is the existing floor: no issue, so the session is not refused."""
        assert acp_tool_gate.session_config_issue(ACP_BACKEND_CODEX, _OLD_ADAPTER) == ""
        assert acp_tool_gate.session_config_issue(ACP_BACKEND_CODEX, _NEW_ADAPTER) == ""


def _client(tmp_path: Path, options: list[dict], writes: list) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CODEX)
    client._acp_config_options = options

    async def _write(config_id: str, value: str) -> None:
        writes.append((config_id, value))

    client.set_config_option = _write  # type: ignore[method-assign]
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "options", "expected"),
    [
        (True, _NEW_ADAPTER, "external-sandbox"),
        (True, _OLD_ADAPTER, "read-only"),
        (False, _NEW_ADAPTER, "read-only"),
    ],
)
async def test_the_client_driver_writes_the_resolved_value(
    tmp_path, monkeypatch, enabled, options, expected
):
    monkeypatch.setattr(backends_routing, "codex_external_sandbox_enabled", lambda: enabled)
    writes: list = []
    await _client(tmp_path, options, writes)._apply_session_permission_routing()
    assert writes == [("mode", expected)]
