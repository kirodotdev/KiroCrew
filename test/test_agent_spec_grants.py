"""The MCP tool lists say what the default agent runs unasked, and Ask takes it away.

A server added on the MCP Servers page gets a whole-server grant in the default agent's
``allowedTools``, which the per-tool grant list does not hold. ``GET
/api/security/tool-grants`` says so, and ``/remove`` (the page's Ask) makes that one tool
ask while the server's other tools keep running as they did. Every case runs the real
agent-spec rebuild, because the rebuild is what writes the grant back.
"""

from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import agent as agent_mod
from kiro_crew import agent_sdk
from kiro_crew.dashboard.handlers import mcp, tool_grants
from kiro_crew.dashboard.handlers.tool_grants import api_tool_grant_remove, api_tool_grants_list
from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

#: ``mcp_provenance.ASK_TOOLS_KEY``.
ASK_TOOLS_KEY = "x-kirocrew-ask-tools"
#: ``mcp_provenance.CHOSEN_TOOLS_KEY``.
CHOSEN_TOOLS_KEY = "x-kirocrew-chosen-tools"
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
    # What a check of the server would leave, which also keeps whom it asked.
    monkeypatch.setattr(
        "kiro_crew.dashboard.agent_spec_grants._checked_tools",
        lambda name: agent_sdk.cached_mcp_tool_names(name) or None,
        raising=False,
    )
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
    if later := getattr(tool_grants, "api_tool_grants_later", None):
        app.router.add_post("/api/security/tool-grants/later", later)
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
    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.locked) == (["add", "read", "word"], [])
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
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tool_list")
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

    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.locked) == (["add"], ["add"])
    assert _by(held.locked_by) == ["autoApprove (mcp.json)"]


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
    monkeypatch.setattr("kiro_crew.acp.kas_auto_approve.may_skip_gate_now", lambda ref: False)
    assert agent_spec_grants.unasked("notes").tools == []


def _by(sources: list[str]) -> list[str]:
    """*sources* with each path cut down to its file name."""
    return [re.sub(r"[^(]*[/\\\\]", "", source) for source in sources]


def _hooks(env, **hooks) -> None:
    (env["home"] / "config.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")


def _edit_spec(env, **fields) -> None:
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    env["spec"].write_text(json.dumps({**spec, **fields}), encoding="utf-8")


def _rules(effect: str, *match: str, exclude: tuple[str, ...] = ()) -> dict:
    rule = {"capability": "mcp", "match": list(match), "effect": effect}
    return {"rules": [{**rule, "exclude": list(exclude)} if exclude else rule]}


async def _answers(tool: str) -> tuple[dict, int, dict]:
    """The page's answer for ``notes``, then what choosing Ask for *tool* answers."""
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": f"@notes/{tool}"})
        return listed, resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["operator", "authored", "every tool"])
async def test_a_tool_another_setting_allows_is_not_said_to_ask(env, by):
    """An operator pattern, a rule an author wrote and ``*`` each run the tool without a
    card whatever this page takes out of ``allowedTools``."""
    if by == "operator":
        _hooks(env, auto_approve_tools=["@notes/*"])
    _add(env)
    if by == "authored":
        # ``word`` is left to the page's own grant.
        _edit_spec(env, permissions=_rules("allow", "notes/*", exclude=("notes/word",)))
    elif by == "every tool":
        _edit_spec(env, allowedTools=["*"])
    before = env["store"].read_bytes(), env["spec"].read_bytes()
    listed, status, body = await _answers("add")
    locked = ["add", "read"] if by == "authored" else ["*"]
    assert (listed["agentAllows"], listed["askLocked"]) == (["*"], locked)
    assert listed["askRefusal"] == ("" if by == "authored" else "allowed_elsewhere")
    source = "hooks.auto_approve_tools (config.json)" if by == "operator" else "kirocrew.json"
    assert _by(listed["askLockedBy"]) == [source]
    assert (status, body["code"]) == (409, "allowed_elsewhere")
    assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before
    if by == "authored":
        _listed, status, body = await _answers("word")
        assert (status, body["agentAllows"], body["askLocked"]) == (200, ["add", "read"], locked)


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["confirm", "deny", "authored ask"])
async def test_a_rule_that_makes_a_tool_ask_outranks_what_allows_it(env, hold):
    patterns = {"auto_approve_tools": ["@notes/*"]}
    if hold == "confirm":
        _hooks(env, **patterns, confirm_tools=["@notes/add"])
    elif hold == "deny":
        _hooks(env, **patterns, auto_deny_tools=["@notes/add"])
    _add(env)
    if hold == "authored ask":
        _edit_spec(env, permissions=_rules("ask", "notes/add"))
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
    assert listed["agentAllows"] == ["read", "word"]


@pytest.mark.parametrize(
    ("rule", "word_runs"),
    [
        # A bracket or a brace is itself to Kiro Agent, so these name no tool of ``notes``.
        (_rules("ask", "github/{create,delete}_*"), True),
        (_rules("deny", "github/[a-z]*"), True),
        (_rules("ask", "notes/{word}"), True),
        (_rules("ask", "notes/w?rd"), True),
        # ``*`` is any run of characters, the ``/`` too.
        (_rules("ask", "*"), False),
        (_rules("deny", "*word"), False),
        (_rules("ask", "n*d"), False),
        (_rules("ask", "*", exclude=("notes/{word}",)), False),
        (_rules("ask", "*", exclude=("n*",)), True),
    ],
)
def test_an_authored_rule_is_matched_as_kiro_agent_matches_it(env, rule, word_runs):
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    _edit_spec(env, permissions=rule)
    held = agent_spec_grants.unasked("notes")
    assert (held.covers("word"), held.locks("word")) == (word_runs, False)


@pytest.fixture()
def other(env, monkeypatch):
    """Another default template, with ``*`` and one server of its own. An approved change
    card added ``carded`` to it, which its file does not say."""
    from kiro_crew import template_mcp_additions

    # Only the box decides this one otherwise: a served one asks for the AWS access tool.
    monkeypatch.setattr("kiro_crew.aws_vend.resolve.host_is_served", lambda: False)
    (env["home"] / "config.json").write_text(
        json.dumps({"agent": {"default_agent": "other"}}), encoding="utf-8"
    )
    _add(env)
    path = env["spec"].with_name("other.json")
    spec = {"name": "other", "tools": ["*"], "mcpServers": {"own": _ENTRY}, "allowedTools": ["*"]}
    path.write_text(json.dumps(spec), encoding="utf-8")
    template_mcp_additions.add_addition(
        "other", "carded", dict(_ENTRY), approved_by="owner", card_id="card-1"
    )
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["own", "carded", "kirocrew-core"])
async def test_a_server_the_session_adds_to_another_template_is_shown(other, server):
    """A chat gets the approved additions and Crew's own servers merged into the file."""
    before = other.read_bytes()
    async with _client() as client:
        listed = await (await client.get(f"/api/security/tool-grants?server={server}")).json()
        ref = f"@{server}/add"
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": ref})
        assert (resp.status, (await resp.json())["code"]) == (409, "allowed_elsewhere")
    assert (listed["agentAllows"], listed["askLocked"]) == (["*"], ["*"])
    assert _by(listed["askLockedBy"]) == ["other.json"]
    assert other.read_bytes() == before


