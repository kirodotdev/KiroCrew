"""``work_grant_mcp``: a conductor adds MCP servers to a worker that asked.

Every case drives the real ``POST /api/work-ledger/grant-mcp`` handler against the
real ledger store in a private data home. The worker's execution record is a
dict-backed stand-in for ``execution_context``'s reader and writer, so each test
reads exactly what the route wrote. Pinned: the fence and its order (each refusal
writes nothing), the record then the ledger with the record put back on a failed
second write, delivery at a turn boundary on KAS and on the reload hosts, the fixed
notice, governance unchanged, the grant dropped when its item closes, and the tool.
claude, codex and pi are covered by the reload seam's own contract here, not live.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import execution_context
from kiro_crew import fabric_worker_mcp_servers as worker_mcp_servers
from kiro_crew import work_ledger as wl
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.dashboard.handlers import work_grant_mcp as grant
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]

CONDUCTOR = "chat-d-conductor"
WORKER_KEY = "chat-w-worker"
_ACCEPT = {"kind": "human_approval"}
WORKER = "kirocrew-worker"
#: The route's own backend reader, before the autouse fixture replaces it.
_REAL_SLOT_BACKEND = grant._slot_backend
_REAL_GRANT_RECORD = grant._grant_record


def _spec() -> dict:
    servers = {"kirocrew-core": {}, "kirocrew-work": {}, "slack": {}, "puppeteer": {}}
    return {
        "name": WORKER,
        "tools": [f"@{n}" for n in servers],
        "allowedTools": ["@slack/read"],
        "mcpServers": servers,
    }


class _Records:
    """The worker's execution record, read and written as the route does."""

    def __init__(self) -> None:
        self.by_key: dict[str, ExecutionContext] = {}
        self.fail_next_bind = False
        self.logged: list[tuple[str, dict]] = []
        self.written: list[str] = []

    def read(self, key: str, **_kw: Any) -> ExecutionContext | None:
        return self.by_key.get(key)

    def bind(self, key: str, execution: ExecutionContext, **kw: Any) -> None:
        expected = kw.get("expected", ...)
        if expected is not ... and self.by_key.get(key) != expected:
            raise ValueError("session changed during admission")
        self.written.append(key)
        self.by_key[key] = execution


@pytest.fixture
def records() -> _Records:
    return _Records()


@pytest.fixture(autouse=True)
def _world(tmp_path, records, _floor_monkeypatch: pytest.MonkeyPatch):
    mp = _floor_monkeypatch
    # Before the records below are built: off, a record carries no selection at all.
    mp.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    mp.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    mp.setattr(routes, "_recognize_session", _recognized)
    mp.setattr(routes, "_is_restricted_session", lambda *a: False)
    mp.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    mp.setattr(execution_context, "read_session_execution", records.read)
    mp.setattr(execution_context, "bind_session_execution", records.bind)
    mp.setattr(worker_mcp_servers, "_child_spec", lambda *a, **_k: _spec())
    mp.setattr(grant, "_slot_backend", lambda slot, execution: (slot.backend_id, None))
    records.by_key[WORKER_KEY] = ExecutionContext(
        None, MemoryStoreRef("default"), "template", WORKER, mcp_selection=()
    )
    # The ledger records into the crew log; a grant's decide goes there too.
    mp.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    mp.setattr(routes.crew_log_emit, "enabled", lambda: True)
    mp.setattr(
        routes.crew_log_emit,
        "on_work_recorded",
        lambda unit, data: records.logged.append((unit, data)) or True,
    )


@pytest.fixture
def delivered(_floor_monkeypatch):
    calls: list[tuple[str, str, str]] = []

    async def fake(state, slot, session_key, backend, notice, *, reload_row):
        calls.append((session_key, backend, notice))
        return grant.NOW

    _floor_monkeypatch.setattr(grant, "deliver", fake)
    return calls


def _worker_slot(backend: str = "kas") -> Any:
    return SimpleNamespace(key=WORKER_KEY, backend_id=backend, project="")


def _open_item(bound: bool = True, key: str = CONDUCTOR) -> str:
    wl.ensure_conductor(key, depth=0, parent_item=None)
    created = wl.apply_conductor_action(key, "create", title="t", acceptance=_ACCEPT)
    item_id = created["item"].item_id
    if bound:
        wl.apply_conductor_action(key, "bind", item_id=item_id, worker_session_key=WORKER_KEY)
    return item_id


def _req(body: dict[str, Any], slot: Any = None, caller: str = CONDUCTOR) -> web.Request:
    app = web.Application()
    app["state"] = MagicMock()
    req = make_mocked_request("POST", grant.ROUTE, app=app, headers={"X-Session-Key": caller})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


async def _grant(body: dict[str, Any], *, slot: Any = "default", caller: str = CONDUCTOR):
    worker = _worker_slot() if slot == "default" else slot
    grant_live = (worker, WORKER_KEY) if worker is not None else (None, "")
    original = grant._live_worker
    grant._live_worker = lambda state, key: grant_live  # type: ignore[assignment]
    try:
        resp = await grant.api_work_grant_mcp(_req(body, caller=caller))
    finally:
        grant._live_worker = original  # type: ignore[assignment]
    return resp.status, json.loads(resp.text)


def _granted(records: _Records) -> tuple[str, ...]:
    return records.by_key[WORKER_KEY].mcp_granted


# ── the fence: every refusal writes nothing ───────────────────────────


async def test_no_ledger_is_refused(records, delivered):
    status, body = await _grant({"item_id": "it_x", "servers": ["slack"]})
    assert (status, body["code"]) == (404, wl.CODE_NO_LEDGER)
    assert _granted(records) == () and delivered == []


async def test_another_conductors_item_reads_as_not_found(records, delivered):
    item_id = _open_item(key="chat-other-conductor")
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert (status, body["code"]) == (404, "item_not_found")
    assert _granted(records) == () and delivered == []


@pytest.mark.parametrize("via_code_channel", [True, False])
async def test_a_code_channels_conductor_is_refused_before_anything_is_read(
    via_code_channel, records, delivered
):
    from kiro_crew.dashboard.handlers.work_ledger_caller import _CODE_CHANNEL_CALLER

    item_id = _open_item()
    req = _req({"item_id": item_id, "servers": ["nonesuch"]})
    if via_code_channel:
        req[_CODE_CHANNEL_CALLER] = True
    original = grant._live_worker
    grant._live_worker = lambda state, key: (_worker_slot(), WORKER_KEY)  # type: ignore[assignment]
    try:
        resp = await grant.api_work_grant_mcp(req)
    finally:
        grant._live_worker = original  # type: ignore[assignment]

    if via_code_channel:
        assert resp.status == 403 and json.loads(resp.text)["code"] == "code_channel", resp.text
        assert not any(n in resp.text for n in _spec()["mcpServers"]), resp.text
    else:  # the refusal that names the worker's servers, as before
        assert resp.status == 409 and "slack" in resp.text, resp.text
    assert _granted(records) == () and delivered == []


async def test_a_closed_item_is_refused(records, delivered):
    item_id = _open_item()
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert (status, body["code"]) == (409, "item_not_open")
    assert _granted(records) == ()


async def test_an_unbound_item_is_refused(records, delivered):
    item_id = _open_item(bound=False)

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert (status, body["code"]) == (409, "item_not_bound")


