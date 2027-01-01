"""A tool result the ACP reader dropped as oversize is output that was dropped.

The reader routes a stand-in carrying a notice in its place
(``runtime_reader_loop._oversize_tool_result_stand_in``) and marks it
``output_dropped``, which the shared parser hands to the result it builds. The notice shows on the call's row, but it is no fact about the
result: hooks are told the output was cut, the crew log records no result digest or
size, and the repeat tracker does not compare it.
"""

from __future__ import annotations

import dataclasses

import pytest
from turn_harness import TurnScript, run_turn

from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.hook_output import bounded_hook_output
from kiro_crew.providers.acp_turns import _to_llm_event

_NOTICE = "This tool result was too large to show (frame 11.0 MB, limit 10 MB)."


_UPDATE = {
    "sessionUpdate": "tool_call_update",
    "toolCallId": "tc_1",
    "status": "completed",
    "content": [{"type": "content", "content": {"type": "text", "text": _NOTICE}}],
}


def _result(*, dropped: bool) -> AcpEvent:
    [event] = [
        e
        for e in parse_session_update(dict(_UPDATE), output_dropped=dropped)
        if e.kind == EVENT_TOOL_RESULT
    ]
    return event


def test_a_dropped_result_reaches_hooks_as_cut_output_with_no_measured_facts():
    event = _result(dropped=True)
    assert (event.tool_output, event.tool_final, event.tool_status) == (
        _NOTICE,
        True,
        "completed",
    )
    assert event.tool_output_dropped is True
    assert (event.hook_tool_output, event.hook_tool_output_cut) == ("", True)
    assert (event.tool_output_digest, event.tool_output_bytes) == ("", -1)
    assert bounded_hook_output(event.tool_output, event.tool_output_dropped)["truncated"] is True
    assert _to_llm_event(event).tool_output_dropped is True


def test_a_host_frame_with_the_same_text_is_an_ordinary_result():
    """The mark comes from the reader, never from the frame's text."""
    event = _result(dropped=False)
    assert event.tool_output_dropped is False
    assert event.hook_tool_output_cut is False
    assert bounded_hook_output(event.tool_output, event.tool_output_dropped)["truncated"] is False


def _three_calls(*, dropped: bool) -> list[AcpEvent]:
    events: list[AcpEvent] = []
    for n in range(3):
        call_id = f"t{n}"
        events.append(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id, title="cat build.log"))
        events.append(
            AcpEvent(
                kind=EVENT_TOOL_RESULT,
                tool_call_id=call_id,
                tool_output=_NOTICE,
                tool_output_dropped=dropped,
                tool_final=True,
                tool_status="completed",
            )
        )
    events.append(AcpEvent(kind=EVENT_TEXT_CHUNK, text="done"))
    events.append(AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN))
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("dropped", [True, False], ids=["dropped", "ordinary"])
async def test_a_dropped_result_records_no_result_facts_and_skips_the_repeat_tracker(
    monkeypatch, dropped
):
    from kiro_crew.dashboard import chat_runner

    fed: list[str] = []
    real = chat_runner.RepeatLoopTracker.note_result

    def _note_result(self, tool_call_id, **kwargs):
        fed.append(tool_call_id)
        return real(self, tool_call_id, **kwargs)

    monkeypatch.setattr(chat_runner.RepeatLoopTracker, "note_result", _note_result)
    record = await run_turn(TurnScript(events=_three_calls(dropped=dropped)))
    completed = record.crew("on_tool_completed")
    assert [c.kwargs["call_id"] for c in completed] == ["t0", "t1", "t2"]
    if dropped:
        assert [c.kwargs["result"] for c in completed] == ["", "", ""]
        assert fed == []
    else:
        assert [c.kwargs["result"] for c in completed] == [_NOTICE] * 3
        assert fed == ["t0", "t1", "t2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("twice", [False, True], ids=["once", "twice"])
async def test_a_dropped_result_keeps_the_output_its_call_already_streamed(monkeypatch, twice):
    """The live row, the saved row and the reloaded window keep the streamed text with
    the notice after it, and every hook is told the output was cut."""
    import turn_harness

    from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, HOOK_EVENT_STOP

    fired: list[tuple[str, dict]] = []

    async def _record(self, event, *args, **kwargs):
        fired.append((event, kwargs))
        return []

    monkeypatch.setattr(turn_harness._NoHooks, "fire", _record)
    streamed = "streamed line 1\nstreamed line 2"
    events = [
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="cat build.log"),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=streamed,
            tool_final=False,
            tool_status="in_progress",
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=_NOTICE,
            tool_output_dropped=True,
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="done"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    if twice:
        # The engine sends a call's terminal update twice; both are dropped.
        events.insert(3, dataclasses.replace(events[2]))
    record = await run_turn(TurnScript(events=events))
    expected = f"{streamed}\n\n{_NOTICE}"
    assert record.frames("tool_result")[-1].payload["output"] == expected
    assert [r["meta"]["output"] for r in record.rows("tool")] == [expected]
    assert [r["meta"]["output"] for r in record.window if r.get("role") == "tool"] == [expected]
    post = [kw for event, kw in fired if event == HOOK_EVENT_POST_TOOL_USE]
    assert post[-1]["tool_response"]["truncated"] is True
    [stop] = [kw for event, kw in fired if event == HOOK_EVENT_STOP]
    calls = [e for e in stop["turn_transcript"] if e["type"] == "tool"]
    assert calls and all(c["tool_response"]["truncated"] is True for c in calls)


def _turn_events(output: str, *, dropped: bool) -> list[AcpEvent]:
    return [
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="cat a.log"),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=output,
            tool_output_dropped=dropped,
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="done"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]