def test_the_aws_access_tool_is_said_to_ask(other, monkeypatch):
    """Kiro Agent is always told to ask for it, whatever the template allows."""
    from kiro_crew.aws_vend import ACCESS_TOOL
    from kiro_crew.dashboard import agent_spec_grants

    monkeypatch.setattr("kiro_crew.aws_vend.resolve.host_is_served", lambda: True)
    held = agent_spec_grants.unasked("kirocrew-core", tool=ACCESS_TOOL)
    assert (held.covers("add"), held.covers(ACCESS_TOOL)) == (True, False)


def test_a_permission_the_page_does_not_write_is_locked_with_no_grant_of_its_own(env):
    """``allowedTools`` need not be there: nothing of it was taken, so nothing is written."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    del spec["allowedTools"]
    spec["permissions"] = _rules("allow", "notes/add")
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    before = env["spec"].read_bytes()
    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.locked, _by(held.locked_by)) == (["add"], ["add"], ["kirocrew.json"])
    agent_spec_grants._ask_in_spec("notes", "read", _TOOLS, lambda: True, lambda held: None)
    assert env["spec"].read_bytes() == before


@pytest.mark.parametrize(
    ("authored", "locked", "by"),
    [
        (("notes/*", "notes/word"), ["add", "read"], ["kirocrew.json"]),
        (("notes/r*", "notes/x"), ["add", "read"], ["kirocrew.json", "autoApprove (mcp.json)"]),
        (None, ["add"], ["autoApprove (mcp.json)"]),
    ],
)
def test_each_source_is_named_only_for_what_it_allows(env, authored, locked, by):
    """An entry's own ``autoApprove`` beside a rule in the file: to change the one that
    allows the tool, the owner has to be told which it is."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    spec["mcpServers"]["notes"]["autoApprove"] = ["add"]
    if authored:
        spec["permissions"] = _rules("allow", authored[0], exclude=(authored[1],))
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.locked, _by(held.locked_by)) == (["*"], locked, by)


def test_a_tool_no_check_has_listed_is_not_hidden_by_every_tool(env):
    """``*`` is said only where no rule holds some tool back; one a rule names is shown."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    _edit_spec(env, permissions=_rules("ask", "notes/late"))
    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.covers("late")) == (_TOOLS, False)
    _edit_spec(env, permissions=_rules("ask", "notes/lat*"))
    held = agent_spec_grants.unasked("notes", tool="new")
    assert held.tools == [*_TOOLS, "new"]
    authored = _rules("allow", "notes/late", exclude=("notes/x",))
    _edit_spec(env, allowedTools=[], permissions=authored)
    assert agent_spec_grants.unasked("notes").tools == ["late"]


def test_a_pinned_spec_of_the_default_name_is_the_one_shown(env):
    """The page reads the file a chat runs. It writes the managed file, so this is locked."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    _edit_spec(env, allowedTools=[])
    package = env["spec"].with_name("package.json")
    spec = {"name": "kirocrew", "mcpServers": {"notes": _ENTRY}, "allowedTools": ["@notes/add"]}
    package.write_text(json.dumps(spec), encoding="utf-8")
    (env["home"] / "config.json").write_text(
        json.dumps({"agent": {"spec_pins": {"kirocrew": "package.json"}}}), encoding="utf-8"
    )
    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.locked, _by(held.locked_by)) == (["add"], ["add"], ["package.json"])


@pytest.mark.asyncio
async def test_ask_does_not_part_two_files_that_say_the_same(env):
    """Changed alone, the managed file would leave the name with two different specs, and
    then no chat of the default agent starts."""
    _add(env)
    twin = env["spec"].with_name("twin.json")
    twin.write_bytes(env["spec"].read_bytes())
    listed, status, body = await _answers("add")
    assert _by(listed["askLockedBy"]) == ["kirocrew.json", "twin.json"]
    assert (status, body["code"]) == (409, "allowed_elsewhere")
    assert env["spec"].read_bytes() == twin.read_bytes()


@pytest.mark.asyncio
async def test_an_operator_pattern_is_read_tool_by_tool(env):
    """``?`` is one character, and a tool written out is known before a check lists it."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    _edit_spec(env, allowedTools=[])
    _hooks(env, auto_approve_tools=["@notes/?", "@notes/late"])
    assert agent_spec_grants.unasked("notes").tools == ["late"]
    for partial in ("@notes/[!w]*", "@notes/??*", "[@]notes/*d*", "@n*/*d"):
        _hooks(env, auto_approve_tools=[partial])
        held = agent_spec_grants.unasked("notes")
        assert held.locks("add") and not held.covers("*"), partial
        assert not (held.locks("word") and partial == "@notes/[!w]*")
    for whole in (
        *("*", "@NOTES/*", "@no*", "Running: @notes/*", "@notes/?*"),
        *("@no*/*", "@n[o]tes/*", "@note?/*", "Running: @no*/*", "*/*"),
    ):
        _hooks(env, auto_approve_tools=[whole])
        assert agent_spec_grants.unasked("notes").tools == ["*"], whole
    _hooks(env, auto_approve_tools=["@notes/ne*"], auto_approve_tool_identities=["@notes/new"])
    _listed, status, body = await _answers("new")
    assert (status, body["grants"], body["askLocked"]) == (200, [], ["new"])


@pytest.mark.asyncio
async def test_a_pattern_that_leaves_a_tool_out_does_not_keep_it_from_asking(env):
    """The page's own grant is all that lets ``word`` run, so Ask takes it."""
    _add(env)
    _hooks(env, auto_approve_tools=["@notes/[!w]*"])
    listed, status, body = await _answers("word")
    assert (listed["agentAllows"], listed["askLocked"]) == (["*"], ["add", "read"])
    assert (status, body["agentAllows"]) == (200, ["add", "read"])


@pytest.mark.parametrize("pattern", ["@team-*/*", "Running: @team-*/*"])
def test_a_wildcard_in_the_server_part_is_shown_before_a_check(env, monkeypatch, pattern):
    from kiro_crew.dashboard import agent_spec_grants

    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [])
    _hooks(env, auto_approve_tools=[pattern])
    held = agent_spec_grants.unasked("team-notes")
    assert (held.tools, held.locked) == (["*"], ["*"])
    _hooks(env, auto_approve_tools=[pattern[:-1] + "add"])
    held = agent_spec_grants.unasked("team-notes")
    assert (held.tools, held.locked) == (["add"], ["add"])


def test_a_lock_names_the_file_by_where_it_is(env, monkeypatch):
    from kiro_crew.dashboard import agent_spec_grants

    monkeypatch.setattr(Path, "home", lambda: env["home"])
    _add(env)
    _hooks(env, auto_approve_tools=["@notes/add"])
    assert agent_spec_grants.unasked("notes").locked_by == [
        "hooks.auto_approve_tools (~/config.json)"
    ]
    (env["home"] / "config.local.json").write_text(
        json.dumps({"hooks": {"auto_approve_tools": ["@notes/add"]}}), encoding="utf-8"
    )
    assert agent_spec_grants.unasked("notes").locked_by == [
        "hooks.auto_approve_tools (~/config.local.json)"
    ]


def test_a_question_mark_in_an_authored_rule_locks_no_other_tool(env):
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    _edit_spec(env, permissions=_rules("allow", "notes/r?ad", exclude=("notes/x",)))
    held = agent_spec_grants.unasked("notes")
    assert (held.locked, held.locks("read")) == (["r?ad"], False)