async def test_a_remote_binding_is_refused_even_beside_a_local_slot_of_its_name(records, delivered):
    """L6: a remote item's worker runs on a peer; a local slot of the same key is not it."""
    item_id = _open_item(bound=False)
    wl.apply_remote_bind(
        CONDUCTOR, item_id, worker_session_key=WORKER_KEY, worker_instance_id="crew-peer-1"
    )

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert (status, body["code"]) == (409, "item_not_bound")
    assert _granted(records) == () and delivered == []


async def test_a_bound_session_that_is_not_open_is_refused(records, delivered):
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]}, slot=None)

    assert (status, body["code"]) == (409, "item_not_bound")


async def test_a_name_the_worker_could_not_have_had_is_refused(records, delivered):
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["github"]})

    assert (status, body["code"]) == (409, "unknown_mcp_server")
    assert "puppeteer, slack" in body["error"]
    assert _granted(records) == () and delivered == []
    assert wl.read_work_item(CONDUCTOR, item_id).decision == ""


async def test_a_backend_outside_the_set_is_refused(records, delivered):
    item_id = _open_item()

    status, body = await _grant(
        {"item_id": item_id, "servers": ["slack"]}, slot=_worker_slot(backend="")
    )

    assert (status, body["code"]) == (409, "mcp_selection_unsupported")
    assert _granted(records) == ()


@pytest.mark.parametrize(
    "body",
    [{"servers": ["slack"]}, {"item_id": "x", "servers": []}, {"item_id": "x", "servers": "slack"}],
)
async def test_a_malformed_call_is_refused(body, records):
    status, reply = await _grant(body)
    assert (status, reply["code"]) == (400, "invalid_value")


async def test_a_narrowed_conductor_cannot_grant_what_it_lacks(records, delivered):
    """M1: a grant is held to the granting conductor's own selection, as dispatch is."""
    records.by_key[CONDUCTOR] = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew-conductor", mcp_selection=()
    )
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert (status, body["code"]) == (409, "unknown_mcp_server")
    assert _granted(records) == () and delivered == []
    assert wl.read_work_item(CONDUCTOR, item_id).decision == ""


async def test_the_granter_is_read_under_its_authenticated_history_key(records, delivered):
    """The record is stored under the key the MCP process presents, not the ledger fold."""
    history_key = f"dashboard:{CONDUCTOR}"
    records.by_key[history_key] = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew-conductor", mcp_selection=()
    )
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]}, caller=history_key)

    assert (status, body["code"]) == (409, "unknown_mcp_server")


async def test_a_narrowed_conductor_grants_what_it_holds(records, delivered):
    records.by_key[CONDUCTOR] = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew-conductor", mcp_selection=("slack",)
    )
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == ["slack"]


# ── the grant ─────────────────────────────────────────────────────────


async def test_a_grant_writes_the_record_then_the_item_and_delivers(records, delivered):
    item_id = _open_item()
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="build it")

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"], "reason": "page"})

    assert status == 200, body
    assert body["servers_added"] == ["puppeteer"] and body["delivery"] == grant.NOW
    assert _granted(records) == ("puppeteer",)
    assert sel.selection_of(records.by_key[WORKER_KEY]) == ("puppeteer",)
    decision = wl.read_work_item(CONDUCTOR, item_id).decision
    assert decision.startswith(grant.granted_text(["puppeteer"]))
    assert "Earlier decision: build it" in decision and "page" not in decision
    assert delivered == [(WORKER_KEY, "kas", grant.granted_text(["puppeteer"]))]
    # The item and its binding are the same: the worker goes on with them.
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.state == "open" and item.worker_session_key == WORKER_KEY
    # The dry run before the record write writes nothing: one record write, one decide.
    assert records.written == [WORKER_KEY]
    assert [d["action"] for _u, d in records.logged].count("decide") == 1, records.logged


async def test_a_name_already_held_writes_nothing(records, delivered):
    item_id = _open_item()
    await _grant({"item_id": item_id, "servers": ["slack"]})
    delivered.clear()

    status, body = await _grant({"item_id": item_id, "servers": ["slack", "kirocrew-core"]})

    assert status == 200 and body["servers_added"] == [] and body["already_granted"] == ["slack"]
    assert delivered == []


async def test_a_worker_with_every_server_has_nothing_to_grant(records, delivered):
    records.by_key[WORKER_KEY] = ExecutionContext(
        None, MemoryStoreRef("default"), "template", WORKER
    )
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == [] and delivered == []


async def test_a_failed_ledger_write_puts_the_record_back(records, delivered, monkeypatch):
    item_id = _open_item()

    def boom(*a, **k):
        raise wl.WorkLedgerError("disk full", code="io_error")

    monkeypatch.setattr(wl, "apply_conductor_action", boom)
    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    # Answered as the record route answers a store error (``_refuse_store_error``).
    assert status == 400 and body["code"] == "io_error"
    assert _granted(records) == () and delivered == []


async def test_a_delivery_that_raises_leaves_the_grant_standing(records, monkeypatch):
    """L4: the grant is committed, so the answer says so instead of a 500."""

    async def boom(*a, **k):
        raise RuntimeError("reload failed")

    monkeypatch.setattr(grant, "deliver", boom)
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == ["slack"]
    assert body["delivery"] == grant.NOT_DELIVERED
    assert "the grant stands" in body["note"]
    assert _granted(records) == ("slack",)


async def test_a_grant_adds_no_allowed_tool_or_auto_approve(records, delivered):
    """Governance: the granted worker reads what one dispatched with the server reads."""
    item_id = _open_item()
    await _grant({"item_id": item_id, "servers": ["slack"]})

    after = sel.narrowed_spec(_spec(), sel.selection_of(records.by_key[WORKER_KEY]))
    dispatched = sel.narrowed_spec(_spec(), ("slack",))

    assert after == dispatched
    assert set(after["allowedTools"]) <= set(_spec()["allowedTools"])
    assert all("autoApprove" not in e for e in after["mcpServers"].values())


async def test_closing_the_item_drops_the_grant(records, delivered):
    item_id = _open_item()
    await _grant({"item_id": item_id, "servers": ["slack"]})
    delivered.clear()
    original = grant._live_worker
    grant._live_worker = lambda state, key: (_worker_slot(), WORKER_KEY)  # type: ignore[assignment]
    try:
        await grant.drop_grants(MagicMock(), WORKER_KEY)
    finally:
        grant._live_worker = original  # type: ignore[assignment]

    assert _granted(records) == ()
    assert sel.selection_of(records.by_key[WORKER_KEY]) == ()
    assert delivered == [(WORKER_KEY, "kas", "")]


@pytest.mark.parametrize(
    ("key", "hist"),
    [
        (WORKER_KEY, f"dashboard:{WORKER_KEY}"),
        (f"dashboard_{WORKER_KEY}", f"dashboard:{WORKER_KEY}"),
        ("slack:1785370133.085469", "slack:1785370133.085469"),  # a channel-born worker
        ("cron-1a2b3c4d", "cron:1a2b3c4d"),  # a cron-born one
    ],
)
async def test_closing_the_item_of_an_archived_worker_drops_the_grant(
    key, hist, records, delivered
):
    """The worker's tab was archived before its item closed: the record still carries the
    grant and a revive would restore it, so it is cleared with no slot, under the key the
    record is stored at; nothing to tell."""
    records.by_key[hist] = replace(records.by_key[WORKER_KEY], mcp_granted=("slack",))
    no_slots = SimpleNamespace(get_slot=lambda name: None)

    await grant.drop_grants(no_slots, key)

    assert records.by_key[hist].mcp_granted == ()
    assert delivered == []


