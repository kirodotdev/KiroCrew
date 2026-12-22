"""``mcp_servers`` on ``session_create`` and ``work_dispatch``: a narrowed worker.

Pinned here, one block per rule of ``kiro_crew.worker_mcp_selection``:

1. it only narrows: a name the worker lacks, or one switched off, is refused before
   any session exists, naming the valid names; nothing is ever added;
2. Kiro Crew's own servers are always kept, from the registry, and ``[]`` leaves
   exactly those the worker's spec carries;
3. a backend outside the positive set refuses a dispatch that names servers, and a
   narrowed session's sub-agent run on such a backend;
4. a dispatch that names nothing leaves every reader returning what it read before;
5. a narrowed worker's sub-agents (its record) and engine sub-agents (KAS's batch)
   never get a withheld server;
6. the selection lives on each child's own record: two creates at once with
   different lists bind different records;
7. no grant, allowed tool or auto-approve is added.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import fabric_worker_mcp_servers as worker_mcp_servers
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    derive_execution,
    execution_from_record,
    read_session_execution,
)
from kiro_crew.hooks import TOOL_DENY, HookManager, ToolCall

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The create seam's own spec reader, before the autouse fixture replaces it.
_REAL_CHILD_SPEC = worker_mcp_servers._child_spec

WORKER = "kirocrew-worker"
CREW_OWN = ("kirocrew-core", "kirocrew-cron", "kirocrew-guide", "kirocrew-mate", "kirocrew-work")
#: What a worker keeps whatever it is given: what it needs to talk to its conductor.
KEPT = ("kirocrew-core", "kirocrew-work")


def _worker_spec() -> dict:
    """The stock worker's shape: Crew's own five plus three of the person's servers."""
    servers = {name: {"command": name} for name in CREW_OWN}
    servers.update(
        slack={"command": "slack-mcp", "autoApprove": ["read"]},
        puppeteer={"command": "npx", "args": ["puppeteer-mcp"]},
        muted={"command": "muted-mcp", "disabled": True},
    )
    return {
        "name": WORKER,
        "tools": ["fs_read", *(f"@{n}" for n in servers)],
        "allowedTools": ["fs_read", "@slack/read", "@puppeteer", "@kirocrew-work"],
        "mcpServers": servers,
    }


def _execution(selection=None) -> ExecutionContext:
    return ExecutionContext(
        None, MemoryStoreRef("default"), "template", WORKER, mcp_selection=selection
    )


def _unmuted(spec: dict) -> set[str]:
    return {n for n, e in spec["mcpServers"].items() if not e.get("disabled")}


# ── the create route ─────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _worker_template(_floor_monkeypatch):
    """Resolve the worker as the shared template, and read the fixture spec as its spec."""
    from kiro_crew.config.sections import ResolvedBindings

    real = sc.resolve_agent_bindings

    def resolve(cfg, requested, *args, **kwargs):
        if requested != WORKER:
            return real(cfg, requested, *args, **kwargs)
        return ResolvedBindings(
            workspace_dir=Path("workspace"),
            memory_store_name="default",
            effective_memory_config={},
            kiro_agent=WORKER,
            selection_kind="template",
            resolved_alias=WORKER,
        )

    _floor_monkeypatch.setattr(sc, "resolve_agent_bindings", resolve)
    _floor_monkeypatch.setattr(worker_mcp_servers, "_child_spec", lambda *a, **_k: _worker_spec())


def _create(state, caller, **kwargs):
    return asyncio.run(
        sc.create_session(
            state, caller_session_key=_key(caller), agent=WORKER, agent_kind="template", **kwargs
        )
    )


def _child_record(state, created) -> ExecutionContext | None:
    return read_session_execution(slot_history_key(state.get_slot(created["target"])))


def test_named_servers_land_on_the_childs_record(tmp_path):
    state = _make_state(tmp_path)
    created = _create(state, _slot(state, "chat-1"), mcp_servers=["slack"])

    assert _child_record(state, created).mcp_selection == ("slack",)


def test_a_persons_chats_agent_opening_a_worker_gives_it_the_default(tmp_path):
    """Any session's worker-template child takes the default, not only a conductor's."""
    state = _make_state(tmp_path)
    created = _create(state, _slot(state, "chat-1"))

    record = _child_record(state, created)
    assert record is not None and record.mcp_selection == ()
    assert record.to_record()["mcp_selection"] == []


@pytest.mark.parametrize(
    ("names", "unknown"),
    [
        (["slack", "github"], "github"),
        (["muted"], "muted"),
        (["Slack"], "Slack"),
    ],
    ids=["not-in-spec", "switched-off-in-spec", "other-case"],
)
@pytest.mark.parametrize("dry_run", [False, True], ids=["create", "dry-run"])
def test_a_name_the_worker_lacks_is_refused_naming_the_valid_ones(
    tmp_path, names, unknown, dry_run
):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        _create(state, caller, mcp_servers=names, dry_run=dry_run)

    assert exc.value.code == "unknown_mcp_server"
    assert unknown in str(exc.value) and "puppeteer, slack" in str(exc.value)
    assert "nothing was created" in str(exc.value)
    assert state.live_slot_count() == before


def test_a_server_a_config_scope_switches_off_is_refused(tmp_path, monkeypatch):
    from kiro_crew import mcp_cleanup

    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset({"slack"}))
    state = _make_state(tmp_path)

    with pytest.raises(sc.SessionControlError) as exc:
        _create(state, _slot(state, "chat-1"), mcp_servers=["slack"])

    assert exc.value.code == "unknown_mcp_server"


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ([], ()),
        (["slack", "slack"], ("slack",)),
        (["kirocrew-core", "slack"], ("slack",)),
    ],
    ids=["empty", "duplicate", "always-kept-name"],
)
def test_the_stored_selection(tmp_path, raw, stored):
    state = _make_state(tmp_path)
    created = _create(state, _slot(state, "chat-1"), mcp_servers=raw)

    assert _child_record(state, created).mcp_selection == stored


@pytest.mark.parametrize("raw", ["slack", [1], [""], ["x" * 129], ["s"] * 65])
def test_a_malformed_list_is_refused(tmp_path, raw):
    state = _make_state(tmp_path)

    with pytest.raises(sc.SessionControlError) as exc:
        _create(state, _slot(state, "chat-1"), mcp_servers=raw)

    assert exc.value.code == "invalid_field_type"


