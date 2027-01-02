"""Where an automated start's MCP scope meets the gateway's way of carrying a server.

``automated_mcp_scope`` decides WHICH servers a sub-agent run, a workflow step or an
agent-started task step has; the front (``mcp_gateway.http_session``) decides only
HOW each one that remains is carried. For a server gatewayd keeps one copy of per
chat (``puppeteer`` here):

1. nothing named: the session has no entry for it and no per-chat copy is asked for;
2. named: the session gets the carried (``http``) entry, asked for per chat;
3. added later to a sub-agent run (``spawn_continue``'s ``mcp_grant_record.grant``):
   the same entry at its next load, as if named.

The warm workflow pool opens sessions on paths main does not have (a worker's start,
its reset, the conversation it prepares ahead). Each must find the step's record on
its key BEFORE the engine session exists; the control case without a record shows
the per-chat entry these tests would otherwise see.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew import automated_mcp_scope as scope
from kiro_crew import execution_context, workflow_memory
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.runtime_session_setup import _drop_withdrawn_stubs
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.mcp_gateway import http_session
from kiro_crew.mcp_gateway import session_servers as session_servers_mod
from kiro_crew.workflows.agent_pool import _WorkflowSessionWorker

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DEFAULT = "kirocrew"
PARENT = "dashboard:p"
_SOCK = "/gatewayd.sock"
_PORT = 4321
#: The server gatewayd does not share: it is served on the front one copy per chat.
_PER_CHAT = "puppeteer"


def _spec() -> dict:
    return {
        "name": DEFAULT,
        "description": "the default agent",
        "prompt": "You work.",
        "tools": ["fs_read", "@slack", f"@{_PER_CHAT}"],
        "allowedTools": ["fs_read"],
        "mcpServers": {"slack": {"command": "slack-mcp"}, _PER_CHAT: {"command": "npx"}},
    }


def _run_record() -> ExecutionContext:
    return ExecutionContext(None, MemoryStoreRef("default"), "template", DEFAULT)


@pytest.fixture
def home(monkeypatch, tmp_path):
    """The default agent's spec with two user servers, records in a table, and
    gatewayd's answer for the per-chat one."""
    import kiro_crew.agent as agent_mod
    import kiro_crew.config.paths as paths_mod
    from kiro_crew import mate_worker, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.config import loader

    agents = tmp_path / "home" / "agents"
    agents.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    (agents / f"{DEFAULT}.json").write_text(json.dumps(_spec()), encoding="utf-8")
    monkeypatch.setattr(
        session_servers_mod,
        "injection_server_names",
        lambda overlay, agent, work_dir=None: frozenset({"slack", _PER_CHAT}),
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: ACP_BACKEND_KAS)
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec()
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())

    table: dict[str, ExecutionContext] = {}

    def bind(key, execution, **_):
        table[key] = execution

    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_: table.get(k))
    monkeypatch.setattr(execution_context, "bind_session_execution", bind)
    monkeypatch.setattr(workflow_memory, "bind_session_execution", bind)

    asked: list[dict] = []

    async def grant(_socket, frame):
        asked.append(frame)
        served = sorted(frame["servers"])
        return _PORT, 99, served, [n for n in served if n == _PER_CHAT]

    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda _s: _PORT)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _s: 99)
    monkeypatch.setattr(
        http_session, "build_claim_frame", lambda *a, **k: {"type": "claim", "caller": {}}
    )
    monkeypatch.setattr(http_session, "_GRANTED", {})
    return table, asked


def _stub(name: str) -> dict:
    return {
        "name": name,
        "command": "python3",
        "args": ["-s", "-m", http_session.STUB_MODULE, "--server", name],
        "env": [],
    }


_TOKENS = iter(range(1_000_000))


async def _start(key: str, token: str = "") -> list[dict]:
    """One start of *key*'s session: its projection, its stubs, then the front.

    Each start of the warm pool's paths is a new session, so it gets a token of its own.
    """
    extras = await KasHarness().session_extras(DEFAULT, work_dir=None, session_key=key)
    stubs = _drop_withdrawn_stubs([_stub("slack"), _stub(_PER_CHAT)], extras.withdrawn_stub_names)
    return await http_session.serve_over_http(
        _SOCK, 1234, key, token or "stub-token", stubs, launch={"argv": []}
    )


def _carried(entries: list[dict]) -> bool:
    """Whether *entries* carry the per-chat server on the front."""
    found = [e for e in entries if e["name"] == _PER_CHAT]
    return bool(found) and found[0]["type"] == "http" and http_session.stands_for_stub(found[0])


def _asked_for(asked: list[dict]) -> bool:
    return any(_PER_CHAT in frame["servers"] for frame in asked)


