"""Execute the RC6 loader seam and active-mode catalogue contract offline."""
from types import SimpleNamespace as NS
import pytest
from kiro_byo.host import crew_pin_effort_patch as pin
from kiro_byo.host.backend_patch import inspect
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.config import KiroByoConfig, ProviderSpec, ModelSpec
from kiro_byo.protocol import default_type_selection_id, type_selection_id
from test_209_capability_derived_priors import _packs

# Minimal executable native seam, derived from the RC6 source shape. This is
# not the complete host loader or a Windows test.
NATIVE = '''def build_config(data, config_cls):
    agent_data = data['agent']
    raw_agents = data.get("agents", {})
    agents: dict[str, KiroCrewAgentConfig] = {}
    if isinstance(raw_agents, dict):
        for name, entry in raw_agents.items():
            if isinstance(entry, dict):
                crew = Reader(entry)
                raw_model = crew.get("model")
                raw_worker_model = crew.get("worker_model")
                agents[name] = KiroCrewAgentConfig(model=raw_model, worker_model=raw_worker_model,
                    reasoning_effort=coerce_effort(crew.get("reasoning_effort")),
                    worker_reasoning_effort=coerce_effort(crew.get("worker_reasoning_effort")))
    cfg = config_cls(
        agent=_build_agent_config(agent_data),
        agents=agents,
    )
    return cfg
'''

class Reader(dict):
    def read(self, key, coerce):
        return coerce(self.get(key))


def test_gateway_loader_executes_once_and_old_patch_upgrades():
    old = NATIVE
    for native, patched in pin._SCOPED[pin.LOADER][2:]:
        old = old.replace(native, patched.replace('_byo_agent_config.member_acp_backend','cfg.agent.member_acp_backend'), 1)
    calls=[]
    def build_agent(d):
        calls.append(d)
        return NS(member_acp_backend=d['backend'])
    ns=dict(Reader=Reader, KiroCrewAgentConfig=NS, _build_agent_config=build_agent,
            _safe_str=lambda x:x if isinstance(x,str) else '', coerce_effort=lambda x:x if x in ('low','high') else '')
    data={'agent':{'backend':'kiro-byo'},'agents':{
        'inherited':{'model':'m','reasoning_effort':'minimal','worker_reasoning_effort':'minimal'},
        'native':{'model':'m','acp_backend':'kas','reasoning_effort':'minimal'},
        'form':{'model':'kiro-byo-type:tiga:multi','reasoning_effort':'high'}}}
    exec(old,ns)
    with pytest.raises(UnboundLocalError): ns['build_config'](data,NS)
    calls.clear()
    fixed=pin.patch_owner(pin.LOADER,NATIVE)
    assert pin.patch_owner(pin.LOADER,old)==fixed
    assert pin.patch_owner(pin.LOADER,fixed)==fixed
    assert inspect(pin.LOADER,old).state=='upgradeable'
    exec(fixed,ns)
    cfg=ns['build_config'](data,NS)
    assert len(calls)==1
    assert cfg.agents['inherited'].reasoning_effort=='minimal'
    assert cfg.agents['inherited'].worker_reasoning_effort=='minimal'
    assert cfg.agents['native'].reasoning_effort==''
    assert cfg.agents['form'].reasoning_effort==''

@pytest.mark.parametrize('pack,form,expected',[('tiga','multi',{'sky','multi','power','glitter'}),('dyna','flash',{'miracle','flash','strong'}),('core','',set())])
@pytest.mark.parametrize('decision_mode',['local','ai'])
def test_session_picker_exact_active_forms_and_concrete_only(pack,form,expected,decision_mode,monkeypatch):
    packs=_packs()
    monkeypatch.setattr('kiro_byo.acp.acp_server.get_policy_pack',packs.get)
    m=ModelSpec('p','P','m','M')
    config=KiroByoConfig(providers=(ProviderSpec('p','P','openai-compatible','https://example.invalid','x',(m,)),),mode_pack=pack,mode_type=form,form_decision_mode=decision_mode,default_model='m')
    previous='kiro-byo-type:tiga:auto'
    session=Session('s','.',previous)
    payload=AcpServer._session_models_payload(session,config)
    concrete=config.public_model_id(m)
    expected_ids={type_selection_id(pack,f) for f in expected}|{concrete}
    assert {x['modelId'] for x in payload['availableModels']}==expected_ids
    assert payload['currentModelId']==(default_type_selection_id(config) if expected else concrete)
    assert {x['value'] for x in AcpServer._model_option(payload)['options']}==expected_ids