def test_a_backend_outside_the_set_refuses_a_list_before_spawn(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        _create(state, caller, mcp_servers=["slack"], backend="")

    assert exc.value.code == "mcp_selection_unsupported"
    assert "kiro backend" in str(exc.value)
    assert state.live_slot_count() == before


def test_the_same_backend_without_a_list_dispatches_as_before(tmp_path):
    state = _make_state(tmp_path)
    created = _create(state, _slot(state, "chat-1"), backend="")

    assert _child_record(state, created).mcp_selection is None


def test_two_creates_at_once_bind_their_own_lists(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    async def both():
        return await asyncio.gather(
            sc.create_session(
                state,
                caller_session_key=_key(caller),
                agent=WORKER,
                agent_kind="template",
                mcp_servers=["slack"],
            ),
            sc.create_session(
                state,
                caller_session_key=_key(caller),
                agent=WORKER,
                agent_kind="template",
                mcp_servers=["puppeteer"],
            ),
        )

    one, two = asyncio.run(both())

    assert _child_record(state, one).mcp_selection == ("slack",)
    assert _child_record(state, two).mcp_selection == ("puppeteer",)


def test_the_module_keeps_no_per_caller_state():
    """The selection lives on the record. The one thing held is which sessions' records
    were read carrying one (``_SEEN_SELECTED``), a copy of each record's own word that
    tells a record that cannot be read from one with no selection."""
    mutable = (dict, list, set)
    assert [
        n for n, v in vars(sel).items() if isinstance(v, mutable) and not n.startswith("__")
    ] == ["_SEEN_SELECTED"]


# ── a nested conductor ───────────────────────────────────────────────


def test_a_narrowed_callers_child_keeps_the_narrowing_and_cannot_widen():
    async def run(raw, caller):
        execution, _receipt = await worker_mcp_servers.mcp_selection_for_child(
            raw, _execution(), caller, None, None, "kas", None
        )
        return execution

    narrowed = _execution(("slack",))
    assert asyncio.run(run(None, narrowed)).mcp_selection == ("slack",)
    assert asyncio.run(run([], narrowed)).mcp_selection == ()
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(run(["puppeteer"], narrowed))
    assert exc.value.code == "unknown_mcp_server"


def test_a_granted_callers_child_takes_the_selection_without_the_grants():
    """L1: a grant ends with its item, so a child never carries it."""
    granted = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        WORKER,
        mcp_selection=("slack",),
        mcp_granted=("puppeteer",),
    )
    child, _receipt = asyncio.run(
        worker_mcp_servers.mcp_selection_for_child(
            None, _execution(), granted, None, None, "kas", None
        )
    )

    assert child.mcp_selection == ("slack",) and child.mcp_granted == ()


def test_a_fork_keeps_no_grant(monkeypatch):
    """L1: a fork of a granted worker is bound without the grant."""
    from kiro_crew import execution_context
    from kiro_crew.dashboard import chat_fork

    granted = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        WORKER,
        mcp_selection=("slack",),
        mcp_granted=("puppeteer",),
    )
    bound: list[ExecutionContext] = []
    monkeypatch.setattr(chat_fork, "_fork_execution_context", lambda *a: granted)
    monkeypatch.setattr(
        execution_context, "bind_session_execution", lambda key, e, **k: bound.append(e)
    )
    monkeypatch.setattr(execution_context, "source_vouch_agrees", lambda *a: False)

    chat_fork._bind_fork_execution(("src",), "child", granted)

    assert bound[0].mcp_selection == ("slack",) and bound[0].mcp_granted == ()


def test_a_narrowed_callers_child_is_refused_where_a_selection_cannot_hold():
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            worker_mcp_servers.mcp_selection_for_child(
                None, _execution(), _execution(("slack",)), None, None, "", None
            )
        )
    assert exc.value.code == "mcp_selection_unsupported"


def test_a_bots_worker_is_checked_against_its_own_kit(monkeypatch):
    from kiro_crew import mate_worker

    kit = {"name": "kirocrew-mate-worker", "tools": ["@jira"], "mcpServers": {"jira": {}}}
    monkeypatch.setattr(mate_worker, "member_worker_spec", lambda crew: kit)
    monkeypatch.setattr(worker_mcp_servers, "_child_spec", _REAL_CHILD_SPEC)

    def run(raw):
        return asyncio.run(
            worker_mcp_servers.mcp_selection_for_child(
                raw, _execution(), None, None, None, "kas", "bot"
            )
        )[0]

    assert run(["jira"]).mcp_selection == ("jira",)
    with pytest.raises(sc.SessionControlError) as exc:
        run(["slack"])
    assert exc.value.code == "unknown_mcp_server" and "jira" in str(exc.value)


# ── the record ───────────────────────────────────────────────────────


def test_the_record_round_trips_and_omits_no_selection():
    plain = _execution()
    narrowed = _execution(("slack",))

    assert "mcp_selection" not in plain.to_record()
    assert narrowed.to_record()["mcp_selection"] == ["slack"]
    record = {"execution_context": narrowed.to_record()}
    assert execution_from_record(record).mcp_selection == ("slack",)
    with pytest.raises(ValueError):
        ExecutionContext(None, MemoryStoreRef("default"), "template", WORKER, mcp_selection="x")  # type: ignore[arg-type]


def test_a_grant_rides_the_record_and_widens_only_the_selection():
    granted = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        WORKER,
        mcp_selection=("slack",),
        mcp_granted=("puppeteer",),
    )
    record = granted.to_record()
    assert record["mcp_granted"] == ["puppeteer"]
    assert "mcp_granted" not in _execution(("slack",)).to_record()
    back = execution_from_record({"execution_context": record})
    assert back.mcp_granted == ("puppeteer",)
    assert sel.selection_of(back) == ("puppeteer", "slack")
    assert sel.selection_of(_execution()) is None


def test_a_sub_agent_inherits_the_selection_whatever_it_targets(monkeypatch):
    from kiro_crew import execution_context

    narrowed = _execution(("slack",))
    assert derive_execution(narrowed).mcp_selection == ("slack",)
    member = ExecutionContext(None, MemoryStoreRef("default"), "template", "bot")
    monkeypatch.setattr(execution_context, "resolve_member_execution", lambda *a, **k: member)
    assert derive_execution(narrowed, target_member="bot", config=object()).mcp_selection == (
        "slack",
    )


def test_a_narrowed_run_is_refused_on_a_backend_outside_the_set(monkeypatch):
    from kiro_crew import mate_worker

    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda cfg, e, b: b)
    narrowed = _execution(("slack",))

    assert asyncio.run(sel.run_refusal(narrowed, "")).startswith("mcp_selection_unsupported:")
    assert asyncio.run(sel.run_refusal(narrowed, "kas")) is None
    assert asyncio.run(sel.run_refusal(_execution(), "")) is None


# ── what a session reads ─────────────────────────────────────────────


def test_empty_leaves_only_what_the_worker_needs_to_talk_to_its_conductor():
    spec = _worker_spec()
    narrowed = sel.narrowed_spec(spec, ())

    assert _unmuted(narrowed) == set(KEPT)
    assert sel.always_kept() == frozenset(KEPT)
    for name in ("kirocrew-cron", "kirocrew-guide", "kirocrew-mate"):
        assert narrowed["mcpServers"][name]["disabled"] is True


def test_crews_other_servers_are_named_or_granted_like_any_other():
    spec = _worker_spec()

    assert {"kirocrew-cron", "kirocrew-guide", "kirocrew-mate"} <= set(sel.offer(spec))
    assert not set(KEPT) & set(sel.offer(spec))
    assert _unmuted(sel.narrowed_spec(spec, ("kirocrew-cron",))) == {*KEPT, "kirocrew-cron"}


