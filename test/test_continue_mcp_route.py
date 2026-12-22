"""``spawn_continue(mcp_servers=...)`` and the other grant paths never answer 500.

Pinned here, at the route: the continue route writes the grant it was asked for,
puts it back when the dispatch fails, raises, or is stopped before its claim, and
answers 503 ``outcome_unknown`` when the record could not be put back. A stale
mirror with a named list is a 400 ``worker_spec_stale`` on the spawn, continue and
create routes; a compare-and-set miss inside the grant is a 503 ``outcome_unknown``.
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
from kiro_crew.dashboard import continue_mcp_grant
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _info(**kw: Any) -> Any:
    base: dict[str, Any] = {"id": "run2", "done": False, "error": "", "user_stopped": False}
    base.update(kw)
    return SimpleNamespace(**base)


def _mgr() -> Any:
    mgr = MagicMock()
    mgr.max_concurrent = 4
    mgr.get.return_value = None
    return mgr


@pytest.fixture
def grants(monkeypatch):
    """The continue's grant and undo, recorded; ``undo`` answers *undo_answer*."""
    seen: dict[str, Any] = {"granted": 0, "undone": 0, "undo_answer": None}
    done = object()

    async def grant(state, raw, conv_id, parent):
        if raw is None:
            return None, {}, None
        seen["granted"] += 1
        return done, {"mcp_servers_added": list(raw)}, None

    async def undo(conv_key, record):
        if record is done:
            seen["undone"] += 1
        return seen["undo_answer"]

    monkeypatch.setattr(continue_mcp_grant, "grant_for_continue", grant)
    monkeypatch.setattr(continue_mcp_grant, "undo", undo)
    return seen


def _continue(mgr, body):
    return _run(
        mod.api_spawn_continue, _Req(_state(subagents=mgr), body, match_info={"agent_id": "conv1"})
    )


def test_the_route_writes_the_grant_and_reports_it(grants):
    mgr = _mgr()
    mgr.continue_conversation.return_value = _info()

    resp = _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})

    assert resp.status == 200 and _payload(resp)["mcp_servers_added"] == ["slack"]
    assert (grants["granted"], grants["undone"]) == (1, 0)


@pytest.mark.parametrize(
    "outcome",
    ["failed", "stopped", "raised"],
)
def test_a_continue_that_does_not_start_puts_the_grant_back(grants, outcome):
    mgr = _mgr()
    if outcome == "failed":
        mgr.continue_conversation.return_value = _info(done=True, error="resume_failed")
    elif outcome == "stopped":
        mgr.continue_conversation.return_value = _info(queued=True, done=True, user_stopped=True)
    else:
        mgr.continue_conversation.side_effect = RuntimeError("dispatch broke")

    _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})

    assert grants["undone"] == 1


@pytest.mark.parametrize("outcome", ["failed", "stopped"])
def test_a_grant_that_cannot_be_put_back_is_outcome_unknown(grants, outcome):
    from aiohttp import web

    grants["undo_answer"] = web.json_response({"code": "outcome_unknown"}, status=503)
    mgr = _mgr()
    mgr.continue_conversation.return_value = (
        _info(done=True, error="resume_failed")
        if outcome == "failed"
        else _info(queued=True, done=True, user_stopped=True)
    )

    resp = _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})

    assert resp.status == 503 and _payload(resp)["code"] == "outcome_unknown"


# ── the grant functions themselves ──


def _spec(name: str = "kirocrew") -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron")}
    servers.update(slack={"command": "slack-mcp"}, puppeteer={"command": "npx"})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _stale(*_a, **_kw):
    from kiro_crew.agent import DerivedSpecStale

    raise DerivedSpecStale("mirror out of date")