LINK_KEY = "slack:1785370133.085469"
#: The name a revive gives the linked chat: its transcript's, never the worker's.
LINK_SLOT = "slack_1785370133.085469"
#: Where the worker's own record is stored (``slot_transcript_key`` of its name).
HIST = f"dashboard:{WORKER_KEY}"


def _plant(records: _Records, key: str = WORKER_KEY) -> None:
    records.by_key[key] = replace(records.by_key[WORKER_KEY], mcp_granted=("slack",))


async def test_closing_the_item_of_an_archived_linked_worker_drops_the_grant(records, delivered):
    """A backstop: if a record did sit under a link key, the close with no slot would
    miss it, and the revive drops it before the session starts."""
    item_id = _open_item()
    _plant(records, LINK_KEY)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    await grant.drop_grants(SimpleNamespace(get_slot=lambda name: None), WORKER_KEY)

    grant.drop_closed_grant(LINK_SLOT, LINK_KEY)

    assert records.by_key[LINK_KEY].mcp_granted == ()
    assert sel.session_scope(LINK_KEY)[0] == ()
    assert delivered == []


async def test_a_revive_while_its_item_is_open_keeps_the_grant_and_the_close_withdraws_once(
    records, delivered
):
    item_id = _open_item()
    _plant(records, HIST)

    grant.drop_closed_grant(WORKER_KEY, HIST)
    assert records.by_key[HIST].mcp_granted == ("slack",)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    original = grant._live_worker
    grant._live_worker = lambda state, key: (_worker_slot(), HIST)  # type: ignore
    try:
        await grant.drop_grants(MagicMock(), WORKER_KEY)
    finally:
        grant._live_worker = original  # type: ignore[assignment]

    assert records.by_key[HIST].mcp_granted == ()
    assert delivered == [(HIST, "kas", "")]


async def test_a_revive_of_the_workers_own_chat_drops_a_grant_its_close_missed(records):
    """The close's own drop failed: the record still holds the grant of a closed item."""
    item_id = _open_item()
    _plant(records, HIST)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")

    grant.drop_closed_grant(WORKER_KEY, HIST)

    assert records.by_key[HIST].mcp_granted == ()


async def test_a_revive_of_an_unlinked_worker_whose_item_closed_has_nothing_to_drop(records):
    item_id = _open_item()
    _plant(records, HIST)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    await grant.drop_grants(SimpleNamespace(get_slot=lambda name: None), WORKER_KEY)
    assert records.by_key[HIST].mcp_granted == ()
    before = dict(records.by_key)

    grant.drop_closed_grant(WORKER_KEY, HIST)

    assert records.by_key == before


async def test_a_link_made_after_the_grant_is_cleared_at_revive(records, delivered):
    """A backstop: if a record did sit under a link key beside the tab's own, the close
    clears the own one and the revive clears the other."""
    item_id = _open_item()
    _plant(records, HIST)
    _plant(records, LINK_KEY)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    await grant.drop_grants(SimpleNamespace(get_slot=lambda name: None), WORKER_KEY)
    assert records.by_key[LINK_KEY].mcp_granted == ("slack",)  # the close cannot see it

    grant.drop_closed_grant(LINK_SLOT, LINK_KEY)

    assert records.by_key[HIST].mcp_granted == () == records.by_key[LINK_KEY].mcp_granted


async def test_another_items_close_leaves_a_live_linked_workers_grant(records, delivered):
    _plant(records, LINK_KEY)
    other = "w-other-worker"
    records.by_key[other] = replace(records.by_key[WORKER_KEY], mcp_granted=("slack",))

    await grant.drop_grants(SimpleNamespace(get_slot=lambda name: None), other)

    assert records.by_key[LINK_KEY].mcp_granted == ("slack",)


async def test_a_revive_of_a_record_with_no_grant_reads_no_binding(records, monkeypatch):
    monkeypatch.setattr(wl, "read_binding", lambda *a, **k: pytest.fail("binding read"))

    grant.drop_closed_grant(WORKER_KEY, WORKER_KEY)

    assert _granted(records) == ()


async def test_an_unreadable_binding_drops_the_grant(records, monkeypatch, caplog):
    _open_item()
    _plant(records)
    wl.binding_path(WORKER_KEY).write_text("{torn", encoding="utf-8")

    grant.drop_closed_grant(WORKER_KEY, WORKER_KEY)

    assert _granted(records) == ()
    assert "dropped at revive" in caplog.text


async def test_a_revive_under_the_dashboard_spelling_keeps_an_open_items_grant(records):
    _open_item()
    _plant(records, HIST)

    assert grant.drop_closed_grant(f"dashboard_{WORKER_KEY}", HIST) is False
    assert records.by_key[HIST].mcp_granted == ("slack",)


async def test_the_open_item_check_is_reached_and_patched_on_its_owner(records, monkeypatch):
    from kiro_crew.dashboard.handlers import fabric_work_ledger_grant

    real = fabric_work_ledger_grant.holds_open_item
    _plant(records)
    with monkeypatch.context() as patched:
        patched.setattr(fabric_work_ledger_grant, "holds_open_item", lambda slot_key: True)
        assert grant.drop_closed_grant(WORKER_KEY, WORKER_KEY) is False
        assert _granted(records) == ("slack",)
    assert fabric_work_ledger_grant.holds_open_item is real
    assert grant.drop_closed_grant(WORKER_KEY, WORKER_KEY) is True


async def test_a_check_that_raises_drops_the_grant(records, monkeypatch, caplog):
    _open_item()
    _plant(records, HIST)

    def boom(*a, **k):
        raise RuntimeError("secret body")

    monkeypatch.setattr(wl, "read_binding", boom)
    assert grant.drop_closed_grant(WORKER_KEY, HIST) is True

    assert "slack" not in (sel.session_scope(HIST)[0] or ())
    assert "RuntimeError" in caplog.text and "secret body" not in caplog.text


async def test_a_drop_that_fails_is_logged_and_does_not_raise(records, monkeypatch, caplog):
    _plant(records, HIST)

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(grant, "_clear", boom)
    assert grant.drop_closed_grant(WORKER_KEY, HIST) is False
    assert "not dropped (OSError)" in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


async def test_a_drop_whose_first_write_loses_is_tried_once_more(records, monkeypatch):
    item_id = _open_item()
    _plant(records, HIST)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    tries: list[str] = []

    def lose_once(key, execution, **kw):
        tries.append(key)
        if len(tries) == 1:
            raise ValueError("session changed during admission")
        records.bind(key, execution, **kw)

    monkeypatch.setattr(execution_context, "bind_session_execution", lose_once)

    assert grant.drop_closed_grant(WORKER_KEY, HIST) is True
    assert tries == [HIST, HIST]
    assert "slack" not in (sel.session_scope(HIST)[0] or ())


async def test_the_revive_check_reads_and_writes_nothing_with_the_switch_off(records, monkeypatch):
    _plant(records)
    reads: list[str] = []
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(grant, "_clear", lambda *a: pytest.fail("written with the switch off"))
    monkeypatch.setattr(
        execution_context, "read_session_execution", lambda key, **k: reads.append(key)
    )
    monkeypatch.setattr(wl, "read_binding", lambda *a, **k: reads.append("binding"))

    grant.drop_closed_grant(WORKER_KEY, WORKER_KEY)

    assert reads == [] and _granted(records) == ("slack",)