def test_narrowing_removes_every_reach_and_adds_nothing():
    spec = _worker_spec()
    narrowed = sel.narrowed_spec(spec, ("slack", "github"))

    assert _unmuted(narrowed) == {*KEPT, "slack"}
    assert "github" not in narrowed["mcpServers"]
    assert narrowed["mcpServers"]["puppeteer"]["disabled"] is True
    assert "@puppeteer" not in narrowed["tools"] and "@puppeteer" not in narrowed["allowedTools"]
    # Nothing granted: allowedTools only loses entries, autoApprove is untouched.
    assert set(narrowed["allowedTools"]) <= set(spec["allowedTools"])
    assert narrowed["mcpServers"]["slack"] == spec["mcpServers"]["slack"]
    # The caller's spec is not changed.
    assert spec == _worker_spec()


def test_no_selection_returns_the_very_objects_read():
    spec = _worker_spec()

    assert sel.narrowed_spec(spec, None) is spec
    assert sel.narrowed_spec(None, ("slack",)) is None


@pytest.fixture
def selections(monkeypatch):
    """Session key -> selection, read where every reader reads the record."""
    table: dict[str, tuple[str, ...]] = {}
    monkeypatch.setattr(sel, "session_scope", lambda key: (table.get(key), False))
    monkeypatch.setattr(sel, "starter_scope", lambda key: (table.get(key), False))
    return table


def test_kas_batch_targets_lose_the_withheld_servers(selections):
    selections["dashboard:w"] = ("slack",)
    spec = sel.narrowed_spec(_worker_spec(), ("slack",))
    target = {
        "id": "helper",
        "tools": ["@puppeteer", "@slack", "fs_read"],
        "allowedTools": ["@puppeteer/goto"],
        "mcpServers": {"puppeteer": {"command": "npx"}, "slack": {"command": "slack-mcp"}},
    }

    out = sel.narrowed_batch_with([{"id": WORKER}, target], *sel.session_scope("dashboard:w"), spec)

    helper = out[1]
    assert set(helper["mcpServers"]) == {"slack"}
    assert helper["tools"] == ["@slack", "fs_read"] and helper["allowedTools"] == []
    assert "@puppeteer" in helper["excludedTools"] and "@slack" not in helper["excludedTools"]
    assert "@puppeteer" in out[0]["excludedTools"]
    assert target["mcpServers"].keys() == {"puppeteer", "slack"}


@pytest.mark.parametrize("key", ["dashboard:chat", "cron:job-1", "dashboard:bot-worker", ""])
def test_a_session_with_no_selection_reads_byte_for_byte_what_it_read(selections, key):
    """Golden: the readers hand back the same objects, so the session/new params are main's."""
    from kiro_crew.acp.session_mcp_crewmate import _crewmate_worker_spec

    spec = _worker_spec()
    batch = [{"id": WORKER, "mcpServers": spec["mcpServers"]}]
    before = json.dumps([spec, batch], sort_keys=True)

    assert sel.narrowed_for_session(spec, key) is spec
    assert sel.narrowed_batch_with(batch, *sel.session_scope(key), spec) is batch
    assert _crewmate_worker_spec(WORKER, spec, key) is spec
    assert json.dumps([spec, batch], sort_keys=True) == before


def test_the_array_projection_withholds_the_server(selections, tmp_path, monkeypatch):
    from kiro_crew.acp import session_mcp

    monkeypatch.setattr(
        session_mcp, "_session_spec_and_snapshot_for", lambda *a, **k: (_worker_spec(), None)
    )
    monkeypatch.setattr(session_mcp, "_global_settings", lambda: {})
    plain = session_mcp.session_mcp_projection(WORKER, session_key="dashboard:w")
    selections["dashboard:w"] = ("slack",)
    narrowed = session_mcp.session_mcp_projection(WORKER, session_key="dashboard:w")

    names = {e.get("name") for e in narrowed.servers}
    assert "puppeteer" in {e.get("name") for e in plain.servers}
    assert "puppeteer" not in names and "slack" in names
    assert "puppeteer" in narrowed.disabled_servers


# ── the gate and the context line ────────────────────────────────────


def _judge(server: str, key: str = "dashboard:w"):
    return HookManager().judge(
        ToolCall(title="call", mcp_server=server, mcp_tool="go"), session_key=key
    )


def test_the_gate_refuses_a_withheld_server_naming_it_and_the_remedy(selections):
    selections["dashboard:w"] = ("slack",)

    verdict = _judge("puppeteer")

    assert (verdict.action, verdict.tier) == (TOOL_DENY, "mcp-not-given")
    assert "mcp_server_not_given: puppeteer" in verdict.reason
    assert "mcp_request" in verdict.reason and verdict.security_deny is False


@pytest.mark.parametrize(
    ("server", "key"),
    [("slack", "dashboard:w"), ("kirocrew-core", "dashboard:w"), ("puppeteer", "dashboard:x")],
    ids=["given", "crews-own", "no-selection"],
)
def test_the_gate_leaves_every_other_call(selections, server, key):
    selections["dashboard:w"] = ("slack",)

    assert _judge(server, key).tier != "mcp-not-given"


def test_a_mcp_title_reaches_the_gate_too(selections):
    selections["dashboard:w"] = ()
    verdict = HookManager().judge(ToolCall(title="mcp__puppeteer__goto"), session_key="dashboard:w")

    assert verdict.tier == "mcp-not-given"


def test_the_worker_is_told_once_what_it_was_not_given(selections, tmp_path, monkeypatch):
    from kiro_crew.agent_sdk.agent_specs import load_agent_spec
    from kiro_crew.config import paths
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly import worker_mcp
    from kiro_crew.memory import MemoryStore

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / f"{WORKER}.json").write_text(json.dumps(_worker_spec()), encoding="utf-8")
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    # Dispatch's spec read answers from the folder as written.
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.worker_session_spec.worker_session_spec",
        lambda agent, backend, work_dir=None: load_agent_spec(agents, agent),
    )
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))
    selections["dashboard:w"] = ("slack",)

    block = worker_mcp.turn_block(builder, "dashboard:w", WORKER, rebuilt=True)

    assert block.startswith("[WORKER MCP] These MCP servers were not given to this worker")
    assert "puppeteer" in block and "slack" not in block and "muted" not in block
    assert "kirocrew-cron" in block and "kirocrew-work" not in block
    assert sel.HOW_TO_GRANT in block
    worker_mcp.settle(builder, "dashboard:w", landed=True)
    assert worker_mcp.turn_block(builder, "dashboard:w", WORKER) == ""
    assert worker_mcp.turn_block(builder, "dashboard:plain", WORKER, rebuilt=True) == ""


def test_a_narrowed_conductor_is_shown_only_what_it_can_grant(selections, tmp_path, monkeypatch):
    """M1: the conductor's [WORKER MCP] block reads its worker narrowed by its own selection."""
    from kiro_crew.agent_sdk.agent_specs import load_agent_spec
    from kiro_crew.config import paths
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly import worker_mcp
    from kiro_crew.memory import MemoryStore

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / f"{WORKER}.json").write_text(json.dumps(_worker_spec()), encoding="utf-8")
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    # Dispatch's spec read answers from the folder as written.
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.worker_session_spec.worker_session_spec",
        lambda agent, backend, work_dir=None: load_agent_spec(agents, agent),
    )
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))
    selections["dashboard:c"] = ("slack",)

    block = worker_mcp.turn_block(builder, "dashboard:c", "kirocrew-conductor", rebuilt=True)
    plain = worker_mcp.turn_block(builder, "dashboard:p", "kirocrew-conductor", rebuilt=True)

    assert "slack" in block and "puppeteer" not in block
    assert "puppeteer" in plain and "slack" in plain