@pytest.mark.asyncio
async def test_a_dropped_result_takes_no_output_from_an_earlier_call_with_its_id():
    """A backend that reissues an id: the earlier turn's output is another call's."""
    record = await run_turn(
        TurnScript(
            events=_turn_events("OLD CALL OUTPUT", dropped=False),
            then=TurnScript(events=_turn_events(_NOTICE, dropped=True), message="again"),
        )
    )
    second = record.then
    assert second is not None
    assert second.frames("tool_result")[-1].payload["output"] == _NOTICE


@pytest.mark.asyncio
async def test_a_dropped_result_gives_spec_hooks_the_streamed_output_too(monkeypatch):
    import turn_harness

    from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE

    fired: list[dict] = []

    async def _record(self, event, *args, **kwargs):
        if event == HOOK_EVENT_POST_TOOL_USE:
            fired.append(kwargs)
        return []

    monkeypatch.setattr(turn_harness._NoHooks, "fire", _record)
    events = _turn_events(_NOTICE, dropped=True)
    events.insert(
        1,
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output="streamed",
            tool_final=False,
            tool_status="in_progress",
        ),
    )
    events[2].hook_tool_output_cut = True
    await run_turn(TurnScript(events=events))
    spec = fired[-1]["extra_hooks_tool_response"]
    assert (spec["output"], spec["truncated"]) == (f"streamed\n\n{_NOTICE}", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("printed", ["streamed", ""], ids=["streamed", "none-streamed"])
async def test_a_sub_agent_card_keeps_what_a_dropped_call_printed(printed):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.subagent_manager.card_tool_results import CardToolResults

    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(id="tr-1", memory_mode="temporary", tool_calls=[], tool_call_appends=0)
    results = CardToolResults(object())
    results.note_call(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="cat a.log"))
    progress = AcpEvent(
        kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output=printed, tool_status="in_progress"
    )
    await results.finish(manager, info, progress, False)
    dropped = AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="t1",
        tool_output=_NOTICE,
        tool_output_dropped=True,
        tool_final=True,
        tool_status="completed",
    )
    expected = f"{printed}\n\n{_NOTICE}" if printed else _NOTICE
    assert results.output_of(dropped) == expected
    await results.finish(manager, info, dropped, True)
    assert info.tool_calls[-1]["output"] == expected


