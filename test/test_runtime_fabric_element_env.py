"""A Crew server a harness starts carries its gateway's frozen Runtime Fabric switch.

``control_plane_instance_env`` names which gateway a Crew server belongs to; with the
fabric on it also carries ``KIROCREW_RUNTIME_FABRIC=1``, so a server whose launcher
clears the environment (codex) reads the value its gateway runs by. Off it writes
nothing, so every element is main's. A spec cannot set the variable itself: the
reserved ``KIROCREW_`` namespace is dropped on the element and the disk paths, and
on the element path Crew's own value is merged last.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.agent_materialization import managed_mcp
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.providers.mirrors import identity

PORT = 47211
CORE = "kirocrew-core"


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


@pytest.fixture(autouse=True)
def _bound_port(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_BOUND_PORT", str(PORT))
    _floor_monkeypatch.delenv("KIROCREW_PORT", raising=False)


def _env(element: dict[str, Any]) -> dict[str, str]:
    return {p["name"]: p["value"] for p in element.get("env") or []}


def _files(root: Path) -> list[str]:
    return sorted(str(p) for p in root.rglob("*"))


@pytest.mark.parametrize("home", [None, "override-home"])
def test_the_instance_and_identity_env_are_mains_off_and_carry_the_value_on(
    fabric, home, tmp_path, monkeypatch
):
    pinned = {"KIROCREW_HOME": str(tmp_path / home)} if home else {}
    monkeypatch.setattr(managed_mcp, "_managed_mcp_env", lambda: dict(pinned))
    main = {**pinned, "KIROCREW_BOUND_PORT": str(PORT)}
    added = {RUNTIME_FABRIC_ENV: "1"} if fabric else {}
    assert identity.control_plane_instance_env(label="codex") == {**main, **added}
    env = identity.control_plane_identity_env("dashboard:chat-1", "", label="codex")
    assert env == {**main, **added, "KIROCREW_SESSION_KEY": "dashboard:chat-1"}


#: An element whose declared env tries to set the switch, as a hand-edited spec could.
def _declared(value: str) -> dict[str, Any]:
    return {
        "name": CORE,
        "command": "kirocrew",
        "args": ["mcp-core"],
        "env": [{"name": RUNTIME_FABRIC_ENV, "value": value}],
    }


def _pi(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from kiro_crew.acp.client_mcp_array import _broker_only_spec_mounts

    client = SimpleNamespace(
        _session_key="dashboard:chat-1", _channel_id="", _stub_session_token=""
    )
    projection = SimpleNamespace(servers=elements, disabled_tools=())
    return _broker_only_spec_mounts(client, projection)  # type: ignore[arg-type]


def _codex(elements):
    from kiro_crew.providers.mirrors.codex import codex_elements

    return codex_elements(elements, session_key="dashboard:chat-1")


def _opencode(elements):
    from kiro_crew.providers.mirrors.opencode import opencode_elements

    return opencode_elements(elements, session_key="dashboard:chat-1")


def _mimocode(elements):
    from kiro_crew.providers.mirrors.mimocode import mimocode_elements

    return mimocode_elements(elements, session_key="dashboard:chat-1")


@pytest.mark.parametrize("build", [_codex, _opencode, _mimocode, _pi], ids=lambda f: f.__name__)
@pytest.mark.parametrize("declared", [None, "0", "1"])
def test_each_mirrors_control_plane_carries_only_crews_value(fabric, build, declared, tmp_path):
    """On, Crew's value wins over a declared one; off, Crew writes none.

    Off, an element that already carries the name keeps it as given: the mirror adds
    and overrides nothing. A spec's own value never gets this far, because the shared
    translation drops the reserved namespace first (the two tests below)."""
    element = _declared(declared) if declared else {**_declared("x"), "env": []}
    before = _files(tmp_path)
    (core,) = [e for e in build([element]) if e["name"] == CORE]
    env = _env(core)
    if fabric:
        assert env[RUNTIME_FABRIC_ENV] == "1"
    elif declared is None:
        assert RUNTIME_FABRIC_ENV not in env
    else:
        assert env[RUNTIME_FABRIC_ENV] == declared
        assert [p["name"] for p in core["env"]].count(RUNTIME_FABRIC_ENV) == 1
    assert _files(tmp_path) == before


def test_a_declared_value_never_reaches_the_translated_element(fabric):
    """The shared translation replaces the control plane from the managed launch, and a
    spec-described server's env drops the reserved namespace (``sanitize_spec_env``)."""
    from kiro_crew.env import sanitize_spec_env

    assert RUNTIME_FABRIC_ENV not in sanitize_spec_env([(RUNTIME_FABRIC_ENV, "1")])


