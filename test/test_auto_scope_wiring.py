"""Route-level wiring of the automated MCP scope: each seam is reached where it runs.

The rules are pinned at the function level in ``test_automated_mcp_scope.py`` and
its neighbours; these pin that the spawn route, the workflow step executors and the
record derivation actually call them, so removing a call goes red.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from handlers_messaging_coverage_helpers import _payload, _Req, _run, _state

import kiro_crew.dashboard.handlers.messaging as mod
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.dashboard import spawn_mcp_scope
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DEFAULT = "kirocrew"
NAMED = "my-reviewer"


def _spec(name: str = DEFAULT) -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron")}
    servers.update(slack={"command": "slack-mcp"})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _record(template=DEFAULT, selection=None, granted=(), bare=False) -> ExecutionContext:
    return ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        template,
        mcp_selection=selection,
        mcp_granted=granted,
        mcp_bare=bare,
    )


@pytest.fixture
def start_on(monkeypatch):
    from kiro_crew import mate_worker, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.config import loader

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: ACP_BACKEND_KAS)
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())


# ── the record a sub-agent run starts from ──


def test_a_run_derived_from_a_bare_step_stays_bare_through_the_spawn_scope(start_on, monkeypatch):
    """``derive_execution`` carries ``mcp_bare`` to a run on a crew member, which keeps
    its starter's narrowing; the spawn scope then keeps it bare."""
    from kiro_crew import execution_context
    from kiro_crew.execution_context import derive_execution

    member = ExecutionContext(
        "alpha", MemoryStoreRef("alpha", "alpha"), "member", NAMED, selection_name="alpha"
    )
    monkeypatch.setattr(execution_context, "resolve_member_execution", lambda *a, **kw: member)

    child = derive_execution(
        _record(selection=(), bare=True), target_member="alpha", config=object()
    )
    assert child.mcp_bare is True

    scoped, _receipt, refusal = asyncio.run(
        spawn_mcp_scope.spawn_mcp_scope(None, child, agent=NAMED, backend=None, cwd="")
    )
    assert refusal is None and scoped.mcp_bare is True


def test_a_named_agents_run_never_keeps_its_starters_grants(start_on):
    """The early return (a named agent keeps the inherited narrowing) still drops the
    starter's grants."""
    parent = _record(selection=(), granted=("slack",))

    scoped, _receipt, refusal = asyncio.run(
        spawn_mcp_scope.spawn_mcp_scope(None, parent, agent=NAMED, backend=None, cwd="")
    )

    assert refusal is None
    assert scoped.mcp_selection == () and scoped.mcp_granted == ()


# ── the spawn route ──


def _mgr() -> Any:
    mgr = MagicMock()
    mgr.max_concurrent = 4
    mgr.all_agents = []
    mgr._agents = {}
    mgr._tasks = {}
    mgr.get.return_value = None
    return mgr


def _info(**kw: Any) -> Any:
    from test_handlers_messaging_coverage import _info as full_info

    return full_info(**kw)


def test_the_spawn_route_reports_the_scopes_receipt(monkeypatch):
    receipt = {"mcp_servers_left_out": ["slack"]}

    async def scope(raw, execution, **_kw):
        return execution, dict(receipt), None

    monkeypatch.setattr(spawn_mcp_scope, "spawn_mcp_scope", scope)
    mgr = _mgr()
    mgr.spawn.return_value = _info(id="a9")

    resp = _run(mod.api_spawn, _Req(_state(subagents=mgr), {"task": "t"}))

    assert resp.status == 200 and _payload(resp)["mcp_servers_left_out"] == ["slack"]


def test_the_spawn_route_answers_the_scopes_refusal_and_spawns_nothing(monkeypatch):
    from aiohttp import web

    async def scope(raw, execution, **_kw):
        return execution, {}, web.json_response({"code": sel.UNKNOWN_CODE}, status=400)

    monkeypatch.setattr(spawn_mcp_scope, "spawn_mcp_scope", scope)
    mgr = _mgr()

    resp = _run(mod.api_spawn, _Req(_state(subagents=mgr), {"task": "t", "mcp_servers": ["x"]}))

    assert resp.status == 400 and _payload(resp)["code"] == sel.UNKNOWN_CODE
    mgr.spawn.assert_not_called()


def test_the_continue_route_answers_the_grants_refusal_and_continues_nothing(monkeypatch):
    from test_continue_mcp_route import _mgr
    from aiohttp import web

    from kiro_crew.dashboard import continue_mcp_grant

    async def grant(state, raw, conv_id, parent):
        return None, {}, web.json_response({"code": sel.UNKNOWN_CODE}, status=400)

    monkeypatch.setattr(continue_mcp_grant, "grant_for_continue", grant)
    mgr = _mgr()

    resp = _run(
        mod.api_spawn_continue,
        _Req(
            _state(subagents=mgr),
            {"task": "x", "mcp_servers": ["x"]},
            match_info={"agent_id": "c1"},
        ),
    )

    assert resp.status == 400
    mgr.continue_conversation.assert_not_called()


# ── the workflow step executors ──


class _Scope:
    """A ``WorkflowScope`` double recording what each step binds."""

    def __init__(self) -> None:
        self.prepared: list[dict] = []

    def worker_key(self, label: str) -> str:
        return f"wf-worker:r:{label}"

    async def validate(self) -> None:
        return None

    async def prepare(self, context, key, **kw):
        self.prepared.append({"key": key, **kw})
        return "default"

    async def prompt(self, context, key, text, **kw):
        return text


