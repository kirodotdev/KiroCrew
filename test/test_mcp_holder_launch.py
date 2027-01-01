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
from kiro_crew.mcp_gateway.stub_register import build_register_payload, current_launch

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
    [{"env": {"MODE": "2"}}, {"env": {"KEY": "${vault:some-key}"}}],
    ids=["env", "credential"],
)
def test_an_edited_env_gives_the_register_a_new_chat_sends(
    agents: Path, tmp_path: Path, edit: dict[str, Any]
) -> None:
    _save(agents, tmp_path, args=["-c", "pass"])
    held = _held(tmp_path)
    assert with_current_launch(held, tmp_path / "overlay") is held

    _save(agents, tmp_path, args=["-c", "pass"], **edit)
    new = _new_chat_register(tmp_path)
    assert {f: held.register[f] for f in _LAUNCH} != {f: new[f] for f in _LAUNCH}
    got = with_current_launch(held, tmp_path / "overlay")
    # Only what is launched changes: whose session it is and what it may do stay.
    assert got.register == {**held.register, **{f: new[f] for f in (*_LAUNCH, "poolable")}}
    assert got == dataclasses.replace(held, register=got.register)


@pytest.mark.parametrize(
    "other",
    [{"args": ["-c", "pass", "v2"]}, {"command": "/bin/sh", "args": ["-c", "pass"]}],
    ids=["args", "command"],
)
def test_another_program_under_the_same_name_is_not_followed(
    agents: Path, tmp_path: Path, other: dict[str, Any]
) -> None:
    """The subscription's arguments and cursor were given to the first one."""
    _save(agents, tmp_path, args=["-c", "pass"])
    held = _held(tmp_path)
    _save(agents, tmp_path, **other)
    assert with_current_launch(held, tmp_path / "overlay") is held


def test_a_damaged_env_file_is_not_an_edit(agents: Path, tmp_path: Path) -> None:
    _save(agents, tmp_path, args=["-c", "pass"], env={"MODE": "1"})
    held = _held(tmp_path)
    (stub,) = session_servers.pooled_session_servers(tmp_path / "overlay", "mine")
    flags = read_stub_flags(stub["args"])
    assert flags is not None and flags.env_file
    Path(flags.env_file).write_text("{", encoding="utf-8")
    assert with_current_launch(held, tmp_path / "overlay") is held


def test_a_crewmates_server_is_read_from_its_sessions_overlay(
    agents: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(agents, tmp_path, args=["-c", "pass"], env={"MODE": "1"})
    (stub,) = session_servers.pooled_session_servers(tmp_path / "overlay", "mine")
    flags = read_stub_flags(stub["args"])
    assert flags is not None
    flags.agent = "crewmate:ada"
    asked: list[tuple[str, Any]] = []

    def _stubs(_dir: Path, agent: str, **kw: Any) -> list[dict[str, Any]]:
        asked.append((agent, kw["worker_session_key"]))
        return [stub]

    monkeypatch.setattr(session_servers, "pooled_session_servers", _stubs)
    monkeypatch.setattr("kiro_crew.mcp_gateway.stub.read_stub_flags", lambda _args: flags)
    register = {**build_register_payload(flags), "effective_env_hash": "before"}
    held = HolderSpec("dashboard:s", "C", "events", register, {})
    got = with_current_launch(held, tmp_path / "overlay")
    assert asked == [("kirocrew-mate-worker", "dashboard:s")]
    assert got.register["effective_env_hash"] != "before"
    # A stub of another crewmate is not this Register's.
    other = dataclasses.replace(held, register={**register, "agent_name": "crewmate:bo"})
    assert with_current_launch(other, tmp_path / "overlay") is other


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


def _open_chat_flags(tmp_path: Path) -> Any:
    (stub,) = session_servers.pooled_session_servers(tmp_path / "overlay", "mine")
    flags = read_stub_flags(stub["args"])
    assert flags is not None
    return flags


@pytest.mark.parametrize(
    ("before", "after"),
    [({}, {"MODE": "1"}), ({"MODE": "1"}, {}), ({"MODE": "1"}, {"MODE": "2"})],
    ids=["first setting", "last setting removed", "edit"],
)
def test_an_open_chats_stub_reads_the_launch_a_new_chat_registers(
    agents: Path, tmp_path: Path, before: dict[str, str], after: dict[str, str]
) -> None:
    """Its flags are from its start, so they must lead it to the env of any later save."""
    _save(agents, tmp_path, args=["-c", "pass"], env=before)
    flags = _open_chat_flags(tmp_path)
    started_with = current_launch(flags)

    _save(agents, tmp_path, args=["-c", "pass"], env=after)
    new = _new_chat_register(tmp_path)
    got = current_launch(flags)
    assert got == {field: new[field] for field in _LAUNCH}
    assert {f for f in _LAUNCH if got[f] != started_with[f]} == {"effective_env_hash"}


def test_a_shared_stub_does_not_follow_a_first_env_that_names_a_secret(
    agents: Path, tmp_path: Path
) -> None:
    """A new chat gets a backend of its own for it; a shared one starts without the key."""
    _save(agents, tmp_path, args=["-c", "pass"])
    flags = _open_chat_flags(tmp_path)
    assert flags.poolable
    _save(
        agents,
        tmp_path,
        args=["-c", "pass"],
        env={"MODE": "1", "AWS_ACCESS_NOTE": "secret://some-key"},
    )
    assert not _open_chat_flags(tmp_path).poolable
    with pytest.raises(ValueError) as refused:
        current_launch(flags)
    assert "some-key" not in str(refused.value)
    # A stub that already has a backend of its own is given the whole env.
    flags.poolable = False
    assert current_launch(flags)


def test_a_damaged_first_env_file_is_not_read_as_no_env(agents: Path, tmp_path: Path) -> None:
    _save(agents, tmp_path, args=["-c", "pass"])
    flags = _open_chat_flags(tmp_path)
    Path(flags.later_env_file).parent.mkdir(parents=True, exist_ok=True)
    Path(flags.later_env_file).write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        current_launch(flags)
