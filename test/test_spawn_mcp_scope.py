"""``spawn_run`` / ``spawn_sub_agents`` ``mcp_servers``: what a sub-agent run carries.

Pinned here: a run on the default agent keeps ``kirocrew-core`` plus what the call
names; a named agent and a Bot's run are unchanged; a run never gets more than
its parent; off the positive backend set a list is refused and the default keeps
every server and says so; both tools carry the argument in their MCP schema and
tell the model to name servers on the first call; the run is told what it lacks.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.dashboard import spawn_mcp_scope as route
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DEFAULT = "kirocrew"
NAMED = "my-reviewer"


def _spec(name: str = DEFAULT) -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron", "kirocrew-guide")}
    servers.update(slack={"command": "slack-mcp"}, puppeteer={"command": "npx"})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _execution(template: str = DEFAULT, selection=None, member=None) -> ExecutionContext:
    store = MemoryStoreRef(member or "default", member) if member else MemoryStoreRef("default")
    return ExecutionContext(member, store, "template", template, mcp_selection=selection)


@pytest.fixture
def start_on(monkeypatch):
    """The backend a run starts on, and the spec it reads, without config or disk."""
    from kiro_crew import mate_worker, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.config import loader

    chosen = {"backend": ACP_BACKEND_KAS, "real": mate_worker.subagent_start_backend}
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: chosen["backend"])
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    return chosen


def _scope(raw, execution, agent=""):
    return asyncio.run(route.spawn_mcp_scope(raw, execution, agent=agent, backend=None, cwd=""))


def test_a_default_agent_run_keeps_kirocrew_core_and_says_what_it_lacks(start_on):
    execution, receipt, refusal = _scope(None, _execution())

    assert refusal is None
    assert execution.mcp_selection == ()
    assert receipt["mcp_servers_left_out"] == [
        "kirocrew-cron",
        "kirocrew-guide",
        "puppeteer",
        "slack",
    ]
    note = route.receipt_note(receipt)
    assert note.startswith("MCP servers not given to this sub-agent: kirocrew-cron")
    assert "mcp_servers" in note


def test_a_named_server_rides_the_run(start_on):
    execution, receipt, refusal = _scope(["slack"], _execution())

    assert refusal is None and execution.mcp_selection == ("slack",)
    assert "slack" not in receipt["mcp_servers_left_out"]


@pytest.mark.parametrize(
    "execution, agent",
    [(_execution(NAMED), ""), (_execution(), NAMED), (_execution(member="bot"), "")],
    ids=["named-template", "named-agent", "member-run"],
)
def test_a_named_agent_or_a_members_run_is_unchanged(start_on, execution, agent):
    out, receipt, refusal = _scope(None, execution, agent)

    assert out is execution and receipt == {} and refusal is None


def test_a_run_never_gets_more_than_its_parent(start_on):
    _, _, refusal = _scope(["puppeteer"], _execution(selection=("slack",)))

    assert refusal is not None and refusal.status == 400
    body = json.loads(refusal.body)
    assert body["code"] == sel.UNKNOWN_CODE and "nothing was spawned" in body["error"]


def test_off_the_set_a_list_is_refused_and_the_default_keeps_every_server(start_on):
    start_on["backend"] = ACP_BACKEND_KIRO

    _, _, refusal = _scope(["slack"], _execution())
    execution, receipt, none = _scope(None, _execution())

    assert json.loads(refusal.body)["code"] == sel.UNSUPPORTED_CODE
    assert none is None and execution.mcp_selection is None
    assert route.receipt_note(receipt).startswith("MCP servers: every MCP server kept")


def test_a_malformed_list_is_refused(start_on):
    _, _, refusal = _scope("slack", _execution())

    assert json.loads(refusal.body)["code"] == sel.INVALID_CODE


# ── the tools ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["spawn_run", "spawn_sub_agents"])
def test_both_spawn_tools_take_mcp_servers_and_say_to_name_them(name):
    from kiro_crew.mcp_tools.spawn_parts.schemas import schemas
    from kiro_crew.validation import validate_tool_args
    from kiro_crew.validation_parts.core_agent_schemas import (
        SPAWN_RUN_SCHEMA,
        SPAWN_SUB_AGENTS_SCHEMA,
    )

    tool = next(t for t in schemas(names_only=True) if t["name"] == name)
    prop = tool["inputSchema"]["properties"]["mcp_servers"]

    assert prop["type"] == "array" and "first call" in prop["description"]
    assert "mcp_servers" in tool["description"]
    schema = SPAWN_RUN_SCHEMA if name == "spawn_run" else SPAWN_SUB_AGENTS_SCHEMA
    args = {
        "mcp_servers": ["slack"],
        **({"agents": [{"prompt": "x"}]} if name != "spawn_run" else {}),
    }
    assert validate_tool_args(args, schema)["mcp_servers"] == ["slack"]


@pytest.mark.parametrize("name", ["spawn_run", "spawn_sub_agents"])
def test_both_spawn_tools_say_which_child_an_omitted_list_narrows(name):
    """With nothing named, only a default-agent child started on kas is narrowed, and
    not on a person's own typed turn (``messaging_api/spawn.py``) or a Bot's run
    (``automated_mcp_scope.start_default``); every other child keeps its agent's."""
    from kiro_crew.agent_sdk.backends import backend_to_stored
    from kiro_crew.mcp_tools.spawn_parts.schemas import schemas

    tool = next(t for t in schemas(names_only=True) if t["name"] == name)
    text = " ".join(tool["inputSchema"]["properties"]["mcp_servers"]["description"].split())

    assert f"on {backend_to_stored(ACP_BACKEND_KAS)} a default-agent child gets only" in text
    assert "kirocrew-core (a worker's also kirocrew-work)" in text
    assert "unless a person typed this turn in their own dashboard chat" in text
    assert "or it is a Bot's run" in text
    assert "any other child keeps its agent's servers" in text
    assert "Never more than this session has" in text


