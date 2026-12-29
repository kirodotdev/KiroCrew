"""An opted-in or legacy KAS agent's ``mcp.json`` servers, one copy per chat.

The engine starts such an agent's file servers itself, one process for every chat on it, so
that chat had an engine of its own. With the runtime fabric on Kiro Crew declares the ones
the agent reaches in its block and the engine starts none. These pin that the agent gets the
tools the engine's own start gives it, that each chat gets its own copy, and which servers
stay the engine's.
"""

from __future__ import annotations

import errno
import json
import logging
import sys
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import test_kas_reopen_parking as parking_tests
import test_kas_settings_mcp_env as shadow_tests
from test_kas_settings_mcp_env import SESSION, URL, _snapshot, _stdio, _write

from kiro_crew.acp import kas_deferral_share_fabric as sharing
from kiro_crew.acp import kas_file_servers_fabric as ours
from kiro_crew.acp import kas_mcp_json_legacy
from kiro_crew.acp.kas_engine_native import engine_native
from kiro_crew.acp.kas_mcp_session_scope import SESSION_SCOPE_ENV, scope_stdio_servers
from kiro_crew.acp.kas_settings_mcp import (
    CREW_SETTINGS_MCP_KEY,
    declared_servers,
    excluded_whole,
    finish_settings_mcp,
)
from kiro_crew.acp.kas_settings_mcp_env import stamp_with_env_shadows
from kiro_crew.acp.types import METHOD_SESSION_LOAD
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings, _kas_pattern_matches
from kiro_crew.config import paths as paths_mod
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.fabric_session_verdict import Tri
from kiro_crew.start_priority import StartPriority

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

# The fixtures of that file, under the names the tests here ask for.
crew_home = shadow_tests.crew_home
settings = shadow_tests.settings
work = shadow_tests.work
_no_pooled_stub_read = parking_tests._no_pooled_stub_read


_TOOLS = ("read", "write", "drop")


def _entry(work, spec: dict[str, Any], *, legacy: bool = False, stubs=frozenset()) -> dict:
    """The stamped entry main's projection makes of agent ``a``."""
    entry = {
        "id": "a",
        "tools": spec.get("tools", ["*"]),
        "excludedTools": spec.get("excludedTools", []),
        "mcpServers": dict(spec.get("mcpServers", {})),
    }
    (out,) = stamp_with_env_shadows(
        [entry],
        "a",
        spec,
        work,
        stub_server_names=stubs,
        session_key=SESSION,
        legacy_mcp_json=legacy,
    )
    return out


def _declared(work, entry, *, stubs=frozenset(), key=SESSION):
    (out,) = ours.declared_by_crew(
        [entry],
        work,
        stub_server_names=stubs,
        session_key=key,
        engine_features=frozenset(),
        forward_ssh_auth_sock=False,
        scope_muted=None,
    )
    return out


def _started_by_engine(entry) -> set[str]:
    """The file servers KAS starts itself for *entry*: none switched off in the file, and
    none it is told to exclude."""
    stamp = entry[CREW_SETTINGS_MCP_KEY]
    on = {n for n in stamp["fileServers"] if not FILES.get(n, {}).get("disabled")}
    return on - excluded_whole(entry) - set(entry["mcpServers"])


def _tools_of(entry, files, stubs=frozenset()) -> set[str]:
    """The MCP tools KAS gives *entry*: of every server started, those its ``tools`` match and
    its ``excludedTools`` do not, and none a file entry's own ``disabledTools`` names."""
    wire = finish_settings_mcp(entry)
    given = set()
    engines = _started_by_engine(entry)
    for server in engines | set(wire["mcpServers"]) | set(stubs):
        off = files[server].get("disabledTools", []) if server in engines else []
        for tool in _TOOLS:
            tags = ("@mcp", f"@{server}", f"@{server}/{tool}")

            def held(patterns):
                return any(_kas_pattern_matches(p, f"id_{tool}", tags) for p in patterns)

            if held(wire["tools"]) and not held(wire["excludedTools"]) and tool not in off:
                given.add(f"{server}/{tool}")
    return given