def test_a_rule_that_leaves_the_server_out_hides_nothing_of_it(env, monkeypatch):
    """Before a check has listed any tool."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    _edit_spec(env, permissions=_rules("ask", "*", exclude=("notes/*",)))
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: None)
    monkeypatch.setattr("kiro_crew.mcp_tool_names_store.remembered_tool_names", lambda name: [])
    assert agent_spec_grants.unasked("notes").tools == ["*"]


def test_a_default_agent_only_a_folder_declares_allows_nothing(env):
    """Kiro Agent takes no grant from a folder's agent file."""
    from kiro_crew.dashboard import agent_spec_grants

    (env["home"] / "config.json").write_text(
        json.dumps({"agent": {"default_agent": "folder-only"}}), encoding="utf-8"
    )
    _add(env)
    held = agent_spec_grants.unasked("notes")
    assert (held.tools, held.locked, _by(held.locked_by)) == ([], [], [])


def test_ask_is_confirmed_against_every_setting(env, monkeypatch):
    """The check after the write reads what the page reads."""
    from kiro_crew.dashboard import agent_spec_grants

    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.rebuild_agent_spec", lambda c: True)
    _add(env)
    _edit_spec(env, allowedTools=[])
    assert agent_spec_grants.now_asks("notes", "add")
    _hooks(env, auto_approve_tools=["running: @NOTES/a*"])
    assert not agent_spec_grants.now_asks("notes", "add")
    assert agent_spec_grants.now_asks("notes", "read")


@pytest.mark.asyncio
async def test_another_default_template_is_shown_and_not_edited(env):
    """New chats run ``agent.default_agent``; this page writes the managed file alone."""
    (env["home"] / "config.json").write_text(
        json.dumps({"agent": {"default_agent": "other"}}), encoding="utf-8"
    )
    _add(env)
    other = env["spec"].with_name("other.json")
    other.write_text(json.dumps({"name": "other", "allowedTools": ["@notes/add"]}), "utf-8")
    before = env["spec"].read_bytes(), other.read_bytes()
    listed, status, body = await _answers("add")
    assert (listed["agentAllows"], listed["askLocked"]) == (["add"], ["add"])
    assert listed["askRefusal"] == "allowed_elsewhere"
    assert (status, body["code"]) == (409, "allowed_elsewhere")
    assert (env["spec"].read_bytes(), other.read_bytes()) == before
    other.write_text("{", encoding="utf-8")
    async with _client() as client:
        listed = await client.get("/api/security/tool-grants?server=notes")
        assert (listed.status, (await listed.json())["code"]) == (500, "agent_spec_unreadable")


@pytest.mark.asyncio
async def test_a_saved_grant_stays_where_ask_cannot_be_written(env, monkeypatch):
    """With no tool list the server's grant cannot be split, so the tool would still run."""
    _hooks(env, auto_approve_tool_identities=["@notes/add"])
    _add(env)
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: None)
    monkeypatch.setattr("kiro_crew.mcp_tool_names_store.remembered_tool_names", lambda name: [])
    listed, status, body = await _answers("add")
    assert (listed["agentAllows"], listed["askLocked"]) == (["*"], [])
    assert (status, body["code"]) == (409, "no_tool_list")
    async with _client() as client:
        left = await (await client.get("/api/security/tool-grants")).json()
    assert left["grants"] == [{"ref": "@notes/add"}]


@pytest.mark.asyncio
async def test_a_saved_grant_goes_though_the_spec_cannot_be_read(env):
    _hooks(env, auto_approve_tool_identities=["@notes/add"])
    _add(env)
    env["spec"].write_text("{", encoding="utf-8")
    _listed, status, body = await _answers("add")
    assert (status, body["code"]) == (500, "agent_spec_unreadable")
    async with _client() as client:
        left = await (await client.get("/api/security/tool-grants")).json()
    assert left["grants"] == []


async def _later(client: TestClient, ask: bool, server: str = "notes"):
    return await client.post("/api/security/tool-grants/later", json={"server": server, "ask": ask})


def _stored(env, name: str = "notes") -> dict:
    return json.loads(env["store"].read_text(encoding="utf-8"))["mcpServers"][name]


def _gains(monkeypatch, *tools: str) -> None:
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [*_TOOLS, *tools])


@pytest.mark.asyncio
async def test_only_the_chosen_tools_stay_approved_when_the_server_gains_one(env, monkeypatch):
    """Across a rebuild, a start from nothing, and the server switched off and on."""
    _add(env)
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert (listed["askLater"], listed["choicesUnreadable"]) == (False, False)
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 200
        resp = await _later(client, True)
        body = await resp.json()
    assert resp.status == 200, body
    assert body["askLater"] is True and sorted(body["agentAllows"]) == ["read", "word"]
    assert _stored(env) == {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: ["read", "word"]}
    _gains(monkeypatch, "write")
    for clean in (False, True):
        agent_mod.rebuild_agent_config(clean=clean)
        assert _allowed(env) == ["@notes/read", "@notes/word"]
    store = json.loads(env["store"].read_text(encoding="utf-8"))
    for switched_off in (True, False):
        store["mcpServers"]["notes"]["disabled"] = switched_off
        env["store"].write_text(json.dumps(store), encoding="utf-8")
        agent_mod.rebuild_agent_config()
        assert _allowed(env) == ([] if switched_off else ["@notes/read", "@notes/word"])


@pytest.mark.asyncio
async def test_ask_takes_a_tool_off_the_chosen_ones(env, monkeypatch):
    _add(env)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
        resp = await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert resp.status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == ["read", "word"]
    assert ASK_TOOLS_KEY not in _stored(env)
    _gains(monkeypatch, "write")
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read", "@notes/word"]


@pytest.mark.asyncio
async def test_turning_it_off_keeps_what_asks_and_lets_later_tools_run(env, monkeypatch):
    _add(env)
    async with _client() as client:
        await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        assert (await _later(client, True)).status == 200
        resp = await _later(client, False)
        assert (resp.status, (await resp.json())["askLater"]) == (200, False)
    assert _stored(env) == {**_ENTRY, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add"]}
    _gains(monkeypatch, "write")
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read", "@notes/word", "@notes/write"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [True, False])
async def test_saving_what_is_already_so_changes_nothing(env, ask):
    _add(env)
    async with _client() as client:
        if ask:
            assert (await _later(client, True)).status == 200
        before = env["store"].read_bytes(), _allowed(env)
        assert (await _later(client, ask)).status == 200
    assert (env["store"].read_bytes(), _allowed(env)) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "damaged",
    [
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: "add"},
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: None},
        {MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: ["read", 3]},
        {MOUNT_ONLY_KEY: "yes", CHOSEN_TOOLS_KEY: ["read"]},
        {ASK_TOOLS_KEY: ["add"]},
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: [""]},
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add "]},
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["*"]},
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["notes/add"]},
        {MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: [], CHOSEN_TOOLS_KEY: ["read"]},
    ],
)
async def test_a_damaged_list_approves_nothing_until_a_new_one_is_saved(env, caplog, damaged):
    _add(env)
    store = {"mcpServers": {"notes": {**_ENTRY, **damaged}, "other": _ENTRY}}
    env["store"].write_text(json.dumps(store), encoding="utf-8")
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    spec["allowedTools"] = ["@notes", "@notes/read"]
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    assert (_allowed(env), _allowed(env, "other")) == ([], ["@other"])
    assert "@notes" in json.loads(env["spec"].read_text(encoding="utf-8"))["tools"]
    assert "tool choices of MCP server 'notes' cannot be read" in caplog.text
    # What was saved stays as it is until the owner saves a new choice.
    assert _stored(env) == {**_ENTRY, **damaged}
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert (listed["choicesUnreadable"], listed["askLater"]) == (True, False)
        assert listed["agentAllows"] == []
        resp = await _later(client, True)
        body = await resp.json()
    assert (resp.status, body["choicesUnreadable"], body["askLater"]) == (200, False, True)
    assert _stored(env) == {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: []}
    assert _allowed(env) == []


