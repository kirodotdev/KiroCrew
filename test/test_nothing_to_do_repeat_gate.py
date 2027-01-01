"""A repeated quiet end stops its parent prompt. The stream still owes its final usage."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from test_nothing_to_do_directive import (  # noqa: F401 - re-exported helpers
    _core_call,
    _drive_turn,
    _kas_call,
    _parked_kas_stream,
    _result,
    _stub_state,
)

from kiro_crew import session_directive
from kiro_crew.acp.tool_call_facts import ToolCallFacts
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_ELICITATION_REQUEST,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    EVENT_TEXT_CHUNK,
    EVENT_TODO_UPDATE,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_FACTS,
    EVENT_TOOL_CALL_UPDATE,
    STOP_REASON_CANCEL_UNACKED,
    AcpEvent,
)
from kiro_crew.dashboard.chat_turn import tool_rows, turn_spec_hooks

pytestmark = pytest.mark.xdist_group("nothing_to_do_directive")


def _repeat_quiet_end_events(
    n_repeats: int = 1, *, tail: list[AcpEvent] | None = None
) -> list[AcpEvent]:
    """A quiet end applied, then *n_repeats* further ``nothing_to_do`` calls with
    the same input, as the field loop made them, then any *tail* events and the
    backend's own completion."""
    marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")
    events = [_core_call("nothing_to_do", "tc-quiet"), _result(marker, "tc-quiet")]
    for i in range(n_repeats):
        call = _core_call("nothing_to_do", f"tc-repeat-{i}")
        call.tool_input = '{"note": "无新请求"}'
        events += [call, _result(marker, f"tc-repeat-{i}")]
    events += list(tail or [])
    events.append(AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"))
    return events


def _tool_rows(slot, *, tcid: str | None = None) -> list[dict]:
    rows = [m for m in slot.messages if m.get("role") == "tool"]
    if tcid is not None:
        rows = [m for m in rows if (m.get("meta") or {}).get("tool_call_id") == tcid]
    return rows


class TestARepeatedQuietEndEndsTheTurn:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("n_repeats", [1, 3])
    async def test_the_first_repeat_ends_the_turn_and_is_not_run(
        self, tmp_path, monkeypatch, caplog, n_repeats
    ):
        from kiro_crew.dashboard.state import is_turn_interrupted

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot(f"repeat-quiet-end-{n_repeats}")
        slot._titled = True
        clients: list = []
        tail = [
            # Events the backend would go on to send: the drain must not dispatch them.
            AcpEvent(kind=EVENT_STEER_CONSUMED, text="late steer"),
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="late text"),
            _core_call("read", "tc-after"),
            _result("file body", "tc-after"),
        ]
        events = _repeat_quiet_end_events(n_repeats, tail=tail)
        with caplog.at_level("WARNING", logger="kiro_crew.dashboard.chat_runner"):
            queue_calls = await _drive_turn(state, slot, events, monkeypatch, clients=clients)
        clients[0].cancel.assert_awaited_once_with(recovery=True)
        assert not any("late " in m["content"] for m in slot.messages)
        assert queue_calls == [], "the repeated quiet end queued a recovery turn"
        assert slot._empty_response_retries == 0
        assert slot._last_stop_reason == "end_turn"
        rows = _tool_rows(slot)
        assert [m["meta"]["tool_call_id"] for m in rows] == ["tc-quiet"], rows
        assert rows[0]["meta"].get("ends_turn") is True
        assert _tool_rows(slot, tcid="tc-after") == []
        # The applied quiet end row is the turn's last: it reads as finished,
        # not interrupted, so the composer offers no Resume.
        assert is_turn_interrupted(slot.messages) is False
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.dashboard.chat_runner"
            and "called again after the quiet end" in r.getMessage()
        ]
        assert len(warnings) == 1
        assert "nothing_to_do" in warnings[0]
        # The gate's own line replaces the generic contract-violation count.
        assert not any("Turn-end contract violation" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_drain_saves_the_response_usage_and_reports_a_quiet_end(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard import chat_runner, crew_api_chat_stream
        from kiro_crew.dashboard.state import is_turn_interrupted
        from kiro_crew.llm_helpers import TurnUsage
        from kiro_crew.monitoring.models import MonitorActionDisposition

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("repeat-quiet-end-billing")
        slot._titled = True
        spent = TurnUsage(credits=1.25, input_tokens=300, output_tokens=20)
        saved = AsyncMock()
        monkeypatch.setattr(chat_runner, "persist_token_record_async", saved)
        monitor = MagicMock(authorize=AsyncMock(return_value=True), complete=AsyncMock())
        clients: list = []
        stop_word = MagicMock()
        monkeypatch.setattr(crew_api_chat_stream, "note_stop_reason", stop_word)
        terminal = AcpEvent(
            kind=EVENT_COMPLETE,
            stop_reason="cancelled",
            engine_stop_reason="canceled",
            usage=spent,
        )

        def stream():
            yield from _repeat_quiet_end_events()[:-1]
            clients[0].cancel.assert_awaited_once_with(recovery=True)
            yield terminal

        queued = await _drive_turn(
            state, slot, stream(), monkeypatch, clients=clients, monitor_completion=monitor
        )
        saved.assert_awaited_once()
        assert saved.await_args is not None
        assert saved.await_args.args[2] is terminal
        assert terminal.stop_reason == "cancelled"
        stop_word.assert_called_once_with(state, slot.key, "canceled")
        assert [
            call.args[1]["result"]
            for call in state.broadcast_ws.call_args_list
            if call.args[0] == "chat.turn.completed"
        ] == ["completed"]
        monitor.complete.assert_awaited_once_with(MonitorActionDisposition.SUCCESS, spent)
        assert slot._last_stop_reason == "end_turn"
        assert not is_turn_interrupted(slot.messages)
        assert not queued

    @pytest.mark.asyncio
    @pytest.mark.parametrize("unacked", [False, True])
    async def test_unanswered_cancel_uses_live_billing(self, tmp_path, monkeypatch, unacked):
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.llm_helpers import TurnUsage
        from kiro_crew.monitoring.models import MonitorActionDisposition

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("repeat-quiet-end-no-response")
        slot._titled = True
        spent = TurnUsage(credits=1.25, input_tokens=300, output_tokens=20)
        usage = MagicMock(return_value=spent)
        saved = AsyncMock()
        monkeypatch.setattr(chat_runner, "provider_last_turn_usage", usage)
        monkeypatch.setattr(chat_runner, "persist_token_record_async", saved)
        clients: list = []
        events = _repeat_quiet_end_events()[:-1]
        if unacked:
            events.append(AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCEL_UNACKED))
        monitor = MagicMock(authorize=AsyncMock(return_value=True), complete=AsyncMock())
        queued = await _drive_turn(
            state, slot, events, monkeypatch, clients=clients, monitor_completion=monitor
        )
        assert usage.call_args.args == (clients[0],)
        assert usage.call_args.kwargs["consume"] is False
        assert "since" in usage.call_args.kwargs
        saved.assert_awaited_once()
        assert saved.await_args is not None
        completion = saved.await_args.args[2]
        assert completion.usage == spent
        assert completion.stop_reason == "cancelled"
        assert completion.synthetic_completion
        monitor.complete.assert_awaited_once_with(MonitorActionDisposition.SUCCESS, spent)
        assert slot._last_stop_reason == "end_turn"
        assert not queued

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("keeps_history", "reason", "landed"),
        [
            (False, "cancelled", False),
            (True, "cancelled", True),
            (True, None, False),
            (False, "end_turn", True),
        ],
    )
    async def test_landing_and_prompt_debts_follow_cancel_retention(
        self, tmp_path, monkeypatch, keeps_history, reason, landed
    ):
        from dataclasses import replace

        from chat_merge_back_helpers import _queued_merge_context

        from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat_turn.prompt_assembly import _copy_landed

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("repeat-replay")
        slot._titled = True
        state.context_builder = MagicMock(conversation_log=None)
        state.context_builder.build_message.side_effect = lambda text, *a, **kw: (text, None)
        card = _queued_merge_context(1)
        card["noteTranscript"] = f"dashboard:{slot.key}"
        slot.append_pending_context(card)
        outcome = AsyncMock(wraps=chat_runner._turn_record_outcome)
        notify = MagicMock()
        monkeypatch.setattr(chat_runner, "_turn_record_outcome", outcome)
        monkeypatch.setattr(chat_runner, "_notify_autonudge_turn_end", notify)
        sessions = state.sessions
        sessions.provider_switch_replay_pending.return_value = True
        sessions.consume_replay_suppression.return_value = False
        sessions.commit_provider_switch_replay_sid.return_value = True
        clients: list = []

        def stream():
            clients[0].capabilities = replace(
                UNKNOWN_BACKEND_CAPABILITIES, keeps_history_on_cancel=keeps_history
            )
            yield from _repeat_quiet_end_events()[:-1]
            if reason:
                yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=reason)

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        clients[0].cancel.assert_awaited_once_with(recovery=True)
        sessions.mark_first_turn_history_owed.assert_called_once()
        assert sessions.commit_provider_switch_replay_sid.call_count == int(landed)
        assert sessions.mark_provider_switch_replay.call_count == int(not landed)
        assert sessions.consume_first_turn_history_owed.call_count == int(landed)
        sessions.note_provider_switch_replay_delivered.assert_not_called()
        assert outcome.await_args is not None
        turn = outcome.await_args.args[0]
        assert card["content"] in turn.full_message
        assert turn._stop_reason == (reason or "cancelled")
        assert turn._turn_landed is landed
        assert _copy_landed(turn) is landed
        assert sessions.record_success.call_count == int(landed)
        assert sessions.note_turn_landed.call_count == int(landed)
        assert notify.call_args.kwargs["nudge_turn"] is landed
        assert slot._pending_context == ([] if landed else [card])
        assert (card["noteId"] in state._consumed_merge_cards) is landed

    @pytest.mark.asyncio
    async def test_drain_answers_requests_and_finishes_an_announced_sibling(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.agent_sdk.elicitation import ELICITATION_CANCEL
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-sibling")
        slot._titled = True
        clients: list = []
        fire = AsyncMock(wraps=turn_spec_hooks._fire)
        monkeypatch.setattr(chat_runner, "_fire", fire)

        def stream():
            clients[0].answer_elicitation = AsyncMock()
            clients[0].reject_tool = AsyncMock()
            yield _core_call("read", "sibling")
            yield from _repeat_quiet_end_events()[:-1]
            yield AcpEvent(kind=EVENT_ELICITATION_REQUEST, request_id=0)
            yield AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="req", tool_call_id="sibling")
            yield AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="sibling", title="read file")
            yield _result("file body", "sibling")
            yield AcpEvent(
                kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="sibling", tool_purpose="inspect file"
            )
            yield _result("repeat output", "tc-repeat-0")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        clients[0].answer_elicitation.assert_awaited_once_with(
            0, ELICITATION_CANCEL, None, person=False
        )
        clients[0].reject_tool.assert_awaited_once_with("req")
        assert not _tool_rows(slot, tcid="tc-repeat-0")
        (row,) = _tool_rows(slot, tcid="sibling")
        assert "file body" in row["meta"]["output"]
        assert row["meta"]["purpose"] == "inspect file"
        posts = [
            call
            for call in fire.await_args_list
            if call.args[1] == chat_runner.HOOK_EVENT_POST_TOOL_USE
        ]
        assert len(posts) == 2
        assert posts[-1].kwargs["tool_name"] == "read file"
        assert posts[-1].kwargs["tool_response"]["output"] == "file body"
        assert posts[-1].args[0]._stop_hook_calls[-1][1]["tool_response"]["output"] == "file body"

    @pytest.mark.asyncio
    async def test_drain_marks_a_child_before_its_result(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-child")
        slot._titled = True
        stop = AsyncMock(wraps=chat_runner._turn_stop_hook)
        monkeypatch.setattr(chat_runner, "_turn_stop_hook", stop)
        events = [
            _core_call("read", "sibling"),
            *_repeat_quiet_end_events()[:-1],
            AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id="child", tool_call_id="sibling"),
            _result("child output", "sibling"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled"),
        ]
        await _drive_turn(state, slot, events, monkeypatch)
        (row,) = _tool_rows(slot, tcid="sibling")
        assert "child output" in row["meta"]["output"]
        assert stop.await_args is not None
        calls = stop.await_args.args[0]._stop_hook_calls
        assert [entry["tool_name"] for _, entry in calls] == ["nothing_to_do"]

    @pytest.mark.asyncio
    async def test_drain_finishes_a_kas_child_with_no_parent_call(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from kiro_crew.acp.types import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.capabilities import capabilities_for
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.mcp_gateway.apps import write_spool

        state = _stub_state(tmp_path)
        state.broadcast_ws_owners = MagicMock()
        slot = state.get_or_create_slot("quiet-kas-child")
        slot._titled = True
        clients: list = []
        fire = AsyncMock(wraps=turn_spec_hooks._fire)
        audit = MagicMock()
        monkeypatch.setattr(chat_runner, "_fire", fire)
        monkeypatch.setattr(chat_runner, "sel", lambda: audit)
        monkeypatch.setenv("KIROCREW_MCP_APPS_SPOOL", str(tmp_path / "apps"))
        spool = write_spool(
            {
                "server": "probe",
                "tool": "draw",
                "session_key": effective_session_key(slot),
                "html": "<p>chart</p>",
            }
        )

        def stream():
            clients[0].capabilities = capabilities_for(ACP_BACKEND_KAS)
            slot._acp_client = SimpleNamespace(
                _handle=SimpleNamespace(
                    kas_projected_agent="parent", kas_shipped_helper_parent="parent"
                )
            )
            yield AcpEvent(
                kind=EVENT_SUBAGENT_LIST,
                subagents=[
                    {
                        "sessionId": "child",
                        "target": "helper",
                        "prompt": "draw a chart",
                        "status": {"type": "running"},
                    }
                ],
            )
            yield from _repeat_quiet_end_events()[:-1]
            for tcid in ("tc-repeat-0", "child-call"):
                yield AcpEvent(
                    kind=EVENT_SUBAGENT_ACTIVITY,
                    sub_session_id="child",
                    tool_call_id=tcid,
                    title="@probe/draw",
                    hook_subject="@probe/draw",
                    tool_final=True,
                    tool_status="completed",
                    tool_output=f"[kirocrew-mcp-app:{spool}] chart",
                )
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        clients[0].cancel.assert_awaited_once_with(recovery=True)
        assert slot._last_stop_reason == "end_turn"
        assert not _tool_rows(slot, tcid="tc-repeat-0")
        assert [
            call.args[1]["tool_call_id"]
            for call in state.broadcast_ws.call_args_list
            if call.args[0] == "subagent_tool"
        ] == ["child-call"]
        assert [
            call.kwargs["tool_name"]
            for call in audit.log_tool_invocation.call_args_list
            if call.kwargs.get("metadata", {}).get("sub_agent")
        ] == ["@probe/draw"]
        posts = [
            call.kwargs["tool_name"]
            for call in fire.await_args_list
            if call.args[1] == chat_runner.HOOK_EVENT_POST_TOOL_USE
        ]
        assert posts == ["nothing_to_do", "@probe/draw"]
        (row,) = _tool_rows(slot, tcid="child-call")
        assert row["meta"]["sub_agent"] == "helper"
        assert row["meta"]["mcp_app"] is True

    @pytest.mark.asyncio
    async def test_drain_keeps_a_siblings_location(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import crew_api_chat_stream

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-location")
        slot._titled = True
        note = MagicMock(wraps=crew_api_chat_stream.note_tool_data)
        monkeypatch.setattr(crew_api_chat_stream, "note_tool_data", note)
        events = [
            _core_call("read", "sibling"),
            *_repeat_quiet_end_events()[:-1],
            AcpEvent(
                kind=EVENT_TOOL_CALL_FACTS,
                tool_call_id="sibling",
                tool_facts=ToolCallFacts(locations=(("a.py", 7),)),
            ),
            _result("body", "sibling"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled"),
        ]
        await _drive_turn(state, slot, events, monkeypatch)
        assert any(
            call.args[2] == "sibling"
            and call.args[3].get("locations") == [{"path": "a.py", "line": 7}]
            for call in note.call_args_list
        )

    @pytest.mark.asyncio
    async def test_drain_finishes_the_parent_checklist_without_a_call_id(
        self, tmp_path, monkeypatch
    ):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-checklist")
        slot._titled = True
        task = {"id": "one", "text": "Read file", "completed": False}
        events = [
            AcpEvent(kind=EVENT_TODO_UPDATE, todo={"tasks": [task]}),
            *_repeat_quiet_end_events()[:-1],
            AcpEvent(kind=EVENT_TODO_UPDATE, todo={"tasks": [{**task, "completed": True}]}),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled"),
        ]
        await _drive_turn(state, slot, events, monkeypatch)
        assert slot.todo_payload()["completed"] == 1

    @pytest.mark.asyncio
    async def test_sibling_hook_time_does_not_spend_the_cancel_budget(self, tmp_path, monkeypatch):
        import asyncio

        from kiro_crew.dashboard import chat_runner
        from kiro_crew.llm_helpers import TurnUsage

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-slow-hook")
        slot._titled = True
        loop = asyncio.get_running_loop()
        real_time = loop.time
        elapsed = 0.0
        saved = AsyncMock()
        monkeypatch.setattr(chat_runner, "persist_token_record_async", saved)
        terminal = AcpEvent(
            kind=EVENT_COMPLETE, stop_reason="cancelled", usage=TurnUsage(credits=1)
        )

        async def slow_hook(turn, kind, *args, **kwargs):
            nonlocal elapsed
            if kind == chat_runner.HOOK_EVENT_POST_TOOL_USE and kwargs.get("tool_name") == "read":
                elapsed = tool_rows._QUIET_CANCEL_DRAIN_SECS + 1
            return await turn_spec_hooks._fire(turn, kind, *args, **kwargs)

        monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)
        monkeypatch.setattr(chat_runner, "_fire", slow_hook)
        events = [
            _core_call("read", "sibling"),
            *_repeat_quiet_end_events()[:-1],
            _result("body", "sibling"),
            terminal,
        ]
        await _drive_turn(state, slot, events, monkeypatch)
        assert elapsed > tool_rows._QUIET_CANCEL_DRAIN_SECS
        saved.assert_awaited_once()
        assert saved.await_args is not None
        assert saved.await_args.args[2] is terminal

    @pytest.mark.asyncio
    @pytest.mark.parametrize("during_cancel", [True, False])
    async def test_sign_in_reaches_the_runner(self, tmp_path, monkeypatch, during_cancel):
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-sign-in")
        slot._titled = True
        clients: list = []
        auth = AsyncMock()
        monkeypatch.setattr(chat_runner, "_on_auth_required", auth)
        error = chat_runner.AcpAuthRequired("signed out")

        def stream():
            if during_cancel:
                clients[0].cancel.side_effect = error
            yield from _repeat_quiet_end_events()[:-1]
            if not during_cancel:
                raise error

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        auth.assert_awaited_once()
        assert auth.await_args is not None
        assert auth.await_args.args[1] is error

    @pytest.mark.asyncio
    @pytest.mark.parametrize("during_cancel", [True, False])
    async def test_process_death_reaches_the_runner(self, tmp_path, monkeypatch, during_cancel):
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-process-death")
        slot._titled = True
        clients: list = []
        died = AsyncMock()
        monkeypatch.setattr(chat_runner, "_on_process_died", died)
        error = chat_runner.AcpProcessDied("engine exited")

        def stream():
            if during_cancel:
                clients[0].cancel.side_effect = error
            yield from _repeat_quiet_end_events()[:-1]
            if not during_cancel:
                raise error

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        died.assert_awaited_once()
        assert died.await_args is not None
        turn, exc = died.await_args.args
        assert turn.slot is slot
        assert exc is error
        assert turn._quiet_repeat is False
        assert getattr(slot, "_quiet_repeat", False) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("phase", ["started", "agent", "ended"])
    async def test_a_live_workflow_keeps_the_parent_running(self, tmp_path, monkeypatch, phase):
        from types import SimpleNamespace

        from kiro_crew.acp import raw_sdk_tasks as tasks
        from kiro_crew.acp.raw_sdk_workflow_cards import WorkflowAgent
        from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-workflow")
        slot._titled = True
        clients: list = []
        sdk = tasks.RawSdkState()
        tasks._note_started(sdk, "wf", {"task_type": tasks.TASK_TYPE_WORKFLOW})
        run = sdk.tasks["wf"].workflow
        assert run is not None and not run.agents
        if phase == "agent":
            run.agents[0] = WorkflowAgent(card_id="active")
        elif phase == "ended":
            tasks._updated(sdk, "wf", {"patch": {"status": "completed"}})

        def stream():
            slot._acp_client = SimpleNamespace(backend=ACP_BACKEND_CLAUDE, _raw_sdk=sdk)
            yield from _repeat_quiet_end_events()

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        if phase == "ended":
            clients[0].cancel.assert_awaited_once_with(recovery=True)
            return
        clients[0].cancel.assert_not_awaited()
        assert _tool_rows(slot, tcid="tc-repeat-0")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("child", [False, True])
    @pytest.mark.parametrize("update", [False, True])
    async def test_large_note_still_waits_for_ownership(self, tmp_path, monkeypatch, child, update):
        import json

        from kiro_crew.constants import MAX_SHORT_STRING
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-large")
        slot._titled = True
        clients: list = []
        fire = AsyncMock(wraps=turn_spec_hooks._fire)
        monkeypatch.setattr(chat_runner, "_fire", fire)
        events = _repeat_quiet_end_events()
        call = events[2]
        if update:
            call = AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id=call.tool_call_id)
            events.insert(3, call)
        secret = "hidden-password"
        prefix = "patrol ".ljust(MAX_SHORT_STRING - len("postgres://admin:") - len(secret))
        note = (
            f"{prefix}postgres://admin:{secret}@db.internal/app "
            + "x" * tool_rows._MAX_HELD_QUIET_BYTES
        )
        call.raw_tool_params = {"note": note}
        call.tool_input = json.dumps(call.raw_tool_params)
        call.tool_facts = ToolCallFacts(raw_input=call.raw_tool_params)
        if child:
            events.insert(
                -2,
                AcpEvent(
                    kind=EVENT_SUBAGENT_ACTIVITY,
                    sub_session_id="child",
                    tool_call_id=call.tool_call_id,
                ),
            )
        await _drive_turn(state, slot, events, monkeypatch, clients=clients)
        assert clients[0].cancel.await_count == int(not child)
        assert bool(_tool_rows(slot, tcid=call.tool_call_id)) is child
        if child:
            (row,) = _tool_rows(slot, tcid=call.tool_call_id)
            preview = json.loads(row["meta"]["input"])
            assert preview["note"].startswith("patrol ") and preview["note"].endswith("…")
            assert len(preview["note"]) <= MAX_SHORT_STRING + 1
            assert secret not in preview["note"]
            if not update:
                posts = [
                    call
                    for call in fire.await_args_list
                    if call.args[1] == chat_runner.HOOK_EVENT_POST_TOOL_USE
                ]
                assert posts[-1].kwargs["tool_input"] == preview

    @pytest.mark.asyncio
    async def test_a_finished_unnamed_call_precedes_the_next_call(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-order")
        slot._titled = True
        stop = AsyncMock(wraps=chat_runner._turn_stop_hook)
        monkeypatch.setattr(chat_runner, "_turn_stop_hook", stop)
        events = _repeat_quiet_end_events(
            0,
            tail=[
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="first", title="Tool"),
                _result("first output", "first"),
                _core_call("read", "second"),
                _result("second output", "second"),
            ],
        )
        await _drive_turn(state, slot, events, monkeypatch)
        assert [row["meta"]["tool_call_id"] for row in _tool_rows(slot)] == [
            "tc-quiet",
            "first",
            "second",
        ]
        assert stop.await_args is not None
        calls = stop.await_args.args[0]._stop_hook_calls
        assert [entry["tool_response"]["output"] for _, entry in calls[-2:]] == [
            "first output",
            "second output",
        ]

    @pytest.mark.asyncio
    async def test_holds_release_on_call_frame_and_payload_overflow(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-bounds")
        slot._titled = True
        monkeypatch.setattr(chat_runner, "_MAX_HELD_QUIET_CALLS", 2)

        snapshots = []

        def snapshot():
            snapshots.append([row["meta"]["tool_call_id"] for row in _tool_rows(slot)])

        def stream():
            yield from _repeat_quiet_end_events(0)[:-1]
            for call in ("oldest", "updates", "large"):
                yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call, title="Tool")
            snapshot()
            for _ in range(tool_rows._MAX_HELD_QUIET_FRAMES):
                yield AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="updates", tool_input="{}")
            snapshot()
            large = "x" * tool_rows._MAX_HELD_QUIET_BYTES
            yield AcpEvent(
                kind=EVENT_TOOL_CALL_UPDATE,
                tool_call_id="large",
                raw_tool_params={"nested": [large]},
            )
            snapshot()
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="output", title="Tool")
            yield _result(large, "output")
            snapshot()
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        await _drive_turn(state, slot, stream(), monkeypatch)
        order = ["tc-quiet", "oldest", "updates", "large", "output"]
        assert snapshots == [order[:n] for n in range(2, len(order) + 1)]

    @pytest.mark.asyncio
    async def test_a_result_can_name_the_repeat_itself(self, tmp_path, monkeypatch):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-result-name")
        slot._titled = True
        clients: list = []
        result = _result("done", "late")
        result.wire_title = "mcp__kirocrew-core__nothing_to_do"
        events = _repeat_quiet_end_events(
            0, tail=[AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="late", title="Tool"), result]
        )
        await _drive_turn(state, slot, events, monkeypatch, clients=clients)
        clients[0].cancel.assert_awaited_once_with(recovery=True)
        assert not _tool_rows(slot, tcid="late")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", ["nothing_to_do", "read"])
    @pytest.mark.parametrize("result_first", [False, True])
    async def test_update_names_a_generic_call(self, tmp_path, monkeypatch, tool, result_first):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-end-refinement")
        slot._titled = True
        clients: list = []
        call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="late", title="Tool")
        update = AcpEvent(
            kind=EVENT_TOOL_CALL_UPDATE,
            tool_call_id="late",
            title=tool,
            claude_mcp_tool_name=f"mcp__kirocrew-core__{tool}",
        )

        def stream():
            yield from _repeat_quiet_end_events(0)[:-1]
            yield call
            assert not _tool_rows(slot, tcid="late")
            if result_first:
                yield _result("done", "late")
            yield update
            if tool == "read":
                assert _tool_rows(slot, tcid="late")
            if not result_first:
                yield _result("done", "late")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        if tool == "read":
            clients[0].cancel.assert_not_awaited()
            assert len(_tool_rows(slot, tcid="late")) == 1
        else:
            clients[0].cancel.assert_awaited_once_with(recovery=True)
            assert not _tool_rows(slot, tcid="late")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ending", ["complete", "exhausted", "error", "cancelled"])
    async def test_unnamed_result_is_released_when_no_refinement_follows(
        self, tmp_path, monkeypatch, ending
    ):
        import asyncio

        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-end-unnamed")
        slot._titled = True
        clients: list = []
        events = _repeat_quiet_end_events(
            0,
            tail=[
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="unknown", title="Tool"),
                _result("ordinary output", "unknown"),
            ],
        )

        def stream():
            yield from events[:-1]
            if ending == "complete":
                yield events[-1]
            elif ending == "error":
                raise chat_runner.AcpError("stream failed")
            elif ending == "cancelled":
                raise asyncio.CancelledError

        await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
        clients[0].cancel.assert_not_awaited()
        (row,) = _tool_rows(slot, tcid="unknown")
        assert "ordinary output" in row["meta"]["output"]

    @pytest.mark.asyncio
    async def test_an_ordinary_tool_call_after_the_quiet_end_is_still_run(
        self, tmp_path, monkeypatch
    ):
        """Counterfactual: the gate is for a repeated terminal directive only.
        Any other call after the quiet end runs and is rowed as before."""
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-end-then-read")
        slot._titled = True
        clients: list = []
        events = _repeat_quiet_end_events(
            0, tail=[_core_call("read", "tc-read"), _result("file body", "tc-read")]
        )
        await _drive_turn(state, slot, events, monkeypatch, clients=clients)
        assert clients[0].cancel.await_count == 0
        assert _tool_rows(slot, tcid="tc-read"), "the ordinary call after the quiet end was skipped"

    @pytest.mark.asyncio
    async def test_a_consumed_person_steer_keeps_a_repeated_quiet_end_running(
        self, tmp_path, monkeypatch
    ):
        """A person stepped in: the turn owes them a reply, so the quiet end no
        longer describes it and the repeat is not a gate."""
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-end-steered-repeat")
        slot._titled = True
        steer = "are you still there?"
        admit = object()
        consumed = AcpEvent(kind=EVENT_STEER_CONSUMED, text=steer)
        events = [admit, consumed, *_repeat_quiet_end_events(1)]

        def _stream():
            for ev in events:
                if ev is admit:
                    slot._pending_steers.append(steer)
                    continue
                yield ev

        clients: list = []
        await _drive_turn(state, slot, _stream(), monkeypatch, clients=clients)
        assert clients[0].cancel.await_count == 0
        assert _tool_rows(slot, tcid="tc-repeat-0"), "the steer's turn was ended by the gate"

    @pytest.mark.asyncio
    async def test_a_pending_person_steer_keeps_a_repeated_quiet_end_running(
        self, tmp_path, monkeypatch
    ):
        """A person's steer is pending, not yet consumed: the reply it is owed
        must not be cut off by the gate."""
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-end-pending-steer-repeat")
        slot._titled = True
        steer = "wait, one more thing"
        admit = object()
        events: list = _repeat_quiet_end_events(1)
        events.insert(3, admit)  # A person steps in while the announcement is held.

        def _stream():
            for ev in events:
                if ev is admit:
                    slot._pending_steers.append(steer)
                    continue
                yield ev

        clients: list = []
        await _drive_turn(state, slot, _stream(), monkeypatch, clients=clients)
        assert clients[0].cancel.await_count == 0
        assert _tool_rows(
            slot, tcid="tc-repeat-0"
        ), "the pending steer's turn was ended by the gate"

    @pytest.mark.asyncio
    async def test_a_refused_quiet_end_on_a_person_s_turn_is_not_gated(self, tmp_path, monkeypatch):
        """The applier refused the quiet end because a person opened the turn,
        so nothing applied and there is nothing to repeat."""
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("refused-quiet-end-repeat")
        slot._titled = True
        clients: list = []
        await _drive_turn(
            state,
            slot,
            _repeat_quiet_end_events(1),
            monkeypatch,
            self_wake=False,
            clients=clients,
        )
        assert clients[0].cancel.await_count == 0
        assert _tool_rows(slot, tcid="tc-repeat-0"), "a refused quiet end was gated as applied"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("late", [False, True])
    async def test_a_native_child_s_repeated_directive_does_not_end_the_parent_turn(
        self, tmp_path, monkeypatch, late
    ):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("child-repeat-quiet-end")
        slot._titled = True
        child_call = AcpEvent(
            kind=EVENT_SUBAGENT_ACTIVITY,
            sub_session_id="child-1",
            tool_call_id="tc-repeat-0",
        )
        marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")
        events = [
            _core_call("nothing_to_do", "tc-quiet"),
            _result(marker, "tc-quiet"),
            child_call,
            _core_call("nothing_to_do", "tc-repeat-0"),
            _result(marker, "tc-repeat-0"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]
        if late:
            events[2], events[3] = events[3], events[2]
            events.insert(
                3,
                AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="tc-repeat-0", tool_input="{}"),
            )
        clients: list = []
        await _drive_turn(state, slot, events, monkeypatch, clients=clients)
        assert clients[0].cancel.await_count == 0
        assert _tool_rows(slot, tcid="tc-repeat-0"), "a child's call ended the parent's turn"

    @pytest.mark.asyncio
    async def test_a_queued_person_message_is_kept_for_the_next_turn(self, tmp_path, monkeypatch):
        """A message queued while the turn ran is handed to the next turn, not
        dropped by the gate's early end."""
        from kiro_crew.dashboard import chat_runner

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("repeat-quiet-end-queued")
        slot._titled = True
        slot.queue_insert(0, "follow up", kind="user")
        await _drive_turn(state, slot, _repeat_quiet_end_events(2), monkeypatch)
        assert slot._queue, "the queued message was dropped"
        handoff = chat_runner._start_next_queued_turn
        assert isinstance(handoff, AsyncMock)
        handoff.assert_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["name", "update", "facts", "missing"])
    async def test_cleanup_only_claims_the_repeat_after_the_drain(
        self, tmp_path, monkeypatch, source
    ):
        from kiro_crew.dashboard import directive_queue
        from kiro_crew.dashboard.chat_utils import effective_session_key

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("quiet-park")
        slot._titled = True
        key = effective_session_key(slot)
        sibling = session_directive.call_input_digest("monitor_stop", {})
        args = {"note": "nothing new"}

        def stream():
            yield from _repeat_quiet_end_events(0)[:-1]
            directive_queue.publish(key, "monitor_stop", {}, sibling)
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="late", title="Tool")
            yield AcpEvent(
                kind=EVENT_TOOL_CALL_UPDATE,
                tool_call_id="late",
                wire_title="mcp__kirocrew-core__nothing_to_do",
                raw_tool_params=args if source == "name" else None,
            )
            if source != "missing":
                directive_queue.publish(
                    key,
                    "nothing_to_do",
                    args,
                    session_directive.call_input_digest("nothing_to_do", args),
                )
            if source == "update":
                yield AcpEvent(
                    kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="late", raw_tool_params=args
                )
            elif source == "facts":
                yield AcpEvent(
                    kind=EVENT_TOOL_CALL_FACTS,
                    tool_call_id="late",
                    tool_facts=ToolCallFacts(raw_input=args),
                )
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")

        try:
            await _drive_turn(state, slot, stream(), monkeypatch)
            assert not _tool_rows(slot, tcid="late")
            assert directive_queue.unclaimed_digest_markers(key, not_before=0) == (
                f"monitor_stop:{sibling[:12]}",
            )
        finally:
            directive_queue.discard(key)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_digest", [True, False])
    async def test_a_kas_repeat_is_gated_by_its_wire_title(
        self, tmp_path, monkeypatch, with_digest
    ):
        """KAS names no tool: the applied quiet end came through the parked
        record, and the repeat is recognised by the wrapper's wire title."""
        from kiro_crew.dashboard import directive_queue
        from kiro_crew.dashboard.chat_turn.directives import UNCLAIMED_DIRECTIVE_NOTICE
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.dashboard.state import is_turn_interrupted

        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("kas-repeat-quiet-end")
        slot._titled = True
        clients: list = []
        events = [
            _kas_call("nothing_to_do", "tc-quiet"),
            _result("Quiet end requested for this turn.", "tc-quiet"),
            _kas_call("nothing_to_do", "tc-repeat-0"),
            _result("Quiet end requested for this turn.", "tc-repeat-0"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]
        if not with_digest:
            events[2].raw_tool_params = None

        def stream():
            yield from _parked_kas_stream(slot, "nothing_to_do", events[:2])
            yield from _parked_kas_stream(slot, "nothing_to_do", events[2:])

        key = effective_session_key(slot)
        try:
            await _drive_turn(state, slot, stream(), monkeypatch, clients=clients)
            assert all(m["content"] != UNCLAIMED_DIRECTIVE_NOTICE for m in slot.messages)
            assert not directive_queue.unclaimed_digest_markers(key, not_before=0)
        finally:
            directive_queue.discard(key)
        assert clients[0].cancel.await_count == 1
        rows = _tool_rows(slot)
        assert [m["meta"]["tool_call_id"] for m in rows] == ["tc-quiet"], rows
        assert rows[0]["meta"].get("ends_turn") is True
        assert is_turn_interrupted(slot.messages) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "shape",
        [
            {"wire_title": "mcp__kirocrew-core__nothing_to_do"},
            {"wire_title": "mcp__kirocrew_core__nothing_to_do"},
            {"wire_title": "kirocrew-core_nothing_to_do"},
            {"claude_mcp_tool_name": "mcp__kirocrew-core__nothing_to_do"},
        ],
        ids=["legacy-claude-title", "pi-title", "opencode-title", "claude-stamp"],
    )
    async def test_another_backend_s_wire_shape_is_gated(self, tmp_path, monkeypatch, shape):
        """Every backend spelling the directive selector knows is gated: the
        applied quiet end came through the parked record, and the repeat is
        resolved by the same selector."""
        from kiro_crew.dashboard import directive_queue
        from kiro_crew.dashboard.chat_utils import effective_session_key

        directive_queue.reset()
        try:
            state = _stub_state(tmp_path)
            slot = state.get_or_create_slot("wire-repeat-quiet-end")
            slot._titled = True
            args = {"note": "patrol: nothing new"}
            first = AcpEvent(
                kind=EVENT_TOOL_CALL,
                tool_call_id="tc-quiet",
                raw_tool_params=args,
                **shape,
            )
            repeat = AcpEvent(
                kind=EVENT_TOOL_CALL, tool_call_id="tc-repeat-0", raw_tool_params=args, **shape
            )
            events = [
                first,
                _result("Quiet end requested for this turn.", "tc-quiet"),
                repeat,
                _result("Quiet end requested for this turn.", "tc-repeat-0"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]

            def _stream():
                # Parked mid-turn, as the tool does, so the claim's turn bound admits it.
                directive_queue.publish(
                    effective_session_key(slot),
                    "nothing_to_do",
                    args,
                    session_directive.call_input_digest("nothing_to_do", args),
                )
                yield from events

            clients: list = []
            await _drive_turn(state, slot, _stream(), monkeypatch, clients=clients)
            assert clients[0].cancel.await_count == 1
            rows = _tool_rows(slot)
            assert [m["meta"]["tool_call_id"] for m in rows] == ["tc-quiet"], rows
            assert rows[0]["meta"].get("ends_turn") is True
        finally:
            directive_queue.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("active", [False, True])
async def test_automatic_cancel_reaches_the_shared_handle(monkeypatch, wrapped, active):
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
    from kiro_crew.providers.acp import AcpProvider

    handle = MagicMock(is_turn_active=active, has_unfinished_turn=False, cancel=AsyncMock())
    runtime = MagicMock(acp_backend=ACP_BACKEND_CLAUDE)
    runtime.is_alive.return_value = True
    runtime.session_prompt_unanswered.return_value = True
    session = AcpSessionProvider(handle, runtime)
    if wrapped:
        provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE)
        monkeypatch.setattr(provider, "_client", session)
        await provider.cancel(recovery=True)
    else:
        await session.cancel(recovery=True)
    handle.cancel.assert_awaited_once_with(grace_secs=0.0, recovery=True)


