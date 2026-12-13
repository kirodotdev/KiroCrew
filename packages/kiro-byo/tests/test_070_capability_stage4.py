"""Stage 4 specialist observations: no new API, no hidden billing or attestation."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from tests._ui_sources import read_all_ui

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.deployment_binding import execution_binding
from kiro_byo.models.model_delegation_readiness import delegation_readiness
from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.specialist_tool_evidence import specialist_tool_observation


def test_specialist_output_is_bounded_fixed_enums_and_no_private_content():
    prompt = 'private prompt 987'
    secret = 'super-secret-token'
    img = json.dumps({'model':'vendor/specialist', 'path':'C:/private/secret_image.png',
                      'bytes':900, 'images':1, 'sha256':'a'*64,
                      'integrity_check':'sha256_verified', 'prompt':prompt, 'token':secret})
    result = specialist_tool_observation('generate_image', img)
    assert result == {'task':'image_generation','tool':'generate_image','state':'output_reported_saved'}
    assert prompt not in json.dumps(result) and secret not in json.dumps(result)
    assert 'secret_image' not in json.dumps(result)
    text = specialist_tool_observation('transcribe_audio', json.dumps({'text':prompt}))
    assert text['state'] == 'text_reported_returned' and prompt not in json.dumps(text)
    assert specialist_tool_observation('synthesize_speech', json.dumps({'path':'x.mp3','bytes':100, 'sha256':'b'*64,
                                                                'integrity_check':'sha256_verified'}))['state'] == 'output_reported_saved'
    assert specialist_tool_observation('generate_image', '{}')['state'] == 'unconfirmed'
    assert specialist_tool_observation('unknown_tool', img) is None
    assert specialist_tool_observation('generate_image', img, interrupt='cancelled')['state'] == 'interrupted_unknown'
    assert specialist_tool_observation('generate_image', img, interrupt='steered')['state'] == 'interrupted_unknown'
    assert specialist_tool_observation('generate_image', 'Error: provider response timeout')['state'] == 'unconfirmed'


def test_async_video_statuses_are_not_false_output_or_retries():
    local_id = 'c' * 64
    base = {'local_id': local_id, 'remote_id': 'remote-c'}
    def observe(action, payload):
        args = {'action': action}
        if action in {'status', 'download', 'reconcile', 'cancel'}:
            args['job_id'] = local_id
        if action == 'reconcile':
            args['remote_id'] = 'remote-c'
        return specialist_tool_observation('video_task', json.dumps(payload), arguments=args)
    assert observe('submit', {**base, 'status': 'queued'})['state'] == 'submitted_pending'
    assert observe('submit', {**base, 'status': 'in_progress'})['state'] == 'submitted_pending'
    assert observe('submit', {**base, 'status': 'completed'})['state'] == 'remote_reported_complete'
    assert observe('submit', {**base, 'status': 'submission_unknown'})['state'] == 'unconfirmed'
    assert observe('submit', {**base, 'status': 'queued', 'duplicate_blocked': True})['state'] == 'duplicate_blocked'
    assert observe('status', {**base, 'status': 'completed'})['state'] == 'remote_reported_complete'
    assert observe('reconcile', {**base, 'status': 'queued'})['state'] == 'remote_pending'
    assert observe('reconcile', {**base, 'status': 'cancelled'})['state'] == 'remote_reported_cancelled'
    assert observe('cancel', {**base, 'status': 'cancelled'})['state'] == 'remote_reported_cancelled'
    verified_video = {**base, 'status': 'completed', 'path': 'C:/private/video.mp4',
                      'bytes': 2048, 'sha256': 'a' * 64, 'integrity_check': 'sha256_verified',
                      'job_binding': 'local_job_id'}
    assert observe('download', verified_video)['state'] == 'output_reported_saved'
    assert observe('download', {**verified_video, 'already_saved': True})['state'] == 'existing_result'
    assert observe('download', {**verified_video, 'job_binding': 'legacy_unbound'})['state'] == 'unconfirmed'
    assert observe('download', {k: v for k, v in verified_video.items() if k != 'job_binding'})['state'] == 'unconfirmed'
    assert observe('poll', {**base, 'status': 'queued'})['state'] == 'unconfirmed'
    assert observe('submit', {**base, 'status': 'unknown', 'prompt': 'confidential'})['state'] == 'unconfirmed'
    assert observe('not-a-verb', {**base, 'status': 'completed'})['state'] == 'unconfirmed'


def _provider_and_models():
    leader = ModelSpec(provider_id='p',provider_name='P',model_id='main',name='main',tool_use=True)
    specialist = ModelSpec(provider_id='p',provider_name='P',model_id='image',name='image',
                           task_types=('image_generation',),input_modalities=('text',),
                           output_modalities=('image',),active_profile=(('api_mode','image'),))
    provider = ProviderSpec(id='p',name='P',type='openai-compatible',base_url='https://relay.example/v1',
                            api_key='not-for-logging',models=(leader,specialist),
                            connection_revision='0123456789abcdef01234567')
    return leader, provider


def test_trace_projector_filters_connection_and_keeps_model_claims_unverified(tmp_path):
    leader, provider = _provider_and_models()
    binding = execution_binding(provider,leader)
    events = RuntimeTraceStore(path=tmp_path/'events.jsonl')
    # A different provider instance or revision may not become this model's evidence.
    for p,m,b,state in [('p','main',binding,'output_reported_saved'),
                        ('p','main','stale','submitted_pending'),
                        ('p','image',binding,'output_reported_saved'),
                        ('other','main',binding,'output_reported_saved'),
                        ('p','main',binding,'unconfirmed')]:
        events.record('tool.specialist.observed',data={'provider_id':p,'model':m,
                      'deployment_binding':b,'task':'image_generation','tool':'generate_image',
                      'state':state,'prompt':'private','path':'C:/private.txt','api_key':'hidden'})
    result = model_runtime_evidence(events.retained_snapshot(),provider_id='p',model_id='main',
                                    trace_mode=events.mode,deployment_binding=binding)
    task=result['specialist']['tasks']['image_generation']
    assert task == {'observed':2,'output_reported':1,'pending':0,'uncertain':1}
    assert result['historical_excluded']==1
    assert result['counts'] == dict(selected=0, started=0, completed=0, failed=0, negotiated=0)
    assert result['capability_verified'] is False and result['quality_verified'] is False
    dump=json.dumps(result)
    assert 'private' not in dump and 'api_key' not in dump and 'C:/' not in dump
    assert binding not in dump
    assert len(result['specialist']['recent']) == 2
    readiness = delegation_readiness(KiroByoConfig(providers=(provider,), tool_only=True),leader,evidence=result)
    rows={r['task']:r for r in readiness['tasks']}
    assert rows['image_generation']['configured_candidates']==1
    assert rows['image_generation']['observed']==2 and rows['image_generation']['reported_outputs']==1
    assert readiness['native_modalities_promoted'] is False


def test_malformed_and_forged_trace_observations_are_not_forwarded():
    forged = []
    for payload in [
        {'task':'image_generation','tool':'generate_image','state':'new_fake_success'},
        {'task':'image_generation','tool':'transcribe_audio','state':'output_reported_saved'},
        {'task':'streaming_video','tool':'video_task','state':'submitted_pending'},
        {'task':[], 'tool':'generate_image','state':'unconfirmed'},
        {'task':'video_generation', 'tool':'video_task','state':'submitted_pending','action':[]},
    ]:
        forged.append({'event':'tool.specialist.observed','data':{'provider_id':'p','model':'main',**payload}})
    result=model_runtime_evidence(forged,provider_id='p',model_id='main',trace_mode='metadata')
    assert all(v['observed']==0 for v in result['specialist']['tasks'].values())
    assert result['specialist']['recent']==[]


def test_legacy_trace_retained_and_disabled_trace_is_no_evidence(tmp_path,monkeypatch):
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','off')
    store=RuntimeTraceStore(path=tmp_path/'events.jsonl')
    store.record('tool.specialist.observed',data={'provider_id':'p','model':'main'})
    assert store.retained_snapshot()==[]
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','metadata')
    result=model_runtime_evidence([{'event':'provider.round.completed','data':{
        'provider_id':'p','requested_model':'main','served_model':'main'}}],
        provider_id='p',model_id='main',trace_mode='metadata')
    assert result['counts']['completed']==1
    assert result['specialist']['tasks']['image_generation']['observed']==0


def test_crew_gate_kept_and_ui_does_not_show_diagnostics_in_capability_drawer():
    root=Path(__file__).resolve().parents[1]
    batch=(root/'src/kiro_byo/runtime/tool_batch_execution.py').read_text()
    dispatcher=(root/'src/kiro_byo/runtime/native_tool_dispatch.py').read_text()
    ui=read_all_ui()
    routes=(root/'backend/routes.py').read_text()
    assert batch.index('ports.dispatch.native(session, call, arguments)') < batch.index('"tool.specialist.observed"')
    assert '_request_tool_permission(' in dispatcher
    assert '_run_authorized_native_invocation(' in dispatcher
    assert 'execution_binding(round_provider, round_model)' in batch
    assert 'delegation_readiness(config, configured_model, evidence=result)' in routes
    assert 'model-delegation-readiness' not in routes
    assert 'loadRuntimeEvidence()' not in ui
    assert 'model_delegation.reported_outputs' not in ui
    assert "detailGroup('model_v5.compatibility'" in ui


def test_real_batch_seam_records_specialist_and_telemetry_failure_never_replays():
    """Exercise the real batch wrapper, not merely a source-string assertion."""
    from threading import Event
    from types import SimpleNamespace
    from kiro_byo.runtime.tool_batch_execution import ToolBatchExecutionMixin

    leader, provider = _provider_and_models()
    class Harness(ToolBatchExecutionMixin):
        def __init__(self, broken=False):
            self.events=[]
            self.results=[]
            self.invocations=0
            self.broken=broken
        def _runtime_event(self, event, session, *, data=None, **kwargs):
            if self.broken and event == 'tool.specialist.observed':
                raise RuntimeError('simulated trace unavailable')
            self.events.append((event,data))
        def _tool_effect_class(self, session, name):
            return 'workspace-write'
        def _execute_native_tool(self, session, call, arguments):
            self.invocations += 1
            return json.dumps({'model':'p/image','path':'C:/private/result.png',
                               'bytes':500,'sha256':'d'*64, 'integrity_check':'sha256_verified',
                               'prompt':'TOP_SECRET_PROMPT'}),0.1,''
        def _append_tool_result(self, session, call_id, result_text):
            self.results.append(result_text)
        def _observe_tool_execution_guard(self,*args,**kwargs):
            from kiro_byo.runtime.execution_guard import GuardDecision
            return GuardDecision(), '', ''

    session=SimpleNamespace(events=[],native=SimpleNamespace(
        has_tool=lambda name: name=='generate_image',
        canonical_name=lambda name:name),cancel_event=Event(),steer_event=Event())
    call=SimpleNamespace(call_id='c1',name='generate_image',arguments_text='{}',
                         validated_arguments=lambda:{'prompt':'TOP_SECRET_PROMPT'})
    from kiro_byo.runtime.execution_guard import ExecutionGuard
    for broken in (False,True):
        guard=ExecutionGuard()
        runner=Harness(broken)
        result=runner._execute_tool_batch_impl(session,tool_calls=[call],round_role='lead',
            round_provider=provider,round_model=leader,step=1,execution_guard=guard,
            provider_rounds_total=1)
        assert result.native_calls==1 and runner.invocations==1
        assert len(runner.results)==1
        observed=[data for name,data in runner.events if name=='tool.specialist.observed']
        if broken:
            assert not observed
        else:
            assert len(observed)==1
            assert observed[0]['state']=='output_reported_saved'
            assert observed[0]['model']=='main'
            assert observed[0]['deployment_binding']==execution_binding(provider,leader)
            assert 'TOP_SECRET_PROMPT' not in json.dumps(observed)
            assert 'C:/private/' not in json.dumps(observed)