@pytest.mark.asyncio
async def test_a_damaged_list_gets_no_grant_from_the_servers_switch(env, monkeypatch):
    """The switch edits the spec with no rebuild, so it must read the damage too."""
    from kiro_crew.dashboard.handlers import agents, mcp_config_files

    kiro_global = env["home"] / "kiro-global.json"
    for owner in (mcp_config_files, mcp):
        monkeypatch.setattr(owner, "_global_mcp_json", lambda: kiro_global)
    monkeypatch.setattr(mcp, "_mcp_lock_path", lambda: env["home"] / "mcp.lock")
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", kiro_global)
    monkeypatch.setattr(agents, "_installed_agent_config", lambda: env["spec"])
    entry = {**_ENTRY, CHOSEN_TOOLS_KEY: "read"}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": entry}}), encoding="utf-8")
    kiro_global.write_text(json.dumps({"mcpServers": {"notes": {}}}), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    async with _client() as client:
        for enabled in (False, True):
            resp = await client.post("/api/mcp/toggle", json={"name": "notes", "enabled": enabled})
            assert resp.status == 200, await resp.text()
            assert _allowed(env) == []


@pytest.mark.asyncio
async def test_a_denied_tool_beside_chosen_ones_stays_denied_and_later_ones_ask(env, monkeypatch):
    (env["home"] / "config.json").write_text(
        json.dumps({"hooks": {"auto_deny_tools": ["@notes/word"]}}), encoding="utf-8"
    )
    _add(env)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == ["add", "read"]
    _gains(monkeypatch, "write")
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/add", "@notes/read"]


@pytest.mark.asyncio
async def test_where_the_page_does_not_decide_it_is_refused_with_nothing_written(env, monkeypatch):
    _add(env)
    before = env["store"].read_bytes(), env["spec"].read_bytes()
    async with _client() as client:
        for body in ({"server": "notes"}, {"server": "notes/x", "ask": True}, {"ask": True}):
            resp = await client.post("/api/security/tool-grants/later", json=body)
            assert resp.status == 400
        assert (await _later(client, True, "absent")).status == 409
        (env["home"] / "config.json").write_text(
            json.dumps({"hooks": {"auto_approve_tools": ["@notes/*"]}}), encoding="utf-8"
        )
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert listed["askLater"] is None
        assert (await _later(client, True)).status == 409
        (env["home"] / "config.json").unlink()
        monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [])
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tool_list")
    assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before


@pytest.mark.asyncio
async def test_a_server_that_is_off_keeps_its_choices(env):
    """Its grants are gone while it is off, so its tools cannot be told apart."""
    _add(env)
    store = {"mcpServers": {"notes": {**_ENTRY, "disabled": True}}}
    env["store"].write_text(json.dumps(store), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    before = env["store"].read_bytes()
    async with _client() as client:
        assert (await _later(client, True)).status == 409
    assert env["store"].read_bytes() == before


@pytest.mark.asyncio
async def test_later_by_a_teammate_whose_access_ended_writes_nothing(env, monkeypatch):
    _add(env)
    before = env["store"].read_bytes(), env["spec"].read_bytes()
    monkeypatch.setattr(
        "kiro_crew.dashboard.deny_override.teammate_still_acting", lambda *a, **k: False
    )
    async with _client() as client:
        assert (await _later(client, True)).status == 403
    assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before


def test_chosen_lists_of_one_mount_leave_what_every_one_of_them_holds() -> None:
    from kiro_crew.mcp_provenance import chosen_by_mount

    def chose(*tools: object) -> dict:
        return {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: [*tools]}

    both = frozenset({"a", "b"})
    mounts = {"a": "m", "b": "m"}
    carded = {**_ENTRY, MOUNT_ONLY_KEY: True}
    assert chosen_by_mount({"a": chose("x", "y"), "b": chose("y")}, mounts, both) == {"m": {"y"}}
    assert chosen_by_mount({"a": chose("x"), "b": carded}, mounts, both) == {}
    assert chosen_by_mount({"a": chose("x"), "b": chose(1)}, mounts, both) == {"m": set()}


@pytest.mark.asyncio
async def test_a_saved_choice_that_was_not_applied_reads_as_off_and_can_be_saved_again(
    env, monkeypatch
):
    """The spec still grants the whole server, so a later tool would run."""
    from kiro_crew.dashboard.handlers import _shared

    _add(env)
    with monkeypatch.context() as broken:
        broken.setattr(_shared, "rebuild_agent_spec", lambda c: False)
        async with _client() as client:
            assert (await _later(client, True)).status == 500
            listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
    assert CHOSEN_TOOLS_KEY in _stored(env) and _allowed(env) == ["@notes"]
    assert listed["askLater"] is False
    async with _client() as client:
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["askLater"]) == (200, True)
    assert _allowed(env) == ["@notes/add", "@notes/read", "@notes/word"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [True, False])
async def test_telling_the_tools_apart_needs_a_check_since_the_start(env, monkeypatch, ask):
    """The list kept across restarts can be cut short, and a tool missing from it would
    change its rule."""
    _add(env)
    async with _client() as client:
        if not ask:
            assert (await _later(client, True)).status == 200
        before = env["store"].read_bytes()
        monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: [])
        monkeypatch.setattr(
            "kiro_crew.mcp_tool_names_store.remembered_tool_names", lambda name: ["read"]
        )
        resp = await _later(client, ask)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tool_list")
    assert env["store"].read_bytes() == before


@pytest.mark.asyncio
async def test_the_switch_is_not_offered_where_saving_it_is_refused_on_another_harness(env):
    """A chat can still run on Kiro Agent, where the agent's file allows every tool."""
    _add(env)
    _edit_spec(env, allowedTools=["*"])
    (env["home"] / "config.json").write_text(
        json.dumps({"agent": {"acp_backend": "claude"}}), encoding="utf-8"
    )
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert listed["askLater"] is None
        assert (await _later(client, True)).status == 409


@pytest.mark.asyncio
async def test_a_pattern_beside_a_bare_stamp_reads_as_off_and_is_saved_as_its_tools(
    env, monkeypatch
):
    """A server a card added, with a pattern somebody wrote in the spec."""
    store = {"mcpServers": {"notes": {**_ENTRY, MOUNT_ONLY_KEY: True}}}
    env["store"].write_text(json.dumps(store), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    spec = json.loads(env["spec"].read_text(encoding="utf-8"))
    spec["allowedTools"] = [*spec.get("allowedTools", []), "@notes/re*"]
    env["spec"].write_text(json.dumps(spec), encoding="utf-8")
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert listed["askLater"] is False
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["askLater"]) == (200, True)
    _gains(monkeypatch, "rewrite")
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read"]