def test_the_disk_path_drops_a_declared_value(fabric):
    """``_enforce_managed_mcp_ownership`` scrubs the reserved namespace from the entry it
    writes, so a spec on disk cannot hand a managed server the switch."""
    entry: dict[str, Any] = {"command": "kirocrew", "args": ["mcp-core"]}
    spec = {"env": {RUNTIME_FABRIC_ENV: "1", "OTHER": "kept"}}
    managed_mcp._enforce_managed_mcp_ownership(entry, spec, False, auto_approve="own")
    assert RUNTIME_FABRIC_ENV not in (entry.get("env") or {})


def test_a_codex_server_element_and_stub_carry_the_value_through_the_projection(
    fabric, tmp_path, monkeypatch
):
    import codex_session_mcp_helpers as helpers

    from kiro_crew import agent as agent_mod
    from kiro_crew.acp import session_mcp
    from kiro_crew.providers.mirrors.codex import codex_projection

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    managed = {CORE: dict(helpers._CORE), "kirocrew-cron": dict(helpers._CRON)}
    monkeypatch.setattr(session_mcp, "managed_mcp_spec_entry", lambda name, **_k: managed.get(name))
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    declared = {**helpers._CORE, "env": {RUNTIME_FABRIC_ENV: "0" if fabric else "1"}}
    helpers._write_spec(
        agents, servers={CORE: declared, "kirocrew-cron": dict(helpers._CRON)}, tools=["*"]
    )
    stub = {"name": CORE, "command": "/stub", "args": [], "type": "stdio", "env": []}
    before = _files(tmp_path)
    for stubs in ([], [stub]):
        out = codex_projection(
            "kirocrew",
            stub_server_names=tuple(s["name"] for s in stubs),
            stub_elements=stubs,
            session_key="dashboard:chat-1",
        ).params["mcpServers"]
        (core,) = [e for e in out if e["name"] == CORE]
        assert _env(core).get(RUNTIME_FABRIC_ENV) == ("1" if fabric else None), stubs
    assert _files(tmp_path) == before


@pytest.mark.parametrize("home", [None, "override-home"])
@pytest.mark.parametrize("server", ["dispatch", "panel"])
def test_a_member_element_is_mains_off_and_carries_the_value_on(
    fabric, home, server, tmp_path, monkeypatch
):
    """The member mounts build their env from scratch (``_member_session_element``),
    from gateway state only: no spec env reaches them, so Crew's value is the only one."""
    from kiro_crew import agent as agent_mod
    from kiro_crew import members

    pinned = {"KIROCREW_HOME": str(tmp_path / home)} if home else {}
    monkeypatch.setattr(agent_mod, "_managed_mcp_env", lambda: dict(pinned))
    monkeypatch.setattr(
        agent_mod, "_kirocrew_mcp_invocation", lambda sub: ("kirocrew", [sub]), raising=False
    )
    build = (
        members.member_dispatch_session_server
        if server == "dispatch"
        else members.member_panel_session_server
    )
    before = _files(tmp_path)
    entry = build("dashboard:member-x", "tok")
    assert entry is not None
    main = [
        *({"name": k, "value": v} for k, v in pinned.items()),
        {"name": "KIROCREW_STUB_SESSION_TOKEN", "value": "tok"},
        {"name": "KIROCREW_SESSION_KEY", "value": "dashboard:member-x"},
        {"name": "KIROCREW_BOUND_PORT", "value": str(PORT)},
    ]
    added = [{"name": RUNTIME_FABRIC_ENV, "value": "1"}] if fabric else []
    assert entry["env"] == main + added
    assert _files(tmp_path) == before