@pytest.mark.asyncio
async def test_a_channel_turn_hook_gets_what_a_dropped_call_printed(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.messaging import tool_hooks

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s")
    hooks = tool_hooks.ChannelTurnHooks(
        provider,
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, False),
    )
    await hooks.on_tool_result(
        AcpEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="streamed", tool_final=False
        )
    )
    await hooks.on_tool_result(
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=_NOTICE,
            tool_output_dropped=True,
            hook_tool_output_cut=True,
            tool_final=True,
            tool_status="completed",
        )
    )
    kwargs = store.fire.await_args.kwargs
    expected = f"streamed\n\n{_NOTICE}"
    assert (kwargs["tool_response"]["output"], kwargs["tool_response"]["truncated"]) == (
        expected,
        True,
    )
    spec = kwargs["extra_hooks_tool_response"]
    assert (spec["output"], spec["truncated"]) == (expected, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("observed", [True, False], ids=["observed", "unobserved"])
async def test_a_channel_turn_keeps_printed_output_for_a_bounded_set_of_calls(
    monkeypatch, observed
):
    """A call whose terminal result never arrives leaves at most the newest calls'
    output held, and none when no hook observes the turn."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.messaging import tool_hooks

    store = SimpleNamespace(fire=AsyncMock(return_value=[])) if observed else None
    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s")
    hooks = tool_hooks.ChannelTurnHooks(
        provider,
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, False),
    )
    for n in range(tool_hooks._PRINTED_CALLS + 5):
        await hooks.on_tool_result(
            AcpEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id=f"t{n}", tool_output="x", tool_final=False
            )
        )
    held = hooks._printed
    assert len(held) == (tool_hooks._PRINTED_CALLS if observed else 0)
    if observed:
        assert ("", f"t{tool_hooks._PRINTED_CALLS + 4}") in held and ("", "t0") not in held


def _channel_hooks(monkeypatch, store):
    from types import SimpleNamespace

    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.messaging import tool_hooks

    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s")
    return tool_hooks.ChannelTurnHooks(
        provider,
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, False),
    )


def _dropped(**kwargs) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_output=_NOTICE,
        tool_output_dropped=True,
        tool_final=True,
        tool_status="completed",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_a_native_child_with_its_parents_call_id_gets_none_of_the_parents_output(
    monkeypatch,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    hooks = _channel_hooks(monkeypatch, store)
    await hooks.on_tool_result(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="PARENT", tool_final=False)
    )
    await hooks.on_tool_result(_dropped(tool_call_id="t1", sub_session_id="child-1"))
    await hooks.on_tool_result(_dropped(tool_call_id="t1"))
    outputs = [c.kwargs["tool_response"]["output"] for c in store.fire.await_args_list]
    assert outputs == [_NOTICE, f"PARENT\n\n{_NOTICE}"]


@pytest.mark.asyncio
async def test_a_channel_turn_keeps_no_printed_output_under_an_overlong_call_id(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.messaging import tool_hooks

    hooks = _channel_hooks(monkeypatch, SimpleNamespace(fire=AsyncMock(return_value=[])))
    longest = tool_hooks._PRINTED_ID_CHARS
    for call_id in ("t" * longest, "t" * (longest + 1)):
        await hooks.on_tool_result(
            AcpEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id=call_id, tool_output="x", tool_final=False
            )
        )
    assert [len(key[1]) for key in hooks._printed] == [longest]


@pytest.mark.asyncio
async def test_a_channel_turn_logs_once_when_it_lets_a_calls_printed_output_go(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.messaging import tool_hooks

    hooks = _channel_hooks(monkeypatch, SimpleNamespace(fire=AsyncMock(return_value=[])))
    with caplog.at_level(logging.INFO, logger=tool_hooks.logger.name):
        for n in range(tool_hooks._PRINTED_CALLS + 3):
            await hooks.on_tool_result(
                AcpEvent(
                    kind=EVENT_TOOL_RESULT, tool_call_id=f"t{n}", tool_output="x", tool_final=False
                )
            )
    evicted = [
        r
        for r in caplog.records
        if r.name == tool_hooks.logger.name and "is not kept" in r.getMessage()
    ]
    assert len(evicted) == 1


@pytest.mark.asyncio
async def test_a_native_childs_dropped_result_takes_no_output_from_the_runs_own_call():
    """A sub-agent run's native child can reuse a call id of the run's own; the run's
    printed output stays the run's, and the child's hook gets its notice alone."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.subagent_manager.card_tool_results import CardCalls

    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(id="tr-1", memory_mode="temporary", tool_calls=[], tool_call_appends=0)
    card = CardCalls(SimpleNamespace())
    card.note_call(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="X", title="cat a.log"))
    progress = AcpEvent(
        kind=EVENT_TOOL_RESULT, tool_call_id="X", tool_output="RUN", tool_status="in_progress"
    )
    await card.finish(manager, info, progress)
    child = AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="X",
        sub_session_id="child-1",
        tool_output=_NOTICE,
        tool_output_dropped=True,
        tool_final=True,
        tool_status="completed",
    )
    assert card.hook_output(child) == _NOTICE