@pytest.fixture
def run_world(monkeypatch):
    from kiro_crew import execution_context, mate_worker, mcp_cleanup, subagent_persistence
    from kiro_crew.config import loader

    records: dict[str, Any] = {
        "subagent:r1": ExecutionContext(
            None, MemoryStoreRef("default"), "template", "kirocrew", mcp_selection=()
        )
    }
    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_: records.get(k))
    monkeypatch.setattr(
        subagent_persistence, "read_state", lambda i: {"cwd": "", "parent_session": "p"}
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: ACP_BACKEND_KAS)
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    monkeypatch.setattr(sel, "session_scope", lambda k: (None, False))
    monkeypatch.setattr(sel, "starter_scope", lambda k: (None, False))
    state = SimpleNamespace(
        subagents=SimpleNamespace(_conversation_busy=lambda k: None),
        sessions=SimpleNamespace(get_provider=lambda k: None),
    )
    return SimpleNamespace(records=records, state=state)


def _go(world, raw=("slack",)):
    return asyncio.run(continue_mcp_grant.grant_for_continue(world.state, list(raw), "r1", "p"))


def test_a_stale_mirror_with_a_named_list_is_a_400_on_continue(run_world, monkeypatch):
    from kiro_crew.agent_sdk import worker_session_spec

    monkeypatch.setattr(worker_session_spec, "worker_session_spec", _stale)

    _done, _keys, refusal = _go(run_world)

    assert refusal is not None and refusal.status == 400
    assert _payload(refusal)["code"] == sel.STALE_CODE


def test_a_compare_and_set_miss_inside_the_grant_is_outcome_unknown(run_world, monkeypatch):
    from kiro_crew import execution_context
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.memory_stores import UnknownMemoryStore

    def miss(*_a, **_kw):
        raise UnknownMemoryStore("session changed during admission")

    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    monkeypatch.setattr(execution_context, "bind_session_execution", miss)

    _done, _keys, refusal = _go(run_world)

    assert refusal is not None and refusal.status == 503
    assert _payload(refusal)["code"] == continue_mcp_grant.OUTCOME_UNKNOWN
    assert run_world.records["subagent:r1"].mcp_granted == ()


def test_undo_after_another_grant_landed_is_outcome_unknown(monkeypatch):
    """The real record writer: grant G1, then G2, then put G1 back."""
    from kiro_crew import mcp_cleanup, mcp_grant_record
    from kiro_crew.execution_context import bind_session_execution

    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    key = "dashboard:worker-undo"
    bind_session_execution(
        key,
        ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew", mcp_selection=()),
    )

    def grant(name):
        return mcp_grant_record.grant(
            key, (name,), granter="", backend=ACP_BACKEND_KAS, spec_of=lambda r: _spec()
        )

    first = grant("slack")
    grant("puppeteer")

    refusal = asyncio.run(continue_mcp_grant.undo(key, first))

    assert refusal is not None and refusal.status == 503
    assert _payload(refusal)["code"] == continue_mcp_grant.OUTCOME_UNKNOWN


def test_a_stale_mirror_with_a_named_list_is_a_400_on_spawn(monkeypatch):
    from kiro_crew import mate_worker
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.config import loader
    from kiro_crew.dashboard import spawn_mcp_scope

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: ACP_BACKEND_KAS)
    monkeypatch.setattr(worker_session_spec, "worker_session_spec", _stale)
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")

    _ex, _receipt, refusal = asyncio.run(
        spawn_mcp_scope.spawn_mcp_scope(["slack"], record, agent="", backend=None, cwd="")
    )

    assert refusal is not None and refusal.status == 400
    assert _payload(refusal)["code"] == sel.STALE_CODE


def test_a_stale_mirror_with_a_named_list_is_a_400_on_create(monkeypatch):
    from kiro_crew import fabric_worker_mcp_servers as worker_mcp_servers
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError

    monkeypatch.setattr(worker_session_spec, "worker_session_spec", _stale)
    child = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")

    with pytest.raises(SessionControlError) as refused:
        asyncio.run(
            worker_mcp_servers.mcp_selection_for_child(
                ["slack"],
                child,
                None,
                SimpleNamespace(agent="kirocrew-conductor"),
                None,
                "kas",
                None,
            )
        )
    assert (refused.value.status, refused.value.code) == (400, sel.STALE_CODE)


def _recorded_abandon(monkeypatch) -> list[int]:
    from kiro_crew.shared_crew import admission_entry

    abandoned: list[int] = []
    real_admit = admission_entry.admit_subagent

    async def admit(*a, **kw):
        admission = await real_admit(*a, **kw)
        original = admission.abandon

        async def abandon():
            abandoned.append(1)
            await original()

        admission.abandon = abandon
        return admission

    monkeypatch.setattr(admission_entry, "admit_subagent", admit)
    return abandoned