async def test_the_record_route_drops_the_grant_at_close(monkeypatch):
    seen: list[str] = []

    async def fake(state, key):
        seen.append(key)

    monkeypatch.setattr(grant, "drop_grants", fake)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    item_id = _open_item()
    req = _req({"action": "close", "item_id": item_id, "state": "abandoned"})
    req.app["state"].get_slot = MagicMock(return_value=None)

    resp = await routes.api_work_ledger_record(req)

    assert resp.status == 200, resp.text
    assert seen == [WORKER_KEY]


async def test_a_new_item_bound_to_the_session_drops_any_grant_left(monkeypatch):
    """L2: retire, destroy, a revived slot or a failed clear all end at the next bind."""
    from kiro_crew.dashboard.handlers import work_ledger_conductor

    seen: list[str] = []

    async def fake(state, key):
        seen.append(key)

    monkeypatch.setattr(grant, "drop_grants", fake)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    monkeypatch.setattr(work_ledger_conductor, "_refuse_unowned_worker", lambda *a: None)
    patrol = AsyncMock(return_value=("armed", ""))
    monkeypatch.setattr(work_ledger_conductor.conductor_patrol, "ensure_patrol", patrol)
    monkeypatch.setattr(work_ledger_conductor.conductor_patrol, "patrol_note", lambda *a: "")
    item_id = _open_item(bound=False)
    req = _req({"action": "bind", "item_id": item_id, "worker_session_key": WORKER_KEY})
    req.app["state"].get_slot = MagicMock(return_value=None)

    resp = await routes.api_work_ledger_record(req)

    assert resp.status == 200, resp.text
    assert seen == [WORKER_KEY]


# ── delivery at a turn boundary ───────────────────────────────────────


def _state_with(provider: Any) -> Any:
    state = MagicMock()
    state.sessions.get_provider = MagicMock(return_value=provider)
    state._background_tasks = set()
    return state


def _queued_slot() -> Any:
    slot = SimpleNamespace(key=WORKER_KEY, queued=[])
    slot.queue_append = lambda text, kind=None: slot.queued.append((text, kind))
    return slot


@pytest.mark.parametrize(("busy", "when"), [(False, grant.NOW), (True, grant.AT_TURN_END)])
async def test_kas_marks_the_reinjection_and_tells_the_worker(busy, when, monkeypatch):
    from kiro_crew.dashboard import queue_edit_hold

    drained: list[Any] = []

    async def drain(state, slot):
        drained.append(slot)

    monkeypatch.setattr(queue_edit_hold, "drain_if_idle", drain)
    provider = MagicMock()
    provider.has_active_turn = MagicMock(return_value=busy)
    slot = _queued_slot()

    out = await grant.deliver(
        _state_with(provider), slot, WORKER_KEY, "kas", "Granted: x", reload_row=grant.GRANTED_ROW
    )

    assert out == when
    provider.mark_mcp_config_changed.assert_called_once_with()
    assert slot.queued == [("[Automation notice] Granted: x", "automation_notice")]


async def test_kas_with_no_live_process_lands_at_the_next_start():
    slot = _queued_slot()
    out = await grant.deliver(
        _state_with(None), slot, WORKER_KEY, "kas", "", reload_row=grant.WITHDRAWN_ROW
    )
    assert out == grant.AT_NEXT_START and slot.queued == []


@pytest.mark.parametrize("backend", ["claude", "codex", "pi"])
@pytest.mark.parametrize(
    ("outcome", "when", "told"),
    [
        ("reloaded", grant.NOW, True),
        ("busy", grant.AT_TURN_END, False),
        ("gone", grant.NOT_DELIVERED, False),
    ],
)
async def test_a_reload_host_reloads_when_idle_and_tells_after(
    backend, outcome, when, told, monkeypatch
):
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod
    from kiro_crew.dashboard import queue_edit_hold

    async def drain(state, slot):
        return None

    async def reload_if_idle(state, slot, *, notice, on_reloaded):
        if outcome == "reloaded":
            on_reloaded()
        return outcome

    monkeypatch.setattr(queue_edit_hold, "drain_if_idle", drain)
    monkeypatch.setattr(reload_mod, "reload_if_idle", reload_if_idle)
    slot = _queued_slot()

    out = await grant.deliver(
        _state_with(MagicMock()),
        slot,
        WORKER_KEY,
        backend,
        "Granted: x",
        reload_row=grant.GRANTED_ROW,
    )

    assert out == when
    assert bool(slot.queued) is told


@pytest.mark.parametrize("backend", ["claude", "codex", "pi"])
async def test_dropping_grants_on_a_reload_host_says_servers_were_removed(
    backend, records, monkeypatch
):
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

    rows: list[str] = []

    async def reload_if_idle(state, slot, *, notice, on_reloaded):
        rows.append(notice)
        return reload_mod.RELOADED

    monkeypatch.setattr(reload_mod, "reload_if_idle", reload_if_idle)
    item_id = _open_item()
    await _grant({"item_id": item_id, "servers": ["slack"]}, slot=_worker_slot(backend))
    rows.clear()
    monkeypatch.setattr(grant, "_live_worker", lambda state, key: (_worker_slot(backend), key))

    await grant.drop_grants(MagicMock(), WORKER_KEY)

    assert len(rows) == 1 and "to add" not in rows[0]
    assert rows == [grant.WITHDRAWN_ROW]


# ── the tool and the conductor's grant ────────────────────────────────


async def test_the_conductor_may_call_it_unasked(monkeypatch):
    from kiro_crew.agent_parts.spec_grants import _CONDUCTOR_DASHBOARD_GRANTS
    from kiro_crew.fabric_fields import granted

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert "@kirocrew-dashboard/work_grant_mcp" in granted(_CONDUCTOR_DASHBOARD_GRANTS)


async def test_the_tool_forwards_and_says_when():
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    reply = {"item_id": "it_0000abcd", "servers_added": ["slack"], "delivery": "at_turn_end"}
    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert "Granted slack" in out and "when its running turn ends" in out
    assert [r.body for r in dash.requests] == [{"item_id": "it_0000abcd", "servers": ["slack"]}]


async def test_the_tool_never_says_told_when_the_route_did_not_deliver():
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    reply = {"item_id": "it_0000abcd", "servers_added": ["slack"], "delivery": "not_delivered"}
    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert "Granted slack" in out and "on the worker's record" in out, out
    assert "it is told" not in out and "was not told" in out, out


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        ({"error": "Item 'it_0000abcd' is done.", "code": "item_not_open"}, "nothing was granted"),
        ({"error": "the put-back failed", "code": "outcome_unknown"}, "outcome unknown"),
        ({"error": "timed out", "transport_error": True}, "outcome unknown"),
        ({"error": "500: Internal Server Error", "server_fault": True}, "outcome unknown"),
    ],
)
async def test_the_tool_says_nothing_was_granted_only_when_the_route_said_so(reply, says):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert out.startswith("Error:") and says in out and reply["error"] in out, out
    assert ("nothing was granted" in out) == (says == "nothing was granted"), out
    if says == "outcome unknown":
        assert "read the item before granting again" in out, out


@pytest.mark.parametrize(
    "args",
    [
        {"item_id": "it_0000abcd", "servers": ["x" * 129]},
        {"item_id": "it_0000abcd", "servers": [f"s{i}" for i in range(17)]},
        {"item_id": "not-an-item", "servers": ["slack"]},
        {"item_id": "it_0000abcd", "servers": ["slack"], "extra": 1},
    ],
)
async def test_the_tool_refuses_out_of_bounds_args_before_the_route(args):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: {}})
    out = TABLE.call(
        "work_grant_mcp", args, ToolContext(dash, Caller.strict("dashboard:chat-1-100"))
    )

    assert out.startswith("Error:") and dash.requests == []