def _bind_subagent(table, key: str, names) -> None:
    child, _receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        names,
        _run_record(),
        template=DEFAULT,
        backend=ACP_BACKEND_KAS,
        spec=_spec(),
    )
    table[key] = child


def _bind_workflow_step(table, key: str, names) -> None:
    run = workflow_memory.WorkflowScope("r1", "default", PARENT, execution_context=_run_record())
    asyncio.run(run.prepare(SimpleNamespace(), key, step_agent="", mcp_servers=names))


def _bind_task_step(table, key: str, names) -> None:
    # What ``start_background`` binds for a run an agent starts, every step's record.
    table[key] = scope.step_execution(_run_record(), names, agent="")


_KINDS = {
    "subagent": ("subagent:s1", _bind_subagent),
    "workflow-step": ("wf:r1:0", _bind_workflow_step),
    "task-step": ("taskrunner:t1:step", _bind_task_step),
}


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_nothing_named_has_no_entry_and_no_copy_is_asked_for(home, kind):
    table, asked = home
    key, bind = _KINDS[kind]
    bind(table, key, None)

    entries = asyncio.run(_start(key))

    assert _PER_CHAT not in {e["name"] for e in entries}
    assert not _asked_for(asked)
    assert (
        "stub-token" not in http_session._GRANTED
        or http_session._GRANTED["stub-token"].frame["per_chat_names"] == []
    )


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_named_per_chat_server_is_carried_by_the_gateway(home, kind):
    table, asked = home
    key, bind = _KINDS[kind]
    bind(table, key, [_PER_CHAT])

    entries = asyncio.run(_start(key))

    assert _carried(entries)
    assert _PER_CHAT in asked[-1]["servers"]
    assert http_session._GRANTED["stub-token"].frame["per_chat_names"] == [_PER_CHAT]


def test_a_server_added_later_to_a_subagent_run_is_carried_the_same_way(home):
    from kiro_crew import mcp_grant_record

    table, asked = home
    key, bind = _KINDS["subagent"]
    bind(table, key, None)
    assert _PER_CHAT not in {e["name"] for e in asyncio.run(_start(key))}
    table[PARENT] = _run_record()

    done = mcp_grant_record.grant(
        key, (_PER_CHAT,), granter=PARENT, backend=ACP_BACKEND_KAS, spec_of=lambda _e: _spec()
    )
    assert done.added == (_PER_CHAT,)
    entries = asyncio.run(_start(key))

    assert _carried(entries)
    assert http_session._GRANTED["stub-token"].frame["per_chat_names"] == [_PER_CHAT]


# ── rf line: the warm pool's own session paths ───────────────────────


class _Provider:
    def __init__(self, sessions: "_Sessions") -> None:
        self._sessions = sessions

    async def new_conversation(self) -> None:
        # The engine's ``session/new``: it projects whatever the key's record says now.
        self._sessions.starts.append(await _start(self._sessions.key, f"tok-{next(_TOKENS)}"))

    def is_process_alive(self) -> bool:
        return True

    def set_delete_delay(self, seconds: float) -> None:
        pass


