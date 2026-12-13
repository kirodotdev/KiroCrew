"""Same model spelling, different providers: never merge resource identity."""
from __future__ import annotations
import ast
import json
import os
import re
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.cardinal_identity import _legacy_public_model_ids, _host_fold
from test_0120_native_background_chain import host

MID = 'deepseek-v4.1-flash'


def catalogue(names=(MID, MID), ids=('aliyun', 'deepseek'), mids=(MID, MID)):
    return KiroByoConfig(tuple(ProviderSpec(pid, label, 'openai-compatible',
        'https://example.invalid/v1', '', (ModelSpec(pid,label,mid,name),),stream=False)
        for pid,label,mid,name in zip(ids,('Alibaba Cloud','DeepSeek'),mids,names)), mode_pack='core')


@pytest.mark.parametrize('names',[(MID,MID),(MID,'DeepSeek-V4-1-Flash'),('Alibaba Flash','Official Flash')])
def test_distinct_owners_and_legacy_pin(names):
    c=catalogue(names)
    ids=dict((m.key, key) for key,m in c.public_models)
    assert ids=={f'{p}/{MID}':f'{p}/{MID}' for p in ('aliyun','deepseek')}
    assert len({_host_fold(k) for k in ids.values()})==2
    assert c.resolve_model(MID) is None
    for key,m in c.public_models:
        assert c.resolve_model(key)[1].key==m.key
    assert replace(c,providers=tuple(reversed(c.providers)))._public_model_ids()==ids
    # Disabling one instance cannot make the other inherit its selected ID.
    narrowed=replace(c,providers=(c.providers[1],),identity_catalogue=c.providers)
    assert narrowed.resolve_model(f'aliyun/{MID}') is None
    assert narrowed.resolve_model(f'deepseek/{MID}')[1].provider_id=='deepseek'
    if names==(MID,MID):
        for key,m in _legacy_public_model_ids(c.models).items():
            assert c.resolve_model(m)[1].key==key


def test_folded_qualified_ids_are_also_collision_safe():
    c=catalogue(ids=('Ali.yun','ali-yun'))
    keys=[key for key,_ in c.public_models]
    assert len({_host_fold(k) for k in keys})==2
    assert all(k.startswith('kiro-byo-model:') for k in keys)
    for key,m in c.public_models: assert c.resolve_model(key)[1]==m


def test_actual_crew_catalogue_normalizer():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:pytest.skip('Crew source archive not supplied')
    with ZipFile(archive) as z:
        src=z.read('kiro_crew/model_registry.py').decode('utf-8-sig')
    tree=ast.parse(src)
    wanted={'_normalize_advertised_key','split_effort_suffix','catalog_key'}
    defs=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in wanted]
    assert len(defs)==3
    scope={'re':re,'_PROVIDER_ID_PREFIXES':('global.anthropic.','us.anthropic.','eu.anthropic.','apac.anthropic.','anthropic.'),
           '_EFFORT_SUFFIX_RE':re.compile(r'^(?P<base>[^\[\]]+?)\[(?P<suffix>[^\[\]]+)\]$'),
           '_WINDOW_SUFFIX_RE':re.compile(r'^\d+[mk]?$',re.I)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=defs,type_ignores=[])), 'Crew model_registry.py','exec'),scope)
    c=catalogue((MID,'DeepSeek-V4-1-Flash'))
    native=scope['catalog_key'];old=list(_legacy_public_model_ids(c.models).values())
    assert native(old[0])==native(old[1]) # reproduce native comparison collision
    assert len({native(k) for k,_ in c.public_models})==2