# ── the MCP tools ────────────────────────────────────────────────────


def _call(tool: str, args: dict):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient(
        {
            "GET /api/chat/slots": [{"key": "chat-1-100", "title": "Caller"}],
            "GET /api/chat/folders": [],
            "POST /api/session-control/create": lambda req: {"target": "chat-9", "title": "w"},
            "POST /api/work-ledger/record": lambda req: {"item": {"item_id": "it_1"}},
            "POST /api/session-control/send": lambda req: {"ok": True},
        }
    )
    out = TABLE.call(tool, args, ToolContext(dash, Caller.strict("dashboard:chat-1-100")))
    return out, [r.body for r in dash.requests if r.path == "/api/session-control/create"]


def test_both_tools_forward_the_list():
    _out, creates = _call("session_create", {"title": "w", "agent": WORKER, "mcp_servers": []})
    assert creates[-1]["mcp_servers"] == []
    dispatch = {
        "title": "item",
        "acceptance": {"kind": "human_approval"},
        "agent": WORKER,
        "seed": "go",
        "mcp_servers": ["slack"],
    }
    _out, creates = _call("work_dispatch", dispatch)
    assert creates and creates[-1]["mcp_servers"] == ["slack"]


def test_a_tool_call_without_the_list_sends_none():
    _out, creates = _call("session_create", {"title": "w", "agent": WORKER})
    assert "mcp_servers" not in creates[-1]


def test_a_remote_crew_is_refused_the_list():
    out, creates = _call(
        "session_create", {"title": "w", "agent": WORKER, "crew": "c", "mcp_servers": []}
    )
    assert out.startswith("Error: mcp_servers is taken only") and not creates


def test_both_schemas_take_the_list(runtime_fabric_on):
    """With the fabric on, the list carries ``mcp_servers`` (main's static rows do not)."""
    from kiro_crew import mcp_dashboard_tool_list

    tools = {tool["name"]: tool for tool in mcp_dashboard_tool_list._list_tools()}
    for name in ("session_create", "work_dispatch"):
        schema = tools[name]["inputSchema"]
        assert schema["properties"]["mcp_servers"]["type"] == "array"
        assert "mcp_servers" not in schema.get("required", [])


# ── the default for a conductor's worker ─────────────────────────────


def _conductor(state, name="chat-1"):
    slot = _slot(state, name)
    slot.agent = "kirocrew-conductor"
    return slot


def test_the_default_is_crews_own_servers_in_one_named_place():
    assert sel.DEFAULT_SELECTION == ()
    assert sel.DEFAULT_TEMPLATES == frozenset({WORKER})


def test_a_conductors_worker_with_no_list_gets_only_crews_own(tmp_path):
    state = _make_state(tmp_path)
    created = _create(state, _conductor(state))

    assert _child_record(state, created).mcp_selection == ()
    assert "mcp_servers_note" not in created


def test_the_receipt_names_what_was_left_out(tmp_path):
    state = _make_state(tmp_path)
    created = _create(state, _conductor(state), mcp_servers=["slack"])

    assert created["mcp_servers_left_out"] == [
        "kirocrew-cron",
        "kirocrew-guide",
        "kirocrew-mate",
        "puppeteer",
    ]
    line = sel.receipt_line(created)
    assert "left out of this worker: kirocrew-cron," in line and "puppeteer;" in line
    assert "slack" not in line
    many = sel.receipt_line({"mcp_servers_left_out": [f"s{i}" for i in range(35)]})
    assert many.count(",") == sel.RECEIPT_NAMES - 1 and "and 5 more" in many


def test_a_conductors_list_still_wins_over_the_default(tmp_path):
    state = _make_state(tmp_path)
    created = _create(state, _conductor(state), mcp_servers=["slack"])

    assert _child_record(state, created).mcp_selection == ("slack",)


def test_off_the_set_the_default_keeps_every_server_and_says_so(tmp_path):
    state = _make_state(tmp_path)
    created = _create(state, _conductor(state), backend="")

    assert _child_record(state, created).mcp_selection is None
    assert (
        "on the kiro backend a start that names no mcp_servers is not narrowed"
        in created["mcp_servers_note"]
    )
    assert (
        "on the kiro backend a start that names no mcp_servers is not narrowed"
        in sel.receipt_line(created)
    )
    assert sel.receipt_line({}) == ""


def test_a_conductors_specialist_agent_keeps_its_own_servers(tmp_path):
    state = _make_state(tmp_path)
    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(_conductor(state)), agent="kirocrew")
    )

    assert _child_record(state, created).mcp_selection is None


#: A Bot's kit: its worker base's Crew servers plus the servers its own file adds.
_BOT_KITS = {
    "bot-a": ("jira", "github", "puppeteer"),
    "bot-b": ("slack",),
    "bot-empty": (),
}


def _bot_kit(crew: str) -> dict:
    servers = {n: {"command": n} for n in (*CREW_OWN, *_BOT_KITS[crew])}
    return {
        "name": "kirocrew-mate-worker",
        "tools": [f"@{n}" for n in servers],
        "allowedTools": ["@kirocrew-work"],
        "mcpServers": servers,
    }


def _bot_child(monkeypatch, raw, crew, backend="kas", caller=None):
    """``mcp_selection_for_child`` for a Bot's own worker, its kit read as the create reads it."""
    from kiro_crew import mate_worker

    monkeypatch.setattr(mate_worker, "member_worker_spec", _bot_kit)
    monkeypatch.setattr(worker_mcp_servers, "_child_spec", _REAL_CHILD_SPEC)
    thread = SimpleNamespace(agent="kirocrew-mate-conductor")
    child = ExecutionContext("bot", MemoryStoreRef("bot", "bot"), "member", "kirocrew-mate-worker")
    return asyncio.run(
        worker_mcp_servers.mcp_selection_for_child(raw, child, caller, thread, None, backend, crew)
    )


def test_a_bots_own_worker_with_no_list_takes_the_plain_workers_default(monkeypatch):
    """The same empty default as a plain worker; its kit is named back as left out."""
    record, receipt = _bot_child(monkeypatch, None, "bot-a")

    assert record.mcp_selection == () and record.mcp_granted == ()
    assert receipt["mcp_servers_left_out"] == [
        "github",
        "jira",
        "kirocrew-cron",
        "kirocrew-guide",
        "kirocrew-mate",
        "puppeteer",
    ]
    mounted = _unmuted(sel.narrowed_spec(_bot_kit("bot-a"), record.mcp_selection))
    assert mounted == _unmuted(sel.narrowed_spec(_worker_spec(), ())) == set(KEPT)


def test_a_bots_own_worker_named_n_servers_mounts_those_n(monkeypatch):
    record, _ = _bot_child(monkeypatch, ["jira"], "bot-a")

    assert record.mcp_selection == ("jira",)
    assert _unmuted(sel.narrowed_spec(_bot_kit("bot-a"), record.mcp_selection)) == {
        *KEPT,
        "jira",
    }


@pytest.mark.parametrize("crew", ["bot-b", "bot-empty"])
def test_another_bots_kit_never_reaches_this_bots_worker(monkeypatch, crew):
    with pytest.raises(sc.SessionControlError) as exc:
        _bot_child(monkeypatch, ["jira"], crew)
    assert exc.value.code == "unknown_mcp_server"


