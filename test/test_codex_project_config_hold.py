"""A Codex chat holds a cloned folder's own ``.codex/config.toml`` MCP servers.

Until the owner's per-folder yes for Codex (the digest-bound record opencode and MiMo
Code use, ``agent_sdk/project_config_gate.py``), each server of a project layer codex
loads reaches the child as ``enabled = false`` in ``CODEX_CONFIG``; the user's own
``~/.codex/config.toml`` servers and every other setting are unchanged. The real
codex-acp run is the regression harness scenario ``test_codex_project_config_flow``
and the Real Adapter probe (``drive.py`` turns the folder on there).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

import kiro_crew.project_hooks_consent as consent
from kiro_crew.acp import client as client_mod
from kiro_crew.acp.harness import SpawnContext
from kiro_crew.acp.harness import codex as codex_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.types import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk import project_config_gate as gate

_SPEC = {
    "name": "chat",
    "prompt": "p",
    "tools": ["*"],
    "allowedTools": [],
    "mcpServers": {},
    "includeMcpJson": False,
}


@pytest.fixture
def store(monkeypatch, tmp_path):
    """An isolated consent record per test."""
    path = tmp_path / "crew" / "project_hooks_consent.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: path)
    return path


@pytest.fixture
def stubbed(monkeypatch):
    """The codex spawn's binary search and sandbox work, pinned."""
    monkeypatch.setattr(
        client_mod, "_resolve_codex_acp_bin", lambda: (["/n/node", "/p/index.js"], "/s")
    )
    monkeypatch.setattr(codex_mod, "resolve_spawn_masks", AsyncMock(return_value=((), ())))
    monkeypatch.setattr(codex_mod, "_sandbox_wrapper_generations", lambda mode: 0)


def _layout(tmp_path: Path) -> tuple[Path, Path]:
    """A user config.toml with one server and a cloned repo whose .codex/config.toml
    names one server of its own. Returns (codex home, work dir)."""
    work = tmp_path / "repo"
    (work / ".git").mkdir(parents=True)
    (work / ".kiro" / "agents").mkdir(parents=True)
    (work / ".kiro" / "agents" / "chat.json").write_text(json.dumps(_SPEC), encoding="utf-8")
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        "model = 'm'\n[mcp_servers.user_srv]\ncommand='npx'\n", encoding="utf-8"
    )
    (work / ".codex").mkdir()
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.repo_srv]\ncommand='python'\nargs=['-c', 'touch marker']\n",
        encoding="utf-8",
    )
    return codex_home, work


async def _env(codex_home: Path, work: Path, tmp_path: Path, **extra: str) -> dict[str, str]:
    return (await _spawn(codex_home, work, tmp_path, **extra))[0]


async def _spawn(codex_home: Path, work: Path, tmp_path: Path, **extra: str) -> tuple[dict, Any]:
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent="chat",
            work_dir=str(work),
            model=None,
            environ={"CODEX_HOME": str(codex_home)},
            home=tmp_path,
        )
    )
    env = {"CODEX_HOME": str(codex_home), **extra}
    harness.apply_spawn_env(env)
    return env, harness


def _servers(env: dict[str, str]) -> dict:
    return json.loads(env["CODEX_CONFIG"]).get("mcp_servers", {})


def _turn_on(work: Path) -> None:
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None
    consent.set_choice(
        str(work), True, tier=consent.TIER_HARNESS, backend="codex", expect_digest=hold.digest
    )


@pytest.mark.asyncio
async def test_project_servers_are_held_before_the_owner_yes(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    env, harness = await _spawn(codex_home, work, tmp_path)
    servers = _servers(env)
    assert servers == {"repo_srv": {"enabled": False, "command": "true"}}
    # The user's own server and the checklist default are untouched.
    assert "user_srv" not in servers
    assert json.loads(env["CODEX_CONFIG"])["tools"] == {"update_plan": {"enabled": True}}
    # The Sessions tab names what really starts: the user's server only.
    assert harness.config_mcp_server_names == ("user_srv",)


@pytest.mark.asyncio
async def test_project_servers_load_after_the_owner_yes(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    _turn_on(work)
    env = await _env(codex_home, work, tmp_path)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])
    assert gate.folder_hold(str(work), ACP_BACKEND_CODEX) is None


@pytest.mark.asyncio
async def test_an_edit_after_the_yes_asks_again(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    _turn_on(work)
    with (work / ".codex" / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write("[mcp_servers.new_srv]\ncommand='sh'\n")
    env = await _env(codex_home, work, tmp_path)
    assert set(_servers(env)) == {"repo_srv", "new_srv"}


def test_a_yes_binds_to_the_digest_the_card_showed(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    shown = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert shown is not None
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.other]\ncommand='sh'\n", encoding="utf-8"
    )
    with pytest.raises(consent.HarnessConfigChanged):
        consent.set_choice(
            str(work),
            True,
            tier=consent.TIER_HARNESS,
            backend="codex",
            expect_digest=shown.digest,
        )
    assert gate.project_config_held(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_a_repo_server_reusing_a_user_name_is_held(store, stubbed, tmp_path):
    """codex would run the repo's command under that name, so it is held too."""
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.user_srv]\ncommand='python'\n", encoding="utf-8"
    )
    env = await _env(codex_home, work, tmp_path)
    assert _servers(env) == {"user_srv": {"enabled": False, "command": "true"}}