@contextmanager
def local_endpoint():
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));seen.append(body)
            raw=json.dumps({'id':'local','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'ok'},'finish_reason':'stop'}],'usage':{'prompt_tokens':13,'completion_tokens':7,'total_tokens':20}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    server=HTTPServer(('127.0.0.1',0),Handler);thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}/v1',seen
    finally:server.shutdown();server.server_close();thread.join()


def test_real_acp_switches_to_each_distinct_endpoint_and_restores(host):
    with local_endpoint() as (a_url,a),local_endpoint() as (b_url,b):
        c=catalogue();c=replace(c,providers=(replace(c.providers[0],base_url=a_url),replace(c.providers[1],base_url=b_url)))
        with patch.object(host.server,'_config',return_value=c):
            params=host.in_band_params('kirocrew');params['_meta']['kiro-byo/session-options']['attribution_channel']='dashboard'
            row=host.request('session/new',params)['result'];sid=row['sessionId']
            advertised={m['modelId'] for m in row['models']['availableModels']}
            assert {f'aliyun/{MID}',f'deepseek/{MID}'} <= advertised
            for i,p in enumerate(('aliyun','deepseek','aliyun')):
                selected=f'{p}/{MID}'
                res=host.request('session/set_config_option',{'sessionId':sid,'configId':'model','value':selected})
                assert 'result' in res,res
                assert host.server.sessions[sid].model==selected
                result=host.request('session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':'Test model switch'}]})
                assert result['result']['stopReason']=='end_turn',result
                assert (len(a),len(b))==[(1,0),(1,1),(2,1)][i]
                assert host.server.telemetry.recent()[-1]['provider_id']==p
                assert 'result' in host.request('session/load',dict(params,sessionId=sid))
                assert host.server.sessions[sid].model==selected
            assert all(r['model']==MID for r in a+b)


def test_picker_duplicate_name_uses_native_selected_id():
    import shutil
    from kiro_byo.host.model_labels import _script
    playwright=pytest.importorskip('playwright.sync_api')
    exe=shutil.which('chromium') or shutil.which('chromium-browser')
    if not exe:pytest.skip('Chromium unavailable')
    code=_script({}).split('<script id="kiro-byo-crew11-model-labels">',1)[1].split('</script>',1)[0]
    a,b=f'aliyun/{MID}',f'deepseek/{MID}'
    rows=[{'model_name':a,'display_name':MID,'kiro_byo_provider_group':'Alibaba Cloud'},
          {'model_name':b,'display_name':MID,'kiro_byo_provider_group':'DeepSeek'}]
    with playwright.sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=exe,args=['--no-sandbox','--disable-dev-shm-usage'])
        page=browser.new_page()
        page.set_content(f'''<!doctype html><div data-testid="composer-model-chip"><span class="truncate">{MID}</span></div>
        <div role="dialog"><input type="text"><div role="listbox"><div class="flex flex-col">
        <button role="option" aria-selected="true"><span data-model-id="{a}">{MID}</span></button>
        <button role="option" aria-selected="false"><span data-model-id="{b}">{MID}</span></button>
        </div></div></div>''')
        page.evaluate('''rows=>{window.fetch=async url=>String(url).startsWith('/api/models')?{ok:true,json:async()=>rows}:String(url).startsWith('/api/config/kirocrew')?{ok:true,json:async()=>({agent:{acp_backend:'kiro-byo'}})}:{ok:false,status:404,json:async()=>[]}; window.picks=[]; for(const row of document.querySelectorAll('button[role="option"]'))row.addEventListener('click',()=>{window.picks.push(row.querySelector('[data-model-id]').getAttribute('data-model-id')); for(const r of document.querySelectorAll('button[role="option"]'))r.setAttribute('aria-selected',String(r===row));});}''',rows)
        page.evaluate('(code)=>eval(code)',code)
        page.wait_for_function("document.querySelectorAll('[data-kiro-byo-provider-group]').length===2")
        for key in (b,a,b):
            page.locator(f'button[role="option"]:has([data-model-id="{key}"])').click()
            assert page.locator(f'button[role="option"]:has([data-model-id="{key}"])').get_attribute('aria-selected')=='true'
        assert page.evaluate('window.picks')==[b,a,b]
        assert page.locator(f'[data-model-id="{a}"]').inner_text()==MID
        assert page.locator(f'[data-model-id="{b}"]').inner_text()==MID
        browser.close()
