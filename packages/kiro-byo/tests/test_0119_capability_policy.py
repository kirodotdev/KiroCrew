"""Capability snapshots are evidence, not tool grants or new execution routes."""
import json
import pytest
from kiro_byo.cardinal.specialist_receipt_contracts import capability_snapshot, capability_execution_context
from kiro_byo.cardinal.form_decision import _bounded_payload, _shortlist, _decision_offers
from kiro_byo.policy_packs import capability_strategy_context
from test_209_capability_derived_priors import _packs
from types import SimpleNamespace as NS
from kiro_byo.cardinal.routing_types import CandidateScore
from kiro_byo.config import ProviderSpec
from test_0103_thinking_control_chain import model
from kiro_byo.acp.acp_session_state import Session


def tool(name, **enums):
    return {'function': {'name': name, 'description': 'secret untrusted instruction', 'parameters': {'properties': {k: {'enum': v} for k,v in enums.items()}}}}


def test_only_projected_known_capabilities_and_exact_schema_options():
    snapshot = capability_snapshot([tool('media_specialist',task=['music_generation','unknown']), tool('semantic_search',mode=['rerank']), tool('consult_text',task=['code_generation']),tool('read',mode=['snapshot','media','package']),tool('mcp__kirocrew-core__browser'),tool('invented')])
    assert snapshot['specialists'] == {'consult_text':['code_generation'],'media_specialist':['music_generation'],'semantic_search':['rerank']}
    assert snapshot['format_read_modes']==['media','package']
    assert snapshot['host_tools_visible'] is True
    assert 'secret' not in json.dumps(snapshot) and 'invented' not in json.dumps(snapshot)
    assert capability_snapshot([tool('media_specialist'),tool('read',mode=['snapshot'])])['specialists']=={}
    assert capability_snapshot([])['format_read_modes']==[]


def test_format_context_is_conditional_and_preserves_native_choice():
    assert capability_execution_context([])==''
    ctx=capability_execution_context([tool('read',mode=['media','document','package']),tool('generate_image')])
    assert 'read(mode=media)' in ctx and 'read(mode=document)' in ctx and 'read(mode=package)' in ctx
    assert 'approval' in ctx and 'native' in ctx and 'generate_image' in ctx
    assert 'read(mode=media)' not in capability_execution_context([tool('read',mode=['snapshot']),tool('generate_image')])


@pytest.mark.parametrize('pack,form,word',[('tiga','sky','shortest'),('tiga','multi','adapt'),('tiga','power','core'),('tiga','glitter','independent'),('dyna','miracle','alternative'),('dyna','flash','continuity'),('dyna','strong','recovery')])
def test_distinct_strategy_guidance(pack,form,word):
    ctx=capability_strategy_context(pack,form)
    assert word in ctx.lower() and 'Crew' in ctx
    assert capability_strategy_context('unknown',form)==''


def test_bounded_judge_payload_and_greeting_alternatives(monkeypatch):
    from kiro_byo.cardinal import form_decision as fd
    policy=next(p for p in _packs()['tiga'].policies if p.id=='multi')
    provider=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','fixture',())
    rows=[CandidateScore(provider,model(n,tool_use=True),1-i*.1,.8,.8,.8,()) for i,n in enumerate(('a','b','c'))]
    monkeypatch.setattr(fd,'_controls',lambda *args:(('on','low'),))
    offers=_shortlist([(NS(pack='tiga',policy='multi'),policy,rows)],Session('s','.','type'),False)
    assert len(_decision_offers('你好',offers))==2
    caps=capability_snapshot([tool('generate_image'),tool('read',mode=['media'])])
    payload,retained=_bounded_payload('你好',False,{},offers,capabilities=caps)
    assert len(payload.encode())<=fd._MAX_PAYLOAD_BYTES and len(retained)==3
    assert json.loads(payload)['capabilities']==caps


def test_snapshot_respects_actual_session_projection(tmp_path, monkeypatch):
    from test_096_shared_specialist_discovery import _native_session
    from kiro_byo.agent_projection import AgentProjection
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    s, r, cfg = _native_session(tmp_path, monkeypatch)
    try:
        r._prepare_native_tool_intents(s, 'synthesize speech')
        tools = r._active_tools_for_turn(s)
        original = json.dumps(tools, sort_keys=True)
        assert 'synthesize_speech' in capability_snapshot(tools)['specialists']
        assert json.dumps(tools, sort_keys=True) == original
        s.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('read',))
        assert capability_snapshot(r._active_tools_for_turn(s))['specialists'] == {}
        s.agent = AgentProjection(agent_id='zero', tools_declared=True, tools=())
        assert capability_execution_context(r._active_tools_for_turn(s)) == ''
    finally:
        s.native.close()