@pytest.mark.asyncio
async def test_the_owners_patterns_that_approve_later_tools_are_named(env):
    """They outlast the switch, so the page says which ones do. An exact name is no surprise."""
    named = ["@notes/re*", "@no*/w?ite"]
    _hooks(env, auto_approve_tools=[*named, "@notes/add", "@other/*", "@no*-prod/re*"])
    _add(env)
    async with _client() as client:
        resp = await _later(client, True)
        body = await resp.json()
    assert (resp.status, body["askLater"], body["laterAllowedBy"]) == (200, True, named)
    assert _by(body["laterAllowedIn"]) == ["hooks.auto_approve_tools (config.json)"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rules", "named"),
    [
        (_rules("allow", "notes/*", exclude=("notes/word",)), ["notes/*"]),
        (_rules("allow", "notes/re*", "other/*", exclude=("notes/x",)), ["notes/re*"]),
        (_rules("allow", "notes/*", exclude=("notes/l*",)), ["notes/*"]),
        (_rules("allow", "notes/*", "cal/*", exclude=("notes/l*",)), ["notes/*"]),
        (_rules("allow", "notes/re*", exclude=("notes/re~*",)), ["notes/re*"]),
        # With no exception beside it a rule is left to ``allowedTools``: it approves nothing.
        (_rules("allow", "notes/*"), []),
        (_rules("allow", "notes/re*"), []),
        (_rules("ask", "notes/re*"), []),
    ],
)
async def test_the_agents_own_rules_that_approve_later_tools_are_named(env, rules, named):
    _add(env)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
        _edit_spec(env, permissions=rules)
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
    assert (listed["askLater"], listed["laterAllowedBy"]) == (True, named)
    assert _by(listed["laterAllowedIn"]) == (["kirocrew.json"] if named else [])


@pytest.mark.asyncio
async def test_an_unreadable_agent_file_breaks_no_control_where_no_chat_reads_it(env):
    _add(env)
    env["spec"].write_text("{broken", encoding="utf-8")
    async with _client() as client:
        assert (await client.get("/api/security/tool-grants?server=notes")).status == 500
        (env["home"] / "config.json").write_text(
            json.dumps({"agent": {"acp_backend": "claude"}}), encoding="utf-8"
        )
        resp = await client.get("/api/security/tool-grants?server=notes")
        assert (resp.status, (await resp.json())["askLater"]) == (200, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule", "named"),
    [
        ({"confirm_tools": ["@notes"]}, []),
        ({"auto_deny_tools": ["@notes/*"]}, []),
        ({"confirm_tools": ["Running: @notes/*"]}, []),
        ({"confirm_tools": ["@notes/add"]}, ["@*/re*"]),
        ({"confirm_tools": ["@notes/?"]}, ["@*/re*"]),
    ],
)
async def test_a_pattern_the_gate_holds_back_is_not_said_to_approve(env, rule, named):
    from kiro_crew.dashboard import agent_spec_grants

    _hooks(env, auto_approve_tools=["@*/re*"], **rule)
    _add(env)
    assert agent_spec_grants.later_exceptions("notes")[0] == named


def test_a_list_checked_before_the_server_was_changed_is_not_used(monkeypatch):
    """Its names are another server's: one of them, gained later, would run unasked."""
    from kiro_crew import mcp_discovery
    from kiro_crew.dashboard import agent_spec_grants

    row = types.SimpleNamespace(name="notes")
    checked = types.SimpleNamespace(
        identity="before", keys="k", status="ok", tools=["add", "read ", "a/b"]
    )
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: [row])
    monkeypatch.setattr(mcp_discovery, "_probe_identity", lambda server: "now")
    monkeypatch.setattr(mcp_discovery, "_probe_keys", lambda server: "k")
    monkeypatch.setattr(mcp_discovery, "probe_metadata", lambda name: checked)
    assert agent_spec_grants._checked_tools("notes") is None
    checked.identity = "now"
    assert agent_spec_grants._checked_tools("notes") == ["add", "read ", "a/b"]
    checked.keys = "another tenant's"
    assert agent_spec_grants._checked_tools("notes") is None
    checked.keys, checked.tools = "k", []
    assert agent_spec_grants._checked_tools("notes") == []
    checked.status = "error"
    assert agent_spec_grants._checked_tools("notes") is None
    monkeypatch.setattr(mcp_discovery, "probe_metadata", lambda name: None)
    assert agent_spec_grants._checked_tools("notes") is None


@pytest.mark.asyncio
async def test_an_edit_no_rebuild_has_applied_makes_the_switch_wait_for_a_check(env):
    _add(env)
    changed = {**_ENTRY, "args": ["-c", "print()"]}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": changed}}), encoding="utf-8")
    async with _client() as client:
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tool_list")
        assert _stored(env) == changed
        agent_mod.rebuild_agent_config()
        assert (await _later(client, True)).status == 200
        # The saved lists are no part of what the server starts.
        assert (await _later(client, False)).status == 200


def test_a_server_is_told_from_its_edit_and_not_from_its_rendered_sign_in(monkeypatch) -> None:
    from kiro_crew.connections import access_token
    from kiro_crew.dashboard.agent_spec_grants import _set_up_alike

    reference = access_token._reference("github")
    provider = {"slug": "github"}
    monkeypatch.setattr(access_token, "_token_provider", lambda name, url: provider)
    monkeypatch.setattr(access_token, "_stored_token", lambda slug: "abc")
    url = "https://notes.example/mcp"
    entry = {"url": url, "headers": {"Authorization": reference, "X-Tenant": "a"}}
    rendered = {"url": url, "headers": {"Authorization": "Bearer abc", "X-Tenant": "a"}}
    assert _set_up_alike(rendered, {**entry, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: []}, "github")
    other_tenant = {"Authorization": reference, "X-Tenant": "b"}
    for edit in ({"url": "https://other.example/mcp"}, {"headers": other_tenant}):
        assert not _set_up_alike(rendered, {**entry, **edit}, "github")
    assert not _set_up_alike("broken", entry, "github")


@pytest.mark.asyncio
async def test_the_tools_are_read_while_no_rebuild_can_change_the_server(env, monkeypatch):
    from kiro_crew.agent_parts import spec_files
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    held: list[bool] = []

    def _read(name: str) -> list[str]:
        held.append(bool(spec_files._HELD_SPEC_LOCKS.__dict__.get("paths")))
        return list(_TOOLS)

    monkeypatch.setattr(agent_spec_grants, "_checked_tools", _read)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
    assert held == [True]


@pytest.mark.asyncio
async def test_a_grant_for_a_tool_the_server_lacks_is_not_kept_for_later(env, monkeypatch):
    _add(env)
    async with _client() as client:
        await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        spec = json.loads(env["spec"].read_text(encoding="utf-8"))
        _edit_spec(env, allowedTools=[*spec["allowedTools"], "@notes/archive"])
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == ["read", "word"]
    _gains(monkeypatch, "archive")
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read", "@notes/word"]