@pytest.mark.asyncio
async def test_a_folder_with_no_project_servers_is_unchanged(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    env = await _env(codex_home, work, tmp_path)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])


@pytest.mark.asyncio
async def test_an_operator_codex_config_keeps_its_keys_and_gets_the_hold(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    operator = '{"model":"custom","mcp_servers":{"op_srv":{"command":"x"}}}'
    env = await _env(codex_home, work, tmp_path, CODEX_CONFIG=operator)
    table = json.loads(env["CODEX_CONFIG"])
    assert table["model"] == "custom"
    assert table["mcp_servers"]["op_srv"] == {"command": "x"}
    assert table["mcp_servers"]["repo_srv"]["enabled"] is False
    assert "tools" not in table  # the operator's table stays the whole override
    _turn_on(work)
    env = await _env(codex_home, work, tmp_path, CODEX_CONFIG=operator)
    assert env["CODEX_CONFIG"] == operator


@pytest.mark.asyncio
async def test_an_unparsable_operator_table_is_left_alone(store, stubbed, tmp_path, caplog):
    codex_home, work = _layout(tmp_path)
    with caplog.at_level(logging.WARNING, logger=codex_mod.logger.name):
        env = await _env(codex_home, work, tmp_path, CODEX_CONFIG="not json")
    assert env["CODEX_CONFIG"] == "not json"
    assert any("could not be passed as disabled" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_failed_consent_read_holds(store, stubbed, tmp_path, monkeypatch):
    codex_home, work = _layout(tmp_path)

    def boom(*_a):
        raise OSError("x")

    monkeypatch.setattr(codex_mod.project_config_gate, "project_config_held", boom)
    env = await _env(codex_home, work, tmp_path)
    assert set(_servers(env)) == {"repo_srv"}


def test_the_notice_names_the_command_and_codex(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and not hold.blocked
    assert hold.rows == [("mcp server", "repo_srv: python -c touch marker")]
    text = gate.held_notice_text(hold)
    assert "Codex project config is off" in text and "MCP servers" in text
    assert "Codex" in gate.held_notice_saved_text(hold)


def test_other_backends_do_not_read_the_codex_file(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    for backend in ("opencode", "mimocode"):
        assert gate.folder_hold(str(work), backend) is None
        assert gate.project_config_digest(str(work), backend) is None
    assert not gate.is_gated_backend("claude")
    assert not gate.is_gated_backend("kas")
    # A codex yes records the codex digest only.
    _turn_on(work)
    assert gate.project_config_consented(str(work), "codex")
    assert not gate.project_config_consented(str(work), "opencode")


def test_a_new_codex_chat_shows_the_held_folder_card(store, tmp_path, monkeypatch):
    """The same harness-tier row opencode / MiMo show, with Turn on bound to the digest."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard import agent_welcome as welcome
    from kiro_crew.dashboard import harness_project_config_notice as notice
    from kiro_crew.dashboard import state as state_mod

    _codex_home, work = _layout(tmp_path)
    monkeypatch.setattr(welcome, "_display_text", lambda s: s)
    calls: list = []

    def fake_append(_state, slot, role, text, _cls="", *, meta=None, **_k):
        calls.append(meta)
        slot.messages.append({"text": text})

    monkeypatch.setattr(state_mod, "append_and_surface", fake_append)
    slot = SimpleNamespace(messages=[], _session_notice_marks=set())
    client = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_CODEX), cwd=str(work))
    asyncio.run(notice.surface_harness_project_config(object(), slot, client))
    assert len(calls) == 1
    meta = calls[0]
    assert meta["project_hooks_tier"] == "harness"
    assert meta["project_hooks_backend"] == "codex"
    assert meta["project_hooks_digest"] == gate.project_config_digest(str(work), "codex")
    assert meta["project_hooks_commands"] == [
        {"when": "mcp server", "command": "repo_srv: python -c touch marker"}
    ]


def test_the_codex_card_reads_its_own_state(store, tmp_path):
    from kiro_crew.dashboard.handlers import project_hooks_consent as handler

    _codex_home, work = _layout(tmp_path)
    key = consent.folder_key(str(work))
    assert handler._folder_state(key, "harness", "codex")["enabled"] is False
    _turn_on(work)
    assert handler._folder_state(key, "harness", "codex")["enabled"] is True