def _omitted_list_text(tool: str) -> str:
    """What *tool* tells the model an omitted ``mcp_servers`` gives, spaces folded."""
    from kiro_crew.mcp_tools.catalog.workflows import schemas as workflow_schemas
    from kiro_crew.mcp_tools.control_parts.schemas import schemas as control_schemas
    from kiro_crew.mcp_tools.spawn_parts.schemas import schemas as spawn_schemas

    if tool == "workflow_run":
        listed = workflow_schemas()
    elif tool == "task_run":
        listed = control_schemas(names_only=True)
    else:
        listed = spawn_schemas(names_only=True)
    row = next(t for t in listed if t["name"] == tool)
    if tool in ("spawn_run", "spawn_sub_agents"):
        return " ".join(row["inputSchema"]["properties"]["mcp_servers"]["description"].split())
    return " ".join(row["description"].split())


@pytest.mark.parametrize(
    "tool, kind",
    [
        ("spawn_run", "subagent"),
        ("spawn_sub_agents", "subagent"),
        ("task_run", "step"),
        ("workflow_run", "step"),
    ],
)
def test_the_bots_run_a_text_names_is_the_start_that_carries_a_bots_id(tool, kind):
    """The start each ``mcp_servers`` text says keeps every server as "a Bot's run" is
    ``start_default``'s *member*: the Bot the run's record names
    (``automated_mcp_scope.run_member``; a crew member is a Bot). The same
    default-agent start without it is narrowed."""
    from kiro_crew import automated_mcp_scope as scope

    assert kind in (scope.KIND_SUBAGENT, scope.KIND_STEP)
    assert "it is a Bot's run" in _omitted_list_text(tool)
    assert scope.start_default(kind, DEFAULT) is not None
    assert scope.start_default(kind, DEFAULT, member="bot") is None


def test_an_older_bots_spawn_with_nothing_named_comes_back_unchanged(monkeypatch):
    """A Bot's record that names it by its selection alone, with no ``member_id``, is
    still a Bot's run: the route returns it as it is and reads no spec."""
    seen: list = []
    monkeypatch.setattr(route, "_scoped", lambda *a: seen.append(a))
    run = ExecutionContext(None, MemoryStoreRef("default"), "member", DEFAULT, selection_name="b")

    out = asyncio.run(route.spawn_mcp_scope(None, run, agent="", backend=None, cwd=""))

    assert out == (run, {}, None) and seen == []


