"""Regression contracts for bounded utility outputs and local title fast path."""
from dataclasses import replace
from types import SimpleNamespace
import asyncio
import os
import re
import zipfile
import pytest
from kiro_byo.cardinal import form_decision as fd
from kiro_byo.host import crew_utility_identity as bridge
from kiro_byo.host.backend_patch import inspect
from kiro_byo.diagnostics.utility_purpose import utility_output_budget
from kiro_byo.config import ProviderSpec
from kiro_byo.providers import xiaomi_mimo
from test_0103_utility_identity import session, model
from crew_utility_source_fixture import previous_patch_state

@pytest.mark.parametrize('purpose,cap', [('chat_title',128),('chat_title_refresh',128),('chat_folders',32),('chat_folder_suggest',32),('stt_endpointing',32),('chat_nav',0),('chat_auto_tag',0),('session_summary',0),('contradiction_check',0),('dynamic_dashboard_card',0)])
def test_small_output_wire_budget(purpose,cap):
    s=session(purpose); m=model(); p=ProviderSpec('mimo','MiMo','xiaomi-mimo-chat','https://example.invalid/v1','',(m,))
    wire,wm,actual=utility_output_budget(s,p,m,'off','',role='lead',tools=[])
    assert actual==cap
    if cap:
        body=xiaomi_mimo._body(wire,m.model_id,[{'role':'user','content':'fixture'}],reasoning_effort=None,thinking_mode='off',model=wm,tools=[])
        assert body['max_completion_tokens']==cap and 'max_tokens' not in body
        assert utility_output_budget(s,replace(p,extra_body={'max_tokens':16}),m,'off','',role='lead',tools=[])[2]==16
    assert p.extra_body=={} and m.max_output_tokens==131072
    s.host_options=replace(s.host_options,attribution_channel='consolidation')
    assert utility_output_budget(s,p,m,'off','',role='lead',tools=[])[2]==0


def test_missing_judge_never_ranks_candidates(monkeypatch):
    monkeypatch.setattr(fd,'collect_offers',lambda *a,**k: pytest.fail('unavailable judge must skip ranking'))
    cfg=SimpleNamespace(form_decision_model='gone',resolve_model=lambda key:None)
    server=SimpleNamespace(_interrupt_requested=lambda s:False)
    initial=object(); audit={}
    assert fd.decide(server,cfg,object(),initial,'Compare alternative algorithms',[],False,[],audit=audit) is initial
    assert audit['reason']=='decision_model_unavailable'

@pytest.mark.parametrize('lang,expected',[('zh-CN','日常问候'),('zh-Hant','日常問候'),('en-US','Greeting'),('ja','挨拶'),('ko','인사'),('','你好'),('fr','')])
def test_local_title_exact_helper_and_exclusions(lang,expected):
    ns={'re':re,'asyncio':asyncio,'_ui_language':lambda:lang,'DEFAULT_TITLE_INSTRUCTIONS':'default','_title_call_settings':lambda:SimpleNamespace(ui_language=lang,instructions='default'),'effective_session_key':lambda slot:'s','_message_attachment_paths':lambda m: m.get('meta',{}).get('files',[])}
    exec(bridge.TITLE_FAST_HELPER,ns)
    helper=ns['_byo_local_greeting_title']
    caps=SimpleNamespace(backend='kiro-byo')
    state=SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda key:SimpleNamespace(capabilities=caps)))
    slot=SimpleNamespace(_app='',linked_session_key=None)
    greeting={'role':'user','content':'你好'}
    async def run():
        assert await helper(state,slot,[greeting])==expected
        for rows in ([{**greeting,'content':'你好，请帮我分析代码'}],[{**greeting,'meta':{'files':['a.txt']}}],[greeting,{'role':'assistant','content':'reply'}],[greeting,greeting]):
            assert await helper(state,slot,rows)==''
        settings=ns['_title_call_settings']; ns['_title_call_settings']=lambda:SimpleNamespace(ui_language=lang,instructions='custom')
        assert await helper(state,slot,[greeting])==''
        ns['_title_call_settings']=settings
        caps.backend='claude'; assert await helper(state,slot,[greeting])==''
        caps.backend='kiro-byo'; slot._app='app'; assert await helper(state,slot,[greeting])==''
    asyncio.run(run())


@pytest.mark.parametrize("archive_env", ["BYO_CREW_SOURCE_ZIP", "BYO_CREW_RC5_SOURCE_ZIP"])
def test_rc5_title_migration_fixed_point_and_scope(archive_env):
    archive=os.getenv(archive_env)
    if not archive: pytest.skip('Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        original=z.read(bridge.TITLE.removeprefix('src/')).decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    if archive_env == "BYO_CREW_SOURCE_ZIP" and inspect(bridge.TITLE,original).state == "patched":
        supplied=original
        original=previous_patch_state(bridge.TITLE,supplied)
        assert bridge.patch_owner(bridge.TITLE,original)==supplied
    old=bridge._patch_identity_owner(bridge.TITLE,original)
    new=bridge.patch_owner(bridge.TITLE,original)
    assert bridge.TITLE_FAST_MARK not in new
    assert bridge.patch_owner(bridge.TITLE,old)==new
    assert bridge.patch_owner(bridge.TITLE,new)==new
    previous=bridge._title_fast(old)
    assert bridge.patch_owner(bridge.TITLE,previous)==new
    assert inspect(bridge.TITLE,previous).state=='upgradeable'
    assert inspect(bridge.TITLE,new).state=='patched'
    assert bridge._function(new,'_generate_title_via_kiro').replace(bridge._TITLE_PRIORITY_NEW,bridge._TITLE_PRIORITY_OLD)==bridge._function(original,'_generate_title_via_kiro')
    assert bridge._function(new,'maybe_refresh_title')==bridge._function(original,'maybe_refresh_title')
    compile(new,bridge.TITLE,'exec')
