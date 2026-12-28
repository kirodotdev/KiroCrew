"""The MCP tool lists say what the default agent runs unasked, and Ask takes it away.

A server added on the MCP Servers page gets a whole-server grant in the default agent's
``allowedTools``, which the per-tool grant list does not hold. ``GET
/api/security/tool-grants`` says so, and ``/remove`` (the page's Ask) makes that one tool
ask while the server's other tools keep running as they did. Every case runs the real
agent-spec rebuild, because the rebuild is what writes the grant back.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import agent as agent_mod
from kiro_crew.dashboard.handlers import mcp
from kiro_crew.dashboard.handlers.tool_grants import api_tool_grant_remove, api_tool_grants_list
from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

#: ``mcp_provenance.ASK_TOOLS_KEY``.
ASK_TOOLS_KEY = "x-kirocrew-ask-tools"
#: A command every machine running the suite has, so the rebuild resolves it.
_ENTRY = {"command": sys.executable, "args": ["-c", "pass"]}
_TOOLS = ["add", "read", "word"]


@pytest.fixture()
def env(tmp_path, monkeypatch) -> dict[str, Path]:
    """A throwaway project, data home and agents dir for ``rebuild_agent_config``."""
    from kiro_crew.apps import bridges

    project = tmp_path / "project" / "agents"
    project.mkdir(parents=True)
    (project / "defaults.json").write_text(
        json.dumps({"name": "kirocrew", "tools": ["@kirocrew-core"]}), encoding="utf-8"
    )
    (project / "prompt.md").write_text("prompt", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "project"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    kiro_dir = tmp_path / ".kiro" / "agents"
    kiro_dir.mkdir(parents=True)
    spec_path = kiro_dir / "kirocrew.json"
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", kiro_dir)
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: kiro_dir)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "kiro-cli-mcp.json")
    monkeypatch.setattr(agent_mod, "_CC_MCP_JSON", tmp_path / "absent-cc.json")
    monkeypatch.setattr(bridges, "_mcp_json_path", lambda: spec_path)
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: list(_TOOLS))
    return {"spec": spec_path, "store": home / "mcp.json", "home": home}


def _add(env, name: str = "notes") -> None:
    env["store"].write_text(json.dumps({"mcpServers": {name: _ENTRY}}), encoding="utf-8")
    agent_mod.rebuild_agent_config()


def _allowed(env, name: str = "notes") -> list[str]:
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    return sorted(t for t in spec.get("allowedTools", []) if t.startswith(f"@{name}"))


@web.middleware
async def _owner(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _client() -> TestClient:
    app = web.Application(middlewares=[_owner])
    app["state"] = types.SimpleNamespace(owner_id="", sessions=None)
    app.router.add_get("/api/security/tool-grants", api_tool_grants_list)
    app.router.add_post("/api/security/tool-grants/remove", api_tool_grant_remove)
    app.router.add_post("/api/mcp/toggle", mcp.api_mcp_toggle)
    app.router.add_post("/api/mcp/toggle-all", mcp.api_mcp_toggle_all)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
async def test_a_page_added_server_reads_as_allowed_and_ask_changes_one_tool(env):
    _add(env)
    assert _allowed(env) == ["@notes"]
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert (listed["grants"], listed["agentAllows"], listed["askRefusal"]) == ([], ["*"], "")
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        body = await resp.json()
    assert resp.status == 200, body
    assert sorted(body["agentAllows"]) == ["read", "word"] and body["askRefusal"] == ""
    # The next rebuild, whatever caused it, must not hand the grant back.
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read", "@notes/word"]
    store = json.loads(env["store"].read_text(encoding="utf-8"))["mcpServers"]
    assert store == {"notes": {**_ENTRY, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add"]}}


@pytest.mark.asyncio
async def test_ask_on_a_second_tool_leaves_the_rest_alone(env):
    _add(env)
    async with _client() as client:
        for tool in ("add", "read"):
            resp = await client.post(
                "/api/security/tool-grants/remove", json={"ref": f"@notes/{tool}"}
            )
            assert resp.status == 200
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/word"]


@pytest.mark.asyncio
async def test_switching_the_server_off_and_on_keeps_ask_on_the_chosen_tool_alone(env, monkeypatch):
    _add(env)
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 200
    store = json.loads(env["store"].read_text(encoding="utf-8"))
    for switched_off in (True, False):
        store["mcpServers"]["notes"]["disabled"] = switched_off
        env["store"].write_text(json.dumps(store), encoding="utf-8")
        agent_mod.rebuild_agent_config()
        assert _allowed(env) == ([] if switched_off else ["@notes/read", "@notes/word"])
    # A tool the server gains runs as its other tools do.
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [*_TOOLS, "write"]
    )
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read", "@notes/word", "@notes/write"]


def test_a_card_added_server_under_the_same_launch_keeps_every_tool_on_ask() -> None:
    from kiro_crew.mcp_provenance import asked_by_mount

    asking = {**_ENTRY, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add"]}
    carded = {**_ENTRY, MOUNT_ONLY_KEY: True}
    both = frozenset({"a", "b"})
    mounts = {"a": "a", "b": "a"}
    assert asked_by_mount({"a": asking, "b": asking}, mounts, both) == {"a": {"add"}}
    assert asked_by_mount({"a": asking, "b": carded}, mounts, both) == {}
    # The list alone, with no stamp, says nothing.
    assert asked_by_mount({"a": {**_ENTRY, ASK_TOOLS_KEY: []}}, {"a": "a"}, frozenset()) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["team:notes", "notes@latest"])
@pytest.mark.parametrize("path", ["/api/mcp/toggle", "/api/mcp/toggle-all"])
async def test_the_switch_gives_the_other_tools_their_grants_back(env, monkeypatch, path, server):
    """The page's switches edit the spec with no rebuild of their own after them."""
    from kiro_crew.dashboard.handlers import agents, mcp_config_files

    kiro_global = env["home"] / "kiro-global.json"
    for owner in (mcp_config_files, mcp):
        monkeypatch.setattr(owner, "_global_mcp_json", lambda: kiro_global)
    monkeypatch.setattr(mcp, "_mcp_lock_path", lambda: env["home"] / "mcp.lock")
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", kiro_global)
    monkeypatch.setattr(agents, "_installed_agent_config", lambda: env["spec"])
    # A name with a colon or an at sign is a legal one on the page.
    entry = {**_ENTRY, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add"]}
    env["store"].write_text(json.dumps({"mcpServers": {server: entry}}), encoding="utf-8")
    kiro_global.write_text(json.dumps({"mcpServers": {server: {}}}), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    others = [f"@{server}/read", f"@{server}/word"]
    assert _allowed(env, server) == others
    async with _client() as client:
        for enabled, granted in ((False, []), (True, others)):
            resp = await client.post(path, json={"name": server, "enabled": enabled})
            assert resp.status == 200, await resp.text()
            assert _allowed(env, server) == granted


def test_a_grant_of_a_server_with_an_at_sign_is_read_as_that_server_and_tool_alone() -> None:
    """The sign that opens a reference is also a part of the name here."""
    from kiro_crew.agent_sdk import mcp_grant_pattern
    from kiro_crew.dashboard import agent_spec_grants

    ref = "@playwright@latest/click"
    assert mcp_grant_pattern(ref) == "playwright@latest/click"
    read_as = {
        server: agent_spec_grants._tool_part(ref, server)
        for server in ("playwright@latest", "playwright", "latest", "@playwright@latest")
    }
    assert read_as == {
        "playwright@latest": "click",
        "playwright": "",
        "latest": "",
        "@playwright@latest": "",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", [[], ["@notes/word"]])
async def test_a_tool_that_asked_before_still_asks(env, monkeypatch, denied):
    """Only what ran without a card keeps its grant when one tool is set to Ask, with a
    deny rule on a third tool too."""
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [*_TOOLS, "slow"])
    (env["home"] / "config.json").write_text(
        json.dumps({"hooks": {"auto_deny_tools": denied}}), encoding="utf-8"
    )
    _add(env)
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    spec["allowedTools"] = ["@notes/add", "@notes/read"]
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 200
    assert _allowed(env) == ["@notes/read"]
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read"]
    if denied:
        return  # beside a deny rule every rebuild grants what the server gains
    # Nor does a tool the server gains start to run unasked.
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [*_TOOLS, "slow", "write"]
    )
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read"]


@pytest.mark.asyncio
async def test_a_choice_that_could_not_be_saved_leaves_the_grant_in_place(env, monkeypatch):
    _add(env)
    before = env["spec"].read_bytes()
    monkeypatch.setattr(mcp, "_replace_kirocrew_spec", lambda *a: False)
    async with _client() as client:
        for _ in range(2):
            resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
            assert resp.status == 500
    assert env["spec"].read_bytes() == before


@pytest.mark.asyncio
async def test_another_agent_harness_is_said_to_ask(env):
    """It takes no grant from the spec, so each of its calls shows a card."""
    _add(env)
    config = {
        "agent": {"acp_backend": "claude"},
        "hooks": {"auto_approve_tool_identities": ["@notes/add"]},
    }
    (env["home"] / "config.json").write_text(json.dumps(config), encoding="utf-8")
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert (listed["agentAllows"], listed["askRefusal"]) == ([], "")
        # A chat can still run on Kiro Agent, so Ask takes the spec's grant as well.
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert (resp.status, (await resp.json())["grants"]) == (200, [])
    assert _allowed(env) == ["@notes/read", "@notes/word"]


@pytest.mark.asyncio
async def test_ask_also_takes_a_card_grant_of_the_same_tool(env, monkeypatch):
    """Both places can hold the tool; Ask leaves neither."""
    (env["home"] / "config.json").write_text(
        json.dumps({"hooks": {"auto_approve_tool_identities": ["@notes/add"]}}), encoding="utf-8"
    )
    _add(env)
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        body = await resp.json()
    assert resp.status == 200, body
    assert body["grants"] == [] and "add" not in body["agentAllows"]


@pytest.mark.asyncio
async def test_a_grant_the_rebuild_would_write_back_offers_no_ask(env):
    """The server is in the spec but not in the page's own file (an app's, Kiro Crew's)."""
    _add(env)
    env["store"].write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    before = env["spec"].read_bytes()
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        code = (await resp.json())["code"]
    assert (listed["agentAllows"], listed["askRefusal"]) == (["*"], "allowed_elsewhere")
    assert (resp.status, code) == (409, "allowed_elsewhere")
    assert env["spec"].read_bytes() == before


@pytest.mark.asyncio
async def test_ask_that_does_not_hold_is_not_reported_as_done(env, monkeypatch):
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    monkeypatch.setattr(agent_spec_grants, "_ask_in_spec", lambda *a: None)
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.rebuild_agent_spec", lambda c: False)
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
    assert resp.status == 500


@pytest.mark.asyncio
async def test_ask_by_a_teammate_whose_access_ended_writes_nothing(env, monkeypatch):
    _add(env)
    before = env["store"].read_bytes(), env["spec"].read_bytes()
    monkeypatch.setattr(
        "kiro_crew.dashboard.deny_override.teammate_still_acting", lambda *a, **k: False
    )
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
    assert resp.status == 403
    assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before


def test_a_wider_pattern_is_split_into_the_other_tools_it_covered(env):
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    spec["allowedTools"] = ["fs_read", "@notes/*d", "@other/add"]
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    assert agent_spec_grants.allowed_tools("notes") == ["*d"]
    agent_spec_grants._ask_in_spec(
        "notes", "add", _TOOLS + ["old"], lambda: True, lambda held: None
    )
    kept = json.loads(env["spec"].read_text(encoding="utf-8"))["allowedTools"]
    assert kept == ["fs_read", "@other/add", "@notes/read", "@notes/word", "@notes/old"]


def test_a_grant_that_stays_is_not_copied_into_single_tools(env):
    """Removing the pattern by hand later must still take its tools' grant away."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    spec["allowedTools"] = ["@notes/add", "@notes/*d*"]
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    agent_spec_grants._ask_in_spec("notes", "word", _TOOLS, lambda: True, lambda held: None)
    kept = json.loads(env["spec"].read_text(encoding="utf-8"))["allowedTools"]
    assert kept == ["@notes/add", "@notes/read"]


@pytest.mark.asyncio
async def test_ask_without_a_tool_list_writes_nothing(env, monkeypatch):
    """Which other tools to keep allowed is not known, so none of them may start to ask."""
    _add(env)
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: None)
    monkeypatch.setattr("kiro_crew.mcp_tool_names_store.remembered_tool_names", lambda name: [])
    before = env["store"].read_bytes(), env["spec"].read_bytes()
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 500
        assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before
        # The list the last check left on disk serves after a restart.
        monkeypatch.setattr(
            "kiro_crew.mcp_tool_names_store.remembered_tool_names", lambda name: list(_TOOLS)
        )
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 200
    assert _allowed(env) == ["@notes/read", "@notes/word"]


@pytest.mark.asyncio
async def test_a_tool_the_entry_approves_itself_is_not_said_to_ask(env, monkeypatch):
    monkeypatch.setitem(_ENTRY, "autoApprove", ["add"])
    _add(env)
    before = env["spec"].read_bytes()
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert (resp.status, (await resp.json())["code"]) == (409, "allowed_elsewhere")
        assert env["spec"].read_bytes() == before
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/read"})
        assert resp.status == 200
    # And the lists say so with no other grant left for it.
    spec = json.loads(before)
    spec["allowedTools"] = []
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    from kiro_crew.dashboard import agent_spec_grants

    assert agent_spec_grants.allowed_tools("notes") == ["add"]


@pytest.mark.asyncio
async def test_an_unreadable_spec_is_an_error_and_not_an_empty_grant_list(env):
    _add(env)
    env["spec"].write_text("{", encoding="utf-8")
    async with _client() as client:
        listed = await client.get("/api/security/tool-grants?server=notes")
        asked = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert (listed.status, asked.status) == (500, 500)
        assert (await asked.json())["code"] == "agent_spec_unreadable"


@pytest.mark.asyncio
async def test_a_card_grant_goes_though_another_setting_allows_the_tool(env):
    (env["home"] / "config.json").write_text(
        json.dumps({"hooks": {"auto_approve_tool_identities": ["@notes/add"]}}), encoding="utf-8"
    )
    _add(env)
    env["store"].write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        body = await resp.json()
    assert resp.status == 200, body
    assert (body["grants"], body["agentAllows"]) == ([], ["*"])


@pytest.mark.asyncio
async def test_ask_works_beside_a_deny_rule_on_another_tool(env):
    (env["home"] / "config.json").write_text(
        json.dumps({"hooks": {"auto_deny_tools": ["@notes/word"]}}), encoding="utf-8"
    )
    _add(env)
    assert _allowed(env) == ["@notes/add", "@notes/read"]
    async with _client() as client:
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 200, await resp.text()
    assert _allowed(env) == ["@notes/read"]
    store = json.loads(env["store"].read_text(encoding="utf-8"))["mcpServers"]
    assert store["notes"][ASK_TOOLS_KEY] == [
        "add"
    ]  # the denied tool is the rule's, not this list's
    # Without the page's own entry the next rebuild would grant it again.
    env["store"].write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    from kiro_crew.dashboard import agent_spec_grants

    assert agent_spec_grants.ask_refusal("notes", ["read"]) == "allowed_elsewhere"


def test_the_spec_is_edited_under_the_lock_its_other_writers_take(env, monkeypatch):
    from kiro_crew.agent_parts import spec_files
    from kiro_crew.dashboard import agent_spec_grants
    from kiro_crew.dashboard.handlers import agents

    _add(env)
    held: list[bool] = []
    write = agents._write_installed_config

    def _write(path, cfg):
        held.append(bool(spec_files._HELD_SPEC_LOCKS.__dict__.get("paths")))
        write(path, cfg)

    monkeypatch.setattr(agents, "_write_installed_config", _write)
    agent_spec_grants._ask_in_spec("notes", "add", _TOOLS, lambda: True, lambda held: None)
    assert held == [True]


def test_an_entry_the_ceiling_withholds_is_not_reported(env, monkeypatch):
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    monkeypatch.setattr("kiro_crew.platform.governance.may_skip_gate_now", lambda ref: False)
    assert agent_spec_grants.allowed_tools("notes") == []