def test_a_bot_with_an_empty_kit_gets_crews_two_servers(monkeypatch):
    record, receipt = _bot_child(monkeypatch, None, "bot-empty")

    assert record.mcp_selection == ()
    assert _unmuted(sel.narrowed_spec(_bot_kit("bot-empty"), ())) == set(KEPT)


def test_an_unreadable_kit_refuses_a_list_and_leaves_the_default_to_the_start(monkeypatch):
    """As a stale mirror does: the default needs no kit; a list does."""
    from kiro_crew import mate_worker

    def unreadable(crew):
        raise mate_worker.WorkerKitUnreadable(f"Bot {crew!r}: its own file is missing")

    monkeypatch.setattr(mate_worker, "member_worker_spec", unreadable)
    monkeypatch.setattr(worker_mcp_servers, "_child_spec", _REAL_CHILD_SPEC)
    child = ExecutionContext("bot", MemoryStoreRef("bot", "bot"), "member", "kirocrew-mate-worker")

    def run(raw):
        return asyncio.run(
            worker_mcp_servers.mcp_selection_for_child(raw, child, None, None, None, "kas", "bot")
        )

    record, receipt = run(None)
    assert record.mcp_selection == () and receipt == {}
    with pytest.raises(sc.SessionControlError) as exc:
        run(["jira"])
    assert exc.value.code == "worker_kit_unreadable"
    assert "its own file is missing" in str(exc.value) and "nothing was created" in str(exc.value)


def test_off_the_set_a_bots_own_worker_keeps_every_server_and_says_so(monkeypatch):
    record, receipt = _bot_child(monkeypatch, None, "bot-a", backend="")

    assert record.mcp_selection is None
    assert "is not narrowed" in receipt["mcp_servers_note"]


def test_a_bots_conducting_workers_child_keeps_its_narrowing_never_its_grant(monkeypatch):
    """A child of a narrowed worker of a Bot: the parent's selection, no grant."""
    parent = ExecutionContext(
        "bot",
        MemoryStoreRef("bot", "bot"),
        "member",
        "kirocrew-mate-worker",
        mcp_selection=("jira",),
        mcp_granted=("github",),
    )
    record, _ = _bot_child(monkeypatch, None, "bot-a", caller=parent)
    assert record.mcp_selection == ("jira",) and record.mcp_granted == ()
    # A sub-agent run is the worker's own turn on its own scope: it keeps the grant.
    assert derive_execution(parent).mcp_granted == ("github",)
    with pytest.raises(sc.SessionControlError) as exc:
        _bot_child(monkeypatch, ["github"], "bot-a", caller=parent)
    assert exc.value.code == "unknown_mcp_server"


def test_a_bots_own_worker_is_told_how_to_ask_for_a_kit_server(monkeypatch):
    """A call to a kit server nobody named: refused by name, with the road to a grant."""
    monkeypatch.setattr(sel, "session_scope", lambda key: ((), False))
    monkeypatch.setattr(sel, "session_template", lambda key: "kirocrew-mate-worker")

    refusal = sel.gate_refusal("dashboard:chat-5-1", "jira")

    assert refusal.startswith("mcp_server_not_given: jira was not given to this worker")
    assert "`question`" in refusal and "`mcp_request`" in refusal
    assert sel.gate_refusal("dashboard:chat-5-1", "kirocrew-work") is None


def test_the_bot_and_its_worker_are_told_to_name_and_grant():
    from kiro_crew import crewmate_prompts
    from kiro_crew import fabric_worker_mcp as worker_mcp_fabric

    rules = " ".join(worker_mcp_fabric._BOT_RULES.split())
    assert "`mcp_servers`" in rules and "`work_grant_mcp`" in rules
    principles = " ".join(crewmate_prompts.text("worker.principles").split())
    assert "`mcp_request`" in principles


@pytest.mark.parametrize(
    "parent",
    [
        ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew"),
        ExecutionContext(None, MemoryStoreRef("default"), "template", WORKER),
    ],
    ids=["a-persons-chat-or-cron-run", "a-plain-worker"],
)
def test_a_sub_agent_cron_run_or_workflow_step_takes_no_default(parent):
    """None of them is opened by session_create from a conductor: the record decides."""
    assert derive_execution(parent).mcp_selection is None


@pytest.mark.parametrize("selection", [(), ("slack",), ("slack", "puppeteer")])
def test_no_selection_adds_a_grant_or_an_auto_approve(selection):
    spec = _worker_spec()
    out = sel.narrowed_spec(spec, selection)

    assert set(out.get("allowedTools", [])) <= set(spec["allowedTools"])
    for name, entry in out["mcpServers"].items():
        assert entry.get("autoApprove") == spec["mcpServers"][name].get("autoApprove")


# ── KAS's projection, end to end ─────────────────────────────────────


@pytest.fixture
def kas_agents(monkeypatch, tmp_path):
    import kiro_crew.agent as agent_mod
    import kiro_crew.config.paths as paths_mod

    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    spec = {
        "name": "narrowed",
        "description": "a worker",
        "prompt": "You work.",
        "tools": ["fs_read", "@slack", "@puppeteer"],
        "allowedTools": ["fs_read", "@puppeteer/goto"],
        "mcpServers": {"slack": {"command": "slack-mcp"}, "puppeteer": {"command": "npx"}},
    }
    (user / "narrowed.json").write_text(json.dumps(spec), encoding="utf-8")
    return user


def _kas_block(key: str) -> dict:
    from kiro_crew.acp.harness.kas import KasHarness

    extras = asyncio.run(KasHarness().session_extras("narrowed", work_dir=None, session_key=key))
    return next(a for a in extras.custom_agents if a.get("id") == "narrowed")


def test_kas_projects_only_the_kept_servers(selections, kas_agents):
    plain = _kas_block("dashboard:plain")
    selections["dashboard:w"] = ("slack",)
    narrowed = _kas_block("dashboard:w")

    assert {"slack", "puppeteer"} <= set(plain.get("mcpServers") or {})
    assert "puppeteer" not in (narrowed.get("mcpServers") or {})
    assert "slack" in (narrowed.get("mcpServers") or {})
    assert not any("puppeteer" in str(t) for t in narrowed.get("tools") or [])
    assert "@puppeteer" in (narrowed.get("excludedTools") or [])
    assert "puppeteer" not in json.dumps(narrowed.get("permissions") or {})


def test_kas_withholds_crews_other_servers_by_default(selections, kas_agents):
    spec = json.loads((kas_agents / "narrowed.json").read_text(encoding="utf-8"))
    for name in ("kirocrew-core", "kirocrew-work", "kirocrew-cron", "kirocrew-guide"):
        spec["mcpServers"][name] = {"command": "kirocrew", "args": ["mcp", name]}
        spec["tools"].append(f"@{name}")
    (kas_agents / "narrowed.json").write_text(json.dumps(spec), encoding="utf-8")
    selections["dashboard:w"] = ()

    block = _kas_block("dashboard:w")

    declared = json.dumps(block.get("mcpServers") or {})
    assert "kirocrew-cron" not in declared and "kirocrew-guide" not in declared
    assert {"@kirocrew-cron", "@kirocrew-guide"} <= set(block.get("excludedTools") or [])
    assert not any(
        t in ("@kirocrew-core", "@kirocrew-work") for t in block.get("excludedTools") or []
    )


