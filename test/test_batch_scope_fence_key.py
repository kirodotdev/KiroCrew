"""The batch route and its restart pass read the caller's scope under its history key.

A dashboard chat's execution record is stored under its history key
(``dashboard:chat-x``); the ledger key is that key with the dashboard prefix folded
off (``chat-x``) and names no record. Read under the fold, a crew member's chat bound
to its private store read as an owner and passed the scope gate the session-control
HTTP route (``_private_caller_refusal``) refuses it at. Each case drives the real
records through the batch route (``retry_unbound``) and the restart pass.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_session_control_owner_dm import _state

from kiro_crew import execution_context as execution
from kiro_crew import memory_stores, session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import session_control as sc_handler
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.history import ConversationLog

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _home(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


@pytest.fixture
def fences(monkeypatch) -> list[tuple[str, bool | None]]:
    """``(label, fence)`` for each start either side reached; nothing is started."""
    seen: list[tuple[str, bool | None]] = []

    async def record(state, key, fence, label, **kw):
        if kw.get("dry_run") or kw.get("refused"):
            return 1, 0
        seen.append((label, fence))
        return 0, 0

    async def passes(*_a, **_k) -> str:
        return ""

    monkeypatch.setattr(batch_fabric, "retry_unbound_as", record)
    monkeypatch.setattr(batch, "_tool_gate_refusal", passes)
    monkeypatch.setattr(batch, "_restart_gate_refusal", passes)
    monkeypatch.setattr(batch, "_session_refusal", AsyncMock(return_value=""))
    return seen


def _switches(monkeypatch, *, member_dispatch: bool) -> None:
    monkeypatch.setattr(sc, "member_dispatch_enabled", lambda: member_dispatch)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: False)


def _conductor(tmp_path, monkeypatch, name: str, *, member: bool):
    """A live chat slot *name* with a board; bound to a crew member's store if *member*."""
    state = _state(tmp_path, monkeypatch)
    state.conversation_log = ConversationLog()
    cfg = KiroCrewConfig.load()
    cfg.agents["writer"] = KiroCrewAgentConfig()
    store = memory_stores.provision_member_memory(cfg, "writer") if member else None
    cfg.save()
    slot = state.get_or_create_slot(name, agent="writer" if member else None)
    sk = effective_session_key(slot)
    if member:
        slot.memory_store = store
        owner = execution.resolve_member_execution(cfg, "writer", validate_memory_files=False)
        execution.bind_session_execution(sk, owner)
    slot.append("user", "plan the round", "msg u")
    slot.drain()
    key = session_ledger.ledger_key(sk)
    wl.ensure_conductor(key, goal="g")
    batch.store_specs(wl.conductor_dir(key), "b_scope", {}, {})
    return state, sk


def _request(state, sk: str, path: str, *, attested: bool = True) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = True
    if attested:
        req["peer_verified"] = True  # what ``token_auth`` sets for an attested peer
    req.json = AsyncMock(return_value={"retry_unbound": True})  # type: ignore[method-assign]
    return req


def _route(state, sk: str, *, attested: bool = True) -> tuple[int, str]:
    req = _request(state, sk, "/api/work-ledger/dispatch", attested=attested)
    resp = asyncio.run(routes.api_work_dispatch_batch(req))
    return resp.status, str(json.loads(resp.text).get("code") or "")


def _session_control(state, sk: str, *, attested: bool = True) -> tuple[int, str]:
    req = _request(state, sk, "/api/session-control/create", attested=attested)
    refusal = asyncio.run(sc_handler._private_caller_refusal(req))
    if refusal is None:
        return 200, ""
    return refusal.status, str(json.loads(refusal.text).get("code") or "")


def test_a_member_chat_not_admitted_is_refused_like_session_control(
    tmp_path, monkeypatch, fences
) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-mem", member=True)
    assert sk != session_ledger.ledger_key(sk)
    _switches(monkeypatch, member_dispatch=False)
    assert _session_control(state, sk) == (403, "member_scope_denied")
    assert _route(state, sk) == (403, "member_scope_denied")
    asyncio.run(batch.restart_unstarted(state))
    assert fences == []


def test_a_member_chat_admitted_is_creator_fenced(tmp_path, monkeypatch, fences) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-mem", member=True)
    _switches(monkeypatch, member_dispatch=True)
    assert _session_control(state, sk) == (200, "")
    assert _route(state, sk) == (200, "")
    asyncio.run(batch.restart_unstarted(state))
    assert fences == [("retry", True), ("restart", True)]


def test_an_owner_chat_passes_unfenced(tmp_path, monkeypatch, fences) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-own", member=False)
    _switches(monkeypatch, member_dispatch=False)
    assert _session_control(state, sk) == (200, "")
    assert _route(state, sk) == (200, "")
    asyncio.run(batch.restart_unstarted(state))
    assert fences == [("retry", None), ("restart", None)]


def test_an_unreadable_record_refuses(tmp_path, monkeypatch, fences) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-own", member=False)
    _switches(monkeypatch, member_dispatch=True)
    real = execution.read_session_execution

    def unreadable(key: str, **kw):
        if key == sk:
            raise execution._unavailable("torn record")
        return real(key, **kw)

    monkeypatch.setattr(execution, "read_session_execution", unreadable)
    monkeypatch.setattr(sc, "read_session_execution", unreadable)
    assert _session_control(state, sk) == (409, "member_identity_unavailable")
    assert _route(state, sk) == (409, "member_identity_unavailable")
    asyncio.run(batch.restart_unstarted(state))
    assert fences == []