FILES = {
    "plain": {"command": sys.executable, "args": ["-c", "pass"]},
    "envy": _stdio(A="${env:SHADOW_A}", B="${SHADOW_B}", C="c"),
    "trimmed": {**_stdio(A="x"), "disabledTools": ["drop", "wr*"]},
    "off": {**_stdio(), "disabled": True},
    "bridged": {"url": URL, "headers": {"A": "Bearer ${env:SHADOW_A}"}},
    "helper": {"url": URL, "headersHelper": ["/opt/tok", "--json"]},
}


@pytest.mark.parametrize("how", ["opted-in", "legacy"])
@pytest.mark.parametrize(
    "spec",
    [
        {"tools": ["*"]},
        {"tools": ["read"]},
        {"tools": ["read", "@plain", "@trimmed", "@off"]},
        {"tools": ["@plain/read", "@envy/wr*", "@bridged"]},
        {"tools": ["*"], "excludedTools": ["@plain", "@envy/drop"]},
        {"tools": ["*"], "excludedTools": ["@mcp"]},
        {"tools": ["*"], "mcpServers": {"plain": {"command": "mine"}}},
    ],
)
def test_the_agent_gets_the_tools_the_engines_own_start_gives(settings, work, spec, how):
    _write(settings / "mcp.json", FILES)
    before = _entry(
        work,
        {**spec, "includeMcpJson": True} if how == "opted-in" else spec,
        legacy=how == "legacy",
    )
    after = _declared(work, before)
    assert _tools_of(after, FILES) == _tools_of(before, FILES)
    assert _started_by_engine(after) == set() != _started_by_engine(before)
    assert after["tools"] == before["tools"]


def test_a_pooled_server_stays_the_sessions_stub(settings, work):
    _write(settings / "mcp.json", FILES)
    stubs = frozenset({"plain"})
    before = _entry(work, {"tools": ["*"], "includeMcpJson": True}, stubs=stubs)
    after = _declared(work, before, stubs=stubs)
    assert "plain" not in after["mcpServers"]
    assert _tools_of(after, FILES, stubs) == _tools_of(before, FILES, stubs)


def test_the_servers_it_connects_count_as_connecting_on_the_engine(settings, work):
    """The session's report declares only what the agent's file does."""
    _write(settings / "mcp.json", FILES)
    stubs = frozenset({"plain", "elsewhere"})
    spec = {"tools": ["@plain", "@envy", "@trimmed", "@mine"], "includeMcpJson": True}
    spec["mcpServers"] = {"mine": {"command": "x"}}
    entry = _declared(work, _entry(work, spec, stubs=stubs), stubs=stubs)
    handle = SimpleNamespace(kas_projected_agent="a", kas_registered_agents=[{"id": "b"}, entry])
    assert ours.connected_from_files(handle) == ("envy", "plain", "trimmed")
    del entry["mcpServers"]["trimmed"]  # a later step withheld it
    assert ours.connected_from_files(handle) == ("envy", "plain")
    assert ours.connected_from_files(None) == ()


def test_each_launch_is_the_files_own_and_each_chat_has_its_copy(settings, work):
    _write(settings / "mcp.json", FILES)
    entry = _declared(work, _entry(work, {"tools": ["*"], "includeMcpJson": True}))
    launch = _snapshot(entry, "envy")
    assert launch["command"] == sys.executable
    assert launch["env"] == {"A": "alpha-value", "B": "beta-value", "C": "c"}
    assert "alpha-value" not in json.dumps(entry)
    assert _snapshot(entry, "helper")["headers_helper"] == ["/opt/tok", "--json"]
    assert "/opt/tok" not in json.dumps(entry)
    chats = [scope_stdio_servers([entry], [], f"dashboard:chat-{n}-1")[0][0] for n in (1, 2)]
    for server in ("plain", "envy", "trimmed", "bridged", "helper"):
        scopes = [c["mcpServers"][server]["env"][SESSION_SCOPE_ENV] for c in chats]
        assert scopes[0] != scopes[1]