def test_kas_without_a_selection_projects_byte_for_byte(selections, kas_agents, monkeypatch):
    """Golden: the projection with the selection hooks bypassed equals the head's."""
    head = json.dumps(_kas_block("dashboard:plain"), sort_keys=True)
    monkeypatch.setattr(sel, "narrowed_spec", lambda spec, selection, bare=False: spec)
    monkeypatch.setattr(sel, "narrowed_batch_with", lambda batch, sel_, bare, spec: batch)
    bypassed = json.dumps(_kas_block("dashboard:plain"), sort_keys=True)

    assert head == bypassed


def test_the_texts_say_where_the_default_holds_and_what_a_worker_gets_elsewhere():
    """L5: the default narrows only on SELECTION_BACKENDS; every text says so."""
    from kiro_crew import fabric_texts_on
    from kiro_crew import fabric_worker_mcp as worker_mcp_fabric

    names = (
        ", ".join(sorted(sel.SELECTION_BACKENDS)[:-1]) + f" or {sorted(sel.SELECTION_BACKENDS)[-1]}"
    )
    texts = {
        "prompt": fabric_texts_on.ON_INSERTS["bind_before_seed"][1],
        "[WORKER MCP]": worker_mcp_fabric._PLAIN_RULES,
        "[WORKER MCP] for a Bot": worker_mcp_fabric._BOT_RULES,
    }
    for where, text in texts.items():
        flat = " ".join(text.split())
        assert names in flat, where
        assert "every MCP server" in flat, where


@pytest.mark.parametrize(
    ("caller", "template", "crew", "takes"),
    [
        ("kirocrew-conductor", WORKER, None, True),
        ("kirocrew-ledger-conductor", WORKER, None, True),
        ("kirocrew", WORKER, None, True),
        ("kirocrew-mate-conductor", WORKER, None, True),
        ("kirocrew-conductor", "kirocrew", None, False),
        ("kirocrew-conductor", WORKER, "bot", True),
        ("kirocrew-mate-conductor", "kirocrew-mate-worker", "bot", True),
        ("kirocrew-conductor", "kirocrew-mate-worker", None, False),
    ],
)
def test_who_takes_the_default_is_decided_in_one_place(caller, template, crew, takes):
    assert sel.takes_default(caller, template, crew) is takes


def _conductor_spec() -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-dashboard", "kirocrew-work")}
    servers["slack"] = {"command": "slack-mcp"}
    return {
        "name": "kirocrew-conductor",
        "tools": [f"@{n}" for n in servers],
        "mcpServers": servers,
    }


def test_a_conductor_child_keeps_its_dashboard_server():
    """The kept set is by kind: a conductor child keeps kirocrew-dashboard to dispatch."""
    narrowed = sel.narrowed_spec(_conductor_spec(), ())

    assert _unmuted(narrowed) == {"kirocrew-core", "kirocrew-dashboard", "kirocrew-work"}
    assert sel.always_kept("kirocrew-conductor") == frozenset(
        {"kirocrew-core", "kirocrew-dashboard", "kirocrew-work"}
    )
    assert sel.always_kept(WORKER) == frozenset(KEPT)
    assert "kirocrew-dashboard" not in sel.offer(_conductor_spec())


def test_the_gate_leaves_a_narrowed_conductor_its_dashboard(monkeypatch):
    from kiro_crew import execution_context

    conductor = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew-conductor", mcp_selection=()
    )
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key, **k: conductor)

    assert sel.gate_refusal("dashboard:c", "kirocrew-dashboard") is None
    assert sel.gate_refusal("dashboard:c", "slack") is not None


@pytest.fixture
def step_records(monkeypatch):
    """Execution records by session key, read and bound as the step openers do."""
    from kiro_crew import execution_context, workflow_memory

    table: dict[str, ExecutionContext] = {
        "dashboard:narrowed-worker": _execution(("slack",)),
        "dashboard:persons-chat": ExecutionContext(
            None, MemoryStoreRef("default"), "template", "kirocrew"
        ),
    }
    monkeypatch.setattr(execution_context, "capture_session_execution", lambda key, **k: table[key])

    def bind(key, execution, **_kw):
        table[key] = execution

    monkeypatch.setattr(workflow_memory, "bind_session_execution", bind)
    return table


@pytest.mark.parametrize(
    ("parent", "selection"),
    [("dashboard:narrowed-worker", ("slack",)), ("dashboard:persons-chat", None)],
    ids=["narrowed-worker", "persons-chat"],
)
def test_a_workflow_step_inherits_its_callers_selection(step_records, parent, selection):
    """workflow_run: the run freezes its caller's record and binds it to every step."""
    from kiro_crew import workflow_memory

    captured = workflow_memory.capture_execution(parent)
    scope = workflow_memory.WorkflowScope("run-1", "default", parent, execution_context=captured)
    step = scope.worker_key("step-a")
    asyncio.run(scope.prepare(SimpleNamespace(), step))

    assert sel.selection_of(step_records[step]) == selection


@pytest.mark.parametrize(
    ("parent", "selection"),
    [("dashboard:narrowed-worker", ("slack",)), ("dashboard:persons-chat", None)],
    ids=["narrowed-worker", "persons-chat"],
)
def test_a_task_step_inherits_its_callers_selection(step_records, monkeypatch, parent, selection):
    """task_run: the start captures its origin's record and binds it to the run's steps."""
    from kiro_crew import taskrunner
    from kiro_crew.taskrunner_parts import run_scope

    bound: dict[str, ExecutionContext] = {}
    # Through the facade: more than one taskrunner owner binds the name.
    monkeypatch.setattr(
        taskrunner, "bind_session_execution", lambda k, e, **kw: bound.update({k: e})
    )
    runner = SimpleNamespace(_ctx=SimpleNamespace())
    runner._capture_execution = lambda key="": run_scope._capture_execution(runner, key)
    run = SimpleNamespace(execution_context=runner._capture_execution(parent))

    asyncio.run(run_scope._bind_run_execution(runner, run, "task:t1:runtime"))

    assert sel.selection_of(bound["task:t1:runtime"]) == selection


# ── rf line: the projection reads the selection off its request ──


def test_the_projection_narrows_from_its_request_not_a_second_read(kas_agents, monkeypatch):
    """The selection is read before the build and rides the request."""
    import dataclasses

    from kiro_crew.acp.harness import kas_projection
    from kiro_crew.acp.harness.kas import KasHarness

    captured: list = []
    real = kas_projection.project

    def spy(req):
        captured.append(req)
        return real(req)

    monkeypatch.setattr(kas_projection, "project", spy)
    monkeypatch.setattr(
        sel,
        "session_scope",
        lambda key: (("slack",), False) if key == "dashboard:w" else (None, False),
    )
    asyncio.run(KasHarness().session_extras("narrowed", work_dir=None, session_key="dashboard:w"))
    assert captured[0].mcp_scope == (("slack",), False)

    # With no record to read, the request alone narrows the build.
    monkeypatch.setattr(sel, "session_scope", lambda key: (None, False))
    result = real(dataclasses.replace(captured[0]))
    block = next(a for a in result.custom_agents if a.get("id") == "narrowed")
    assert "puppeteer" not in (block.get("mcpServers") or {})
    assert "@puppeteer" in (block.get("excludedTools") or [])


