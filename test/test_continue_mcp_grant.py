"""``spawn_continue(mcp_servers=...)``: adding a server a sub-agent reported missing.

Pinned here: the fence and the write are the one ``mcp_grant_record.grant`` the
worker grant uses; a run never gains a server its parent lacks; gone, an
unknown or unheld name and an unsupported backend write nothing; a run on a named
agent is not narrowed, so nothing is written and the reply says so; a kept KAS session
still loaded is marked for re-injection, a run reloaded from disk reads the new record;
the record is put back when the dispatch fails; a child of the run takes the
selection without the grant; a continue with no list is today's.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew import automated_mcp_scope as scope
from kiro_crew import mcp_grant_record
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.dashboard import continue_mcp_grant as route
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEY = "subagent:r1"
PARENT = "dashboard:p"
#: The fence's own reader, before ``world`` replaces it.
_REAL_STARTER_SCOPE = sel.starter_scope


def _spec(name: str = "kirocrew") -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron")}
    servers.update(slack={"command": "slack-mcp"}, puppeteer={"command": "npx"})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _record(selection=(), template="kirocrew") -> ExecutionContext:
    return ExecutionContext(
        None, MemoryStoreRef("default"), "template", template, mcp_selection=selection
    )


class _Provider:
    def __init__(self) -> None:
        self.marked = 0

    def mark_mcp_config_changed(self) -> None:
        self.marked += 1


@pytest.fixture
def world(monkeypatch):
    from kiro_crew import execution_context, mate_worker, mcp_cleanup, subagent_persistence
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.config import loader

    records: dict[str, ExecutionContext | None] = {KEY: _record()}
    parents: dict[str, tuple] = {PARENT: (None, False)}
    w = SimpleNamespace(
        records=records,
        parents=parents,
        backend=ACP_BACKEND_KAS,
        provider=None,
        writes=0,
    )

    def bind(key, execution, **_kw):
        w.writes += 1
        records[key] = execution

    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_: records.get(k))
    monkeypatch.setattr(execution_context, "bind_session_execution", bind)
    # Through the facade: more than one persistence owner binds the name.
    monkeypatch.setattr(
        subagent_persistence, "read_state", lambda i: {"cwd": "", "parent_session": PARENT}
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: w.backend)
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    monkeypatch.setattr(sel, "session_scope", lambda k: parents.get(k, (None, False)))
    monkeypatch.setattr(sel, "starter_scope", lambda k: parents.get(k, (None, False)))
    w.state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda k: w.provider),
    )
    return w


def _go(w, raw):
    return asyncio.run(route.grant_for_continue(w.state, raw, "r1", PARENT))


def test_no_list_is_todays_continue(world):
    assert _go(world, None) == (None, {}, None)
    assert world.writes == 0


def test_a_completed_run_gets_the_server_on_its_record(world):
    done, keys, refusal = _go(world, ["slack"])

    assert refusal is None and keys == {"mcp_servers_added": ["slack"]}
    assert world.records[KEY].mcp_granted == ("slack",)
    assert sel.selection_of(world.records[KEY]) == ("slack",)


def test_a_kept_kas_session_still_loaded_is_marked(world):
    world.provider = _Provider()

    _go(world, ["slack"])

    assert world.provider.marked == 1


def test_a_non_kas_run_is_written_and_not_marked(world):
    world.backend = ACP_BACKEND_CLAUDE
    world.provider = _Provider()

    _, keys, refusal = _go(world, ["slack"])

    assert refusal is None and keys["mcp_servers_added"] == ["slack"]
    assert world.provider.marked == 0


def test_a_non_kas_session_still_loaded_is_told_the_servers_wait_for_its_next_load(world):
    """No reload is built for it: the reply says the run continues without them."""
    from kiro_crew.dashboard import continue_mcp_grant

    world.backend = ACP_BACKEND_CLAUDE
    world.provider = _Provider()

    _, keys, _refusal = _go(world, ["slack"])

    assert keys == {"mcp_servers_added": ["slack"], "mcp_note": continue_mcp_grant.NEXT_LOAD}
    assert "next loads" in continue_mcp_grant.NEXT_LOAD


def test_a_session_that_is_not_loaded_or_reinjects_gets_no_wait_note(world):
    world.backend = ACP_BACKEND_CLAUDE
    world.provider = None
    _, unloaded, _ = _go(world, ["slack"])

    assert unloaded == {"mcp_servers_added": ["slack"]}


@pytest.mark.parametrize(
    ("setup", "code", "status"),
    [
        ("gone", "conversation_gone", 404),
        ("unknown", sel.UNKNOWN_CODE, 400),
        ("parent-lacks", sel.UNKNOWN_CODE, 400),
        ("unsupported", sel.UNSUPPORTED_CODE, 400),
        ("malformed", sel.INVALID_CODE, 400),
    ],
)
def test_every_refusal_writes_nothing(world, setup, code, status):
    raw = ["slack"]
    if setup == "gone":
        world.records[KEY] = None
    elif setup == "unknown":
        raw = ["github"]
    elif setup == "parent-lacks":
        world.parents[PARENT] = (("puppeteer",), False)
    elif setup == "unsupported":
        world.backend = ACP_BACKEND_KIRO
    elif setup == "malformed":
        raw = "slack"
    before = world.records.get(KEY)

    done, keys, refusal = _go(world, raw)

    assert done is None and keys == {}
    assert refusal.status == status and json.loads(refusal.body)["code"] == code
    assert world.writes == 0 and world.records.get(KEY) is before
    if setup in ("unknown", "parent-lacks"):
        assert "slack" in json.loads(refusal.body)["error"] or setup == "parent-lacks"


def _bot_worker(monkeypatch) -> ExecutionContext:
    from kiro_crew import crewmate_harness, mate_worker

    monkeypatch.setattr(crewmate_harness, "crew_for_member_id", lambda _cfg, _id: "atlas")
    kit = _spec(mate_worker.MATE_WORKER_AGENT)
    kit["tools"].append("@jira")
    kit["mcpServers"]["jira"] = {"command": "jira-mcp"}
    monkeypatch.setattr(mate_worker, "member_worker_spec", {"atlas": kit}.__getitem__)
    worker = mate_worker.MATE_WORKER_AGENT
    return ExecutionContext(
        "m1", MemoryStoreRef("member-m1", "m1"), "template", worker, mcp_selection=()
    )


def test_a_bots_worker_gets_a_server_of_that_bots_kit(world, monkeypatch):
    world.records[KEY] = _bot_worker(monkeypatch)

    _done, keys, refusal = _go(world, ["jira"])

    assert refusal is None and keys == {"mcp_servers_added": ["jira"]}


def test_a_bot_whose_harness_cannot_start_refuses_before_the_dispatch(world, monkeypatch):
    """Typed, so the route gives the admission back instead of saying the run may have started."""
    from kiro_crew import mate_worker
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

    world.records[KEY] = _bot_worker(monkeypatch)
    refused = CrewmateHarnessUnavailable("atlas", "codex")

    def start(*_args):
        raise refused

    monkeypatch.setattr(mate_worker, "subagent_start_backend", start)

    done, _keys, refusal = _go(world, ["slack"])

    body = json.loads(refusal.body)
    assert done is None and world.writes == 0
    assert (refusal.status, body["code"]) == (400, refused.code)
    assert str(refused) in body["error"]


def test_a_named_agents_run_is_not_narrowed_and_the_reply_says_so(world):
    world.records[KEY] = _record(selection=None, template="my-reviewer")

    done, keys, refusal = _go(world, ["slack"])

    assert refusal is None and keys == {"mcp_note": route.NOT_APPLIED}
    assert world.writes == 0


def test_a_failed_dispatch_puts_the_record_back(world):
    before = world.records[KEY]
    done, _, _ = _go(world, ["slack"])

    asyncio.run(route.undo(KEY, done))

    assert world.records[KEY] == before


def test_the_worker_grant_and_the_continue_share_one_writer():
    from kiro_crew.dashboard.handlers import work_grant_mcp

    src = open(work_grant_mcp.__file__, encoding="utf-8").read()
    assert (
        "mcp_grant_record.grant(" in src
        and "bind_session_execution(\n        session_key, after" not in src
    )


def test_a_child_of_a_granted_run_takes_the_selection_without_the_grant():
    granted = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "kirocrew",
        mcp_selection=(),
        mcp_granted=("slack",),
    )

    with pytest.raises(sel.SelectionRefused):
        scope.child_selection(
            scope.KIND_SUBAGENT,
            ["slack"],
            granted,
            template="kirocrew",
            backend=ACP_BACKEND_KAS,
            spec=_spec(),
        )
    child, _ = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        granted,
        template="kirocrew",
        backend=ACP_BACKEND_KAS,
        spec=_spec(),
    )
    assert child.mcp_granted == ()


def test_the_tool_forwards_the_list_and_says_it_is_the_way_to_add_one(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import spawn
    from kiro_crew.mcp_tools.spawn_parts.schemas import schemas

    posted: list[dict] = []
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: PARENT)
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda path, body, **_: posted.append(body) or {"id": "r2", "mcp_servers_added": ["slack"]},
    )

    reply = spawn.spawn_continue(
        "spawn_continue", {"conversation": "r1", "task": "t", "mcp_servers": ["slack"]}
    )
    spawn.spawn_continue("spawn_continue", {"conversation": "r1", "task": "t"})
    tools = {t["name"]: t for t in schemas(names_only=True)}

    assert posted[0]["mcp_servers"] == ["slack"] and "mcp_servers" not in posted[1]
    assert reply.startswith("MCP servers added: slack.")
    assert "reported missing" in tools["spawn_continue"]["description"]
    assert "mcp_servers" in tools["spawn_continue"]["inputSchema"]["properties"]
    assert "mcp_servers" not in tools["spawn_steer"]["inputSchema"]["properties"]
    assert (
        "first call"
        in tools["spawn_run"]["inputSchema"]["properties"]["mcp_servers"]["description"]
    )


def test_the_tool_says_when_the_added_servers_wait_for_the_next_load(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import spawn

    note = route.NEXT_LOAD
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: PARENT)
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda path, body, **_: {"id": "r2", "mcp_servers_added": ["slack"], "mcp_note": note},
    )

    reply = spawn.spawn_continue(
        "spawn_continue", {"conversation": "r1", "task": "t", "mcp_servers": ["slack"]}
    )

    assert reply.startswith(f"MCP servers added: slack. {note}. ")


def test_grant_names_the_valid_ones_when_it_refuses(world):
    with pytest.raises(sel.SelectionRefused) as exc:
        mcp_grant_record.grant(
            KEY, ("github",), granter=PARENT, backend=ACP_BACKEND_KAS, spec_of=lambda r: _spec()
        )

    assert "slack" in str(exc.value) and world.writes == 0


def test_the_continue_fence_leaves_out_the_parents_own_grants(world, monkeypatch):
    """A parent narrowed to () that its conductor granted slack cannot hand slack to
    its run by a continue, as it could not at spawn."""
    # The parent's selection with its grant, and without it.
    monkeypatch.setattr(sel, "session_scope", lambda k: (("slack",), False))
    monkeypatch.setattr(sel, "starter_scope", lambda k: ((), False))
    writes = world.writes

    _done, _keys, refusal = _go(world, ["slack"])

    assert refusal is not None and refusal.status == 400
    assert json.loads(refusal.body)["code"] == sel.UNKNOWN_CODE
    assert world.writes == writes


@pytest.mark.parametrize("selection", [("slack",), None], ids=["dispatched", "persons-own"])
def test_a_parent_whose_record_cannot_be_read(world, monkeypatch, selection):
    """The parent's selection is the fence. A parent read carrying a selection whose
    record then cannot be read leaves it unknown, so the continue is refused (503) and
    nothing is written. A person's own chat never carries a selection, so it fences
    nothing, read or not, and the server is added."""
    from kiro_crew import execution_context

    world.records[PARENT] = _record(selection)
    assert _REAL_STARTER_SCOPE(PARENT) == (selection, False)

    def read(key, **_kw):
        if key == PARENT:
            raise execution_context._unavailable("session record is unreadable")
        return world.records.get(key)

    monkeypatch.setattr(execution_context, "read_session_execution", read)
    monkeypatch.setattr(sel, "starter_scope", _REAL_STARTER_SCOPE)
    before = world.records[KEY]

    done, keys, refusal = _go(world, ["slack"])

    if selection is None:
        assert refusal is None and keys == {"mcp_servers_added": ["slack"]}
        assert world.records[KEY].mcp_granted == ("slack",)
        return
    assert done is None and keys == {}
    assert refusal is not None and refusal.status == 503
    assert json.loads(refusal.body)["code"] == sel.UNREADABLE_CODE
    assert world.writes == 0 and world.records[KEY] is before


@pytest.mark.parametrize("parent", ["", "dashboard:someone-else"])
def test_only_the_runs_recorded_parent_may_add_servers(world, monkeypatch, parent):
    """A session that is not the run's parent cannot widen it; nothing is written."""
    writes = world.writes

    _done, _keys, refusal = asyncio.run(
        route.grant_for_continue(world.state, ["slack"], "r1", parent)
    )

    assert refusal is not None and refusal.status == 403
    assert json.loads(refusal.body)["code"] == route.NOT_PARENT_CODE
    assert world.writes == writes


def test_a_plain_continue_from_any_parent_is_unchanged(world):
    assert asyncio.run(route.grant_for_continue(world.state, None, "r1", "dashboard:x")) == (
        None,
        {},
        None,
    )


def test_a_stop_during_the_write_takes_the_grant_back(world, monkeypatch):
    """The write's thread outlives the cancel, and the route never learns it landed."""
    import threading

    from kiro_crew.testing.wait import async_wait_until

    started, go = threading.Event(), threading.Event()
    real = route._grant

    def slow(*args):
        started.set()
        assert go.wait(30)
        return real(*args)

    monkeypatch.setattr(route, "_grant", slow)

    async def run():
        call = asyncio.ensure_future(route.grant_for_continue(world.state, ["slack"], "r1", PARENT))
        await async_wait_until(started.is_set)
        call.cancel()
        await asyncio.sleep(0)
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(run())
    assert world.writes == 2 and world.records[KEY].mcp_granted == ()