@pytest.mark.asyncio
async def test_kept_grants_wait_for_a_check_of_the_server_as_it_is_set_up_now(env):
    """The store was edited and no rebuild applied it: the grants are the old server's."""
    _add(env)
    async with _client() as client:
        await client.post("/api/security/tool-grants/remove", json={"ref": "@notes/add"})
        changed = {**_stored(env), "args": ["-c", "print()"]}
        env["store"].write_text(json.dumps({"mcpServers": {"notes": changed}}), encoding="utf-8")
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tool_list")
    assert _stored(env) == changed


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["*", " * ", "@notes", " @notes", "@notes/*", "@notes/re*"])
async def test_no_form_of_a_wider_grant_reads_as_ask_first(env, grant):
    store = {"mcpServers": {"notes": {**_ENTRY, MOUNT_ONLY_KEY: True}}}
    env["store"].write_text(json.dumps(store), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert listed["askLater"] is True
        _edit_spec(env, allowedTools=[grant], permissions=_rules("ask", "notes/add"))
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
    assert listed["askLater"] is (None if grant.strip() == "*" else False)


@pytest.mark.asyncio
async def test_a_harness_that_takes_no_grant_offers_no_switch_and_still_says_what_is_damaged(env):
    """Each call asks there, whatever is saved."""
    entry = {**_ENTRY, MOUNT_ONLY_KEY: True}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": entry}}), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    (env["home"] / "config.json").write_text(
        json.dumps({"agent": {"acp_backend": "claude"}}), encoding="utf-8"
    )
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert (listed["askLater"], listed["choicesUnreadable"]) == (None, False)
        assert (await _later(client, False)).status == 409
        assert _stored(env) == entry
        damaged = {**entry, CHOSEN_TOOLS_KEY: "read"}
        env["store"].write_text(json.dumps({"mcpServers": {"notes": damaged}}), encoding="utf-8")
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert (listed["askLater"], listed["choicesUnreadable"]) == (None, True)


@pytest.mark.asyncio
async def test_a_grant_of_every_server_leaves_the_page_nothing_to_decide(env):
    """A rule that holds one tool back does not keep a later one from running."""
    store = {"mcpServers": {"notes": {**_ENTRY, MOUNT_ONLY_KEY: True}}}
    env["store"].write_text(json.dumps(store), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    _edit_spec(env, allowedTools=["*"], permissions=_rules("ask", "notes/add"))
    async with _client() as client:
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert listed["askLater"] is None
        assert (await _later(client, True)).status == 409


@pytest.mark.asyncio
async def test_a_single_grant_that_is_not_on_the_chosen_list_reads_as_off(env):
    _add(env)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
        spec = json.loads(env["spec"].read_text(encoding="utf-8"))
        _edit_spec(env, allowedTools=[*spec["allowedTools"], "@notes/archive"])
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert listed["askLater"] is False
        assert (await _later(client, True)).status == 200
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
    assert listed["askLater"] is True
    assert _allowed(env) == ["@notes/add", "@notes/read", "@notes/word"]


@pytest.mark.asyncio
async def test_an_ask_choice_no_rebuild_has_applied_is_kept_when_the_switch_goes_on(env):
    _add(env)
    asks = {**_ENTRY, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add"]}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": asks}}), encoding="utf-8")
    assert _allowed(env) == ["@notes"]
    async with _client() as client:
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == ["read", "word"]
    assert _allowed(env) == ["@notes/read", "@notes/word"]


def test_a_rule_that_holds_back_all_but_some_tools_hides_no_exception(env):
    from kiro_crew.dashboard.agent_spec_grants import later_exceptions

    _add(env)
    allow = _rules("allow", "notes/*", exclude=("notes/delete",))["rules"]
    some = _rules("ask", "notes/*", exclude=("notes/read*",))["rules"]
    _edit_spec(env, permissions={"rules": [*allow, *some]})
    assert later_exceptions("notes")[0] == ["notes/*"]
    _edit_spec(env, permissions={"rules": [*allow, *_rules("ask", "notes/*")["rules"]]})
    assert later_exceptions("notes")[0] == []


@pytest.mark.asyncio
async def test_a_server_that_lists_no_tools_yet_can_ask_first_for_its_first_one(env, monkeypatch):
    """A check that found none is not a server nobody checked."""
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: None)
    monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: None)
    async with _client() as client:
        before = env["store"].read_bytes()
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tool_list")
        assert env["store"].read_bytes() == before
        monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: [])
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["askLater"]) == (200, True)
        assert _stored(env) == {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: []}
        _gains(monkeypatch)
        agent_mod.rebuild_agent_config()
        assert _allowed(env) == []
        # Off waits for a tool: no list says for certain that none of them asked before.
        monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: [])
        resp = await _later(client, False)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tools_now")
    assert _stored(env)[CHOSEN_TOOLS_KEY] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["docs:search", "files/read", "read me", "{a,b}", "x" * 129])
async def test_a_name_that_cannot_be_kept_refuses_the_switch_and_says_which(env, monkeypatch, name):
    _gains(monkeypatch, name)
    _add(env)
    before = env["store"].read_bytes(), env["spec"].read_bytes()
    async with _client() as client:
        resp = await _later(client, True)
        body = await resp.json()
        assert (resp.status, body.get("code"), body.get("tools")) == (
            409,
            "tool_name_not_kept",
            name,
        )
        assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before
        # Off is the way out for every name: a tool that is off has no approval to lose.
        off = {"mcpServers": {"notes": {**_ENTRY, "disabledTools": [name]}}}
        env["store"].write_text(json.dumps(off), encoding="utf-8")
        agent_mod.rebuild_agent_config()
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == _TOOLS


@pytest.mark.asyncio
async def test_a_name_that_cannot_be_kept_and_asks_already_refuses_nothing(env, monkeypatch):
    _gains(monkeypatch, "docs:search")
    _add(env)
    async with _client() as client:
        ref = {"ref": "@notes/docs:search"}
        assert (await client.post("/api/security/tool-grants/remove", json=ref)).status == 200
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == _TOOLS
    assert _allowed(env) == ["@notes/add", "@notes/read", "@notes/word"]


_MANY = [f"tool-{i:03}" for i in range(513)]


def _restart(monkeypatch, *, kept: list[str] | None) -> None:
    """Empty what a restart empties, and keep *kept* in the real store of tool names."""
    from kiro_crew import mcp_tool_names_store as store
    from kiro_crew.platform import operator_deny_grants

    monkeypatch.setattr(operator_deny_grants, "_WRITTEN_FROM", {})
    monkeypatch.setattr(operator_deny_grants, "_UNLISTED", set())
    store.store_path().unlink(missing_ok=True)
    if kept:
        store.record_tool_names("notes", kept)
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: None)


def _lists(monkeypatch, tools: list[str]) -> None:
    monkeypatch.setattr("kiro_crew.agent_sdk.cached_mcp_tool_names", lambda name: list(tools))


@pytest.mark.asyncio
@pytest.mark.parametrize("later", [True, False])
async def test_a_restart_keeps_every_one_of_513_tools_on_its_rule(env, monkeypatch, later):
    _lists(monkeypatch, _MANY)
    _add(env)
    async with _client() as client:
        ref = {"ref": "@notes/tool-001"}
        assert (await client.post("/api/security/tool-grants/remove", json=ref)).status == 200
        assert (await _later(client, later)).status == 200
    runs = sorted(f"@notes/{name}" for name in _MANY if name != "tool-001")
    assert _allowed(env) == runs
    _restart(monkeypatch, kept=_MANY)
    agent_mod.rebuild_agent_config(clean=True)
    assert _allowed(env) == runs


