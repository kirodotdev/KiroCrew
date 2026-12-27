"""The lesson-trigger check on a chat permission request: which store, which rungs."""

from __future__ import annotations

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _set_stream,
)

from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.hooks import ToolHookResult
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent


def _shell_event() -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="git status",
        tool_kind="execute",
        request_id="req-1",
        tool_input='{"command": "git status"}',
        tool_name="shell",
    )


@pytest.mark.asyncio
async def test_a_hook_auto_approve_goes_on_when_a_lesson_matches(tmp_path, monkeypatch) -> None:
    from kiro_crew import lesson_triggers_runtime as ltr

    monkeypatch.setattr(ltr, "configured_mode", lambda: ltr.MODE_ENFORCE)
    monkeypatch.setattr(
        ltr,
        "check_call",
        lambda store, names, tool_input, *, session_key: ltr.Decision(
            mode=ltr.MODE_ENFORCE, notice="[Learned corrections] keep stderr apart"
        ),
    )
    state, client = _make_state(
        tmp_path, context_builder=_context_builder(ToolHookResult.auto_approve())
    )
    slot = _make_slot()
    _set_stream(client, [_shell_event(), _complete_event()])
    with _patch_stats():
        await _run_chat(state, slot, "hello")
    client.approve_tool.assert_called_once_with("req-1")
    client.reject_tool.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("can_steer, sent", [(False, False), (True, False), (True, True)])
async def test_a_lesson_is_marked_shown_only_once_its_notice_is_delivered(
    monkeypatch, can_steer, sent
) -> None:
    from types import SimpleNamespace

    from kiro_crew import lesson_triggers as lt
    from kiro_crew import lesson_triggers_runtime as ltr
    from kiro_crew.dashboard import chat_runner as gate

    rule = "Keep stderr in its own file"
    lessons = [("k1", rule, {"trigger": {"tool": "shell", "command": "2>&1"}})]
    monkeypatch.setattr(ltr, "configured_mode", lambda: ltr.MODE_ENFORCE)
    monkeypatch.setattr(ltr, "triggered_lessons", lambda store: lessons)
    monkeypatch.setattr(ltr, "record", lambda store, decision: None)
    monkeypatch.setattr(gate, "_session_lesson_store", lambda state, key: ("", object()))
    lt.WARN_LEDGER.clear()
    steered: list[str] = []

    async def _steer(text, origin=None):
        steered.append(text)
        return sent

    client = SimpleNamespace(supports_refusal_steer=can_steer, steer=_steer)
    turn = SimpleNamespace(session_key="s1", slot=SimpleNamespace(), state=None, client=client)
    event = SimpleNamespace(
        title="make",
        tool_name="shell",
        mcp_server_name="",
        harness_tool_id="",
        raw_tool_params=None,
        tool_input='{"command": "make 2>&1"}',
    )
    await gate._lesson_triggers_advise(turn, event)
    assert bool(steered) == can_steer
    assert lt.WARN_LEDGER.first("s1", "k1") is not sent


@pytest.mark.asyncio
async def test_a_hook_auto_approve_goes_on_when_no_lesson_matches(tmp_path, monkeypatch) -> None:
    from kiro_crew import lesson_triggers_runtime as ltr

    monkeypatch.setattr(ltr, "configured_mode", lambda: ltr.MODE_ENFORCE)
    monkeypatch.setattr(
        ltr,
        "check_call",
        lambda store, names, tool_input, *, session_key: ltr.Decision(mode=ltr.MODE_ENFORCE),
    )
    state, client = _make_state(
        tmp_path, context_builder=_context_builder(ToolHookResult.auto_approve())
    )
    slot = _make_slot()
    _set_stream(client, [_shell_event(), _complete_event()])
    with _patch_stats():
        await _run_chat(state, slot, "hello")
    client.approve_tool.assert_called_once_with("req-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("withheld_by", ["session", "config", "custom_agent", "others_read_it"])
async def test_a_session_that_withholds_lessons_gets_no_trigger_notice(
    monkeypatch, withheld_by
) -> None:
    from types import SimpleNamespace

    from kiro_crew import context
    from kiro_crew import lesson_triggers_runtime as ltr
    from kiro_crew.context_assembly.inclusion import CONTEXT_GROUP_LESSONS
    from kiro_crew.dashboard import chat_runner as gate

    monkeypatch.setattr(ltr, "configured_mode", lambda: ltr.MODE_ENFORCE)
    checked: list = []
    monkeypatch.setattr(ltr, "check_call", lambda *a, **k: checked.append(a) or ltr.Decision())
    monkeypatch.setattr(gate, "_session_lesson_store", lambda state, key: ("", object()))
    slot = SimpleNamespace()
    if withheld_by == "session":
        slot.context_withheld = frozenset({CONTEXT_GROUP_LESSONS})
    elif withheld_by == "custom_agent":
        slot.agent = "my-reviewer"
    elif withheld_by == "config":
        monkeypatch.setattr(
            context,
            "_config_scoped_groups",
            lambda groups, cfg=None: frozenset(groups) - {CONTEXT_GROUP_LESSONS},
        )
    turn = SimpleNamespace(session_key="s1", slot=slot, state=None, client=SimpleNamespace())
    turn._shared_session = withheld_by == "others_read_it"
    event = SimpleNamespace(
        title="make",
        tool_name="shell",
        mcp_server_name="",
        harness_tool_id="",
        raw_tool_params=None,
        tool_input='{"command": "make 2>&1"}',
    )
    await gate._lesson_triggers_advise(turn, event)
    assert checked == []


def test_a_session_on_a_replacing_provider_reads_no_crew_lessons(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import pre_tool_gate as gate
    from kiro_crew.dashboard.handlers import _shared
    from kiro_crew.memory_provider import chokepoints

    monkeypatch.setattr(_shared, "_session_memory_store", lambda state, key: "")
    monkeypatch.setattr(chokepoints, "session_route", lambda s, k: SimpleNamespace(replaces=True))
    assert gate._session_lesson_store(object(), "s") == ("", None)


def test_a_session_bound_to_a_named_store_reads_that_store(monkeypatch) -> None:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.chat_turn import pre_tool_gate as gate
    from kiro_crew.dashboard.handlers import _shared

    class Mem:
        def __init__(self, name):
            self.vector_store = name

    from types import SimpleNamespace

    from kiro_crew.memory_provider import chokepoints

    monkeypatch.setattr(chokepoints, "session_route", lambda s, k: SimpleNamespace(replaces=False))
    monkeypatch.setattr(_shared, "_session_memory_store", lambda state, key: "crew-a")
    monkeypatch.setattr(_shared, "_get_memory", lambda state: Mem("global"))
    monkeypatch.setattr(
        ContextBuilder,
        "get_memory_for",
        staticmethod(lambda memory_store=None: Mem(memory_store)),
    )
    assert gate._session_lesson_store(object(), "s") == ("crew-a", "crew-a")
    monkeypatch.setattr(_shared, "_session_memory_store", lambda state, key: "")
    assert gate._session_lesson_store(object(), "s") == ("", "global")