@pytest.mark.asyncio
async def test_cancel_body_type_error_does_not_retry_as_stop():
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_runner

    attempts = []

    def cancel(*, recovery=False):
        attempts.append(recovery)
        raise TypeError("cancel failed")

    with pytest.raises(TypeError, match="cancel failed"):
        cancel_repeat = getattr(chat_runner, "_cancel_quiet_repeat")
        await cancel_repeat(SimpleNamespace(client=SimpleNamespace(cancel=cancel)))
    assert attempts == [True]


@pytest.mark.asyncio
async def test_cancel_drain_deadline_and_legacy_provider(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.llm_helpers import TurnUsage

    cancelled = False

    async def cancel():
        nonlocal cancelled
        cancelled = True

    async def unanswered():
        await asyncio.Event().wait()
        yield AcpEvent(kind=EVENT_COMPLETE)

    turn = SimpleNamespace(
        client=SimpleNamespace(cancel=cancel),
        _event_stream=unanswered(),
        _turn_stats0=object(),
        slot=SimpleNamespace(key="deadline"),
    )
    monkeypatch.setattr(chat_runner, "_QUIET_CANCEL_DRAIN_SECS", 0)
    monkeypatch.setattr(
        chat_runner, "provider_last_turn_usage", MagicMock(return_value=TurnUsage())
    )
    drain = getattr(chat_runner, "_quiet_cancel_response")
    terminal = await drain(turn)
    assert cancelled
    assert terminal.synthetic_completion
    assert terminal.stop_reason == "cancelled"
