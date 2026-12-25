"""Carried while off (not behaviour): the three MCP fields of an execution record.

``ExecutionContext.mcp_selection``, ``mcp_granted`` and ``mcp_bare`` are carried as
stored in every process, because a process the gateway did not start (``kirocrew cron
add``) reads the switch as off and must not strip what an on gateway stored. With the
switch off they are inert: every site that acts on them reads the switch first and
takes main's path, a record main wrote round-trips byte for byte, and a withdrawal
removes a vouch an on run wrote as well, while nothing off writes a vouch main would not.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import _durable_vouch as dv
from kiro_crew import automated_mcp_scope, execution_context, worker_mcp_selection
from kiro_crew.execution_context import (
    EXECUTION_CONTEXT_KEY,
    ExecutionContext,
    MemoryStoreRef,
    execution_from_record,
)

#: MAIN_BASE value: ExecutionContext(None, MemoryStoreRef("default"), "template",
#: "kirocrew-worker").to_record(), as json.dumps prints it
_MAIN_RECORD = (
    '{"member_id": null, "store": {"store_id": "default", "member_id": null}, '
    '"selection_kind": "template", "template_id": "kirocrew-worker", '
    '"memory_mode": "persistent", "app": "", "selection_name": "", '
    '"selection_revision": ""}'
)
#: MAIN_BASE value: the durable vouch file record_durable_vouch("chat-x", that record)
#: writes
_MAIN_VOUCH_FILE = '{"session_key": "chat-x", "execution": ' + _MAIN_RECORD + "}"
_SELECTION = {"mcp_selection": ["slack"], "mcp_granted": ["github"], "mcp_bare": True}


def _plain() -> ExecutionContext:
    return ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")


def _on_written() -> dict:
    return {**json.loads(_MAIN_RECORD), **_SELECTION}


@pytest.fixture
def carried(monkeypatch):
    """The execution an on run recorded, as the session's record."""
    record = execution_from_record({EXECUTION_CONTEXT_KEY: _on_written()})
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key, **kw: record)
    # The worker's Crew spec declares slack and puppeteer.
    known = frozenset(map(worker_mcp_selection._fold, ("slack", "puppeteer")))
    monkeypatch.setattr(worker_mcp_selection, "_declared", lambda *a: known)
    return record


def test_off_a_carried_selection_starts_mains_set(monkeypatch, carried):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    sel = worker_mcp_selection
    assert sel.selection_of(carried) is None and sel.bare_of(carried) is False
    assert sel.session_scope("dashboard:w") == (None, False)
    assert sel.starter_scope("dashboard:w") == (None, False)
    assert sel.gate_refusal("dashboard:w", "puppeteer") is None
    child, receipt = automated_mcp_scope.child_selection(
        automated_mcp_scope.KIND_WORKER,
        ["slack"],
        carried,
        template="kirocrew-worker",
        backend="kas",
        spec=None,
    )
    assert child is carried and receipt == {}


def test_on_the_carried_selection_applies(monkeypatch, carried):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    sel = worker_mcp_selection
    assert sel.selection_of(carried) == ("github", "slack")
    assert sel.bare_of(carried) is True
    assert sel.gate_refusal("dashboard:w", "puppeteer") is not None
    assert sel.gate_refusal("dashboard:w", "slack") is None


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_a_record_round_trips_byte_for_byte(monkeypatch, fabric):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    assert json.dumps(_plain().to_record()) == _MAIN_RECORD
    main = execution_from_record({EXECUTION_CONTEXT_KEY: json.loads(_MAIN_RECORD)})
    assert json.dumps(main.to_record()) == _MAIN_RECORD
    # An on run's record keeps its three keys as stored, and gains none.
    on = execution_from_record({EXECUTION_CONTEXT_KEY: _on_written()})
    assert on.to_record() == _on_written()


def test_off_nothing_writes_a_vouch_main_would_not(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    dv.record_durable_vouch("chat-x", _plain().to_record())
    assert dv.durable_vouch_path("chat-x").read_text(encoding="utf-8") == _MAIN_VOUCH_FILE


def test_off_a_withdrawal_removes_what_an_on_run_wrote(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    off_form = json.loads(_MAIN_RECORD)
    dv.record_durable_vouch("chat-y", _on_written())
    dv.forget_durable_vouch("chat-y", only_if=off_form)
    assert not dv.durable_vouch_path("chat-y").exists()
    # A vouch that differs in any other field is left standing, as on main.
    dv.record_durable_vouch("chat-z", {**_on_written(), "template_id": "other"})
    dv.forget_durable_vouch("chat-z", only_if=off_form)
    assert dv.durable_vouch_path("chat-z").exists()


def _reads_of_a_plain_withdrawal(monkeypatch) -> int:
    dv.record_durable_vouch("chat-w", _plain().to_record())
    reads: list[str] = []
    real = dv.read_durable_vouch
    monkeypatch.setattr(dv, "read_durable_vouch", lambda key: reads.append(key) or real(key))
    dv.forget_durable_vouch("chat-w")
    assert not dv.durable_vouch_path("chat-w").exists()
    return len(reads)


def test_off_a_plain_withdrawal_reads_no_vouch(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert _reads_of_a_plain_withdrawal(monkeypatch) == 0


def test_on_a_plain_withdrawal_reads_no_vouch(monkeypatch, runtime_fabric_on):
    """It compares nothing, and its caller can be on the event loop."""
    assert _reads_of_a_plain_withdrawal(monkeypatch) == 0