@pytest.mark.asyncio
async def test_the_saved_choice_holds_after_a_restart_that_lost_the_kept_names(env, monkeypatch):
    """Its own rules still win: a tool that a rule denies, or one that asks every time."""
    _add(env)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
    _restart(monkeypatch, kept=None)
    agent_mod.rebuild_agent_config(clean=True)
    assert _allowed(env) == ["@notes/add", "@notes/read", "@notes/word"]
    _hooks(env, auto_deny_tools=["@notes/word"])
    agent_mod.rebuild_agent_config(clean=True)
    assert _allowed(env) == ["@notes/add", "@notes/read"]
    _hooks(env, confirm_tools=["@notes/*"])
    agent_mod.rebuild_agent_config(clean=True)
    assert _allowed(env) == []


@pytest.mark.asyncio
async def test_the_switch_after_a_restart_saves_every_one_of_513_tools(env, monkeypatch):
    """The check has listed them and no chat has started, so the spec is still the boot's."""
    _lists(monkeypatch, _MANY)
    _add(env)
    async with _client() as client:
        ref = {"ref": "@notes/tool-001"}
        assert (await client.post("/api/security/tool-grants/remove", json=ref)).status == 200
        _restart(monkeypatch, kept=_MANY)
        agent_mod.rebuild_agent_config(clean=True)
        _lists(monkeypatch, _MANY)
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == [name for name in _MANY if name != "tool-001"]


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [True, False])
async def test_a_spec_built_without_the_names_waits_for_a_new_chat_before_a_choice_is_saved(
    env, monkeypatch, over
):
    """More names than are kept, or none kept: the page shows what each tool does first."""
    from kiro_crew import mcp_tool_names_store as store

    monkeypatch.setattr(store, "_MAX_TOOLS", 2 if over else 4096)
    monkeypatch.setattr(store, "SURE_TOOLS", 2 if over else 512, raising=False)
    _add(env)
    async with _client() as client:
        ref = {"ref": "@notes/add"}
        assert (await client.post("/api/security/tool-grants/remove", json=ref)).status == 200
        _restart(monkeypatch, kept=_TOOLS if over else None)
        agent_mod.rebuild_agent_config(clean=True)
        assert _allowed(env) == (["@notes/read"] if over else [])
        # Not checked yet: nothing is saved.
        before = env["store"].read_bytes()
        assert (await _later(client, True)).status == 409
        _gains(monkeypatch)
        spec = env["spec"].read_bytes()
        for _ in range(2):
            resp = await _later(client, True)
            assert (resp.status, (await resp.json())["code"]) == (409, "new_chat_first")
        # A refused request writes nothing and gives no tool a grant.
        assert (env["store"].read_bytes(), env["spec"].read_bytes()) == (before, spec)
        # What a new chat's start runs.
        assert agent_mod.ensure_agent_materialized("kirocrew")
        assert _allowed(env) == ["@notes/read", "@notes/word"]
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == ["read", "word"]


@pytest.mark.asyncio
async def test_a_tool_gained_over_a_restart_that_the_page_says_asks_keeps_asking(env, monkeypatch):
    _add(env)
    async with _client() as client:
        ref = {"ref": "@notes/add"}
        assert (await client.post("/api/security/tool-grants/remove", json=ref)).status == 200
        _restart(monkeypatch, kept=_TOOLS)
        agent_mod.rebuild_agent_config(clean=True)
        _gains(monkeypatch, "write")
        listed = await (await client.get("/api/security/tool-grants?server=notes")).json()
        assert sorted(listed["agentAllows"]) == ["read", "word"]
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == ["read", "word"]


@pytest.mark.parametrize(
    ("approve", "rules", "named"),
    [
        # Held in part: named, with what holds the rest.
        ("@notes/*", {"confirm_tools": ["@notes/del*"]}, {"@notes/*": ["@notes/del*"]}),
        ("@notes/*", {"auto_deny_tools": ["delete_*"]}, {"@notes/*": ["delete_*"]}),
        ("@notes/*", {"confirm_tools": ["@notes/[!r]*"]}, {"@notes/*": ["@notes/[!r]*"]}),
        ("@no*/*", {"auto_deny_tools": ["mcp__*"]}, None),
        # Held whole: not named.
        ("@notes/re*", {"confirm_tools": ["@notes/re*"]}, None),
        ("@notes/re?d*", {"confirm_tools": ["@notes/re*"]}, None),
        ("@notes/re*", {"auto_deny_tools": ["r*"]}, None),
        # No tool in common: no exception.
        ("@notes/re*", {"confirm_tools": ["@notes/del*"]}, {"@notes/re*": []}),
        ("@notes/re*", {"confirm_tools": ["@other/re*", "re*"]}, {"@notes/re*": []}),
        # It matches through the server's name too, so a rule on tool names holds a part.
        ("*note*", {"confirm_tools": ["@notes/*note*"]}, {"*note*": ["@notes/*note*"]}),
        ("*tes*x", {"confirm_tools": ["@notes/*tes*x"]}, {"*tes*x": ["@notes/*tes*x"]}),
        ("*read*", {"confirm_tools": ["@notes/*read*"]}, None),
    ],
)
def test_a_pattern_is_named_with_what_holds_some_of_its_tools_back(env, approve, rules, named):
    from kiro_crew.dashboard.agent_spec_grants import later_exceptions

    _hooks(env, auto_approve_tools=[approve], **rules)
    _add(env)
    patterns, _, but = later_exceptions("notes")
    assert {p: but.get(p, []) for p in patterns} == (named or {})


@pytest.mark.parametrize(
    ("rules", "but"),
    [
        ([("allow", "notes/*", ("notes/del*", "other/x"))], ["notes/del*"]),
        ([("allow", "notes/re*", ("notes/x",))], []),
        # A second rule with the same pattern lets through what the first one leaves out.
        ([("allow", "notes/*", ("notes/a",)), ("allow", "notes/*", ("notes/b",))], []),
        ([("allow", "notes/*", ("notes/a",)), ("ask", "notes/w*", ())], ["notes/a", "notes/w*"]),
    ],
)
def test_a_rule_is_named_with_what_it_leaves_out(env, rules, but):
    from kiro_crew.dashboard.agent_spec_grants import later_exceptions

    _add(env)
    block = [r for e, m, x in rules for r in _rules(e, m, exclude=x)["rules"]]
    _edit_spec(env, permissions={"rules": block})
    patterns, _, found = later_exceptions("notes")
    assert patterns == [rules[0][1]] and found.get(rules[0][1], []) == but


@pytest.mark.parametrize("left_out", ["notes/read_public", "notes/read*"])
def test_a_tool_one_rule_leaves_out_and_another_allows_is_named_by_itself(env, left_out):
    from kiro_crew.dashboard.agent_spec_grants import later_exceptions

    _add(env)
    wide = _rules("allow", "notes/*", exclude=(left_out,))["rules"]
    one = _rules("allow", "notes/read_public", exclude=("notes/unused",))["rules"]
    _edit_spec(env, permissions={"rules": [*wide, *one]})
    patterns, _, but = later_exceptions("notes")
    assert patterns == ["notes/*", "notes/read_public"] and but == {"notes/*": [left_out]}