@pytest.mark.asyncio
async def test_a_native_childs_dropped_result_takes_no_output_from_its_parents_row():
    """On a dashboard turn, a child frame with its parent's call id leaves the parent's
    streamed text where it is and shows the child's notice alone."""
    events = [
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="cat a.log"),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output="PARENT",
            tool_final=False,
            tool_status="in_progress",
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            sub_session_id="child-1",
            tool_output=_NOTICE,
            tool_output_dropped=True,
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="done"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events))
    outputs = [f.payload.get("output") for f in record.frames("tool_result")]
    assert f"PARENT\n\n{_NOTICE}" not in outputs


def test_a_dropped_result_reads_its_own_row_past_a_newer_row_of_another_session():
    """A newer row another backend session holds under the id is skipped, not taken as
    the end of the search: the call's own row this turn still holds what it printed."""
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import tool_results
    from kiro_crew.dashboard.chat_turn.tool_rows import _session_tag

    rows = [
        {"role": "tool", "ts": "1", "meta": {"tool_call_id": "t1", "mid": "m1", "output": "MINE"}},
        {
            "role": "tool",
            "ts": "2",
            "meta": {"tool_call_id": "t1", "mid": "m2", "output": "THEIRS"},
        },
    ]
    notes = {"m1": _session_tag("sA"), "m2": _session_tag("sB")}
    turn = SimpleNamespace(
        client=SimpleNamespace(session_id="sA"),
        slot=SimpleNamespace(messages=rows, _tool_row_sessions=notes),
        _rows_before_turn=set(),
    )
    assert tool_results._streamed_output(turn, "t1") == "MINE"


@pytest.mark.asyncio
async def test_a_channel_call_reissuing_an_id_takes_no_output_of_the_earlier_call(monkeypatch):
    """An earlier call under the id whose terminal result never arrived leaves its printed
    output behind; a new call under that id starts with none."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.messaging import tool_hooks

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s")
    hooks = tool_hooks.ChannelTurnHooks(
        provider,
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, False),
    )
    await hooks.on_tool_call(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="a"))
    await hooks.on_tool_result(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="OLD", tool_final=False)
    )
    await hooks.on_tool_call(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="b"))
    await hooks.on_tool_result(
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=_NOTICE,
            tool_output_dropped=True,
            tool_final=True,
            tool_status="completed",
        )
    )
    assert store.fire.await_args.kwargs["tool_response"]["output"] == _NOTICE


def test_a_dropped_join_keeps_the_whole_notice_inside_a_cap():
    """Cut to a cap, the joined text gives up earlier output, never the notice."""
    from kiro_crew.hook_output import HOOK_OUTPUT_CHAR_CAP, join_dropped_output

    joined = join_dropped_output("x" * 5000, _NOTICE, HOOK_OUTPUT_CHAR_CAP)
    assert len(joined) == HOOK_OUTPUT_CHAR_CAP
    assert joined.startswith("x") and joined.endswith(f"\n\n{_NOTICE}")
    assert join_dropped_output(joined, _NOTICE, HOOK_OUTPUT_CHAR_CAP) == joined
    assert join_dropped_output("", _NOTICE, 10) == _NOTICE
    response = bounded_hook_output(f"{'x' * 5000}\n\n{_NOTICE}", True, _NOTICE)
    assert response["output"].endswith(_NOTICE) and response["truncated"] is True


@pytest.mark.asyncio
async def test_a_sub_agent_card_keeps_the_notice_after_long_printed_output():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.subagent_manager.card_tool_results import OUTPUT_CHARS, CardCalls

    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(id="tr-1", memory_mode="temporary", tool_calls=[], tool_call_appends=0)
    card = CardCalls(object())
    card.note_call(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="cat a.log"))
    progress = AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="t1",
        tool_output="x" * (OUTPUT_CHARS + 1000),
        tool_status="in_progress",
    )
    await card.finish(manager, info, progress)
    dropped = AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="t1",
        tool_output=_NOTICE,
        tool_output_dropped=True,
        tool_final=True,
        tool_status="completed",
    )
    hook_text = card.hook_output(dropped)
    await card.finish(manager, info, dropped)
    row = info.tool_calls[-1]["output"]
    assert len(row) <= OUTPUT_CHARS and row.endswith(f"\n\n{_NOTICE}")
    response = card.post_tool_response(dropped, hook_text)
    assert response["output"].endswith(f"\n\n{_NOTICE}") and response["truncated"] is True


@pytest.mark.asyncio
async def test_a_dashboard_hook_keeps_the_notice_after_long_streamed_output(monkeypatch):
    import turn_harness

    from kiro_crew.hook_output import HOOK_OUTPUT_CHAR_CAP
    from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE

    fired: list[dict] = []

    async def _record(self, event, *args, **kwargs):
        if event == HOOK_EVENT_POST_TOOL_USE:
            fired.append(kwargs)
        return []

    monkeypatch.setattr(turn_harness._NoHooks, "fire", _record)
    streamed = "y" * (HOOK_OUTPUT_CHAR_CAP + 500)
    events = _turn_events(_NOTICE, dropped=True)
    events.insert(
        1,
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=streamed,
            tool_final=False,
            tool_status="in_progress",
        ),
    )
    await run_turn(TurnScript(events=events))
    response = fired[-1]["tool_response"]
    assert response["output"].endswith(f"\n\n{_NOTICE}") and response["truncated"] is True
    assert fired[-1]["extra_hooks_tool_response"]["output"] == f"{streamed}\n\n{_NOTICE}"


@pytest.mark.asyncio
async def test_a_channel_hook_keeps_the_notice_after_long_printed_output(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.hook_output import HOOK_OUTPUT_CHAR_CAP
    from kiro_crew.messaging import tool_hooks

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s")
    hooks = tool_hooks.ChannelTurnHooks(
        provider,
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, False),
    )
    streamed = "z" * (HOOK_OUTPUT_CHAR_CAP + 500)
    await hooks.on_tool_result(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output=streamed, tool_final=False)
    )
    await hooks.on_tool_result(
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=_NOTICE,
            tool_output_dropped=True,
            tool_final=True,
            tool_status="completed",
        )
    )
    kwargs = store.fire.await_args.kwargs
    assert kwargs["tool_response"]["output"].endswith(f"\n\n{_NOTICE}")
    assert kwargs["extra_hooks_tool_response"]["output"] == f"{streamed}\n\n{_NOTICE}"


def _secret_across(cut: int) -> tuple[str, str]:
    """A synthetic token placed across offset *cut*, and the output holding it."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    return secret, "x" * (cut - 20) + " " + secret + " " + "y" * 3000