@pytest.mark.parametrize("undo_fails", [False, True], ids=["undone", "undo-fails"])
def test_a_raise_in_the_dispatch_takes_the_grant_back_and_leaves_the_child(
    grants, monkeypatch, undo_fails
):
    """H2: never a 500. The run may have started, so the admitted child is not
    abandoned; the grant is taken back and the answer says so."""
    from aiohttp import web

    abandoned = _recorded_abandon(monkeypatch)
    if undo_fails:
        grants["undo_answer"] = web.json_response({"code": "outcome_unknown"}, status=503)
    mgr = _mgr()
    mgr.continue_conversation.side_effect = RuntimeError("dispatch broke")

    resp = _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})

    assert resp.status == 503 and _payload(resp)["code"] == "outcome_unknown"
    assert grants["undone"] == 1 and abandoned == []
    if not undo_fails:
        error = _payload(resp)["error"]
        assert "may have started" in error and "taken back" in error
        assert "nothing was started" not in error


def test_a_run_that_started_before_the_raise_loses_the_servers_this_call_added(grants, monkeypatch):
    """The known limit: a raise after the run started (spawn_async's awaits after
    claim_and_start) takes the grant back from a live run; its starter names them
    again."""
    abandoned = _recorded_abandon(monkeypatch)
    started: list[str] = []
    mgr = _mgr()

    def dispatch(*_a, **_kw):
        started.append("run2")
        raise RuntimeError("raised after the start")

    mgr.continue_conversation.side_effect = dispatch

    resp = _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})

    assert started == ["run2"] and grants["undone"] == 1 and abandoned == []
    assert resp.status == 503


def _abandon_raises(monkeypatch) -> None:
    from kiro_crew.shared_crew import admission_entry

    real_admit = admission_entry.admit_subagent

    async def admit(*a, **kw):
        admission = await real_admit(*a, **kw)

        async def abandon():
            raise RuntimeError("abandon broke")

        admission.abandon = abandon
        return admission

    monkeypatch.setattr(admission_entry, "admit_subagent", admit)


def test_a_failed_continue_puts_the_grant_back_when_abandon_raises(grants, monkeypatch):
    """K2, the not-started arm: the undo runs whatever abandon does; the run's own
    refusal is still the answer."""
    _abandon_raises(monkeypatch)
    mgr = _mgr()
    mgr.continue_conversation.return_value = _info(done=True, error="resume_failed")

    resp = _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})

    assert resp.status == 400
    assert grants["undone"] == 1


@pytest.mark.parametrize("outcome", ["started", "failed", "stopped", "raised", "attach_raised"])
def test_the_run_is_open_to_the_next_grant_once_this_one_is_settled(grants, monkeypatch, outcome):
    """Settled whichever way the route ends: held longer, no later continue could add one."""
    settled: list[tuple[str, int]] = []
    real = continue_mcp_grant.finished

    def finished(conv_key, done):
        settled.append((conv_key, grants["undone"]))
        real(conv_key, done)

    monkeypatch.setattr(continue_mcp_grant, "finished", finished)
    mgr = _mgr()
    if outcome == "raised":
        mgr.continue_conversation.side_effect = RuntimeError("dispatch broke")
    else:
        mgr.continue_conversation.return_value = {
            "failed": _info(done=True, error="resume_failed"),
            "stopped": _info(queued=True, done=True, user_stopped=True),
        }.get(outcome, _info())
    if outcome == "attach_raised":
        from kiro_crew.shared_crew import admission_gate

        async def boom(*_a, **_kw):
            raise RuntimeError("attach broke")

        monkeypatch.setattr(admission_gate.Admission, "attach_child", boom)
        with pytest.raises(RuntimeError):
            _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})
    else:
        _continue(mgr, {"task": "x", "mcp_servers": ["slack"]})
    # After the take-back, where there was one.
    undone = 0 if outcome in ("started", "attach_raised") else 1
    assert settled == [("subagent:conv1", undone)]