# ── rf line: work_dispatch_batch ─────────────────────────────────────


@pytest.mark.parametrize("names", [None, [], ["slack"]], ids=["none", "empty", "named"])
def test_a_batch_hands_its_mcp_servers_to_every_create(monkeypatch, names):
    """The batch's template list reaches each item's create, where it is checked."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import work_dispatch_batch as batch

    body = {
        "title": "t {{n}}",
        "seed": "s",
        "agent": WORKER,
        "acceptance": {"kind": "human_approval"},
        "items": [{"n": 1}, {"n": 2}],
        **({} if names is None else {"mcp_servers": names}),
    }
    template, specs = batch.plan(body)
    session = {k: template[k] for k in batch.SESSION_FIELDS if k in template}
    fake = SimpleNamespace(
        create_session=AsyncMock(return_value={"target": "w"}),
        prewarm_enabled_check=AsyncMock(),
        send_to_target=AsyncMock(),
    )
    monkeypatch.setattr(batch, "_wait_for_a_seat", AsyncMock())
    # The items are not on a board: the start's own re-read of each would refuse them.
    monkeypatch.setattr(batch_fabric, "batch_item_unstarted", lambda key, item_id, **_k: True)
    monkeypatch.setattr(batch_fabric, "batch_note_start", lambda key, item_id: True)

    for spec in specs:
        asyncio.run(
            batch._start_one(
                object(),
                "chat-c",
                session,
                "it_1",
                spec,
                fence=None,
                write=AsyncMock(),
                bind=AsyncMock(return_value=""),
                sc=fake,
                record_setup_failure=AsyncMock(),
            )
        )

    assert [c.kwargs.get("mcp_servers") for c in fake.create_session.await_args_list] == [names] * 2


def test_the_batch_tool_forwards_the_list():
    from kiro_crew.dispatch_batch_tool_fabric import run_work_dispatch_batch
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient({"POST /api/work-ledger/dispatch": lambda req: {"created": 1}})
    run_work_dispatch_batch(
        {
            "title": "t",
            "seed": "s",
            "agent": WORKER,
            "acceptance": {},
            "items": [{}],
            "mcp_servers": [],
        },
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert dash.requests[-1].body["mcp_servers"] == []


# ── rf line: HTTP front entries and a shared engine ──────────────────


def test_a_withheld_servers_http_front_entry_leaves_the_session_array(
    selections, kas_agents, monkeypatch
):
    """The front entries replace stubs by name, so the withdrawn names drop them too."""
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.acp.runtime_session_setup import _drop_withdrawn_stubs
    from kiro_crew.mcp_gateway import http_session
    from kiro_crew.mcp_gateway import session_servers as session_servers_mod

    monkeypatch.setattr(
        session_servers_mod,
        "injection_server_names",
        lambda overlay, agent, work_dir=None: frozenset({"slack", "puppeteer"}),
    )
    selections["dashboard:w"] = ("slack",)
    extras = asyncio.run(
        KasHarness().session_extras("narrowed", work_dir=None, session_key="dashboard:w")
    )
    stubs = [
        {"name": n, "command": "kirocrew", "args": ["mcp-stub", n], "env": []}
        for n in ("slack", "puppeteer")
    ]
    fronts = [http_session.http_element(e, 4321, "tok") for e in stubs]

    assert "puppeteer" in extras.withdrawn_stub_names
    assert "slack" not in extras.withdrawn_stub_names
    for array in (stubs, fronts):
        kept = _drop_withdrawn_stubs(array, extras.withdrawn_stub_names)
        assert [e["name"] for e in kept] == ["slack"]


def test_two_sessions_on_one_shared_engine_project_their_own_sets(selections, kas_agents):
    """One harness (one engine process) serves both; each start reads its own record."""
    from kiro_crew.acp.harness.kas import KasHarness

    harness = KasHarness()
    selections["dashboard:a"] = ("slack",)
    selections["dashboard:b"] = ("puppeteer",)

    async def both():
        return await asyncio.gather(
            harness.session_extras("narrowed", work_dir=None, session_key="dashboard:a"),
            harness.session_extras("narrowed", work_dir=None, session_key="dashboard:b"),
        )

    a, b = asyncio.run(both())
    block_a = next(x for x in a.custom_agents if x.get("id") == "narrowed")
    block_b = next(x for x in b.custom_agents if x.get("id") == "narrowed")
    users = {"slack", "puppeteer"}
    assert set(block_a.get("mcpServers") or {}) & users == {"slack"}
    assert set(block_b.get("mcpServers") or {}) & users == {"puppeteer"}


def test_the_lazy_launchers_wrap_no_withheld_server(selections, kas_agents):
    """rf line: every user stdio server goes through the lazy launcher at scope time;
    a withheld one never reaches it."""
    from kiro_crew.acp import kas_mcp_lazy_launch
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.acp.kas_mcp_session_scope import scope_stdio_servers

    key = "dashboard:w"
    selections[key] = ("slack",)
    extras = asyncio.run(KasHarness().session_extras("narrowed", work_dir=None, session_key=key))
    agents, _servers = scope_stdio_servers(extras.custom_agents, [], key)

    block = next(a for a in agents if a.get("id") == "narrowed")
    declared = block.get("mcpServers") or {}
    assert "puppeteer" not in declared
    assert kas_mcp_lazy_launch.is_wrapped(declared["slack"])


@pytest.mark.parametrize(
    ("names", "starter", "kept"),
    [
        (None, ("kirocrew-dashboard",), {"kirocrew-dashboard"}),
        ([], ("kirocrew-dashboard",), set()),
        (["kirocrew-core"], ("kirocrew-core",), {"kirocrew-core"}),
    ],
    ids=["nothing-named", "empty-list", "names-core-the-starter-has"],
)
def test_a_bare_starters_worker_is_bare(monkeypatch, names, starter, kept):
    """The worker route: a step that may call session_create opens a worker template
    child that keeps only what the step had, never kirocrew-core or kirocrew-work back."""
    from kiro_crew import mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec

    spec = _worker_spec()
    for name in ("kirocrew-core", "kirocrew-work", "kirocrew-dashboard"):
        spec["mcpServers"][name] = {"command": name}
        spec["tools"].append(f"@{name}")
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: spec
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    caller = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "kirocrew",
        mcp_selection=starter,
        mcp_bare=True,
    )
    conductor = SimpleNamespace(agent="kirocrew")

    child, _keys = asyncio.run(
        worker_mcp_servers.mcp_selection_for_child(
            names, _execution(), caller, conductor, None, "kas", None
        )
    )

    out = sel.narrowed_spec(spec, child.mcp_selection, child.mcp_bare)
    assert child.mcp_bare is True
    assert {n for n, e in out["mcpServers"].items() if not e.get("disabled")} == kept


def test_a_bare_starters_worker_cannot_name_kirocrew_core_it_lacks(monkeypatch):
    from kiro_crew import mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec

    spec = _worker_spec()
    spec["mcpServers"]["kirocrew-core"] = {"command": "kirocrew-core"}
    spec["tools"].append("@kirocrew-core")
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: spec
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    caller = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "kirocrew",
        mcp_selection=("kirocrew-dashboard",),
        mcp_bare=True,
    )

    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(
            worker_mcp_servers.mcp_selection_for_child(
                ["kirocrew-core"],
                _execution(),
                caller,
                SimpleNamespace(agent="kirocrew"),
                None,
                "kas",
                None,
            )
        )
    assert refused.value.code == sel.UNKNOWN_CODE


def test_the_session_tools_schema_says_what_an_omitted_list_gives():
    """``session_create`` / ``work_dispatch``'s ``mcp_servers`` text matches the code:
    the kept set is named, and an omitted list on the worker template or a Bot's own
    worker is not every server (``takes_default``) where a harness narrows."""
    from kiro_crew.fabric_fields_on import _MCP_SERVERS_PROPERTY

    text = " ".join(_MCP_SERVERS_PROPERTY["description"].split())

    assert "Omit to give every server" not in text
    assert "kirocrew-core and kirocrew-work are always kept" in text
    assert "a `kirocrew-worker` or a Bot's own worker gets only the always-kept servers" in text
    assert "(every server on a harness that cannot narrow)" in text
    assert set(sel.CONDUCTOR_CHANNEL_SERVERS) == {"kirocrew-core", "kirocrew-work"}


# ── a Bot's conducting worker keeps its session control ──────────────

_CONDUCTING = "dashboard:chat-7-1785396512"


@pytest.fixture
def conducting_bot(monkeypatch):
    """``pixel``'s worker on ``_CONDUCTING``, opened by its thread, its record narrowed;
    the Bot's ``worker_conducts`` switch is the fixture's ``record``."""
    from kiro_crew import execution_context, members
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    record = KiroCrewAgentConfig(kiro_agent="pixel", member_id="pixel-id", worker_conducts=True)
    cfg = KiroCrewConfig()
    cfg.agents["pixel"] = record
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    state = SimpleNamespace(selection=())

    def read(key, **_kw):
        if key != _CONDUCTING:
            return None
        return ExecutionContext(
            "pixel-id",
            MemoryStoreRef("member-pixel", "pixel-id"),
            "template",
            "kirocrew-mate-worker",
            mcp_selection=state.selection,
        )

    monkeypatch.setattr(execution_context, "read_session_execution", read)
    members.note_crewmate_worker_session(_CONDUCTING, "pixel-id")
    members.note_worker_lineage(_CONDUCTING, "member-pixel")
    yield SimpleNamespace(record=record, state=state)
    members.forget_crewmate_worker_session(_CONDUCTING)
    members.note_worker_lineage(_CONDUCTING, "")


@pytest.mark.parametrize("selection", [(), ("jira",)], ids=["default", "named"])
@pytest.mark.parametrize("tool", ["session_create", "session_send", "work_dispatch"])
def test_a_bots_conducting_worker_dispatches_under_any_selection(conducting_bot, selection, tool):
    conducting_bot.state.selection = selection

    verdict = HookManager().judge(
        ToolCall(title=tool, mcp_server="kirocrew-dashboard", mcp_tool=tool),
        session_key=_CONDUCTING,
    )

    assert verdict.tier != "mcp-not-given"
    kit = {"name": "kirocrew-mate-worker", "mcpServers": {"kirocrew-dashboard": {}, "jira": {}}}
    assert "kirocrew-dashboard" in _unmuted(sel.narrowed_for_session(kit, _CONDUCTING))


def test_a_bots_worker_that_does_not_conduct_gets_no_session_control(conducting_bot):
    conducting_bot.record.worker_conducts = False

    verdict = HookManager().judge(
        ToolCall(title="session_create", mcp_server="kirocrew-dashboard", mcp_tool="x"),
        session_key=_CONDUCTING,
    )

    assert (verdict.action, verdict.tier) == (TOOL_DENY, "mcp-not-given")
    kit = {"name": "kirocrew-mate-worker", "mcpServers": {"kirocrew-dashboard": {}}}
    assert "kirocrew-dashboard" not in _unmuted(sel.narrowed_for_session(kit, _CONDUCTING))


@pytest.mark.parametrize("tool", ["session_create", "session_send", "work_dispatch"])
@pytest.mark.parametrize("mounted", [True, False], ids=["start-mounted", "start-plain"])
def test_a_switch_off_mid_turn_follows_what_the_start_mounted(
    conducting_bot, monkeypatch, tool, mounted
):
    """``worker_conducts`` turned off while the worker runs: a start that mounted session
    control keeps its dispatch until its reload; a start that did not stays refused."""
    from kiro_crew import crewmate_harness_notice

    provider = SimpleNamespace(member_dispatch_mounted=mounted)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda key: provider))
    monkeypatch.setattr(crewmate_harness_notice, "bound_state", lambda: state)
    conducting_bot.record.worker_conducts = False

    verdict = HookManager().judge(
        ToolCall(title=tool, mcp_server="kirocrew-dashboard", mcp_tool=tool),
        session_key=_CONDUCTING,
    )

    if mounted:
        assert verdict.tier != "mcp-not-given"
    else:
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "mcp-not-given")


def test_the_step_and_sub_agent_refusal_names_the_fix():
    # Owner review 3, P2: the refusal a person reads names where to put the server.
    for where in ("mcp_servers=[...]", "spawn_run", "ctx.agent()", "task_run"):
        assert where in sel.HOW_TO_ASK_IN_REPLY


@pytest.fixture
def _remote_run(monkeypatch):
    """A sub-agent run in a remote workspace, and one here, each narrowed to nothing."""
    from kiro_crew import session_environment as se

    monkeypatch.setattr(sel, "session_template", lambda key: "kirocrew")
    monkeypatch.setitem(se._remote_workspaces, "subagent:away", ("rfbox", "/home/user/work"))


@pytest.mark.parametrize(
    "selection", [(), ("slack",)], ids=["automated-turn-named-none", "spawn-run-named-one"]
)
@pytest.mark.parametrize("server", ["workspace", "connected-computer-files"])
def test_rf_row_122_a_remote_run_keeps_the_servers_it_reaches_its_workspace_by(
    _remote_run, monkeypatch, selection, server
):
    """They are its only way to read a file or run a command, and no starter can name them."""
    monkeypatch.setattr(sel, "session_scope", lambda key: (selection, False))
    assert sel.gate_refusal("subagent:away", server) is None
    here = sel.gate_refusal("subagent:here", server)
    assert here and here.startswith(f"mcp_server_not_given: {server} was not given")
    assert sel.gate_refusal("subagent:away", "jira").startswith("mcp_server_not_given: jira")
    assert sel.gate_refusal("subagent:away", "workspace-notes") is not None


def test_rf_row_121_an_unreadable_record_does_not_take_the_workspace_away(_remote_run, monkeypatch):
    def unreadable(key):
        raise sel.SelectionUnreadable(key)

    monkeypatch.setattr(sel, "session_scope", unreadable)
    assert sel.gate_refusal("subagent:away", "workspace") is None
    assert sel.gate_refusal("subagent:away", "jira").startswith(sel.UNREADABLE_CODE)
