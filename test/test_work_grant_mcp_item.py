"""A worker's MCP grant is recorded for its item and gives nothing on another one.

A close or a bind made with the Runtime Fabric off drops no grant, so the record can
reach the next run on still naming one. Real ledger, real execution records.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from kiro_crew import execution_context, mcp_grant_record
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_grant_mcp
from kiro_crew.dashboard.handlers.fabric_work_ledger_grant import item_ref
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, read_session_execution
from kiro_crew.worker_mcp_selection import session_scope

CONDUCTOR = "chat-d-conductor"
WORKER = "chat-w-worker"
KEY = f"dashboard:{WORKER}"
_SERVERS = {"slack": {}, "puppeteer": {}}
_SPEC = {"name": "w", "tools": [f"@{n}" for n in _SERVERS], "mcpServers": _SERVERS}


@pytest.fixture(autouse=True)
def _worker(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "w", mcp_selection=())
    execution_context.bind_session_execution(KEY, record)


def _bound_item() -> str:
    accept = {"kind": "human_approval"}
    item = wl.apply_conductor_action(CONDUCTOR, "create", title="t", acceptance=accept)["item"]
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item.item_id, worker_session_key=WORKER)
    return item.item_id


def _grant(name: str, item_id: str) -> None:
    mcp_grant_record.grant(
        KEY,
        (name,),
        granter="",
        backend="kas",
        spec_of=lambda _record: _SPEC,
        item=item_ref(CONDUCTOR, item_id),
    )


def _next_item_while_off(monkeypatch, item_id: str) -> str:
    """Close *item_id* and bind the worker to a new item with the switch off, then on."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    following = _bound_item()
    carried = read_session_execution(KEY)  # an off run writes the record back
    execution_context.bind_session_execution(
        KEY, carried.with_template("w2", ""), replace_existing=True
    )
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    return following


def _servers() -> tuple[str, ...]:
    return session_scope(KEY)[0] or ()


def test_a_grant_stands_for_its_own_item_and_across_a_restart():
    item_id = _bound_item()
    _grant("slack", item_id)
    assert _servers() == ("slack",)

    execution_context._VOUCHED_EXECUTIONS.clear()  # a new process holds only the file

    assert read_session_execution(KEY).mcp_granted_for == item_ref(CONDUCTOR, item_id)
    assert _servers() == ("slack",)
    assert work_grant_mcp.drop_closed_grant(WORKER, KEY) is False


def test_a_grant_gives_nothing_on_the_item_bound_while_the_switch_was_off(monkeypatch):
    first = _bound_item()
    _grant("slack", first)

    second = _next_item_while_off(monkeypatch, first)

    assert read_session_execution(KEY).mcp_granted == ("slack",)  # no write dropped it
    assert _servers() == ()
    _grant("puppeteer", second)
    assert _servers() == ("puppeteer",)  # the new item's grant does not bring it back


def test_a_revive_drops_a_grant_of_another_item(monkeypatch):
    first = _bound_item()
    _grant("slack", first)
    _next_item_while_off(monkeypatch, first)

    assert work_grant_mcp.drop_closed_grant(WORKER, KEY) is True

    record = read_session_execution(KEY)
    assert (record.mcp_granted, record.mcp_granted_for) == ((), "")


def test_a_record_without_the_item_stands_while_an_item_is_open(monkeypatch):
    item_id = _bound_item()
    execution = read_session_execution(KEY)
    older = replace(execution, mcp_granted=("slack",))
    assert "mcp_granted_for" not in older.to_record()
    execution_context.bind_session_execution(KEY, older, replace_existing=True)

    assert _servers() == ("slack",)
    _grant("puppeteer", item_id)
    assert _servers() == ("puppeteer", "slack")
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    assert _servers() == ()


def test_an_oversized_item_reference_is_not_vouched():
    from kiro_crew.execution_context_fabric import oversized_servers

    held = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "w",
        mcp_granted=("slack",),
        mcp_granted_for="c/" + "i" * 100_000,
    )
    assert oversized_servers((KEY, ""), held) is True
