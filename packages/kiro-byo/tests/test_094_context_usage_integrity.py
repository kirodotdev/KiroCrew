"""Context projection and usage receipts; no live network or user data."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.paths import use_app_home
from kiro_byo.providers.base import ChatTurn, UsageInfo, ToolCall
from kiro_byo.session.session_events import append_message
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, TurnRequestLimitExceeded, MAX_TOOL_CALLS
from kiro_byo.runtime.turn_telemetry_builder import build_turn_telemetry


def fixture():
    model = ModelSpec('p', 'P', 'm', 'M')
    provider = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', '', (model,))
    return provider, model


@pytest.mark.parametrize('missing', [False, True])
def test_actual_provider_invocation_maps_active_boundary(tmp_path, monkeypatch, missing):
    provider, model = fixture()
    session = Session('test', '.', 'm')
    rows = [{'role': 'user', 'content': 'old request'},
            {'role': 'assistant', 'content': '', 'tool_calls': [
                {'id': 'call1', 'type': 'function', 'function': {'name': 'read', 'arguments': '{}'}}]}]
    if not missing:
        rows.append({'role': 'tool', 'tool_call_id': 'call1', 'content': 'old result'})
    boundary = len(rows)
    rows.extend([{'role': 'user', 'content': 'active request'}, {'role': 'assistant', 'content': 'active reply'}])
    for row in rows:
        append_message(session, row)
    original = deepcopy(session.messages)
    captured = []

    class Round(AcpServer):
        def __init__(self): pass
        def _runtime_event(self, *a, **kw): pass
        def _fit_provider_context(self, session, messages, tools, model, active_from):
            captured.append((messages, active_from))
            return messages

    monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn', lambda *a, **kw: ChatTurn('ok'))
    with use_app_home(tmp_path):
        Round()._invoke_provider_round_impl(session, step=1, round_role='lead', round_stage='main',
            round_provider=provider, round_model=model, round_effort='', round_thinking='',
            round_reasoning_signals=None, tools=[], runtime_mode_context='', pending_replan_notice='',
            on_text=lambda _: None, on_reasoning=lambda _: None, history_start=boundary)
    messages, active = captured[0]
    assert messages[active]['content'] == 'active request'
    assert messages[active-1]['role'] == 'tool'
    assert session.messages == original


def test_direct_peak_is_not_child_aggregate_or_missing_usage():
    p, m = fixture()
    state = _ProviderLoopState(p,m,[],None,'','','','')
    state.add_usage(UsageInfo(input_tokens=200_000, output_tokens=10))
    state.add_usage(UsageInfo(input_tokens=300_000, output_tokens=20))
    state.add_usage(UsageInfo())
    state.add_usage({'input_tokens': 214_491, 'output_tokens': 30}, aggregate=True)
    t = build_turn_telemetry(SimpleNamespace(session_id='s',model='m'), state, outcome='success',
            completed_at=10, total_ms=1000, first_ms=5, reasoning_summary=lambda _: 'default')
    assert t.input_tokens == 714_491
    assert t.direct_input_tokens == 500_000
    assert t.peak_direct_input_tokens == 300_000
    assert t.direct_input_observations == 2
    assert t.direct_usage_rounds == 3
    assert t.child_input_tokens == 214_491


def test_no_reported_direct_input_keeps_peak_unknown():
    p,m=fixture()
    state=_ProviderLoopState(p,m,[],None,'','','','')
    state.add_usage(UsageInfo())
    state.add_usage({'input_tokens': 12345}, aggregate=True)
    assert state.peak_direct_input_tokens is None
    assert state.direct_input_observations == 0
    assert state.child_input_tokens == 12345


def test_tool_budget_rejection_preserves_received_usage(tmp_path):
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    harness, session, state, *_ = _lead_fixture()
    harness.cardinal.invoke_provider = lambda *a, **kw: SimpleNamespace(
        turn=ChatTurn('reply', tool_calls=(ToolCall('id','read','{}'),), usage=UsageInfo(input_tokens=1234,output_tokens=56)),
        elapsed_ms=5.0)
    state.tool_calls_total = MAX_TOOL_CALLS
    with use_app_home(tmp_path), pytest.raises(TurnRequestLimitExceeded):
        _lead_round(harness, session, state)
    assert state.input_tokens == 1234
    assert state.output_tokens == 56
    assert state.peak_direct_input_tokens == 1234


def test_rebased_boundary_allows_old_incomplete_group_to_be_omitted():
    from kiro_byo.cardinal.context_budget import project_context
    from kiro_byo.runtime.tool_transcript_repair import repair_tool_result_gaps
    # A synthetic unknown-outcome result must never become a detached tool row
    # when the older user/assistant group cannot fit the existing budget.
    rows = [{'role':'user','content':'x'*12000},
            {'role':'assistant','content':'','tool_calls':[{'id':'a','type':'function','function':{'name':'read','arguments':'{}'}}]},
            {'role':'user','content':'new request'}]
    projected = repair_tool_result_gaps(rows)
    wire_boundary = len(repair_tool_result_gaps(rows[:2]))
    result = project_context(projected, [], context_window=1000, max_output_tokens=200, active_from=wire_boundary)
    assert result.messages == [rows[-1]]
    assert result.omitted == 3
    assert len(rows) == 3


def test_single_direct_round_is_counted_once_and_preserved_on_disk(tmp_path):
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
    from kiro_byo.runtime.provider_round_projection import ProviderRoundProjectionMixin
    harness, session, state, *_ = _lead_fixture()
    harness.cardinal.invoke_provider = lambda *a, **kw: SimpleNamespace(
        turn=ChatTurn('ok', usage=UsageInfo(input_tokens=4321,output_tokens=7)), elapsed_ms=5.0)
    with use_app_home(tmp_path):
        _lead_round(harness, session, state)
    assert state.input_tokens == 4321 and state.direct_usage_rounds == 1
    assert ProviderRoundProjectionMixin._provider_prompt_result(state,'end_turn')['inputTokens'] == 4321
    row = build_turn_telemetry(session, state, outcome='success', completed_at=10,
                              total_ms=1000, first_ms=5, reasoning_summary=lambda _: 'default')
    store = TurnTelemetryStore(tmp_path/'turns.jsonl')
    store.record(row)
    actual = store.recent()[0]
    assert actual['input_tokens'] == actual['direct_input_tokens'] == actual['peak_direct_input_tokens'] == 4321
    assert actual['direct_input_observations'] == actual['direct_usage_rounds'] == 1
    assert actual['child_input_tokens'] is None
