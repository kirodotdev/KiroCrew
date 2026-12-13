from kiro_byo.models.provider_admin import _preserve_model_thinking_preferences
from kiro_byo.config import _load_model
from kiro_byo.runtime.turn_telemetry_builder import build_turn_telemetry
from types import SimpleNamespace


def test_manual_name_survives_provider_discovery_and_reappearance():
    existing = {'models':[{'id':'flash','name':'Provider Name','display_name':'My Flash'}]}
    existing['models'] = _preserve_model_thinking_preferences(existing,[{'id':'flash','name':'New API Name'}])
    assert existing['models'][0]['display_name'] == 'My Flash'
    assert existing['models'][0]['name'] == 'New API Name'
    existing['models'] = _preserve_model_thinking_preferences(existing,[])
    assert existing['unlisted_model_preferences']['flash']['display_name'] == 'My Flash'
    existing['models'] = _preserve_model_thinking_preferences(existing,[{'id':'flash','name':'API v3'}])
    row=existing['models'][0]
    spec=_load_model('p','Provider',row)
    assert (spec.name,spec.model_id,spec.wire_model_id)==('My Flash','flash','flash')
    row.pop('display_name')
    assert _load_model('p','Provider',row).name == 'API v3'


def test_snapshot_only_for_matching_served_identity():
    class State:
        served_provider_id='p'
        served_model_id='flash'
        model=_load_model('p','Provider',{'id':'flash','name':'API Flash','display_name':'My Flash'})
        observed_efforts=set()
        observed_thinking_modes=set()
        def __getattr__(self,key): return 0
    session=SimpleNamespace(session_id='s',model='flash',agent=SimpleNamespace(agent_id='kirocrew'))
    state=State()
    def build():
        return build_turn_telemetry(session,state,outcome='success',completed_at=1,total_ms=2,first_ms=1,reasoning_summary=lambda _: 'auto')
    assert build().served_model_name=='My Flash'
    state.served_model_id='different'
    assert build().served_model_name==''
    state.served_model_id='flash'
    state.served_provider_id='other'
    assert build().served_model_name==''


def test_provider_display_snapshot_uses_only_matching_connection():
    class State:
        served_provider_id='relay'
        served_model_id='flash'
        model=_load_model('relay','My Relay',{'id':'flash','name':'DeepSeek Flash'})
        observed_efforts=set()
        observed_thinking_modes=set()
        def __getattr__(self,key): return 0
    session=SimpleNamespace(session_id='s',model='flash',agent=SimpleNamespace(agent_id='kirocrew'))
    state=State()
    def build():
        return build_turn_telemetry(session,state,outcome='success',completed_at=1,total_ms=2,first_ms=1,reasoning_summary=lambda _: 'auto')
    assert build().provider_name=='My Relay'
    state.served_provider_id='other'
    assert build().provider_name==''
