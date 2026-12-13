"""Purpose comes from Crew call sites, never user text or a model's answer."""
import asyncio
import os
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import zipfile
import pytest
from kiro_byo.host import crew_utility_identity as bridge, crew_background_budget as budget
from kiro_byo.host.backend_patch import inspect, patch_text
from kiro_byo.host.crew_patch_common import PatchError
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.cardinal.background_reasoning import background_round_controls
from kiro_byo.diagnostics.utility_purpose import admitted_utility_purpose, utility_output_budget, PURPOSES, ECONOMY
from kiro_byo.diagnostics.resource_attribution import public_attribution
from kiro_byo.providers import xiaomi_mimo


def session(purpose='chat_title', **kwargs):
    s=Session('s','.','m',host_options=CrewSessionOptions(crew_managed=True,confirmed=True,attribution_channel='background'), **kwargs)
    s.agent=AgentProjection(agent_id='kirocrew-lite',tools_declared=True,tools=(),allowed_tools=())
    s.active_workload='background';s.active_utility_purpose=purpose
    return s


def model():
    return ModelSpec('mimo','MiMo','mimo-v2.6-flash','MiMo Flash',max_output_tokens=131072,reasoning_supported=True,reasoning_mode='toggle',reasoning_can_disable=True,reasoning_disable_value='disabled')


def test_only_allowlisted_metadata_and_confirmed_lite():
    s=session()
    def param(value):return {'prompt':[{'text':'chat_title'}], '_meta':{'kiro':{'byoUtilitySurface':value}}}
    assert admitted_utility_purpose(s,param('chat_title_refresh'))=='chat_title_refresh'
    assert admitted_utility_purpose(s,param('secret or unknown text'))=='bg_oneliner'
    assert admitted_utility_purpose(s,param({}))==''
    assert admitted_utility_purpose(s,{'prompt':[{'text':'chat_title'}]})==''
    s.host_options=replace(s.host_options,confirmed=False)
    assert admitted_utility_purpose(s,param('chat_title'))==''
    s.host_options=replace(s.host_options,confirmed=True);s.agent=AgentProjection(agent_id='kirocrew')
    assert admitted_utility_purpose(s,param('chat_title'))==''


@pytest.mark.parametrize('purpose',sorted(PURPOSES-ECONOMY))
def test_complex_and_unknown_utility_keep_reasoning(purpose):
    assert background_round_controls(session(purpose),model(),'xiaomi-mimo-chat','on','',role='lead')==('on','','utility_task_strategy_preserved')


def test_consolidation_never_gets_legacy_economy():
    s=session('');s.host_options=replace(s.host_options,attribution_channel='consolidation')
    assert background_round_controls(s,model(),'xiaomi-mimo-chat','on','',role='lead')==('on','','memory_consolidation_preserved')


def test_mimo_wire_title_budget_and_existing_config_unchanged():
    s=session();m=model();p=ProviderSpec('mimo','MiMo','xiaomi-mimo-chat','https://example.invalid/v1','',(m,))
    thinking,effort,_=background_round_controls(s,m,p.type,'on','',role='lead')
    assert thinking=='off'
    wire,wm,cap=utility_output_budget(s,p,m,thinking,effort,role='lead',tools=[])
    assert cap==128 and m.max_output_tokens==131072 and p.extra_body=={}
    body=xiaomi_mimo._body(wire,m.model_id,[{'role':'user','content':'title fixture'}],reasoning_effort=None,thinking_mode=thinking,model=wm,tools=[])
    assert body['max_completion_tokens']==128 and 'max_tokens' not in body and body['thinking']=={'type':'disabled'}
    smaller=replace(p,extra_body={'max_tokens':64})
    assert utility_output_budget(s,smaller,m,thinking,effort,role='lead',tools=[])[2]==64
    for purpose in ('session_summary','dynamic_dashboard_card','contradiction_check','bg_oneliner',''):
        s.active_utility_purpose=purpose
        assert utility_output_budget(s,p,m,'off','',role='lead',tools=[])==(p,m,0)
    s.active_utility_purpose='chat_title';s.thinking_user_set=True
    assert utility_output_budget(s,p,m,'off','',role='lead',tools=[])==(p,m,0)
    s.thinking_user_set=False
    assert utility_output_budget(s,p,m,'on','',role='lead',tools=[])==(p,m,0)
    assert utility_output_budget(s,p,m,'off','',role='lead',tools=[{}])==(p,m,0)
    relay=replace(p,type='openai-compatible')
    assert utility_output_budget(s,relay,m,'off','',role='lead',tools=[])==(relay,m,0)


def test_purpose_record_projection_sanitizes_old_and_unknown():
    row={'request_source':'background','request_source_basis':'agent_id','request_utility_purpose':'chat_title_refresh'}
    assert public_attribution(row)['request_utility_purpose']=='chat_title_refresh'
    assert public_attribution({**row,'request_utility_purpose':'arbitrary text'})['request_utility_purpose']==''
    assert public_attribution({**row,'request_source':'session'})['request_utility_purpose']==''
    assert public_attribution({'is_background_role':True})['request_utility_purpose']==''


def test_contextvar_concurrent_and_cancelled_wrapper():
    # Execute the exact generated wrapper, including retry-scoped context reset.
    import textwrap
    ctx=ContextVar('fixture',default='');seen=[]
    async def run(value,backend='kiro-byo',fail=False):
        async def drive(_):
            await asyncio.sleep(0)
            seen.append((value,ctx.get()))
            if fail: raise asyncio.CancelledError
            return ctx.get()
        ns={'_byo_utility_surface':ctx,'_run':drive,'byo_surface':'','sel_source':value,'session':SimpleNamespace(backend=backend)}
        exec(textwrap.dedent(bridge.WRAPPER),ns)
        try:return await ns['_run_scoped']('m')
        finally: assert ctx.get()==''
    async def main():
        assert await asyncio.gather(run('chat_title'),run('session_summary'),run('other','claude'))==['chat_title','session_summary','']
        with pytest.raises(asyncio.CancelledError):await run('chat_title_refresh',fail=True)
    asyncio.run(main());assert ('chat_title','chat_title') in seen and ('session_summary','session_summary') in seen


def test_uploaded_crew_source_contract():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive: pytest.skip('Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        for name in (budget.OWNER,*bridge.OWNERS):
            original=z.read(name.removeprefix('src/')).decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
            result=patch_text(name,original)
            compile(result,name,'exec')
            assert bridge.MARK in result and patch_text(name,result)==result
            assert inspect(name,result).state=='patched'
            if name==budget.OWNER:assert budget.patch_owner(result)==result
            if name==bridge.TITLE:assert result.count('byo_surface="chat_title_refresh"')==1
