"""The MCP generation mark beside a session's execution record, across a rollback.

An on run writes ``mcp_selection``, ``mcp_granted`` and ``mcp_bare`` into the payload.
Main's writers rewrite that payload from main's ``to_record``, which has none of them,
and merge it into the record (a chat's metadata line, a sub-agent run's
``state.json``), so after a rollback to main a rewrite drops the fields and back on the
session reads as no selection: every server, main's answer. Main rewrites a sub-agent
run's payload on its first continue, and a chat's only where it publishes its execution
again (an agent or member switch, a privacy tightening), not on a person's ordinary
turn. The mark (``execution_context_fabric.MCP_MARK_KEY``) sits beside the payload, so
main's merge keeps it: the first read on logs the loss once, and the answer stays
main's. Off, nothing writes or reads the mark.

The main writer here is the off merge, which ``rf_switch_guards.py off-projection``
pins equal to main's ``metadata_record_for_update``, fed main's record bytes.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew import execution_context_fabric as ecf
from kiro_crew import worker_mcp_selection
from kiro_crew.execution_context import (
    EXECUTION_CONTEXT_KEY,
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    read_session_execution,
)
from kiro_crew.history import ConversationLog

KEY = "dashboard:worker-1"
#: MAIN_BASE value: ExecutionContext(None, MemoryStoreRef("default"), "template",
#: "kirocrew-worker").to_record(), what main's writers put in the payload
_MAIN_PAYLOAD = {
    "member_id": None,
    "store": {"store_id": "default", "member_id": None},
    "selection_kind": "template",
    "template_id": "kirocrew-worker",
    "memory_mode": "persistent",
    "app": "",
    "selection_name": "",
    "selection_revision": "",
}
_LOST = "lost the MCP selection a Runtime Fabric run wrote"


def _plain() -> ExecutionContext:
    return ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")


def _narrowed() -> ExecutionContext:
    return ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew-worker", mcp_selection=()
    )


def _line(key: str = KEY) -> dict:
    return ConversationLog().get_metadata(key)


def _main_rewrites(monkeypatch, key: str = KEY) -> None:
    """A rewrite on main (an agent switch, say): its writer merges main's payload in."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    ConversationLog().update_metadata(key, {EXECUTION_CONTEXT_KEY: dict(_MAIN_PAYLOAD)})
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")


def _lost_lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == ecf.__name__ and _LOST in r.getMessage()]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setattr(ecf, "_LOST_LOGGED", set())


def test_an_on_write_marks_a_payload_that_carries_the_fields(on):
    bind_session_execution(KEY, _narrowed())
    line = _line()
    assert line[EXECUTION_CONTEXT_KEY]["mcp_selection"] == []
    assert line[ecf.MCP_MARK_KEY] == ecf.MCP_FIELDS_GENERATION


def test_main_keeps_the_mark_and_the_return_logs_the_loss_once(on, monkeypatch, caplog):
    bind_session_execution(KEY, _narrowed())
    _main_rewrites(monkeypatch)
    line = _line()
    assert "mcp_selection" not in line[EXECUTION_CONTEXT_KEY]
    assert line[ecf.MCP_MARK_KEY] == ecf.MCP_FIELDS_GENERATION

    caplog.set_level(logging.WARNING, logger=ecf.__name__)
    execution = read_session_execution(KEY)
    # Main's answer: no selection, every server; nothing narrowed or refused.
    assert worker_mcp_selection.selection_of(execution) is None
    assert [r.levelno for r in _lost_lines(caplog)] == [logging.WARNING]
    assert KEY in _lost_lines(caplog)[0].getMessage()
    read_session_execution(KEY)
    assert len(_lost_lines(caplog)) == 1


def test_the_next_on_write_of_a_payload_without_the_fields_drops_the_mark(on, monkeypatch):
    bind_session_execution(KEY, _narrowed())
    _main_rewrites(monkeypatch)
    bind_session_execution(KEY, _plain(), replace_existing=True)
    assert ecf.MCP_MARK_KEY not in _line()


def test_an_on_write_that_drops_the_fields_drops_the_mark_and_logs_nothing(on, caplog, monkeypatch):
    bind_session_execution(KEY, _narrowed())
    bind_session_execution(KEY, _plain(), replace_existing=True)
    assert ecf.MCP_MARK_KEY not in _line()
    caplog.set_level(logging.WARNING, logger=ecf.__name__)
    read_session_execution(KEY)
    assert _lost_lines(caplog) == []


