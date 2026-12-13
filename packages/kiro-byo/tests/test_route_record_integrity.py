from dataclasses import replace, asdict
from types import SimpleNamespace
import json

from kiro_byo.cardinal import mode_router as router
from kiro_byo.diagnostics.routing_events import selected_route_event_data
from kiro_byo.cardinal.management_composition import records_dashboard_snapshot
from kiro_byo.diagnostics.record_center import _turn_route_events
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
from kiro_byo.state_io import DIAGNOSTIC_MAX_ROW_BYTES
from kiro_byo.paths import use_app_home
from kiro_byo.runtime.turn_telemetry_builder import build_turn_telemetry
from test_joint_reasoning_route import fixture_model, provider
from test_209_capability_derived_priors import _config, _packs
from test_120_type_telemetry_optional_isolation import _run


def decision(monkeypatch, n=30):
    monkeypatch.setattr(router, 'get_policy_pack', _packs().get)
    d = router.route_model(_config([provider(*(fixture_model(f'm{i:03d}',thinking_preference='on') for i in range(n)))]),
                           pack='dyna', policy='flash', prompt='hello', history=[], has_image=False, use_runtime_evidence=False)
    # A session continuity or exploration pick may be outside the display top 24.
    row = d.candidates[-1]
    return replace(d, provider=row.provider, model=row.model), row


def test_selected_plan_does_not_depend_on_top24(monkeypatch):
    d, row = decision(monkeypatch)
    data = selected_route_event_data(requested_model='dyna:flash', selection={}, decision=d,
        execution_plan=router.build_execution_plan(d), review_target=None, provider=d.provider, model=d.model)
    assert not any(c['model']==d.model.model_id for c in data['candidates'])
    assert data['planned_thinking']==row.planned_thinking=='on'
    assert data['planned_effort']==row.planned_effort
    diag = router.route_diagnostics(d, served_provider='other', served_model='fallback')
    assert diag['planned_effort']==row.planned_effort
    assert diag['selected_model']['model']==d.model.model_id
    assert diag['served_model']['model']=='fallback'


def test_recovered_route_keeps_plan_not_served_controls(monkeypatch):
    d,row=decision(monkeypatch)
    turn={'timestamp':100,'turn_id':'t','run_id':'r','route_diagnostics':router.route_diagnostics(d,served_model='other'),
          'thinking_mode':'off','effort':'max'}
    events=_turn_route_events([turn],[])
    assert len(events)==1 and events[0]['data']['planned_thinking']=='on'
    assert events[0]['data']['planned_effort']==row.planned_effort
    assert events[0]['data']['resolved_model']==d.model.model_id
    for k in ['planned_thinking','planned_effort']: del turn['route_diagnostics'][k]
    data=_turn_route_events([turn],[])[0]['data']
    assert 'planned_thinking' not in data and 'planned_effort' not in data


def test_truncated_trace_not_a_route_and_not_masking_valid_turn(tmp_path,monkeypatch):
    d,_=decision(monkeypatch)
    turn={'timestamp':100,'turn_id':'t','run_id':'r','route_diagnostics':router.route_diagnostics(d)}
    marker={'timestamp':99,'turn_id':'t','run_id':'r','event':'model.route.selected','record_truncated':True}
    with use_app_home(tmp_path):
        for name,row in [('data/telemetry/turns.jsonl',turn),('data/runtime_trace/events.jsonl',marker)]:
            p=tmp_path/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(row)+'\n')
        dashboard=records_dashboard_snapshot()
        assert dashboard['records']['summary']['routing']==1
        assert dashboard['records']['summary']['runtime']==1
        assert len(dashboard['trace']['events'])==1
        assert dashboard['trace']['events'][0]['data']['resolved_model']==d.model.model_id


def test_large_real_route_keeps_usage_without_research_replay(tmp_path,monkeypatch):
    d,row=decision(monkeypatch,128)
    session,state=_run()
    turn=build_turn_telemetry(session,state,outcome='success',completed_at=100,total_ms=3000,first_ms=1,
        routing_decision=d,reasoning_summary=lambda _:'off')
    assert turn.route_replay_snapshot is None
    with use_app_home(tmp_path):
        store=TurnTelemetryStore();store.record(turn);saved=store.recent(1)[0]
        assert store.path.stat().st_size<=DIAGNOSTIC_MAX_ROW_BYTES
    assert saved['input_tokens']==5578 and saved['output_tokens']==19
    assert saved['route_diagnostics']['planned_effort']==row.planned_effort
    assert saved.get('route_replay_snapshot') is None


def test_oversized_replay_is_omitted_not_partially_retained(tmp_path,monkeypatch):
    d,_=decision(monkeypatch,1)
    session,state=_run()
    turn=build_turn_telemetry(session,state,outcome='success',completed_at=100,total_ms=3000,first_ms=1,
        routing_decision=d,reasoning_summary=lambda _:'off')
    turn=replace(turn,route_replay_snapshot={'data':'x'*40000})
    with use_app_home(tmp_path):
        store=TurnTelemetryStore();store.record(turn);saved=store.recent(1)[0]
    assert saved['input_tokens']==5578
    assert saved['route_replay_snapshot'] is None
    assert saved['route_diagnostics']['replay_omitted'] is True