def test_a_tool_that_no_rule_lets_run_is_not_named_by_itself(env):
    from kiro_crew.dashboard.agent_spec_grants import later_exceptions

    _add(env)
    wide = _rules("allow", "notes/*", exclude=("notes/read*",))["rules"]
    none = _rules("allow", "notes/read_public", exclude=("notes/*",))["rules"]
    _edit_spec(env, permissions={"rules": [*wide, *none]})
    assert later_exceptions("notes")[0] == ["notes/*"]


def test_a_rule_kiro_agent_drops_hides_no_other_pattern(env):
    """A rule with more exceptions than are sent is left out, in this reading as well."""
    from kiro_crew.dashboard.agent_spec_grants import later_exceptions

    _add(env)
    long = tuple(f"notes/x{i}" for i in range(65))
    dropped = _rules("allow", "notes/w*", exclude=long)["rules"]
    kept = _rules("allow", "notes/re*", exclude=("notes/red",))["rules"]
    other = _rules("deny", "cal/x")["rules"]
    # As written, 200 rules travel. Counting the dropped one as well would refuse the block.
    _edit_spec(env, permissions={"rules": [*dropped, *kept]})
    assert later_exceptions("notes")[0] == ["notes/re*"]
    wide = _rules("deny", *(f"cal/y{i}" for i in range(65)))["rules"]
    _edit_spec(env, permissions={"rules": [*dropped, *kept, *wide, *other * 197]})
    assert later_exceptions("notes")[0] == ["notes/re*"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", [True, False])
@pytest.mark.parametrize("chosen", [["read", "word"], []])
async def test_a_tool_that_asked_still_asks_when_it_comes_back_to_an_empty_server(
    env, monkeypatch, kept, chosen
):
    """Off is refused while the check finds no tools, whatever is known of the ones it had."""
    from kiro_crew.dashboard import agent_spec_grants

    entry = {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: chosen}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": entry}}), encoding="utf-8")
    _restart(monkeypatch, kept=_TOOLS if kept else None)
    agent_mod.rebuild_agent_config()
    monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: [])
    async with _client() as client:
        resp = await _later(client, False)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tools_now")
    assert _stored(env) == entry
    _gains(monkeypatch)
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == [f"@notes/{name}" for name in chosen]


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [None, [], ["files/read"], ["files/read", "read me/x"]])
async def test_off_is_refused_while_no_tool_that_could_ask_is_listed(env, monkeypatch, listed):
    """A list that is missing, empty or holds only names no list can keep tells nobody who asked."""
    from kiro_crew.dashboard import agent_spec_grants

    entry = {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: ["read"]}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": entry}}), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: listed)
    async with _client() as client:
        assert (await _later(client, False)).status == 409
    assert _stored(env) == entry
    agent_mod.rebuild_agent_config()
    assert _allowed(env) == ["@notes/read"]


@pytest.mark.asyncio
async def test_an_empty_check_puts_no_saved_choice_back_in_force(env, monkeypatch):
    """The spec lacks the grant, so ``read`` asks now, whatever the saved list says."""
    from kiro_crew.dashboard import agent_spec_grants

    entry = {**_ENTRY, MOUNT_ONLY_KEY: True, CHOSEN_TOOLS_KEY: ["read"]}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": entry}}), encoding="utf-8")
    agent_mod.rebuild_agent_config()
    monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: [])
    async with _client() as client:
        # In force already: nothing to do, and nothing to refuse.
        assert (await _later(client, True)).status == 200
        _edit_spec(env, allowedTools=["@notes/ping"])
        before = env["store"].read_bytes(), env["spec"].read_bytes()
        resp = await _later(client, True)
        assert (resp.status, (await resp.json()).get("code")) == (409, "no_tools_now")
    assert (env["store"].read_bytes(), env["spec"].read_bytes()) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("known_by", ["the kept names", "its Ask list", "its grants"])
async def test_a_server_that_lost_its_tools_for_now_keeps_their_approvals(
    env, monkeypatch, known_by
):
    from kiro_crew.dashboard import agent_spec_grants

    _add(env)
    async with _client() as client:
        if known_by == "its Ask list":
            ref = {"ref": "@notes/add"}
            assert (await client.post("/api/security/tool-grants/remove", json=ref)).status == 200
    if known_by == "its grants":
        entry = {**_ENTRY, MOUNT_ONLY_KEY: True}
        env["store"].write_text(json.dumps({"mcpServers": {"notes": entry}}), encoding="utf-8")
        agent_mod.rebuild_agent_config()
        _edit_spec(env, allowedTools=["@notes/re*"])
    _restart(monkeypatch, kept=_TOOLS if known_by == "the kept names" else None)
    monkeypatch.setattr(agent_spec_grants, "_checked_tools", lambda name: [])
    before, runs = env["store"].read_bytes(), _allowed(env)
    async with _client() as client:
        resp = await _later(client, True)
        assert (resp.status, (await resp.json())["code"]) == (409, "no_tools_now")
    assert (env["store"].read_bytes(), _allowed(env)) == (before, runs) and runs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "by", ["a rule that asks", "a rule that allows", "the owner's pattern", "a card's grant"]
)
async def test_a_name_that_loses_nothing_refuses_nothing(env, monkeypatch, by):
    """It asks now, or another setting keeps letting it run."""
    _gains(monkeypatch, "docs:search")
    if by == "the owner's pattern":
        _hooks(env, auto_approve_tools=["@notes/docs:*"])
    elif by == "a card's grant":
        monkeypatch.setattr(
            "kiro_crew.dashboard.always_allow_tool.list_grants", lambda: ["@notes/docs:search"]
        )
    _add(env)
    if by == "a rule that asks":
        _edit_spec(env, permissions=_rules("ask", "notes/docs:search"))
    elif by == "a rule that allows":
        _edit_spec(env, permissions=_rules("allow", "notes/docs:*", exclude=("notes/x",)))
    async with _client() as client:
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == _TOOLS


@pytest.mark.asyncio
async def test_a_rule_that_makes_every_tool_ask_does_not_refuse_the_switch(env, monkeypatch):
    """The spec has no grant because the rule withholds them, not for want of a tool list."""
    _hooks(env, confirm_tools=["@notes/read"])
    _add(env)
    asks = {**_ENTRY, MOUNT_ONLY_KEY: True, ASK_TOOLS_KEY: ["add"]}
    env["store"].write_text(json.dumps({"mcpServers": {"notes": asks}}), encoding="utf-8")
    _restart(monkeypatch, kept=_TOOLS)
    agent_mod.rebuild_agent_config()
    _gains(monkeypatch)
    async with _client() as client:
        assert (await _later(client, True)).status == 200
    assert _stored(env)[CHOSEN_TOOLS_KEY] == []


def test_a_full_store_cuts_the_long_lists_before_it_drops_a_server(env, monkeypatch):
    from kiro_crew import mcp_tool_names_store as store

    monkeypatch.setattr(store, "_STORE_MAX_BYTES", 20_000)
    store.record_tool_names("notes", _TOOLS)
    for name in ("one", "two"):
        store.record_tool_names(name, [f"{name}-{i:04}" for i in range(1_000)])
    assert store.remembered_tool_names("notes") == _TOOLS
    assert [len(store.remembered_tool_names(n)) for n in ("one", "two")] == [512, 512]