def test_a_write_that_names_no_payload_keeps_the_mark(on, monkeypatch):
    bind_session_execution(KEY, _narrowed())
    _main_rewrites(monkeypatch)
    ConversationLog().update_metadata(KEY, {"title": "renamed"})
    assert _line()[ecf.MCP_MARK_KEY] == ecf.MCP_FIELDS_GENERATION


def test_off_nothing_writes_or_reads_the_mark(monkeypatch, caplog):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(ecf, "_LOST_LOGGED", set())
    bind_session_execution(KEY, _narrowed())
    assert ecf.MCP_MARK_KEY not in _line()
    # An on run's mark with main's payload under it: off, read as main reads it.
    ConversationLog().update_metadata(
        KEY, {EXECUTION_CONTEXT_KEY: dict(_MAIN_PAYLOAD), ecf.MCP_MARK_KEY: 1}
    )
    caplog.set_level(logging.WARNING, logger=ecf.__name__)
    read_session_execution(KEY)
    assert _lost_lines(caplog) == []
    assert _line()[ecf.MCP_MARK_KEY] == 1


def test_a_sub_agent_run_keeps_the_mark_through_mains_rewrite(on, monkeypatch, caplog):
    from kiro_crew import subagent_persistence as sp

    sp.create_agent_folder(
        "r5mark", task="t", agent="kirocrew-worker", execution_context=_narrowed()
    )
    state_path = sp._agent_dir("r5mark") / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state[ecf.MCP_MARK_KEY] == ecf.MCP_FIELDS_GENERATION

    # Main's ``update_execution_context``: ``state.update(execution_context=...)``.
    state.update(execution_context=dict(_MAIN_PAYLOAD))
    state_path.write_text(json.dumps(state), encoding="utf-8")
    caplog.set_level(logging.WARNING, logger=ecf.__name__)
    execution = sp.read_run_execution("r5mark")
    assert worker_mcp_selection.selection_of(execution) is None
    assert [r.getMessage() for r in _lost_lines(caplog)] == [
        r.getMessage() for r in _lost_lines(caplog) if "subagent:r5mark" in r.getMessage()
    ]
    assert len(_lost_lines(caplog)) == 1

    sp.update_execution_context("r5mark", _plain())
    assert ecf.MCP_MARK_KEY not in json.loads(state_path.read_text(encoding="utf-8"))


def test_a_tightened_sub_agent_run_drops_the_mark_on_its_durable_file(on, caplog):
    """A persisted run tightened to a non-persistent mode keeps its ``state.json`` as well as
    its live record. An on write that drops the fields drops the mark from both, or a read
    from disk after a restart would log a loss no writer without the fabric caused."""
    from kiro_crew import subagent_persistence as sp
    from kiro_crew import subagent_persistence_state as sps

    sp.create_agent_folder(
        "r5tight", task="t", agent="kirocrew-worker", execution_context=_narrowed()
    )
    state_path = sp._agent_dir("r5tight") / "state.json"
    assert json.loads(state_path.read_text(encoding="utf-8"))[ecf.MCP_MARK_KEY] == 1

    sp.update_execution_context("r5tight", _plain().with_mode("temporary"))
    durable = json.loads(state_path.read_text(encoding="utf-8"))
    assert durable["memory_mode"] == "temporary"
    assert "mcp_selection" not in durable[EXECUTION_CONTEXT_KEY]
    assert ecf.MCP_MARK_KEY not in durable
    assert ecf.MCP_MARK_KEY not in sp.read_state("r5tight")  # the live record

    sps._LIVE_RUN_STATES.pop(sps._live_run_key("r5tight"))  # a restart: read from disk
    caplog.set_level(logging.WARNING, logger=ecf.__name__)
    execution = sp.read_run_execution("r5tight")
    assert execution.memory_mode == "temporary"
    assert _lost_lines(caplog) == []


def test_the_logged_sessions_are_bounded_and_reset_per_test(on, monkeypatch, caplog):
    import conftest_resets_memos

    monkeypatch.setattr(ecf, "_MAX_LOST_LOGGED", 2)
    caplog.set_level(logging.WARNING, logger=ecf.__name__)
    for n in range(4):
        ecf.note_lost_mcp_fields(f"dashboard:chat-{n}", {ecf.MCP_MARK_KEY: 1})
    assert len(ecf._LOST_LOGGED) == len(_lost_lines(caplog)) == 2
    conftest_resets_memos._to_import_state()
    assert not ecf._LOST_LOGGED
