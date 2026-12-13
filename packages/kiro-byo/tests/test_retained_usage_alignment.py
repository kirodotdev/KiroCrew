import json
from kiro_byo.accounts.usage import retained_usage_projection, usage_receipt, merge_receipt, local_usage_snapshot
from kiro_byo.accounts.service import account_status_payload
from kiro_byo.cardinal.management_composition import records_dashboard_snapshot
from kiro_byo.paths import use_app_home


def event(tid,p,inp,out,kind='provider.round.completed',**kw):
    return {'event':kind,'turn_id':tid,'timestamp':105,'data':{'provider_id':p,'input_tokens':inp,'output_tokens':out,**kw}}


def turn(tid,p,inp,out,**kw):
    return {'turn_id':tid,'provider_id':p,'timestamp':108,'started_at':100,'completed_at':108,'outcome':'success','input_tokens':inp,'output_tokens':out,**kw}


def test_deepseek_turn_survives_trace_rotation_and_account_total_matches_records(tmp_path):
    row=turn('old','deepseek',18208,7,direct_usage_rounds=1,direct_input_tokens=18208,direct_input_observations=1,
             reasoning_call_count=1,reasoning_calls=[{'provider_id':'deepseek'}], mode_type='concrete')
    other=turn('fresh','mimo',2165,1695,provider_usage={'mimo':usage_receipt({'input_tokens':2165,'output_tokens':1695})})
    for path,rows in [(tmp_path/'data/telemetry/turns.jsonl',[row,other]),(tmp_path/'data/runtime_trace/events.jsonl',[event('fresh','mimo',2165,1695)])]:
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
    with use_app_home(tmp_path):
        result=account_status_payload([], [{'provider_id':'deepseek'},{'provider_id':'mimo'}])
        deep,mi=[x['local_usage'] for x in result['accounts']]
        dash=records_dashboard_snapshot()['diagnostics']['usage_summary']
        assert deep['completed_rounds']==1 and deep['input_tokens']==18208 and deep['output_tokens']==7
        assert deep['from']==100 and deep['to']==108
        assert mi['completed_rounds']==1
        assert deep['input_tokens']+mi['input_tokens']==dash['input_tokens']==20373
        assert deep['output_tokens']+mi['output_tokens']==dash['output_tokens']==1702
        assert local_usage_snapshot()['total']==dash


def test_mixed_snapshot_and_trace_deduplicated_decision_separate():
    p=usage_receipt({'input_tokens':100,'output_tokens':10,'cached_tokens':20,'cached_tokens_reported':True})
    q=usage_receipt({'input_tokens':40,'output_tokens':5,'reasoning_tokens':0,'reasoning_tokens_reported':True})
    rows=[turn('t','a',140,15,cached_tokens=20,provider_usage={'a':p,'b':q}),
          turn('t:decision','b',5,2,request_source='form_decision',decision_returned=True)]
    trace=[event('t','a',100,10,cached_tokens=20,cached_tokens_reported=True),event('t','b',40,5,'agent.subagent.provider_completed'),
           event('t','a',5,2,'model.route.ai_decision',judge_provider='b',judge_returned=True),
           event('t','b',7,3,'account.auxiliary.completed',role='compaction')]
    out=retained_usage_projection(rows,trace)
    assert out['providers']['a']['input_tokens']==100
    assert out['providers']['b']['input_tokens']==52
    assert out['providers']['b']['completed_rounds']==3
    assert out['providers']['b']['reasoning_tokens']==0
    assert out['total']['input_tokens']==152 and out['total']['output_tokens']==20
    assert not out['total']['unassigned'].get('turns')
    aged=retained_usage_projection(rows,[])
    assert aged['total']['input_tokens']==145 and aged['providers']['b']['input_tokens']==45


def test_ambiguous_old_mixed_turn_never_credits_final_provider():
    row=turn('x','a',140,15,direct_usage_rounds=1,direct_input_tokens=100,child_input_tokens=40,
             direct_input_observations=1,reasoning_call_count=1,reasoning_calls=[{'provider_id':'a'}])
    out=retained_usage_projection([row],[event('x','a',100,10)])
    assert out['providers']['a']['input_tokens']==100
    assert 'b' not in out['providers']
    assert out['total']['input_tokens']==140
    assert out['total']['unassigned']['input_tokens']==40
    assert out['total']['unassigned']['output_tokens']==5


def test_unknown_zero_and_actual_reported_zero_and_no_duplicate_after_rotation():
    bad=turn('bad:decision','a',0,0,request_source='form_decision',outcome='error',decision_returned=False)
    q=usage_receipt({'input_tokens':5,'output_tokens':0,'reasoning_tokens':0,'reasoning_tokens_reported':True})
    good=turn('ok','b',5,0,provider_usage={'b':q})
    out=retained_usage_projection([bad,good],[])
    assert 'a' not in out['providers']
    assert out['providers']['b']['reasoning_tokens']==0
    assert 'output_tokens' not in out['providers']['b']
    assert out['total']['completed_rounds']==1


def test_partial_snapshot_does_not_hide_known_trace_child():
    row=turn('x','a',15,3,provider_usage={'a':usage_receipt({'input_tokens':10,'output_tokens':1})})
    out=retained_usage_projection([row],[event('x','a',10,1),event('x','b',5,2,'agent.subagent.provider_completed')])
    assert out['total']['input_tokens']==15 and out['providers']['b']['input_tokens']==5


def test_legacy_miracle_lead_only_graph_recovers_both_counters():
    row=turn('x','deepseek',18208,7,direct_usage_rounds=1,direct_input_tokens=18208,direct_input_observations=1,reasoning_call_count=1,reasoning_calls=[{'provider_id':'deepseek'}],mode_type='miracle',agent_join_status='completed')
    graph={'event':'agent.plan.completed','turn_id':'x','data':{'agents':[{'role':'lead'}]}}
    recovered=retained_usage_projection([row],[graph])
    assert recovered['providers']['deepseek']['output_tokens']==7
    uncertain=retained_usage_projection([row],[])
    assert uncertain['providers']['deepseek']['input_tokens']==18208
    assert 'output_tokens' not in uncertain['providers']['deepseek']
    assert uncertain['total']['unassigned']['output_tokens']==7
