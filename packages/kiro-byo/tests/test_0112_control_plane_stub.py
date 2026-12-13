"""Regression for RC6's core/cron Gateway stubs missing in BYO sessions.

Run actual Crew validator bodies from the supplied archive; no live credentials,
Gateway or paid model required. Only host I/O and the projection data are mocked.
"""
import ast
import os
import sys
import types
import zipfile
from typing import Any, Mapping, Sequence
from types import SimpleNamespace
from pathlib import Path
import pytest
from kiro_byo.host import crew_shared_patch as shared


@pytest.fixture
def crew_validators(monkeypatch):
    archive = os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:
        pytest.skip('original Crew ZIP required')
    with zipfile.ZipFile(archive) as z:
        def tree(path):
            return ast.parse(z.read('kiro_crew/'+path).decode('utf-8-sig'))
        def value(path,name):
            return next(ast.literal_eval(n.value) for n in tree(path).body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in n.targets))
        def functions(path,names,scope):
            nodes=[n for n in tree(path).body if isinstance(n,ast.FunctionDef) and n.name in names]
            assert {n.name for n in nodes}==set(names)
            exec(compile(ast.Module(body=nodes,type_ignores=[]),'<original Crew '+path+'>','exec'),scope)
        def module(name,**values):
            m=types.ModuleType(name);m.__dict__.update(values);monkeypatch.setitem(sys.modules,name,m);return m
        core=value('mcp_cleanup.py','CONTROL_PLANE_SERVERS')
        token_name=value('mcp_gateway/claim.py','STUB_SESSION_TOKEN_ENV')
        per_chat=value('mcp_gateway/session_confinement.py','PER_CHAT_ENV')
        module('kiro_crew.acp.session_mcp',CONTROL_PLANE_SERVERS=core)
        module('kiro_crew.mcp_gateway.session_confinement',PER_CHAT_ENV=per_chat)
        m=module('kiro_crew.mcp_gateway.session_servers',Any=Any,Mapping=Mapping,STUB_SESSION_TOKEN_ENV=token_name)
        functions('mcp_gateway/session_servers.py',{'stub_env_binds'},m.__dict__)
        # Crew's real shareability function, with its real constant sets.
        discovery=tree('mcp_discovery_managed.py')
        names={'_MANAGED_SERVER_SUBCOMMANDS','_MANAGED_SERVER_NAMES','_MANAGED_SERVERS_CALLER_AWARE','managed_server_is_session_bound'}
        nodes=[]
        for n in discovery.body:
            targets=n.targets if isinstance(n,ast.Assign) else [n.target] if isinstance(n,ast.AnnAssign) else []
            if (isinstance(n,ast.FunctionDef) and n.name in names) or any(isinstance(t,ast.Name) and t.id in names for t in targets):nodes.append(n)
        d=module('kiro_crew.mcp_discovery_managed')
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'<Crew managed servers>','exec'),d.__dict__)
        # Plain and expanded broker flag parsing are the actual Crew code.
        hash_scope={'Any':Any,'Sequence':Sequence,'STUB_FLAGS_FLAG':value('mcp_gateway/hashing.py','STUB_FLAGS_FLAG')}
        functions('mcp_gateway/hashing.py',{'expand_stub_flags'},hash_scope)
        c=module('kiro_crew.providers.mirrors.codex',Any=Any,Mapping=Mapping,
            _ACP_BASELINE_TRANSPORT='stdio',STUB_MODULE=value('mcp_gateway/__init__.py','STUB_MODULE'),
            expand_stub_flags=hash_scope['expand_stub_flags'],
            _identity_bound_crew_servers=lambda: frozenset(d._MANAGED_SERVER_NAMES)-frozenset(core))
        functions('providers/mirrors/codex.py',{'_stub_registered_servers','_is_stub_for','is_session_bound_crew_stub'},c.__dict__)
        module('kiro_crew.providers.mirrors.identity',control_plane_instance_env=lambda **kw:{'KIROCREW_BOUND_PORT':'fixture-port'})
    return SimpleNamespace(core=core,token_name=token_name,per_chat=per_chat,codex=c)