@pytest.mark.asyncio
async def test_a_sub_agent_card_redacts_before_it_cuts_for_the_notice():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.subagent_manager.card_tool_results import OUTPUT_CHARS, CardCalls

    secret, printed = _secret_across(OUTPUT_CHARS - len(_NOTICE) - 2)
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(id="tr-1", memory_mode="temporary", tool_calls=[], tool_call_appends=0)
    card = CardCalls(object())
    card.note_call(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="cat a.log"))
    progress = AcpEvent(
        kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output=printed, tool_status="in_progress"
    )
    await card.finish(manager, info, progress)
    dropped = AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="t1",
        tool_output=_NOTICE,
        tool_output_dropped=True,
        tool_final=True,
        tool_status="completed",
    )
    await card.finish(manager, info, dropped)
    row = info.tool_calls[-1]["output"]
    assert row.endswith(f"\n\n{_NOTICE}") and len(row) <= OUTPUT_CHARS
    assert secret[:12] not in row


@pytest.mark.asyncio
async def test_a_channel_turn_redacts_printed_output_before_it_keeps_a_cut(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.hook_output import SPEC_HOOK_OUTPUT_CHAR_CAP
    from kiro_crew.messaging import tool_hooks

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s")
    hooks = tool_hooks.ChannelTurnHooks(
        provider,
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, False),
    )
    secret, printed = _secret_across(SPEC_HOOK_OUTPUT_CHAR_CAP - len(_NOTICE) - 2)
    await hooks.on_tool_result(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output=printed, tool_final=False)
    )
    await hooks.on_tool_result(
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=_NOTICE,
            tool_output_dropped=True,
            tool_final=True,
            tool_status="completed",
        )
    )
    spec = store.fire.await_args.kwargs["extra_hooks_tool_response"]["output"]
    assert spec.endswith(f"\n\n{_NOTICE}") and secret[:12] not in spec