@pytest.mark.parametrize(("stored", "runtime"), [("", "kas"), ("claude", "claude"), ("kiro", "")])
async def test_the_workers_backend_is_its_slots_pick_else_the_default(stored, runtime):
    execution = ExecutionContext(None, MemoryStoreRef("default"), "template", WORKER)

    assert _REAL_SLOT_BACKEND(SimpleNamespace(backend=stored), execution) == (runtime, None)


# ── the checks the route reaches through the facade ─────


async def test_a_ledger_read_error_reads_as_no_such_item(records, delivered, monkeypatch):
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)

    def broken(*_a, **_kw):
        raise wl.WorkLedgerError("unreadable item", code="x")

    monkeypatch.setattr(wl, "read_work_item", broken)
    status, body = await _grant({"item_id": "it_abc123", "servers": ["slack"]})

    assert (status, body["code"]) == (404, "item_not_found")
    assert _granted(records) == ()


async def test_an_unreadable_ledger_is_a_503_not_a_missing_item(records, delivered, monkeypatch):
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)

    def broken(*_a, **_kw):
        raise OSError("disk")

    monkeypatch.setattr(wl, "read_work_item", broken)
    status, body = await _grant({"item_id": "it_abc123", "servers": ["slack"]})

    assert (status, body["code"]) == (503, "ledger_unreadable")
    assert _granted(records) == ()


async def test_the_decision_is_cut_to_the_fields_bound(records, delivered, monkeypatch):
    monkeypatch.setattr(grant, "_decision", lambda names, prior: "x" * (wl.MAX_DECISION_CHARS + 50))
    item_id = _open_item()

    status, _body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200
    decides = [d for _u, d in records.logged if d.get("action") == "decide"]
    assert len(decides[-1]["decision"]) == wl.MAX_DECISION_CHARS


async def test_the_grants_write_is_a_decide_in_its_fields_and_its_action(
    records, delivered, monkeypatch
):
    """The action word rides twice into the commit path, once in the cleaned fields and
    once as the action; both are ``decide``."""
    handed: list[tuple[str, dict]] = []
    real = routes._record_conductor_write

    async def spy(state, key, unit, action, cleaned, **kw):
        handed.append((action, dict(cleaned)))
        return await real(state, key, unit, action, cleaned, **kw)

    monkeypatch.setattr(routes, "_record_conductor_write", spy)
    item_id = _open_item()

    status, _body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200
    # The dry run ahead of the record write, then the write itself.
    assert [(a, c["action"], c["item_id"]) for a, c in handed] == [
        ("decide", "decide", item_id)
    ] * 2


async def test_a_refused_name_is_audited_as_denied(records, delivered, monkeypatch):
    audits: list[tuple] = []
    monkeypatch.setattr(routes, "_audit", lambda *a, **kw: audits.append((a, kw)))
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["no-such-server"]})

    assert status == 409 and body["code"] == "unknown_mcp_server"
    assert any(
        a[2] == "denied"
        and kw.get("error") == "unknown_mcp_server"
        and kw.get("resources") == item_id
        for a, kw in audits
    )


async def test_the_grants_decide_is_recorded_like_every_conductor_write(
    records, delivered, monkeypatch
):
    """The decide reaches the crew log the ledger is rebuilt from, under the board
    lock, as the record route and the session_send hand-back write theirs."""
    import contextlib

    from kiro_crew.dashboard.handlers import work_ledger_conductor

    locked: list[str] = []
    real = work_ledger_conductor._board_lock

    @contextlib.asynccontextmanager
    async def lock(slot):
        locked.append(slot)
        async with real(slot):
            yield

    monkeypatch.setattr(routes, "_board_lock", lock)
    item_id = _open_item()

    status, _body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200
    decides = [d for _u, d in records.logged if d.get("action") == "decide"]
    assert decides and decides[-1]["item_id"] == item_id
    assert "slack" in decides[-1]["decision"]
    assert CONDUCTOR in locked


async def test_a_stale_derived_mirror_is_named_not_a_500(records, delivered, monkeypatch):
    """H3: as spawn, continue and create answer it."""
    from kiro_crew.agent import DerivedSpecStale

    def stale(*_a, **_kw):
        raise DerivedSpecStale("mirror out of date")

    monkeypatch.setattr(worker_mcp_servers, "_child_spec", stale)
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert (status, body["code"]) == (409, sel.STALE_CODE)
    assert _granted(records) == () and delivered == []


async def _remote_write(action: str, item_id: str) -> web.Response:
    """A write on an item bound to a PEER's slot, as the remote dispatch records it."""
    body: dict[str, Any] = {"action": action, "item_id": item_id}
    if action == "bind":
        body |= {"worker_session_key": WORKER_KEY, "worker_instance_id": "crew-peer"}
    else:
        body["state"] = "abandoned"
    return await routes._record_conductor_write(
        MagicMock(), CONDUCTOR, f"unit:{CONDUCTOR}", action, body, operation="session_create.crew"
    )


async def test_a_remote_bind_and_close_keep_a_local_namesake_workers_grant(
    records, delivered, monkeypatch
):
    """A peer's slot key may equal a local worker's, and a remote bind writes no binding,
    so it lands while that worker's own item, and the grant it holds, are open."""
    from kiro_crew.dashboard.handlers import work_ledger_conductor

    patrol = AsyncMock(return_value=("armed", ""))
    monkeypatch.setattr(work_ledger_conductor.conductor_patrol, "ensure_patrol", patrol)
    monkeypatch.setattr(work_ledger_conductor.conductor_patrol, "patrol_note", lambda *a: "")
    monkeypatch.setattr(grant, "_live_worker", lambda state, key: (_worker_slot(), WORKER_KEY))
    own_item = _open_item()
    _plant(records)
    remote_item = _open_item(bound=False)

    for action in ("bind", "close"):
        resp = await _remote_write(action, remote_item)
        assert resp.status == 200, resp.text
        assert _granted(records) == ("slack",), action
    assert delivered == []
    from kiro_crew.dashboard.handlers import fabric_work_ledger_grant

    assert fabric_work_ledger_grant.holds_open_item(WORKER_KEY)
    assert wl.read_binding(WORKER_KEY) == (CONDUCTOR, own_item)


# ── a write that lands while the grant is off the loop ───────────────


def _in_the_gap(monkeypatch, write) -> None:
    """Run *write* after the grant read the item and before its ``decide``."""
    real = grant._grant_record

    def gapped(*a: Any, **k: Any):
        out = real(*a, **k)
        write()
        return out

    monkeypatch.setattr(grant, "_grant_record", gapped)


async def test_a_decide_in_the_gap_is_not_overwritten(records, delivered, monkeypatch):
    item_id = _open_item()
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="D0")
    _in_the_gap(
        monkeypatch,
        lambda: wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="D1"),
    )

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 409 and body["code"] == grant.ITEM_CHANGED, body
    assert "Nothing was granted" in json.dumps(body) and "retry" in json.dumps(body)
    assert wl.read_work_item(CONDUCTOR, item_id).decision == "D1"
    # Nothing of the grant took effect: the record, the selection, no notice owed.
    assert _granted(records) == () and sel.selection_of(records.by_key[WORKER_KEY]) == ()
    assert delivered == []

    monkeypatch.setattr(grant, "_grant_record", _REAL_GRANT_RECORD)
    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 200 and body["servers_added"] == ["puppeteer"], body
    assert "Earlier decision: D1" in wl.read_work_item(CONDUCTOR, item_id).decision


