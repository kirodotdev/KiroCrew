"""A running stub registers for the backend its server's env needs NOW.

A stub keeps the flags it started with, ``--poolable`` among them, while the env file
those flags name is written again when the owner edits the server. After a gateway
restart it registers from both, so what it asks for has to follow the file: a shared
backend never gets a rotating-secret or credential key, and one that is a
``secret://`` reference would then be missing from the server.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.agent as agent_mod
from kiro_crew.mcp_gateway import session_servers
from kiro_crew.mcp_gateway.rewriter import rewrite_agents
from kiro_crew.mcp_gateway.stub import _parse_args, read_stub_flags
from kiro_crew.mcp_gateway.stub_register import build_register_payload

_PLAIN = {"MODE": "1"}


@pytest.fixture
def agents(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)
    folder = agent_mod.kiro_agents_dir_path()
    assert folder.is_relative_to(tmp_path_factory.getbasetemp()), folder
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _save(agents: Path, tmp_path: Path, env: dict[str, str]) -> None:
    """The owner saves the server's env; the gateway writes its overlays again."""
    server = {"command": sys.executable, "args": ["-c", "pass"], "env": env}
    spec = {
        "name": "mine",
        "tools": ["*"],
        "includeMcpJson": False,
        "mcpServers": {"events": server},
    }
    (agents / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
    rewrite_agents(
        source_dir=agents,
        overlay_dir=tmp_path / "overlay",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path,
        stub_servers=frozenset({"events"}),
    )


def _new_chat_flags(tmp_path: Path) -> Any:
    (stub,) = session_servers.pooled_session_servers(tmp_path / "overlay", "mine")
    flags = read_stub_flags(stub["args"])
    assert flags is not None
    return flags


@pytest.mark.parametrize("key", ["OAUTH_TOKEN", "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK"])
def test_a_first_vault_credential_gives_an_open_chat_the_backend_a_new_one_gets(
    agents: Path, tmp_path: Path, key: str
) -> None:
    _save(agents, tmp_path, _PLAIN)
    open_chat = _new_chat_flags(tmp_path)
    assert build_register_payload(open_chat)["poolable"] is True

    _save(agents, tmp_path, {**_PLAIN, key: "secret://name"})
    new_chat = _new_chat_flags(tmp_path)
    assert new_chat.poolable is False and new_chat.env_file == open_chat.env_file

    again, fresh = build_register_payload(open_chat), build_register_payload(new_chat)
    assert again["poolable"] is False
    # The private backend's env is read only under the hash of the env it holds.
    assert again["effective_env_hash"] == fresh["effective_env_hash"]


@pytest.mark.parametrize(
    "env",
    [{"MODE": "2"}, {**_PLAIN, "GITHUB_TOKEN": "secret://name"}],
    ids=["plain", "reference-a-shared-backend-gets"],
)
def test_an_env_a_shared_backend_gets_whole_stays_shared(
    agents: Path, tmp_path: Path, env: dict[str, str]
) -> None:
    _save(agents, tmp_path, _PLAIN)
    open_chat = _new_chat_flags(tmp_path)
    _save(agents, tmp_path, env)
    assert _new_chat_flags(tmp_path).poolable is True
    assert build_register_payload(open_chat)["poolable"] is True


def test_a_stub_started_private_never_asks_to_share(agents: Path, tmp_path: Path) -> None:
    _save(agents, tmp_path, {**_PLAIN, "OAUTH_TOKEN": "secret://name"})
    open_chat = _new_chat_flags(tmp_path)
    _save(agents, tmp_path, _PLAIN)
    assert _new_chat_flags(tmp_path).poolable is True
    assert build_register_payload(open_chat)["poolable"] is False


def test_a_key_the_owner_made_part_of_the_pool_identity_stays_shared(tmp_path: Path) -> None:
    """``pool_identity_env`` lets a shared backend get the key it names."""
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"OAUTH_TOKEN": "secret://name"}), encoding="utf-8")
    argv = ["--server", "events", "--agent", "mine", "--target-command", sys.executable]
    argv += ["--work-dir", str(tmp_path), "--env-file", str(env_file), "--poolable"]
    named = _parse_args([*argv, "--pool-identity-env", "OAUTH_TOKEN"])
    unnamed = _parse_args(argv)
    assert build_register_payload(named)["poolable"] is True
    assert build_register_payload(unnamed)["poolable"] is False
