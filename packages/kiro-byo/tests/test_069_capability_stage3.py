"""Stage 3: revision-scoped observations and passive specialist delegation."""
from __future__ import annotations

from dataclasses import replace
import json

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.deployment_binding import execution_binding
from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
from kiro_byo.models.model_delegation_readiness import delegation_readiness


def _model(name='main', **kwargs):
    return ModelSpec(provider_id='p',provider_name='P',model_id=name,name=name,**kwargs)


def _provider(**kwargs):
    return ProviderSpec(id='p',name='P',type='openai-compatible',base_url='https://relay.example/v1',
                        api_key='secret-not-shared',models=(_model(),),connection_revision='0123456789abcdef01234567',**kwargs)


def _event(stamp, event='provider.round.completed'):
    return {'timestamp':1794978000,'event':event,
            'data':{'provider_id':'p','requested_model':'main','model':'main',
                    'deployment_binding':stamp, 'served_model':'main','input_tokens':16}}


def test_connection_version_and_model_wire_gate_partition_runtime_records():
    p=_provider()
    stamp=execution_binding(p,p.models[0])
    assert len(stamp)==32
    assert 'secret-not-shared' not in stamp
    assert execution_binding(p,p.models[0])==stamp
    assert execution_binding(replace(p,connection_revision='fedcba9876543210fedcba98'),p.models[0])!=stamp
    assert execution_binding(replace(p,base_url='https://elsewhere.example/v1'),p.models[0])!=stamp
    assert execution_binding(p,replace(p.models[0],invocation_target='some-other-wire'))!=stamp
    assert execution_binding(replace(p,type='openai-responses'),p.models[0])!=stamp
    assert execution_binding(replace(p,chat_completions_path='/custom'),p.models[0])!=stamp
    assert execution_binding(replace(p,connection_revision=''),p.models[0])==''


def test_scoped_counts_exclude_legacy_and_other_deployments_with_no_leakage():
    p=_provider()
    stamp=execution_binding(p,p.models[0])
    events=[_event(stamp),_event(''),_event('wrong-stamp'),_event(stamp,'provider.round.failed')]
    result=model_runtime_evidence(events,provider_id='p',model_id='main',trace_mode='full',deployment_binding=stamp)
    assert result['counts']['completed']==1
    assert result['counts']['failed']==1
    assert result['historical_excluded']==2
    assert result['connection_binding']=='revision_scoped_not_attested'
    assert result['quality_verified'] is False and result['capability_verified'] is False
    assert 'secret-not-shared' not in json.dumps(result)
    # Legacy events remain explicitly unbound and not rewritten to appear current.
    legacy=model_runtime_evidence(events,provider_id='p',model_id='main',trace_mode='metadata')
    assert legacy['connection_binding']=='historical_instance_id_not_current_deployment'


def test_delegation_is_configuration_not_native_model_capability_or_permission():
    main=_model(tool_use=None)
    image=_model('image',task_types=('image_generation',),input_modalities=('text',),
                 output_modalities=('image',),active_profile=(('api_mode','image'),))
    speech=_model('speech',task_types=('speech_synthesis',),input_modalities=('text',),
                  output_modalities=('audio',),active_profile=(('speech_protocol','openai_audio_speech'),))
    p=replace(_provider(),models=(main,image,speech))
    snapshot=delegation_readiness(KiroByoConfig(providers=(p,), tool_only=True),main)
    entries={row['task']:row for row in snapshot['tasks']}
    assert entries['image_generation']['configured_candidates']==1
    assert entries['speech_synthesis']['configured_candidates']==1
    assert entries['video_generation']['configured_candidates']==0
    assert snapshot['lead_tool_claim']=='unknown'
    assert snapshot['native_modalities_promoted'] is False
    assert snapshot['permission']=='crew_host_required_for_every_specialist_call'
    assert delegation_readiness(KiroByoConfig(providers=(p,), tool_only=True),replace(main,tool_use=False))['lead_tool_claim']=='declared_unsupported'


def test_runtime_event_stamps_stay_backend_only_without_new_manager():
    from pathlib import Path
    from tests._ui_sources import read_all_ui
    root=Path(__file__).resolve().parents[1]
    sources=[(root/'src/kiro_byo'/n).read_text('utf-8') for n in
             ['diagnostics/routing_events.py','runtime/provider_round_invocation.py','runtime/turn_runner.py']]
    assert all('execution_binding(' in s for s in sources)
    routes=(root/'backend/routes.py').read_text('utf-8')
    assert 'deployment_binding=binding' in routes
    assert 'delegation_readiness(config, configured_model, evidence=result)' in routes
    ui=read_all_ui()
    # Delegation eligibility is still available to the backend but is not a
    # read-only drawer group and no longer fetches while editing JSON fields.
    assert 'modelDelegation.tasks' not in ui
    assert 'loadRuntimeEvidence()' not in ui
    assert "detailGroup('model_v5.inference'" in ui
    assert 'model-delegation-readiness' not in routes  # no extra request on Crew startup