async def test_an_ask_filed_in_the_gap_is_not_cleared(records, delivered, monkeypatch):
    item_id = _open_item()
    _in_the_gap(monkeypatch, lambda: wl.apply_ask_record(CONDUCTOR, item_id, what="Pick one"))

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 409 and body["code"] == grant.ITEM_CHANGED, body
    assert wl.read_work_item(CONDUCTOR, item_id).ask is not None
    assert _granted(records) == () and delivered == []


async def test_an_item_with_an_open_ask_is_refused_and_keeps_its_ask(records, delivered):
    """A grant's decide would clear the ask to the person: the grant is refused."""
    item_id = _open_item()
    wl.apply_ask_record(CONDUCTOR, item_id, what="Pick one")
    asked = wl.read_work_item(CONDUCTOR, item_id).ask

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 409 and body["code"] == "item_asked", body
    assert "Nothing was granted" in body["error"], body
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.ask == asked and not item.decision, item
    assert _granted(records) == () and sel.selection_of(records.by_key[WORKER_KEY]) == ()
    assert delivered == []


async def test_an_open_ask_is_refused_before_the_record_is_written(records, delivered):
    """No worker start can read names the ledger refuses: the record is never written."""
    item_id = _open_item()
    wl.apply_ask_record(CONDUCTOR, item_id, what="Pick one")

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 409 and body["code"] == "item_asked", body
    assert records.written == [], records.written


def _no_unit(mp: pytest.MonkeyPatch) -> None:
    mp.setattr(routes, "unit_for_session_key", lambda sessions, key: "")


@pytest.mark.parametrize(
    "refuse, code",
    [
        (lambda mp: mp.setattr(routes.crew_log_emit, "enabled", lambda: False), "crew_log_off"),
        (_no_unit, "crew_log_unit_unknown"),
        (lambda mp: wl.mark_cache_dirty(CONDUCTOR, "test"), wl.CODE_CACHE_DIRTY),
        (
            lambda mp: mp.setattr(routes.crew_log_emit, "work_entry_fits", lambda data: False),
            "work_item_too_large",
        ),
    ],
)
async def test_a_refusal_the_ledger_write_makes_comes_before_the_record_write(
    refuse, code, records, delivered, monkeypatch
):
    """Each check the decide makes ahead of its write refuses before the record write."""
    item_id = _open_item()
    refuse(monkeypatch)

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status in (400, 409) and body["code"] == code, body
    assert records.written == [], records.written
    assert not wl.read_work_item(CONDUCTOR, item_id).decision and delivered == []


async def test_a_release_in_the_gap_is_refused_and_puts_the_record_back(
    records, delivered, monkeypatch
):
    """The worker's chat is deleted while the grant is off the loop: no worker holds
    the grant, so the board must not say granted."""
    item_id = _open_item()
    _in_the_gap(
        monkeypatch,
        lambda: wl.apply_local_release(CONDUCTOR, item_id, worker_session_key=WORKER_KEY),
    )

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 409 and body["code"] == grant.ITEM_CHANGED, body
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert not item.worker_session_key and not item.decision, item
    assert _granted(records) == () and sel.selection_of(records.by_key[WORKER_KEY]) == ()
    assert delivered == []


async def test_a_single_grant_still_quotes_the_decision_it_read(records, delivered):
    item_id = _open_item()
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="D0")

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 200, body
    decision = wl.read_work_item(CONDUCTOR, item_id).decision
    assert decision == grant.granted_text(["puppeteer"]) + "\n\nEarlier decision: D0"


class _Watched:
    """Lock maps whose locks count the grants parked on them, readable from a thread."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.parked = 0
        self.wrote = 0

    def map(self) -> Any:
        locks: dict[Any, asyncio.Lock] = {}
        watched = self

        class _Map:
            def setdefault(self, key: Any, default: asyncio.Lock) -> Any:
                return _ParkingLock(watched, locks.setdefault(key, default))

        return _Map()

    def note(self, parked: int = 0, wrote: int = 0) -> None:
        with self.cond:
            self.parked += parked
            self.wrote += wrote
            self.cond.notify_all()

    def until(self, ready: Callable[[], bool], what: str) -> None:
        """Wait for *ready*; a deadline that passes fails the test, never lets it on."""
        with self.cond:
            if not self.cond.wait_for(ready, timeout=30):
                raise AssertionError(f"never happened: {what}")


class _ParkingLock:
    def __init__(self, watched: _Watched, lock: asyncio.Lock) -> None:
        self._watched, self._lock = watched, lock

    async def __aenter__(self) -> None:
        parks = self._lock.locked()
        if parks:
            self._watched.note(parked=1)
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=30)
        finally:
            if parks:
                self._watched.note(parked=-1)

    async def __aexit__(self, *exc: Any) -> None:
        self._lock.release()


def _first_waits_for_the_rest(monkeypatch, parties: int) -> None:
    """The first grant to write the record waits, inside that write, until each other
    grant is parked on the item lock or has written the record itself. With the lock the
    others park, so the grants run one at a time; without it they all read the item and
    write before the first decides, so they interleave. Nothing here passes by a timeout."""
    watched = _Watched()
    monkeypatch.setattr(grant, "_ITEM_LOCKS", watched.map())
    real_grant = grant._grant_record
    first: list[bool] = []

    def gated_grant(session_key, slot, names, granter):
        with watched.cond:
            leads = not first
            first.append(True)
        try:
            out = real_grant(session_key, slot, names, granter)
        finally:
            if not leads:
                watched.note(wrote=1)
        if leads:
            watched.until(
                lambda: watched.parked + watched.wrote == parties - 1,
                "every other grant parked on the lock or wrote the record",
            )
        return out

    monkeypatch.setattr(grant, "_grant_record", gated_grant)


def _with_github(monkeypatch) -> None:
    # One live worker for every call: ``_grant`` swaps it per call, which races here.
    monkeypatch.setattr(grant, "_live_worker", lambda state, key: (_worker_slot(), WORKER_KEY))
    spec = _spec()
    spec["mcpServers"]["github"] = {}
    spec["tools"].append("@github")
    monkeypatch.setattr(worker_mcp_servers, "_child_spec", lambda *a, **_k: spec)


async def _call(body: dict[str, Any]):
    resp = await grant.api_work_grant_mcp(_req(body))
    return resp.status, json.loads(resp.text)


async def test_three_grants_on_one_worker_run_one_at_a_time(records, delivered, monkeypatch):
    _with_github(monkeypatch)
    item_id = _open_item()
    _first_waits_for_the_rest(monkeypatch, 3)

    out = await asyncio.gather(
        *(_call({"item_id": item_id, "servers": [n]}) for n in ("puppeteer", "slack", "github"))
    )

    assert [status for status, _ in out] == [200, 200, 200], out
    assert _granted(records) == ("github", "puppeteer", "slack")
    told = sorted(n for _k, _b, n in delivered)
    assert told == sorted(grant.granted_text([n]) for n in ("puppeteer", "slack", "github"))
    decision = wl.read_work_item(CONDUCTOR, item_id).decision
    for n in ("puppeteer", "slack", "github"):
        assert decision.count(grant.granted_text([n])) == 1, decision


async def test_four_overlapping_grants_each_name_told_once(records, delivered, monkeypatch):
    _with_github(monkeypatch)
    item_id = _open_item()
    asks = (["puppeteer"], ["slack"], ["puppeteer", "github"], ["slack", "github"])
    _first_waits_for_the_rest(monkeypatch, len(asks))

    out = await asyncio.gather(*(_call({"item_id": item_id, "servers": n}) for n in asks))

    assert [status for status, _ in out] == [200] * 4, out
    added = [n for _s, body in out for n in body["servers_added"]]
    assert sorted(added) == ["github", "puppeteer", "slack"], out
    assert _granted(records) == ("github", "puppeteer", "slack")
    told = [n for _k, _b, text in delivered for n in ("github", "puppeteer", "slack") if n in text]
    assert sorted(told) == ["github", "puppeteer", "slack"], delivered
    decision = wl.read_work_item(CONDUCTOR, item_id).decision
    for _s, body in out:
        if body["servers_added"]:
            assert decision.count(grant.granted_text(body["servers_added"])) == 1, decision


@pytest.mark.parametrize(
    "asks",
    [
        (["puppeteer"], ["slack", "puppeteer"]),
        (["slack", "puppeteer"], ["puppeteer"]),
        (["puppeteer"], ["slack", "puppeteer"], ["github", "puppeteer"], ["github"]),
    ],
)
async def test_an_already_granted_answer_stays_true(asks, records, delivered, monkeypatch):
    _with_github(monkeypatch)
    item_id = _open_item()
    _first_waits_for_the_rest(monkeypatch, len(asks))

    out = await asyncio.gather(*(_call({"item_id": item_id, "servers": n}) for n in asks))

    assert all(status == 200 for status, _ in out), out
    held = {n for _s, body in out for n in body["already_granted"]}
    assert held <= set(_granted(records)), (out, _granted(records))


async def test_a_refused_grant_on_an_old_item_keeps_the_grant_on_the_workers_next_item(
    records, delivered, monkeypatch
):
    """Inside a grant on item A, the conductor closes A (its grants dropped), binds the
    worker to item B and grants on B. A's refused decide rolls back its own names, and
    must not take back what B's 200 just named: grants on one worker run one at a time."""
    _with_github(monkeypatch)
    watched = _Watched()
    monkeypatch.setattr(grant, "_WORKER_LOCKS", watched.map(), raising=False)
    item_a = _open_item()
    loop = asyncio.get_running_loop()
    on_b: list[Any] = []
    real_grant = grant._grant_record

    def gapped(session_key, slot, names, granter):
        out = real_grant(session_key, slot, names, granter)
        if on_b:
            return out
        wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_a, state="abandoned")
        grant._clear(session_key, slot)
        item_b = _open_item()
        on_b.append(
            asyncio.run_coroutine_threadsafe(_call({"item_id": item_b, "servers": ["slack"]}), loop)
        )
        on_b[0].add_done_callback(lambda _f: watched.note())
        watched.until(
            lambda: watched.parked == 1 or on_b[0].done(),
            "the grant on B parked on the worker or ended",
        )
        return out

    monkeypatch.setattr(grant, "_grant_record", gapped)

    status_a, _body_a = await _call({"item_id": item_a, "servers": ["slack"]})
    status_b, body_b = await asyncio.wrap_future(on_b[0])

    assert status_a == 409, _body_a
    assert status_b == 200 and "slack" in body_b["servers_added"] + body_b["already_granted"]
    assert _granted(records) == ("slack",), (body_b, _granted(records))