def mirror(crew, *, granted=True, disabled=False, zero=False, code=None):
    spec={'tools':[] if zero else ['@'+n for n in crew.core]}
    p=SimpleNamespace(servers=[],disabled_servers=set(crew.core) if disabled else set(),disabled_tools=set(),
        allowlist=SimpleNamespace(grants=lambda n: granted),agent_spec=spec,zero_tools=zero,derived_spec_snapshot=None)
    def with_env(e,env):
        return {**e,'env':[*e['env'],*({'name':k,'value':v} for k,v in env.items())]}
    scope={'AgentConfigMirror':object,'ACP_BACKEND_KIRO_BYO':'kiro-byo','SessionProjection':SimpleNamespace,
        'session_mcp_projection':lambda *a,**kw:p,'control_plane_identity_env':lambda *a,**kw:{},
        'IDENTITY_BOUND_SERVERS':crew.core,'with_env':with_env,
        'managed_mcp_spec_entry':lambda *a,**kw:pytest.fail('must not bypass stub with raw launch'),
        'acp_server_element':lambda *a,**kw:pytest.fail('must not bypass stub')}
    exec(compile('from __future__ import annotations\n'+(code or shared._KIRO_BYO_MIRROR_SHARED),'<BYO mirror>','exec'),scope)
    return scope['KiroByoMirror']()


def stub(crew,name,token='session-A',per_chat=False):
    return {'name':name,'command':'crew-python','args':['-m',crew.codex.STUB_MODULE,'--server',name],
        'env':[{'name':crew.token_name,'value':token}]+([{'name':crew.per_chat,'value':'1'}] if per_chat else [])}


@pytest.mark.parametrize('agent',['ordinary','kirocrew-mate-worker'])
@pytest.mark.parametrize('per_chat',[False,True])
def test_valid_control_plane_stubs_are_not_codex_withheld(crew_validators,agent,per_chat):
    c=crew_validators
    stubs=[stub(c,n,per_chat=per_chat) for n in c.core]
    # Reproduce exact upstream distinction: the public Codex helper excludes
    # control plane by design, while the underlying validator accepts both.
    assert all(not c.codex.is_session_bound_crew_stub(s,'session-A') for s in stubs)
    assert all(c.codex._is_stub_for(s,s['name'],'session-A') for s in stubs)
    result=mirror(c).session_projection(agent,session_key='worker-key',session_token='session-A',stub_server_names=c.core,stub_elements=stubs)
    assert [s['name'] for s in result.params['mcpServers']]==list(c.core)
    for element in result.params['mcpServers']:
        assert element['env'][-1]=={'name':'KIROCREW_BOUND_PORT','value':'fixture-port'}
        assert element['env'][0]=={'name':c.token_name,'value':'session-A'}


@pytest.mark.parametrize('case',['wrong_token','wrong_server','extra_env','wrong_module','no_token','missing','denied','disabled','zero'])
def test_control_plane_stubs_keep_exact_host_restrictions(crew_validators,case):
    c=crew_validators
    entries=[stub(c,n) for n in c.core]; token='session-A'
    if case=='wrong_token':
        for s in entries:s['env'][0]['value']='other-session'
    if case=='wrong_server':
        for s in entries:s['args'][-1]='other-server'
    if case=='extra_env':
        for s in entries:s['env'].append({'name':'FAKE','value':'1'})
    if case=='wrong_module':
        for s in entries:s['args'][1]='untrusted'
    if case=='no_token':token=''
    if case=='missing':entries=[]
    result=mirror(c,granted=case!='denied',disabled=case=='disabled',zero=case=='zero').session_projection('ordinary',session_key='session-key',session_token=token,stub_server_names=c.core,stub_elements=entries)
    assert result.params['mcpServers']==[]


def test_previous_0112_mirror_upgrades_idempotently():
    old=shared._KIRO_BYO_MIRROR_PRE_CONTROL_PLANE_STUBS
    new=shared._KIRO_BYO_MIRROR_SHARED
    assert old!=new
    assert shared._upgrade_owned_mirror_rulings(old)==new
    assert shared._upgrade_owned_mirror_rulings(new)==new
