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