async def test_a_grant_cancelled_while_it_holds_the_locks_frees_them(records, monkeypatch):
    _with_github(monkeypatch)
    entered = asyncio.Event()
    told: list[str] = []

    async def deliver(state, slot, session_key, backend, notice, *, reload_row):
        told.append(notice)
        if len(told) == 1:
            entered.set()
            await asyncio.wait_for(asyncio.Event().wait(), timeout=30)  # until cancelled
        return grant.NOW

    monkeypatch.setattr(grant, "deliver", deliver)
    item_id = _open_item()
    first = asyncio.create_task(_call({"item_id": item_id, "servers": ["slack"]}))
    await asyncio.wait_for(entered.wait(), timeout=30)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    status, body = await asyncio.wait_for(
        _call({"item_id": item_id, "servers": ["puppeteer"]}), timeout=30
    )
    assert status == 200 and body["servers_added"] == ["puppeteer"], body


# ── a close or a bind through the record route beside a grant ────────


async def _record_route(monkeypatch, body: dict[str, Any]) -> web.Response:
    from kiro_crew.dashboard.handlers import work_ledger_conductor

    monkeypatch.setattr(work_ledger_conductor, "_refuse_unowned_worker", lambda *a: None)
    patrol = AsyncMock(return_value=("armed", ""))
    monkeypatch.setattr(work_ledger_conductor.conductor_patrol, "ensure_patrol", patrol)
    monkeypatch.setattr(work_ledger_conductor.conductor_patrol, "patrol_note", lambda *a: "")
    req = _req(body)
    req.app["state"].get_slot = MagicMock(return_value=None)
    return await routes.api_work_ledger_record(req)


class _Flags:
    """Named events a thread and the loop both wait on; a deadline fails the test."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.set_: set[str] = set()

    def set(self, name: str) -> None:
        with self.cond:
            self.set_.add(name)
            self.cond.notify_all()

    def until(self, *names: str) -> str:
        with self.cond:
            if not self.cond.wait_for(lambda: self.set_ & set(names), timeout=30):
                raise AssertionError(f"never happened: {names}")
            return sorted(self.set_ & set(names))[0]


def _pause_the_clear(monkeypatch, records, flags: _Flags) -> None:
    """A clear's write waits, once, until the grant wrote: it read the record before."""
    real = records.bind

    def bind(key: str, execution: ExecutionContext, **kw: Any) -> None:
        clearing = not execution.mcp_granted and getattr(kw.get("expected"), "mcp_granted", ())
        if clearing and "drop_at_write" not in flags.set_:
            flags.set("drop_at_write")
            flags.until("grant_wrote")
        real(key, execution, **kw)

    monkeypatch.setattr(execution_context, "bind_session_execution", bind)


@pytest.mark.parametrize("drop_reads_first", [True, False])
async def test_a_close_through_the_route_beside_a_grant_leaves_no_grant(
    drop_reads_first, records, delivered, monkeypatch
):
    """GPT 6.1 on 17522ca45a2. The close's clear runs under the board lock alone; a grant
    in flight answers 409, and the item's older grant is gone when the close returns.
    Also the deadlock probe: a close that waited for the worker lock under the board lock
    hung against the grant waiting for the board lock (8aeecf069ff)."""
    _with_github(monkeypatch)
    item_id = _open_item()
    assert (await _call({"item_id": item_id, "servers": ["slack"]}))[0] == 200
    flags, loop, close = _Flags(), asyncio.get_running_loop(), []
    at_close: list[tuple[str, ...]] = []
    if drop_reads_first:
        _pause_the_clear(monkeypatch, records, flags)
    real = grant._grant_record

    def gapped(*a: Any, **k: Any):
        def start() -> None:
            body = {"action": "close", "item_id": item_id, "state": "abandoned"}
            close.append(asyncio.run_coroutine_threadsafe(_record_route(monkeypatch, body), loop))
            close[0].add_done_callback(
                lambda _f: (at_close.append(_granted(records)), flags.set("closed"))
            )

        if drop_reads_first:
            start()
            flags.until("drop_at_write")
        out = real(*a, **k)
        flags.set("grant_wrote")
        if not drop_reads_first:
            start()
        flags.until("closed")
        return out

    monkeypatch.setattr(grant, "_grant_record", gapped)

    status, body = await asyncio.wait_for(
        _call({"item_id": item_id, "servers": ["puppeteer"]}), timeout=30
    )

    assert close[0].result().status == 200
    assert status == 409 and body["code"] == grant.ITEM_CHANGED, body
    assert "slack" not in at_close[0], at_close
    assert _granted(records) == ()


