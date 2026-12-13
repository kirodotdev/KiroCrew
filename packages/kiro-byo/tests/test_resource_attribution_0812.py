from types import SimpleNamespace
from kiro_byo.diagnostics.resource_attribution import attribute_session, record_attribution, public_attribution
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.host.crew_session_options import CrewSessionOptions
import pytest

@pytest.mark.parametrize(('agent','source'), [('kirocrew','session'),('kirocrew-lite','background'),('kirocrew-knowledge','knowledge'),('kirocrew-research','research'),('kirocrew-heartbeat','heartbeat'),('kirocrew-conductor','conductor'),('kirocrew-worker','worker'),('kirocrew-pipeline-conductor','conductor'),('kirocrew-custom','custom_agent'),('','unknown')])
def test_official_roles_and_unknown(agent, source):
    s=SimpleNamespace(agent=SimpleNamespace(agent_id=agent),model='mimo',selection_source='user_set_config')
    assert CardinalSystem.attribute_session(s)[0] == source


def test_host_role_and_worklink_require_positive_evidence():
    s=SimpleNamespace(agent=SimpleNamespace(agent_id='kirocrew'), host_options=CrewSessionOptions(orchestration_role='bot',confirmed=True))
    assert attribute_session(s)==('bot','host_role','')
    s.host_options=CrewSessionOptions(orchestration_role='bot',confirmed=False)
    assert attribute_session(s)[0]=='session'
    s.host_work_link={'taskId':'task-1','role':'worker','parentSessionId':'p-1'}
    assert attribute_session(s)==('worker','work_link','p-1')
    s.host_work_link={'role':'worker','parentSessionId':'p-1'}
    assert attribute_session(s)==('session','agent_id','')
    s.agent.agent_id='kirocrew-lite'
    assert attribute_session(s)[0]=='background'


def test_legacy_does_not_guess_or_modify():
    r={'selection_source':'user_set_config','is_background_role':True,'served_model':'mimo'}
    assert record_attribution(r)==('background','legacy_role')
    assert public_attribution(r)['request_source']=='background' and 'request_source' not in r
    assert record_attribution({'selection_source':'user_set_config','is_background_role':False})==('unknown','unknown')
    assert record_attribution({'selection_source':'knowledge_model'})==('knowledge','legacy_selection')
    assert record_attribution({'request_source':[],'request_source_basis':{}})==('unknown','unknown')


def test_source_totals_do_not_double_count(tmp_path):
    rows=[{'input_tokens':10,'output_tokens':2,'is_background_role':True},{'input_tokens':5,'output_tokens':1,'request_source':'session','request_source_basis':'agent_id'},{'input_tokens':7,'output_tokens':3}]
    summary=TurnTelemetryStore(tmp_path/'ledger.jsonl').summary(rows=rows)
    buckets=summary['by_request_source']
    assert set(buckets)=={'background','session','unknown'}
    for key in ('turns','input_tokens','output_tokens'):
        assert sum(b[key] for b in buckets.values())==summary[key]


@pytest.mark.parametrize(("channel", "source"), [("cron", "cron"), ("subagent", "subagent"), ("taskrunner", "taskrunner"), ("workflow_pool", "workflow"), ("consolidation", "consolidation"), ("heartbeat", "heartbeat")])
def test_confirmed_canonical_channel(channel, source):
    data = {"memory_mode": "persistent", "side_read_only": False, "attribution_channel": channel}
    opt = CrewSessionOptions.from_host(data, confirmed=True)
    s = SimpleNamespace(agent=SimpleNamespace(agent_id="kirocrew-lite"), host_options=opt)
    assert attribute_session(s) == (source, "host_channel", "")
    assert "attribution_channel" not in opt.record()
    s.host_options = CrewSessionOptions.from_host(data, confirmed=False)
    assert attribute_session(s)[0] == "background"

def test_invalid_channel_is_ignored():
    for value in [[], {}, "private:123", "title"]:
        assert CrewSessionOptions.from_host({"attribution_channel":value}).attribution_channel == ""


def test_confirmed_generic_background_channel_does_not_mask_specific_agent():
    opt = CrewSessionOptions.from_host({'memory_mode':'persistent','side_read_only':False,'attribution_channel':'background'}, confirmed=True)
    s = SimpleNamespace(agent=SimpleNamespace(agent_id='kirocrew'), host_options=opt)
    assert attribute_session(s) == ('background','host_channel','')
    s.agent.agent_id = 'kirocrew-knowledge'
    assert attribute_session(s) == ('knowledge','agent_id','')
    s.host_options = CrewSessionOptions.from_host({'attribution_channel':'background'}, confirmed=False)
    s.agent.agent_id = 'kirocrew'
    assert attribute_session(s) == ('session','agent_id','')


def test_dialogue_decision_group_projection_and_totals(tmp_path):
    from kiro_byo.diagnostics.resource_attribution import SOURCE_GROUPS, SOURCES
    assert tuple(SOURCE_GROUPS) == ('chat', 'system', 'knowledge', 'collaboration', 'automation', 'unknown')
    assert SOURCE_GROUPS['chat'] == {'session', 'bot', 'guest', 'side', 'thread', 'form_decision', 'native_decision'}
    assert set().union(*SOURCE_GROUPS.values()) == SOURCES
    assert sum(map(len, SOURCE_GROUPS.values())) == len(SOURCES) == 23
    rows = [dict(request_source=s, request_source_basis='decision_request' if s == 'form_decision' else 'agent_id',
                 input_tokens=10, output_tokens=2, request_source_group='decision' if s == 'form_decision' else 'unknown',
                 is_background_role=False, outcome='success') for s in sorted(SOURCES)]
    judge = next(r for r in rows if r['request_source'] == 'form_decision')
    judge.update(decision_mode_pack='dyna', decision_mode_type='flash', provider_id='judge-provider', served_model='judge')
    projected = public_attribution(judge)
    assert projected['request_source_group'] == 'chat'
    assert projected['request_source'] == 'form_decision'
    assert projected['request_source_basis'] == 'decision_request'
    assert projected['request_form']['kind'] == 'none'
    assert projected['request_form']['basis'] == 'not_applicable'
    assert projected['provider_id'] == 'judge-provider'
    assert projected['is_background_role'] is False
    assert judge['request_source_group'] == 'decision'  # history is not rewritten
    summary = TurnTelemetryStore(tmp_path/'ledger.jsonl').summary(rows=rows)
    assert summary['by_request_group']['chat'] == {'turns':7,'input_tokens':70,'output_tokens':14}
    assert summary['by_request_source']['form_decision'] == {'turns':1,'input_tokens':10,'output_tokens':2}
    assert 'decision' not in summary['by_request_group']
    for key in ('turns','input_tokens','output_tokens'):
        assert sum(v[key] for v in summary['by_request_group'].values()) == summary[key]
        assert sum(v[key] for v in summary['by_request_source'].values()) == summary[key]
    assert public_attribution({'request_source_group':'decision'})['request_source_group'] == 'unknown'