class _Sessions:
    """A session manager whose every session creation runs a real start of the key."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.starts: list[list[dict]] = []
        self.retiring: set = set()

    async def get_or_create(self, key, **kwargs):
        self.starts.append(await _start(key, f"tok-{next(_TOKENS)}"))
        return _Provider(self), True, False

    async def end_children_for(self, key):
        pass

    async def run_identity_check(self):
        pass

    def is_retiring(self, key):
        return key in self.retiring

    async def recycle_if_sandbox_tightened(self, key):
        return False

    async def reset(self, key, *, ends_conversation=False):
        pass

    def release(self, key, *, cleanup=False):
        pass

    async def destroy(self, key):
        pass


@pytest.fixture
def no_delay(monkeypatch):
    async def configured(self):
        return 0

    monkeypatch.setattr(_WorkflowSessionWorker, "_configured_delete_delay", configured)


def _worker(sessions: _Sessions, with_record: bool) -> _WorkflowSessionWorker:
    run = workflow_memory.WorkflowScope("r1", "default", PARENT, execution_context=_run_record())
    return _WorkflowSessionWorker(
        sessions,
        key=sessions.key,
        agent=None,
        model=None,
        cwd=None,
        memory_scope=run if with_record else None,
        context_builder=SimpleNamespace(),
    )


async def _pool_path(worker: _WorkflowSessionWorker, path: str) -> None:
    await worker.start()
    if path == "reset":
        await worker.reset()
    elif path == "hard-reset":
        worker._sessions.retiring.add(worker._key)
        await worker.reset()
    elif path == "prepared-ahead":
        assert await worker.prepare_reuse()
        await worker.reset()


_POOL_PATHS = ["start", "reset", "hard-reset", "prepared-ahead"]


@pytest.mark.parametrize("path", _POOL_PATHS)
def test_every_pool_session_starts_with_the_steps_record_in_place(home, no_delay, path):
    _table, asked = home
    sessions = _Sessions("wf-pool:r1:0")

    asyncio.run(_pool_path(_worker(sessions, with_record=True), path))

    assert len(sessions.starts) == (1 if path == "start" else 2)
    for entries in sessions.starts:
        assert _PER_CHAT not in {e["name"] for e in entries}
    assert not _asked_for(asked)


@pytest.mark.parametrize("path", _POOL_PATHS)
def test_without_the_record_each_pool_session_carries_the_server(home, no_delay, path):
    """The control: the assertion above is what tells the two apart."""
    _table, asked = home
    sessions = _Sessions("wf-pool:r1:0")

    asyncio.run(_pool_path(_worker(sessions, with_record=False), path))

    assert all(_carried(entries) for entries in sessions.starts)
    assert _asked_for(asked)


def test_one_warm_worker_stays_bare_across_every_reuse_path(home, no_delay):
    """Six sessions on one worker: start, prepared, prepared, full, prepared, hard.

    A prepared-ahead conversation is made on the record the step before left on the
    key, so a reuse that writes the run's own record back shows only from the next
    prepared session on.
    """
    from kiro_crew.worker_mcp_selection import session_scope

    _table, asked = home
    sessions = _Sessions("wf-pool:r1:0")
    worker = _worker(sessions, with_record=True)
    scopes: list = []

    async def steps() -> None:
        await worker.start()
        scopes.append(session_scope(worker._key))
        for path in ("prepared", "prepared", "full", "prepared", "hard"):
            if path == "prepared":
                assert await worker.prepare_reuse()
            if path == "hard":
                sessions.retiring.add(worker._key)
            await worker.reset()
            sessions.retiring.discard(worker._key)
            scopes.append(session_scope(worker._key))

    asyncio.run(steps())

    assert len(sessions.starts) == 6
    assert scopes == [((), True)] * 6
    for entries in sessions.starts:
        assert _PER_CHAT not in {e["name"] for e in entries}
    assert not _asked_for(asked)


class _UnpooledScope:
    """The run's real ``WorkflowScope`` for the bind; the rest of a turn is inert."""

    def __init__(self) -> None:
        self._run = workflow_memory.WorkflowScope(
            "r1", "default", PARENT, execution_context=_run_record()
        )

    def worker_key(self, label: str) -> str:
        return self._run.worker_key(label)

    async def prepare(self, context, key, **kwargs) -> str:
        return await self._run.prepare(context, key, **kwargs)

    async def validate(self) -> None:
        pass

    async def prompt(self, context, key, text, **_kwargs) -> str:
        return text


@pytest.mark.parametrize(
    ("opts", "carried"),
    [
        ({"mcp_servers": ["slack"]}, {"slack"}),
        ({"session": "chain"}, set()),
    ],
    ids=["names-a-server", "explicit-session"],
)
def test_an_unpooled_step_carries_only_what_it_names(home, monkeypatch, opts, carried):
    """A step the pool sends to a session of its own, on a run with no selection,
    binds its own record: the servers it names, nothing more."""
    from kiro_crew.workflows import agent_exec, agent_pool

    _table, asked = home

    async def vet(*, session_key, agent, cwd, app, sessions=None, can_claim_pool=True):
        return cwd

    async def nothing(*_a, **_k):
        return None

    async def step(provider, prompt, hooks=None, **_k):
        return "done"

    monkeypatch.setattr(agent_pool, "vet_step_spawn", vet)
    monkeypatch.setattr(agent_pool, "publish_turn_identity", nothing)
    monkeypatch.setattr(agent_pool, "wait_for_declared_mcp", nothing)
    monkeypatch.setattr(agent_exec, "persist_step_usage_row", nothing)
    monkeypatch.setattr(agent_pool, "_run_step", step)
    sessions = _Sessions("unused")
    agent_fn, _pool = agent_pool.build_pooled_agent_fn(
        sessions,
        run_id="r1",
        default_agent=DEFAULT,
        memory_scope=_UnpooledScope(),
        context_builder=SimpleNamespace(),
    )

    assert asyncio.run(agent_fn("go", opts)) == "done"

    [entries] = sessions.starts
    users = {e["name"] for e in entries} & {"slack", _PER_CHAT}
    assert users == carried
    assert not _asked_for(asked)