@pytest.fixture
def posted(monkeypatch):
    from unittest.mock import MagicMock

    from kiro_crew import mcp_core

    bodies: list[dict] = []

    def _post(path, body, **_kw):
        bodies.append(dict(body))
        return {"id": f"r{len(bodies)}", "status": "spawned", "mcp_note": "MCP servers not given"}

    monkeypatch.setattr(mcp_core, "_post", _post)
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:p")
    monkeypatch.setattr(mcp_core, "sel", lambda: MagicMock())
    return bodies


def test_spawn_run_forwards_the_list_to_every_child(posted):
    from kiro_crew.mcp_tools import spawn

    step = spawn.spawn_run("spawn_run", {"tasks": ["a", "b"], "mcp_servers": ["slack"]})
    step._submit_one(0)
    step._submit_one(1)

    assert [b.get("mcp_servers") for b in posted] == [["slack"], ["slack"]]


def test_spawn_run_without_a_list_sends_no_key(posted):
    from kiro_crew.mcp_tools import spawn

    spawn.spawn_run("spawn_run", {"task": "a"})._submit_one(0)

    assert "mcp_servers" not in posted[0]


def test_spawn_sub_agents_forwards_the_list_and_keeps_the_note_once(posted):
    from kiro_crew.mcp_tools.spawn_parts import wave

    step = wave.spawn_sub_agents(
        "spawn_sub_agents",
        {"agents": [{"prompt": "a"}, {"prompt": "b"}], "mcp_servers": ["slack"]},
    )
    step._submit_one()
    step._submit_one()

    assert [b.get("mcp_servers") for b in posted] == [["slack"], ["slack"]]
    assert step.mcp_notes == ["MCP servers not given"]


def test_a_finished_wave_says_once_what_its_children_were_not_given(posted, monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools.spawn_parts import wave

    monkeypatch.setattr(mcp_core, "_get", lambda *_a, **_k: {"done": True, "result": "ok"})
    step = wave.spawn_sub_agents("spawn_sub_agents", {"agents": [{"prompt": "a"}, {"prompt": "b"}]})
    step._submit_one()
    step._submit_one()
    step.mcp_notes.append(step.mcp_notes[0])  # a note cut to its cap is kept per child

    reply = step._collect()

    assert reply.count('"status": "completed"') == 2
    assert reply.count("MCP servers not given") == 1 and '"status": "mcp_servers"' in reply


# ── the run is told ────────────────────────────────────────────────────


def test_a_sub_agent_is_told_what_it_was_not_given(tmp_path: Path, monkeypatch):
    from kiro_crew.agent_sdk.agent_specs import load_agent_spec
    from kiro_crew.config import paths
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly import worker_mcp
    from kiro_crew.memory import MemoryStore

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / f"{DEFAULT}.json").write_text(json.dumps(_spec()), encoding="utf-8")
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    # Dispatch's spec read answers from the folder as written.
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.worker_session_spec.worker_session_spec",
        lambda agent, backend, work_dir=None: load_agent_spec(agents, agent),
    )
    monkeypatch.setattr(
        sel, "session_scope", lambda key: ((), False) if key == "subagent:r1" else (None, False)
    )
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))

    block = worker_mcp.turn_block(builder, "subagent:r1", DEFAULT, rebuilt=True)

    assert block.startswith("[WORKER MCP] These MCP servers were not given to this sub-agent")
    assert "slack" in block and "kirocrew-core" not in block
    assert sel.HOW_TO_ASK_IN_REPLY in block
    assert worker_mcp.turn_block(builder, "subagent:r2", DEFAULT, rebuilt=True) == ""


def test_the_gate_tells_a_sub_agent_to_ask_in_its_reply(monkeypatch):
    monkeypatch.setattr(sel, "session_scope", lambda key: ((), False))
    monkeypatch.setattr(sel, "session_template", lambda key: DEFAULT)

    reason = sel.gate_refusal("subagent:r1", "slack")

    assert "slack was not given to this sub-agent (its parent named only: none)" in reason
    assert sel.HOW_TO_ASK_IN_REPLY in reason