class _Sessions:
    def __init__(self) -> None:
        self.keys: list[str] = []

    async def get_or_create(self, key, **kw):
        self.keys.append(key)
        return (
            SimpleNamespace(
                key=key,
                new_conversation=_noop,
                is_process_alive=lambda: True,
                set_delete_delay=lambda s: None,
            ),
            True,
            False,
        )

    def release(self, key, *, cleanup=False):
        return None

    async def destroy(self, key):
        return None

    async def end_children_for(self, key):
        return None

    async def run_identity_check(self):
        return None

    def is_retiring(self, key):
        return False

    async def recycle_if_sandbox_tightened(self, key):
        return False


async def _noop(*_a, **_kw):
    return None


@pytest.fixture
def steps(monkeypatch):
    from kiro_crew.workflows import agent_exec, agent_pool

    async def echo(provider, message, **kw):
        return "ok"

    async def no_wait(*_a, **_kw):
        return None

    for module in (agent_exec, agent_pool):
        monkeypatch.setattr(module, "stream_and_collect", echo)
        for name in ("wait_for_declared_mcp", "publish_turn_identity", "persist_step_usage_row"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, no_wait)
    monkeypatch.setattr(agent_exec, "vet_step_spawn", lambda **kw: _vetted(kw))
    monkeypatch.setattr(agent_pool, "vet_step_spawn", lambda **kw: _vetted(kw), raising=False)


async def _vetted(kw):
    return kw.get("cwd")


def test_a_cold_step_binds_its_own_step_record(steps):
    """``agent_exec``: a step's bind names its step agent (``""`` for the run's
    template), so ``prepare`` scopes it instead of binding the run's whole record."""
    from kiro_crew.workflows.agent_exec import build_agent_fn

    scope = _Scope()
    fn = build_agent_fn(_Sessions(), run_id="wf_c", memory_scope=scope, context_builder=object())

    asyncio.run(fn("do it", {"mcp_servers": ["slack"]}))

    (bound,) = scope.prepared
    assert bound["step_agent"] == "" and bound["mcp_servers"] == ["slack"]


def test_a_step_that_names_servers_runs_unpooled(steps):
    """``agent_pool``: a named list never reaches a warm worker, which carries only
    what a step naming none carries."""
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    scope = _Scope()
    sessions = _Sessions()
    fn, pool = build_pooled_agent_fn(
        sessions, run_id="wf_p", memory_scope=scope, context_builder=object()
    )

    async def go():
        try:
            await fn("do it", {"mcp_servers": ["slack"]})
        finally:
            await pool.shutdown()

    asyncio.run(go())

    assert sessions.keys and all(k.startswith("wf-unpooled:wf_p:") for k in sessions.keys)
    assert scope.prepared[0]["mcp_servers"] == ["slack"]


def test_a_worker_never_keeps_its_callers_grants(start_on):
    """The worker route: a granted caller's worker takes the caller's selection
    without its grants (``mcp_selection_for_child``, then ``child_selection``)."""
    from kiro_crew import fabric_worker_mcp_servers as worker_mcp_servers

    caller = _record(template="kirocrew-worker", selection=(), granted=("slack",))
    child = _record(template="kirocrew-worker")

    scoped, _keys = asyncio.run(
        worker_mcp_servers.mcp_selection_for_child(
            None, child, caller, SimpleNamespace(agent="kirocrew-conductor"), None, "kas", None
        )
    )

    assert scoped.mcp_selection == () and scoped.mcp_granted == ()


def test_a_cold_named_session_step_names_its_session_to_prepare(steps):
    """``agent_exec``: a ``session=`` step hands its name to ``prepare``, which fixes
    the session's servers at its first call."""
    from kiro_crew.workflows.agent_exec import build_agent_fn

    scope = _Scope()
    fn = build_agent_fn(_Sessions(), run_id="wf_n", memory_scope=scope, context_builder=object())

    asyncio.run(fn("do it", {"session": "s", "mcp_servers": ["slack"]}))

    assert scope.prepared[0]["session"] == "s"


def test_a_pooled_runs_named_session_step_names_its_session_to_prepare(steps):
    """``agent_pool``'s unpooled path does the same for a ``session=`` step."""
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    scope = _Scope()
    fn, pool = build_pooled_agent_fn(
        _Sessions(), run_id="wf_q", memory_scope=scope, context_builder=object()
    )

    async def go():
        try:
            await fn("do it", {"session": "s"})
        finally:
            await pool.shutdown()

    asyncio.run(go())

    assert scope.prepared[0]["session"] == "s"


def test_the_workflow_run_route_reports_the_steps_receipt(monkeypatch):
    from unittest.mock import AsyncMock

    from handlers_taskrunner_coverage_helpers import _body, _request

    from kiro_crew import automated_mcp_scope
    from kiro_crew.dashboard.handlers import workflows

    admission = SimpleNamespace(
        rejected=False,
        replayed=False,
        work=None,
        attach_child=AsyncMock(),
        abandon=AsyncMock(),
    )
    svc = SimpleNamespace(start=AsyncMock(return_value={"run_id": "wf_1", "name": "n"}))
    monkeypatch.setattr(workflows, "_svc", lambda request: svc)
    monkeypatch.setattr(workflows, "_private_memory_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(workflows, "_admit_workflow_run", AsyncMock(return_value=admission))
    monkeypatch.setattr(
        automated_mcp_scope, "step_receipt", lambda *a, **kw: {"mcp_servers_left_out": ["slack"]}
    )
    request = _request(SimpleNamespace(), json_body={"source": "async def workflow(ctx): pass"})
    request["internal_auth"] = True

    response = asyncio.run(workflows.api_workflow_run(request))

    assert response.status == 200 and _body(response)["mcp_servers_left_out"] == ["slack"]