_NOT_OURS = {
    "cwd": {**_stdio(), "cwd": "/tmp"},
    "command-reference": {"command": "${HOME}/bin/x"},
    "args-reference": {**_stdio(), "args": ["${env:SHADOW_A}"]},
    "remote-sign-in": {"url": URL},
    "oauth": {"url": URL, "headers": {"A": "${env:SHADOW_A}"}, "oauth": {"clientId": "c"}},
    "engine-expands": {"url": URL, "headers": {"A": "${SHADOW_A}"}},
    "registry": {"type": "registry"},
    "tool-switch": {**_stdio(), "disabledTools": "all"},
}


@pytest.mark.parametrize("name", _NOT_OURS)
def test_a_server_crew_cannot_declare_leaves_the_engine_to_it(settings, work, name):
    _write(settings / "mcp.json", {"plain": FILES["plain"], "odd": _NOT_OURS[name]})
    spec = {"tools": ["*"], "includeMcpJson": True}
    entry = _entry(work, spec)
    assert _declared(work, entry) is entry
    assert ours.crew_can_declare(spec, work) is False
    # The same file does not matter to an agent that reaches only the other server.
    narrow = {**spec, "tools": ["read", "@plain"]}
    assert ours.crew_can_declare(narrow, work) is True
    assert _started_by_engine(_declared(work, _entry(work, narrow))) == set()


def test_a_server_of_the_chats_own_folder_stays_the_engines(settings, work):
    """It is held until the person approves it there, by a reader of the file."""
    _write(work / ".kiro" / "settings" / "mcp.json", {"plain": FILES["plain"]})
    spec = {"tools": ["@plain"], "includeMcpJson": True}
    assert ours.crew_can_declare(spec, work) is False
    assert ours.crew_can_declare(spec, None) is True


@pytest.mark.parametrize("text", ["{not json", json.dumps({"powers": {"mcpServers": {"p": {}}}})])
def test_a_file_that_cannot_be_read_or_adds_powers_stays_the_engines(settings, work, text):
    (settings / "mcp.json").write_text(text, encoding="utf-8")
    assert ours.crew_can_declare({"tools": ["read"], "includeMcpJson": True}, work) is False


def test_a_switch_the_projection_reads_and_the_engine_does_not(settings, work, monkeypatch):
    _write(settings / "mcp.json", {"plain": FILES["plain"]})
    monkeypatch.setattr(
        "kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", lambda: frozenset({"plain"})
    )
    assert ours.crew_can_declare({"tools": ["*"], "includeMcpJson": True}, work) is False


def test_a_launch_that_was_not_made_leaves_the_entry_alone(settings, work, monkeypatch):
    _write(settings / "mcp.json", {"plain": FILES["plain"]})
    entry = _entry(work, {"tools": ["*"], "includeMcpJson": True})
    monkeypatch.setattr("kiro_crew.acp.kas_agents._project_mcp_servers", lambda *a, **k: {})
    assert _declared(work, entry) is entry


def test_an_agent_that_does_not_opt_in_is_not_touched(settings, work):
    _write(settings / "mcp.json", FILES)
    entry = _entry(work, {"tools": ["*"]})
    assert _declared(work, entry) is entry and declared_servers({}) == []


