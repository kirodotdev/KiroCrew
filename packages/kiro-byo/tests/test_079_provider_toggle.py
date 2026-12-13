import asyncio
import json
import subprocess
import sys
import types
from pathlib import Path
from tests._ui_sources import read_all_ui
from dataclasses import replace
import pytest
from kiro_byo.models import provider_admin
from kiro_byo.config import load_config, load_catalog_config, ConfigError
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.paths import use_app_home


def setup_catalog(home):
    path = home / 'config' / 'providers.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{'id': p, 'name': p.upper(), 'base_url': 'https://example.invalid/v1',
             'credential_ref': 'provider:'+p, 'models': [{'id':'m','name':'Same','agent_candidate':True}, {'id':'hidden','name':'Hidden'}],
             'hidden_model_ids':['hidden'], 'default_model':'m'} for p in ('a','b')]
    raw={'providers':rows,'default_model':'a/m','credential_schema_version':1}
    path.write_text(json.dumps(raw))
    return path, raw


def test_toggle_reversible_and_identity_isolated(tmp_path):
    path, raw=setup_catalog(tmp_path)
    store=MemoryCredentialStore();store.set('provider:a','fake-a');store.set('provider:b','fake-b')
    with use_app_home(tmp_path):
        before=load_config(store);labels=dict(before._public_model_ids())
        assert len(before.providers)==2
        state=provider_admin.set_provider_enabled('a',False,store=store)
        assert state['enabled'] is False and state['active_model_count']==0
        after=load_config(store)
        assert [p.id for p in after.providers]==['b']
        assert [(m.key) for _,m in after.public_models]==['b/m']
        assert after.resolve_model(labels['a/m']) is None
        assert after.resolve_model('a/m') is None and after.resolve_model('m') is None
        assert after.resolve_catalogue_identity('a/m') is None
        assert after.public_model_id(after.models[0])==labels['b/m']
        assert after.default_model==''
        # Narrowed copies cannot reintroduce models through identity reservations.
        assert replace(after,providers=()).resolve_catalogue_identity('b/m') is None
        assert load_catalog_config()._public_model_ids()==labels
        assert [p['enabled'] for p in provider_admin.list_providers(store=store)]==[False,True]
        assert store.get('provider:a')=='fake-a'
        assert json.loads(path.read_text())['default_model']=='a/m'
        with pytest.raises(ConfigError,match='disabled'):
            provider_admin.set_default_model('a','m',store=store)
        provider_admin.set_provider_enabled('a',True,store=store)
        restored=load_config(store)
        assert restored.default_model=='a/m' and restored._public_model_ids()==labels
        updated=json.loads(path.read_text());updated['providers'][0].pop('enabled')
        assert updated==raw


def test_all_disabled_does_not_read_vault(tmp_path):
    path,raw=setup_catalog(tmp_path)
    for row in raw['providers']:row['enabled']=False
    path.write_text(json.dumps(raw))
    class NoVault:
        def get(self,*args):raise AssertionError('disabled credential read')
    with use_app_home(tmp_path):
        cfg=load_config(NoVault())
        assert not cfg.providers and not cfg.models and not cfg.default_model
        assert not cfg.public_models
        assert cfg.resolve_model('a/m') is None


def test_disabled_duplicate_identity_and_invalid_state_rejected(tmp_path):
    path,raw=setup_catalog(tmp_path)
    raw['providers'][0]['enabled']=False
    raw['providers'][1]['id']='a'
    path.write_text(json.dumps(raw))
    with pytest.raises(ConfigError,match='unique'):load_catalog_config(path)
    raw['providers'][1]['id']='b';raw['providers'][0]['enabled']='false';path.write_text(json.dumps(raw))
    with pytest.raises(ConfigError,match='boolean'):load_catalog_config(path)