@pytest.mark.parametrize("drop_reads_first", [True, False])
async def test_a_clear_after_the_dry_run_takes_the_grant(
    drop_reads_first, records, delivered, monkeypatch
):
    """The commit point (``kept``): the dry run passed and let the board lock go, then the
    worker's clear (``drop_grants``, what a close or bind runs) takes the record while the
    grant writes it. The grant's own item is unchanged, so only the record tells: 409,
    and no name is left. No route reaches this today with the item still open (a bind of
    the worker's next item is refused ``worker_already_dispatched``); the clear is called
    as a close or bind calls it."""
    _with_github(monkeypatch)
    item_id = _open_item()
    assert (await _call({"item_id": item_id, "servers": ["slack"]}))[0] == 200
    flags, loop, clear = _Flags(), asyncio.get_running_loop(), []
    if drop_reads_first:
        _pause_the_clear(monkeypatch, records, flags)
    real = grant._grant_record

    def gapped(*a: Any, **k: Any):  # after the dry run, under the worker lock only
        def start() -> None:
            clear.append(
                asyncio.run_coroutine_threadsafe(grant.drop_grants(None, WORKER_KEY), loop)
            )
            clear[0].add_done_callback(lambda _f: flags.set("cleared"))

        if drop_reads_first:
            start()
            flags.until("drop_at_write")
        out = real(*a, **k)
        flags.set("grant_wrote")
        if not drop_reads_first:
            start()
        flags.until("cleared")
        return out

    monkeypatch.setattr(grant, "_grant_record", gapped)
    monkeypatch.setattr(grant, "_live_worker", lambda state, key: (_worker_slot(), WORKER_KEY))

    status, body = await asyncio.wait_for(
        _call({"item_id": item_id, "servers": ["puppeteer"]}), timeout=30
    )

    assert clear[0].result() is None
    assert wl.read_work_item(CONDUCTOR, item_id).state == "open"
    assert status == 409 and body["code"] == grant.ITEM_CHANGED, body
    assert _granted(records) == ()


@pytest.mark.parametrize(
    ("order", "answer"),
    [("grant_waits_for_the_bind", 200), ("clear_ends_first", 200)],
)
async def test_a_bind_through_the_route_beside_a_grant_on_its_item(
    order, answer, records, monkeypatch
):
    """The grant reads the item the bind just wrote, before the bind's clear. Its dry run
    needs the bind's board lock, so its record write comes after the clear: 200, its
    names on the record."""
    _with_github(monkeypatch)
    at_answer: list[tuple[str, ...]] = []

    async def deliver(state, slot, session_key, backend, notice, *, reload_row):
        if notice:
            at_answer.append(_granted(records))
        return grant.NOW

    monkeypatch.setattr(grant, "deliver", deliver)
    earlier = _open_item()
    assert (await _call({"item_id": earlier, "servers": ["slack"]}))[0] == 200
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=earlier, state="abandoned")
    at_answer.clear()
    item_id = _open_item(bound=False)
    flags, on_item = _Flags(), []
    real_grant, real_drop = grant._grant_record, grant.drop_grants

    def gapped(*a: Any, **k: Any):
        if order == "clear_ends_first":
            flags.until("dropped")
        assert "dropped" in flags.set_, "the record was written inside the bind's board lock"
        out = real_grant(*a, **k)
        flags.set("grant_wrote")
        return out

    async def drop(state, worker_key):  # under the bind's board lock
        on_item.append(asyncio.ensure_future(_call({"item_id": item_id, "servers": ["puppeteer"]})))
        await real_drop(state, worker_key)
        flags.set("dropped")

    monkeypatch.setattr(grant, "_grant_record", gapped)
    monkeypatch.setattr(grant, "drop_grants", drop)

    resp = await asyncio.wait_for(
        _record_route(
            monkeypatch, {"action": "bind", "item_id": item_id, "worker_session_key": WORKER_KEY}
        ),
        timeout=30,
    )
    status, body = await asyncio.wait_for(on_item[0], timeout=30)

    assert resp.status == 200, resp.text
    assert status == answer, body
    if status == 200:
        assert at_answer == [("puppeteer",)] and _granted(records) == ("puppeteer",), at_answer
    else:
        assert body["code"] == grant.ITEM_CHANGED, body
        assert at_answer == [] and _granted(records) == ()


async def test_two_grants_and_a_close_leave_no_grant(records, delivered, monkeypatch):
    _with_github(monkeypatch)
    item_id = _open_item()
    loop, close, second = asyncio.get_running_loop(), [], []
    real = grant._grant_record

    def gapped(*a: Any, **k: Any):
        out = real(*a, **k)
        if not close:
            second.append(
                asyncio.run_coroutine_threadsafe(
                    _call({"item_id": item_id, "servers": ["slack"]}), loop
                )
            )
            body = {"action": "close", "item_id": item_id, "state": "abandoned"}
            close.append(asyncio.run_coroutine_threadsafe(_record_route(monkeypatch, body), loop))
            flags = _Flags()
            close[0].add_done_callback(lambda _f: flags.set("closed"))
            flags.until("closed")
        return out

    monkeypatch.setattr(grant, "_grant_record", gapped)

    first = await asyncio.wait_for(_call({"item_id": item_id, "servers": ["puppeteer"]}), 30)
    other = await asyncio.wait_for(asyncio.wrap_future(second[0]), 30)

    assert close[0].result().status == 200
    assert first[0] == 409 and other[0] == 409, (first, other)
    assert _granted(records) == ()


@pytest.mark.parametrize(("losses", "cleared"), [(2, True), (3, False)])
async def test_a_clear_is_tried_three_times(losses, cleared, records, monkeypatch):
    _plant(records)
    tries: list[str] = []

    def lose(key, execution, **kw):
        tries.append(key)
        if len(tries) <= losses:
            raise ValueError("session changed during admission")
        records.bind(key, execution, **kw)

    monkeypatch.setattr(execution_context, "bind_session_execution", lose)

    if cleared:
        grant._clear(WORKER_KEY, None)
        assert _granted(records) == () and len(tries) == 3
    else:
        with pytest.raises(ValueError):
            grant._clear(WORKER_KEY, None)
        assert len(tries) == 3 and _granted(records) == ("slack",)


async def test_a_close_whose_clear_loses_three_times_still_lands_and_is_audited(
    records, delivered, monkeypatch
):
    _with_github(monkeypatch)
    item_id = _open_item()
    assert (await _call({"item_id": item_id, "servers": ["slack"]}))[0] == 200
    audits: list[tuple] = []
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: audits.append((*a, k)))
    real = records.bind

    def lose(key, execution, **kw):
        if not execution.mcp_granted:
            raise ValueError("session changed during admission")
        real(key, execution, **kw)

    monkeypatch.setattr(execution_context, "bind_session_execution", lose)

    body = {"action": "close", "item_id": item_id, "state": "abandoned"}
    resp = await asyncio.wait_for(_record_route(monkeypatch, body), timeout=30)

    assert resp.status == 200, resp.text
    assert wl.read_work_item(CONDUCTOR, item_id).is_terminal
    assert _granted(records) == ("slack",)
    row = (WORKER_KEY, grant.OPERATION, "error", f"grants_not_dropped {WORKER_KEY}", {})
    assert row in audits, audits