def _bare_starter(selection: tuple[str, ...]) -> ExecutionContext:
    """A sub-agent run's record as ``derive_execution`` copies it from a bare step."""
    from dataclasses import replace

    return replace(_execution(selection=selection), mcp_bare=True)


def _kept(execution: ExecutionContext) -> set[str]:
    spec = sel.narrowed_spec(_spec(), execution.mcp_selection, execution.mcp_bare)
    return {n for n, e in spec["mcpServers"].items() if not e.get("disabled")}


def test_a_bare_starters_run_with_nothing_named_is_bare(start_on):
    execution, _receipt, refusal = _scope(None, _bare_starter(()))

    assert refusal is None
    assert execution.mcp_selection == () and execution.mcp_bare is True
    assert _kept(execution) == set()


def test_a_bare_starters_run_takes_kirocrew_core_only_from_the_starters_set(start_on):
    _execution_, _receipt, refusal = _scope(["kirocrew-core"], _bare_starter(()))
    assert refusal is not None and json.loads(refusal.body)["code"] == sel.UNKNOWN_CODE

    execution, _receipt, refusal = _scope(["kirocrew-core"], _bare_starter(("kirocrew-core",)))
    assert refusal is None and execution.mcp_bare is True
    assert _kept(execution) == {"kirocrew-core"}


def test_every_mcp_servers_schema_caps_a_name_as_the_validators_do(runtime_fabric_on):
    """The tool schemas say what ``item_max_len=128`` enforces."""
    from kiro_crew.fabric_fields_on import _MCP_SERVERS_PROPERTY
    from kiro_crew.mcp_tools.control_parts.schemas import schemas as control_schemas
    from kiro_crew.mcp_tools.spawn_parts.schemas import schemas as spawn_schemas

    tools = {t["name"]: t for t in (*spawn_schemas(), *control_schemas())}
    props = [
        tools[name]["inputSchema"]["properties"]["mcp_servers"]
        for name in ("spawn_run", "spawn_sub_agents", "spawn_continue", "task_run")
    ]

    for prop in (*props, _MCP_SERVERS_PROPERTY):
        assert prop["items"] == {"type": "string", "maxLength": sel.MAX_NAME_CHARS}
        assert prop["maxItems"] == sel.MAX_NAMES


@pytest.mark.parametrize(
    ("gateway", "own", "narrowed"),
    [(ACP_BACKEND_KAS, "claude", False), ("claude", ACP_BACKEND_KAS, True)],
    ids=["claude-run-on-a-kas-gateway", "kas-run-on-a-claude-gateway"],
)
def test_the_runs_own_backend_decides_the_default(start_on, monkeypatch, gateway, own, narrowed):
    """The run's own backend (``subagent_start_backend``'s answer for a named one), never
    the gateway's: a claude run keeps every server, a KAS run takes the default."""
    from types import SimpleNamespace

    from kiro_crew import mate_worker
    from kiro_crew.config import loader

    config = SimpleNamespace(agent=SimpleNamespace(acp_backend=gateway))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: config))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", start_on["real"])
    execution, receipt, refusal = asyncio.run(
        route.spawn_mcp_scope(None, _execution(), agent="", backend=own, cwd="")
    )
    assert refusal is None
    assert (execution.mcp_selection == ()) is narrowed
    assert ("mcp_servers_note" in receipt) is not narrowed


def test_a_narrowed_workers_claude_run_is_told_what_it_carries(start_on):
    """``spawn_run``'s line for a narrowed worker's run that names nothing on claude."""
    start_on["backend"] = "claude"
    parent = _execution("kirocrew-worker", selection=())

    execution, receipt, refusal = _scope(None, parent)

    assert refusal is None and execution is parent
    assert route.receipt_note(receipt) == (
        "MCP servers: it keeps this session's narrowing, so of Crew's MCP servers it "
        "carries only kirocrew-core; mcp_servers only narrows that list, so a server "
        "outside it cannot be given to it"
    )