def test_crew_route_uses_request_home(tmp_path,monkeypatch):
    crew=types.ModuleType('kiro_crew');crew.__path__=[]
    apps=types.ModuleType('kiro_crew.apps');apps.__path__=[]
    registry=types.ModuleType('kiro_crew.apps.route_registry');registry.AppRoute=lambda *a,**kw:(a,kw)
    for name,mod in [('kiro_crew',crew),('kiro_crew.apps',apps),('kiro_crew.apps.route_registry',registry)]:monkeypatch.setitem(sys.modules,name,mod)
    from Core.backend import routes
    from Core.src.kiro_byo.credential_store import MemoryCredentialStore as CrewStore
    routes._load_runtime_dependencies()
    home=tmp_path/'correct';path,_=setup_catalog(home)
    other=tmp_path/'other';other_path,_=setup_catalog(other)
    monkeypatch.setenv('KIRO_BYO_HOME',str(other));monkeypatch.setattr(routes,'default_credential_store',lambda:CrewStore())
    async def app_home(ctx):return home
    monkeypatch.setattr(routes,'_app_home',app_home)
    class Req:
        method='PUT';match_info={'provider_id':'a'}
        async def json(self):return {'enabled':False}
    resp=asyncio.run(routes.update_provider_enabled(Req(),types.SimpleNamespace(data_dir=home)))
    assert resp.status==200,resp.body
    assert json.loads(path.read_text())['providers'][0]['enabled'] is False
    assert 'enabled' not in json.loads(other_path.read_text())['providers'][0]


def test_crew_ui_switch_and_folded_group():
    source=read_all_ui()
    function=source[source.index('function ProvidersPage('):source.index('\nreturn {ProviderForm,ProvidersPage}')]
    js=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
let first=true,calls=[],reloads=0,notifications=[],invalidations=0;
const fn=vm.runInNewContext('('+process.argv[1]+')',{
 h:(type,props,...children)=>({type,props:props||{},children}),Panel:'Panel',ProviderForm:'ProviderForm',
 useState:v=>{if(first){first=false;return ['',()=>{}]}return [v,()=>{}]},useEffect:()=>{},useRef:v=>({current:v}),
 tr:(k,p)=>p?k+':'+p.v0:k, api:async(path,options)=>calls.push([path,JSON.parse(options.body)]),
 notifyCrewModeChanged:v=>notifications.push(v),invalidateAccountPageCache:()=>invalidations++,alert:e=>{throw Error(e)}
});
let root=fn({providers:[{id:'a',name:'A',models:[]},{id:'b',name:'B',enabled:false,models:[]}],presets:[],onReload:async()=>reloads++});
function walk(n){return n&&typeof n==='object'?[n,...(n.children||[]).flatMap(walk)]:[]}
let nodes=walk(root),switches=nodes.filter(n=>n.props.role==='switch'),group=nodes.find(n=>n.type==='details');
assert.equal(switches.length,2);assert.equal(switches[0].props['aria-checked'],true);assert.equal(switches[1].props['aria-checked'],false);
assert.ok(group);assert.ok(!group.props.open);assert.equal(walk(group).filter(n=>n.props.role==='switch').length,1);
(async()=>{await switches[0].props.onClick();await switches[1].props.onClick();assert.deepEqual(calls,[['/providers/a/enabled',{enabled:false}],['/providers/b/enabled',{enabled:true}]]);assert.equal(reloads,2);assert.deepEqual(notifications,['models','models']);assert.equal(invalidations,2)})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result=subprocess.run(['node','-e',js,function],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr


def test_enabled_model_summary_tracks_real_catalogue_mutations(tmp_path):
    from kiro_byo.diagnostics.overview_state import count_enabled_models, build_overview_snapshot
    setup_catalog(tmp_path)
    store=MemoryCredentialStore()
    def count():
        providers=provider_admin.list_providers(store=store)
        snapshot=build_overview_snapshot(version='0.11.1', app_home=str(tmp_path),
            credential_backend='memory', providers=providers, runtime_capabilities={},
            native_tools=[], integration={}, diagnostics={})
        assert snapshot['model_count']==count_enabled_models(providers)
        assert snapshot['model_count']==sum(p['active_model_count'] for p in providers)
        assert all(p['model_count']==2 for p in providers)
        return snapshot['model_count']
    with use_app_home(tmp_path):
        assert count()==2  # same model ID on separate connections counts twice
        provider_admin.set_provider_model_visibility('a',['hidden'],hidden=False,store=store)
        assert count()==3
        provider_admin.set_provider_enabled('a',False,store=store)
        assert count()==1
        provider_admin.set_provider_model_visibility('b',['m'],hidden=True,store=store)
        assert count()==0
        provider_admin.set_provider_enabled('a',True,store=store)
        assert count()==2
        provider_admin.set_provider_model_visibility('a',['hidden'],hidden=True,store=store)
        assert count()==1
