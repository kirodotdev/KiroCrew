"""User-facing continuation, native state and child side-effect regressions."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.cardinal.context_budget import ContextBudgetExceeded, SUMMARY_PREFIX
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.providers.base import ChatTurn, ToolCall
from kiro_byo.providers.wire import responses_api, gemini_interactions
from kiro_byo.session.session_compaction import SessionCompactionMixin, _compaction_partition
from kiro_byo.session.session_events import append_message, derive_messages
from kiro_byo.runtime.turn_review_messages import format_review_transcript
from kiro_byo.runtime.subagent_execution import _durable_child_tool
from kiro_byo.session.durable_runs import DurableRunStore
from test_phase3_consolidated import _parent, _task
from test_native_provider_transports import provider, model
from test_cardinal_collaboration_boundary import runtime, run_child


def test_compaction_preserves_recent_complete_turns_and_archive(monkeypatch):
    s = Session('s', '.', 'fixture')
    recent = [{'role':'user','content':'retain exact file path α.py'}, {'role':'assistant','content':'not yet validated'}, {'role':'user','content':'use port 4812, no writes'}, {'role':'assistant','content':'acknowledged'}]
    original = [{'role':'user','content':'older requirement '*2600}, {'role':'assistant','content':'old reply'}, *recent]
    for row in original: append_message(s, row)
    h = SessionCompactionMixin(); h._reasoning_wire_value = lambda *a: None
    monkeypatch.setattr(CardinalSystem, 'configured_context_limit', staticmethod(lambda:None))
    m = replace(model(), context_window=100000)
    with patch('kiro_byo.session.session_compaction.chat_completion_turn', return_value=ChatTurn('older requirement retained')) as invoke:
        h._compact_session(s, provider('openai-compatible'), m, '')
    assert invoke.call_count == 1
    assert 'retain exact file path' not in str(invoke.call_args.args[2])
    assert s.messages[0]['content'].startswith(SUMMARY_PREFIX)
    assert s.messages[1:] == recent and derive_messages(s.events) == s.messages
    assert CardinalSystem.recover_checkpoint(s.events, token_budget=100000) == original


def test_compaction_rejects_no_gain_without_mutating_transcript(monkeypatch):
    s = Session('s', '.', 'fixture')
    for row in [{'role':'user','content':'older requirement '*2600}, {'role':'assistant','content':'reply'}, {'role':'user','content':'recent'}, {'role':'assistant','content':'done'}]: append_message(s,row)
    original=list(s.messages); events=list(s.events)
    h=SessionCompactionMixin();h._reasoning_wire_value=lambda *a:None
    monkeypatch.setattr(CardinalSystem,'configured_context_limit',staticmethod(lambda:None))
    with patch('kiro_byo.session.session_compaction.chat_completion_turn',return_value=ChatTurn('older requirement '*2800)):
        with pytest.raises(ContextBudgetExceeded):h._compact_session(s,provider('openai-compatible'),replace(model(),context_window=100000),'')
    assert s.messages==original and s.events==events


def test_tail_never_replays_native_tool_or_host_envelope():
    prefix=[{'role':'user','content':'older '*5000},{'role':'assistant','content':'old'}]
    for tail in ([{'role':'user','content':'new'},{'role':'assistant','content':'','tool_calls':[{'id':'x'}]},{'role':'tool','content':'result'}],
                 [{'role':'user','content':'[SESSION CONTEXT]\nsecret\n[END OF SESSION CONTEXT]\n[CURRENT USER REQUEST]\nhi'},{'role':'assistant','content':'reply'}]):
        assert _compaction_partition(prefix+tail)==(prefix+tail,[])


def test_responses_continuation_resends_current_instructions_and_rejects_static_ids():
    p=replace(provider('qwen-responses',preset_id='qwen'),extra_body={'previous_response_id':'foreign','conversation':'foreign'})
    history=[{'role':'system','content':'current policy'},{'role':'user','content':'one'},
             {'role':'assistant','content':'two','_kiro_provider_context':{'provider_id':'p1','transport':p.type,'data':{'response_id':'scoped','output':[]}}}, {'role':'user','content':'three'}]
    kw=dict(reasoning_effort=None,thinking_mode='',model=None,cache_key='',tools=None)
    body=responses_api._body(p,'qwen3.8-max',history,**kw)
    assert body['previous_response_id']=='scoped' and body['instructions']=='current policy' and len(body['input'])==1 and 'conversation' not in body
    body=responses_api._body(p,'qwen3.8-max',history,allow_previous=False,**kw)
    assert 'previous_response_id' not in body and len(body['input'])==3
    projected=CardinalSystem.project_messages(history,CrewSessionOptions(include_memory=False))
    assert 'response_id' not in projected[2]['_kiro_provider_context']['data'] and 'response_id' in history[2]['_kiro_provider_context']['data']
    assert 'previous_response_id' not in responses_api._body(p,'qwen3.8-max',projected,**kw)


def test_gemini_stateless_cannot_attach_configured_foreign_interaction():
    p=replace(provider('gemini-interactions'),extra_body={'previous_interaction_id':'foreign'})
    body=gemini_interactions._body(p,'gemini-3-flash',[{'role':'user','content':'hi'}],reasoning_effort=None,thinking_mode='',model=None,tools=None,force_stateless=True)
    assert body['store'] is False and 'previous_interaction_id' not in body


def test_reviewer_retains_objective_and_latest_evidence():
    rows=[{'role':'user','content':'DO NOT WRITE FILES'},{'role':'tool','content':'x'*60000+'TEST FAILED'},{'role':'assistant','content':'draft'}]
    text=format_review_transcript(rows,max_chars=1000)
    assert len(text)==1000 and 'DO NOT WRITE FILES' in text and 'TEST FAILED' in text and 'truncated' in text


@pytest.mark.parametrize('calls',[(ToolCall('a','read','{bad'),),(ToolCall('a','read','{}'),ToolCall('a','read','{}')),(ToolCall('','read','{}'),),(ToolCall('a','web_search','{"strategy":"provider_native"}'),)])
def test_child_does_not_dispatch_invalid_or_paid_read_only_calls(runtime,calls):
    server,s,task,p,m=runtime
    s.native=Mock();s.native.has_tool.return_value=True;s.native.capability_for.return_value='web_search' if calls[0].name=='web_search' else 'fs_read'
    offered=[{'type':'function','function':{'name':calls[0].name,'parameters':{}}}]
    with patch.object(server,'_active_tools_for_turn',return_value=offered),patch.object(server,'_subagent_chat_completion_turn',side_effect=[ChatTurn('',calls),ChatTurn('done')]),patch.object(server,'_execute_native_tool') as execute:
        run_child(runtime)
    execute.assert_not_called()


@pytest.mark.parametrize('uncertain',[True,False])
def test_child_risky_tool_admission_persisted_before_dispatch(tmp_path,uncertain):
    store=DurableRunStore(tmp_path);parent=_parent(store);task=_task();host=SimpleNamespace(_durable_run_store=lambda:store)
    child=SimpleNamespace(native=SimpleNamespace(has_tool=lambda _:True,capability_for=lambda _:'fs_write'))
    def dispatch(*args):
        rows=DurableRunStore(tmp_path).get(parent.active_run_id)['tool_batches']
        assert len(rows)==1 and next(iter(rows.values()))['status']=='admitted'
        return 'result',1.0,'uncertain' if uncertain else ''
    wrapped=_durable_child_tool(host,parent,task,dispatch)
    out=wrapped(child,ToolCall('a','write','{}'),{})
    row=DurableRunStore(tmp_path).get(parent.active_run_id)
    assert next(iter(row['tool_batches'].values()))['status']==('admitted' if uncertain else 'completed')
    assert out[2]==('uncertain' if uncertain else '')
    if uncertain:
        with pytest.raises(ValueError):store.checkpoint(parent.active_run_id,step_id=parent.active_run_step_id,attempt_id=parent.active_run_attempt_id,name='provider_round_admitted',data={'round_id':'1'*32},session_event_seq=0)
    task.generation+=1
    assert wrapped(child,ToolCall('b','write','{}'),{})[2]=='cancelled'
