"""``with_current_launch``: a holder's Register follows an edit of its server.

The overlay is a real rewrite of a real agent file, and what is compared with it is the
Register the stub of a new chat would send.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.agent as agent_mod
from kiro_crew.mcp_gateway import session_servers
from kiro_crew.mcp_gateway.holder_launch import with_current_launch
from kiro_crew.mcp_gateway.resource_holder import HolderSpec
from kiro_crew.mcp_gateway.rewriter import rewrite_agents
from kiro_crew.mcp_gateway.stub import read_stub_flags
from kiro_crew.mcp_gateway.stub_register import build_register_payload

_LAUNCH = ("command_args_hash", "effective_env_hash", "work_dir", "binary_version")


@pytest.fixture
def agents(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)
    folder = agent_mod.kiro_agents_dir_path()
    assert folder.is_relative_to(tmp_path_factory.getbasetemp()), folder
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _save(agents: Path, tmp_path: Path, **server: Any) -> None:
    """The owner saves the server; the gateway writes its overlays again."""
    servers = {"events": {"command": sys.executable, **server}} if server else {}
    spec = {"name": "mine", "tools": ["*"], "includeMcpJson": False, "mcpServers": servers}
    (agents / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
    rewrite_agents(
        source_dir=agents,
        overlay_dir=tmp_path / "overlay",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path,
        stub_servers=frozenset({"events"}),
    )


def _new_chat_register(tmp_path: Path) -> dict[str, Any]:
    (stub,) = session_servers.pooled_session_servers(tmp_path / "overlay", "mine")
    flags = read_stub_flags(stub["args"])
    assert flags is not None
    return build_register_payload(flags)


def _held(tmp_path: Path) -> HolderSpec:
    return HolderSpec("dashboard:s", "C", "events", _new_chat_register(tmp_path), {})


@pytest.mark.parametrize(
    "edit",
    [{"args": ["-c", "pass", "v2"]}, {"args": ["-c", "pass"], "env": {"MODE": "2"}}],
    ids=["args", "env"],
)
def test_an_edited_server_gives_the_register_a_new_chat_sends(
    agents: Path, tmp_path: Path, edit: dict[str, Any]
) -> None:
    _save(agents, tmp_path, args=["-c", "pass"])
    held = _held(tmp_path)
    assert with_current_launch(held, tmp_path / "overlay") is held

    _save(agents, tmp_path, **edit)
    new = _new_chat_register(tmp_path)
    assert {f: held.register[f] for f in _LAUNCH} != {f: new[f] for f in _LAUNCH}
    got = with_current_launch(held, tmp_path / "overlay")
    # Only what is launched changes: whose session it is and what it may do stay.
    assert got.register == {**held.register, **{f: new[f] for f in _LAUNCH}}
    assert got == dataclasses.replace(held, register=got.register)


def test_a_server_the_overlay_does_not_hold_keeps_its_register(
    agents: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(agents, tmp_path, args=["-c", "pass"])
    held = _held(tmp_path)
    nameless = dataclasses.replace(held, register={**held.register, "agent_name": ""})
    assert with_current_launch(nameless, tmp_path / "overlay") is nameless
    assert with_current_launch(held, tmp_path / "nowhere") is held

    def _unreadable(*_a: Any, **_k: Any) -> Any:
        raise OSError("gone")

    monkeypatch.setattr(session_servers, "pooled_session_servers", _unreadable)
    assert with_current_launch(held, tmp_path / "overlay") is held