def test_a_caller_whose_two_keys_are_one_reads_that_record(tmp_path, monkeypatch) -> None:
    _state(tmp_path, monkeypatch)
    cfg = KiroCrewConfig.load()
    cfg.agents["writer"] = KiroCrewAgentConfig()
    memory_stores.provision_member_memory(cfg, "writer")
    cfg.save()
    sk = "slack:1700000000.000100"
    assert session_ledger.ledger_key(sk) == sk
    owner = execution.resolve_member_execution(cfg, "writer", validate_memory_files=False)
    execution.bind_session_execution(sk, owner)
    _switches(monkeypatch, member_dispatch=False)
    assert batch.scope_fence(sk, None) == (None, "member_scope_denied")
    _switches(monkeypatch, member_dispatch=True)
    assert batch.scope_fence(sk, None) == (True, "")


def test_with_the_switch_off_the_batch_route_is_not_served(tmp_path, monkeypatch) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-mem", member=True)
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    with pytest.raises(web.HTTPNotFound):
        _route(state, sk)


@pytest.mark.parametrize("member", [False, True])
def test_an_unattested_caller_is_refused_like_session_control(
    tmp_path, monkeypatch, fences, member
) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-x", member=member)
    _switches(monkeypatch, member_dispatch=True)
    refused = (409, "member_identity_unavailable")
    assert _session_control(state, sk, attested=False) == refused
    assert _route(state, sk, attested=False) == refused
    assert fences == []


def _cron_conductor(tmp_path, monkeypatch, sk: str):
    """A cron session *sk* with a board, no transcript record, and its job's captured
    execution on a crew member's private store in the scheduler's registry."""
    state = _state(tmp_path, monkeypatch)
    state.conversation_log = ConversationLog()
    cfg = KiroCrewConfig.load()
    cfg.agents["writer"] = KiroCrewAgentConfig()
    memory_stores.provision_member_memory(cfg, "writer")
    cfg.save()
    owner = execution.resolve_member_execution(cfg, "writer", validate_memory_files=False)
    job = SimpleNamespace(id="job1", execution_context=owner.to_record())
    state.crons = SimpleNamespace(_jobs=[job])
    state.get_or_create_slot("cron-slot", linked_session_key=sk)
    key = session_ledger.ledger_key(sk)
    wl.ensure_conductor(key, goal="g")
    batch.store_specs(wl.conductor_dir(key), "b_scope", {}, {})
    return state


@pytest.mark.parametrize("sk", ["cron:job1", "cron:job1:run1"])
def test_a_cron_caller_is_read_from_the_scheduler_record(tmp_path, monkeypatch, fences, sk) -> None:
    state = _cron_conductor(tmp_path, monkeypatch, sk)
    _switches(monkeypatch, member_dispatch=False)
    monkeypatch.setattr(routes, "_recognize_session", AsyncMock(return_value=None))
    assert execution.read_session_execution(sk) is None
    assert _session_control(state, sk) == (403, "member_scope_denied")
    assert _route(state, sk) == (403, "member_scope_denied")
    asyncio.run(batch.restart_unstarted(state))
    assert fences == []


def test_a_cron_caller_whose_job_is_gone_is_refused(tmp_path, monkeypatch, fences) -> None:
    state = _cron_conductor(tmp_path, monkeypatch, "cron:job1")
    state.crons = SimpleNamespace(_jobs=[])
    _switches(monkeypatch, member_dispatch=True)
    asyncio.run(batch.restart_unstarted(state))
    assert fences == []


@pytest.fixture
def denied_rows(monkeypatch) -> list[dict]:
    """Every denied work-ledger SEL row, as the route's audit writes it."""
    from kiro_crew.dashboard.handlers import work_ledger_refusals

    rows: list[dict] = []

    def log_api_access(**row):
        if row.get("outcome") == "denied":
            rows.append(row)

    sel = SimpleNamespace(log_api_access=log_api_access)
    monkeypatch.setattr(work_ledger_refusals, "_sel", lambda: sel)
    return rows


def _one_denied(rows: list[dict], caller: str, code: str) -> None:
    assert [(r["caller"], r["operation"], r["error"]) for r in rows] == [
        (caller, "work_dispatch_batch", code)
    ]


def test_a_cron_refusal_writes_one_denied_row(tmp_path, monkeypatch, fences, denied_rows) -> None:
    state = _cron_conductor(tmp_path, monkeypatch, "cron:job1")
    _switches(monkeypatch, member_dispatch=False)
    monkeypatch.setattr(routes, "_recognize_session", AsyncMock(return_value=None))
    assert _route(state, "cron:job1") == (403, "member_scope_denied")
    _one_denied(denied_rows, "cron:job1", "member_scope_denied")


def test_an_unattested_refusal_writes_one_denied_row(
    tmp_path, monkeypatch, fences, denied_rows
) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-own", member=False)
    assert _route(state, sk, attested=False) == (409, "member_identity_unavailable")
    _one_denied(denied_rows, sk, "member_identity_unavailable")


def test_an_owner_call_writes_no_denied_row(tmp_path, monkeypatch, fences, denied_rows) -> None:
    state, sk = _conductor(tmp_path, monkeypatch, "chat-own", member=False)
    assert _route(state, sk) == (200, "")
    assert denied_rows == []