@pytest.mark.parametrize(
    ("files", "tools", "expected"),
    [
        ({}, ["*"], Tri.NO),
        ({"plain": FILES["plain"]}, ["*"], Tri.NO),
        ({"odd": _NOT_OURS["cwd"]}, ["read"], Tri.NO),
        ({"odd": _NOT_OURS["cwd"]}, ["*"], Tri.YES),
    ],
)
@pytest.mark.parametrize("fields", [{"includeMcpJson": True}, {}], ids=["opted-in", "legacy"])
def test_the_verdict_asks_the_same_rule(settings, work, files, tools, expected, fields):
    _write(settings / "mcp.json", files)
    folder = paths_mod.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    spec = {"name": "mine", "prompt": "p", "tools": tools, "mcpServers": {}, **fields}
    (folder / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
    kas_mcp_json_legacy.list_path().unlink(missing_ok=True)
    assert engine_native("kas", "mine", work, "dashboard:chat-1-1790000001") is expected


@pytest.mark.parametrize("disk_full", [False, True])
def test_no_env_or_header_value_reaches_a_log_the_wire_or_an_engines_key(
    settings, work, monkeypatch, caplog, disk_full
):
    """They stay in the private launch file: never in a log line, the declared entry, a
    launcher's argument, or what a chat's engine is keyed by."""
    env, header, dropped = (f"planted-{n}-{uuid.uuid4().hex}" for n in ("env", "header", "object"))
    monkeypatch.setenv("SHADOW_A", header)
    _write(
        settings / "mcp.json",
        {
            "plain": _stdio(TOKEN=env, NESTED={"k": dropped}),
            "bridged": {"url": URL, "headers": {"A": "Bearer ${env:SHADOW_A}", "B": env}},
        },
    )

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device", "launch.json")

    if disk_full:
        monkeypatch.setattr("kiro_crew.acp.kas_env_launch._write_snapshot", full)
    caplog.set_level(logging.DEBUG)
    spec = {"tools": ["read", "@plain", "@bridged"], "includeMcpJson": True, "mcpServers": {}}
    after = _declared(work, _entry(work, spec))
    assert {"plain", "bridged"} <= after["mcpServers"].keys()
    [wire], _ = scope_stdio_servers([finish_settings_mcp(after)], [], "dashboard:chat-1-1")
    assert ours.crew_can_declare(spec, work) is True
    monkeypatch.setattr(sharing, "_spec", lambda *a: (spec, ()))
    key = sharing.deferral_surface(ToolSearchSettings(True), "a", work, "cron:job")
    assert key.startswith(sharing.SURFACE_PREFIX)
    seen = "\n".join([caplog.text, json.dumps(after), json.dumps(wire), key])
    assert not [value for value in (env, header, dropped) if value in seen]


def _excluded(params: dict[str, Any]) -> list[str]:
    return params["_meta"]["kiro"]["customAgents"][0].get("excludedTools", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("focus", [False, True], ids=["typed", "opened"])
@pytest.mark.parametrize("fabric", ["1", "0"])
async def test_a_reopen_parks_the_chat_with_the_servers_it_takes_out_excluded(
    tmp_path, monkeypatch, _no_pooled_stub_read, focus, fabric
):
    """Every reopen a person waits on goes this way: a resumed chat, one in a new gateway,
    one whose servers move to the front. The parking load drops the agent's declarations,
    and an ``mcp.json`` server of the name would then be the engine's to start."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, fabric)
    stub = {"name": "pooled", "command": "stub", "args": [], "env": []}
    monkeypatch.setattr(
        "kiro_crew.acp.runtime._pooled_session_servers_and_ref_spec",
        lambda *_a, **_k: ([stub], None, (), ()),
    )
    rt, wire = parking_tests._runtime(tmp_path), parking_tests._Wire()
    parking_tests._resumable(rt, monkeypatch, wire, tools=("fs_read", "@github", "@jira"))
    await rt.load_session(
        "",
        "sess-reopen",
        cwd=str(tmp_path),
        agent="kirocrew",
        start_priority=StartPriority.BACKGROUND if focus else StartPriority.FOREGROUND,
        focus_resume=focus,
    )
    parked, real = (p for m, p in wire.sent if m == METHOD_SESSION_LOAD)
    assert "mcpServers" not in parked["_meta"]["kiro"]["customAgents"][0]
    taken = {"@github", "@jira", "@pooled"}
    assert (taken <= set(_excluded(parked))) is (fabric == "1")
    # The load that follows sends the agent whole again.
    assert not taken & set(_excluded(real))
    assert real["_meta"]["kiro"]["customAgents"][0]["mcpServers"].keys() == {"github", "jira"}


def test_the_parked_agent_keeps_its_own_exclusions_and_the_callers_load_is_not_changed():
    own = {"id": "a", "excludedTools": ["@x/y"], "mcpServers": {"mcp": {}, "files": {}}}
    load = {"mcpServers": [], "_meta": {"kiro": {"customAgents": [own]}}}
    before = json.dumps(load)
    bare = {"id": "a", "excludedTools": ["@x/y"], "includeMcpJson": False}
    out = ours.parked_without_files(bare, load)
    # ``@mcp`` would be every MCP tool to the engine.
    assert out == {**bare, "excludedTools": ["@x/y", "@files", "@mcp/*"]}
    assert json.dumps(load) == before and bare["excludedTools"] == ["@x/y"]
