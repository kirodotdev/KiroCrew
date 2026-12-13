"""Worker projection and Crew-native exclusions; original RC6 source is the oracle."""
import ast
import os
import sys
import types
import zipfile
from pathlib import Path
import pytest
from kiro_byo.host import backend_patch
from kiro_byo.host.agent_projection import AgentProjection
from test_151_crew_session_options import OVERLAY
from test_crew_tools_settings_078 import extras


def worker_matcher():
    tree = ast.parse(OVERLAY.read_text(encoding='utf-8'))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_require_worker_projection_match')
    scope = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), '<worker-policy>', 'exec'), scope)
    return scope[fn.name]


@pytest.mark.parametrize('field,value', [('tools',['*']), ('excludedTools',[]),
    ('allowedTools',['shell']), ('mcpServers', {'ops': {'command':'changed'}}),
    ('toolsSettings',{'shell': {'denyByDefault': True}}), ('hooks',{'PreToolUse':[]}),
    ('permissions', {'rules':[]}), ('includeMcpJson',True)])
def test_worker_rejects_policy_changes_between_host_reads(field,value):
    base = {'tools':['read','@ops'], 'excludedTools':['@ops/write'],
            'allowedTools':[], 'mcpServers':{'ops':{'command':'original'}}, 'prompt':'file://prompt.md'}
    with pytest.raises(RuntimeError, match='policy changed'):
        worker_matcher()({**base,field:value},(base,None,('ops',)))


def test_worker_accepts_same_policy_with_resolved_prompt():
    base={'tools':['read','@ops'], 'prompt':'file://prompt.md'}
    worker_matcher()({**base,'prompt':'literal resolved prompt'}, (base,None,('ops',)))


@pytest.mark.parametrize('snapshot',[None,({},), (None,None,())])
def test_worker_missing_snapshot_refuses(snapshot):
    with pytest.raises(RuntimeError, match='snapshot missing'):
        worker_matcher()({'tools':['read']},snapshot)


@pytest.mark.parametrize('ref,denied', [('fsRead',{'read','read_files','list_directory'}),
    ('fsWrite',{'write','edit','delete_file'}), ('executeCmd',{'shell','execute_shell_process','control_shell_process'}),
    ('execute_cmd',{'shell','execute_shell_process','control_shell_process'}),
    ('fs_write',{'write','edit','delete_file'}), ('fs_read',{'read','read_files','list_directory'}),
    ('run_command',{'shell','execute_shell_process','control_shell_process'}),
    ('control_pwsh_process',{'control_shell_process'}), ('fs_append',{'write'})])
def test_crew_native_exclusion_spelling(ref,denied,monkeypatch):
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive: pytest.skip('Crew source archive not supplied')
    name='kiro_crew.platform.tool_names'
    with zipfile.ZipFile(archive) as z:
        source=z.read('kiro_crew/platform/tool_names.py').decode('utf-8-sig')
    module=types.ModuleType(name)
    exec(compile(source,name,'exec'),module.__dict__)
    monkeypatch.setitem(sys.modules,name,module)
    descriptor=extras({'tools':['*'],'excludedTools':[ref,'@ops/remove']}).custom_agents[0]
    policy=AgentProjection(agent_id='test',tools=('*',),excluded_tools=tuple(descriptor['excludedTools']))
    assert not policy.allowed_native_names(denied | {'web_search'}) & denied
    assert policy.allowed_native_names({'web_search'})=={'web_search'}
    assert not policy.allows_mcp(server_name='ops',tool_name='remove',public_name='mcp__ops__remove')
    assert policy.allows_mcp(server_name='ops',tool_name='lookup',public_name='mcp__ops__lookup')


def test_worker_handoff_on_real_crew_create_load_and_previous_patch_upgrade():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive: pytest.skip('Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        for rel in (backend_patch._SESSION_CREATE,backend_patch._SESSION_LOAD):
            source=z.read(rel.removeprefix('src/')).decode('utf-8-sig')
            new=backend_patch.patch_text(rel,source)
            assert 'mirrored.denied_tools)} if self.acp_backend == "kiro-byo" and mirrored is not None' in new
            old=new.replace(backend_patch._BOT_SNAPSHOT_ARG,backend_patch._BOT_SNAPSHOT_PRE_WORKER)
            assert old!=new
            assert backend_patch.inspect(rel,old).state=='upgradeable'
            assert backend_patch.patch_text(rel,old)==new
            assert backend_patch.patch_text(rel,new)==new
            compile(new,rel,'exec')
            # Crew's independent per-call deny path is unchanged.
            assert 'denied_tools = mirrored.denied_tools' in new
            assert 'handle.spec_denied_tools = denied_tools' in new


def test_exact_crew_mcp_denies_are_consumed_by_model_projection_and_member_exception():
    from kiro_byo.host.agent_projection import from_session_params
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    base={'tools':['*']}
    denied=frozenset({('app:office','write__raw'),('kirocrew-dashboard','spawn_run'),('ops','a*b')})
    descriptor=extras(base,byo_mirror_snapshot=(base,None,('app:office','ops','kirocrew-dashboard'),denied)).custom_agents[0]
    assert {tuple(pair) for pair in descriptor['byoDeniedMcpTools']}==denied
    agent=from_session_params({'_meta':{'kiro':{'customAgents':[descriptor]}}})
    s=Session('s','.', 'fixture',host_options=CrewSessionOptions(crew_managed=True,confirmed=True))
    s.agent=agent
    m=s.mcp=McpManager([],share_catalog=False)
    m.servers={n:object() for n in ('app:office','ops','kirocrew-dashboard')}
    m.is_crew_member_mount=lambda n:n=='kirocrew-dashboard'
    m.has_crew_member_mount=lambda:True
    for server,tool,public in [('app:office','write__raw','mcp__app_office__write__raw'),('app:office','lookup','mcp__app_office__lookup'),('ops','a*b','mcp__ops__a_b'),('ops','ab','mcp__ops__ab'),('kirocrew-dashboard','spawn_run','mcp__kirocrew_dashboard__spawn_run')]:
        m.bindings[public]=ToolBinding(public,server,tool,'',{'type':'object'})
        m._live_verified_servers.add(server)
        assert TurnRunnerMixin._mcp_visible_to_agent(s,m.bindings[public])==((server,tool) not in denied)
    s.loaded_tool_names=list(m.bindings)
    offered={t['function']['name'] for t in TurnRunnerMixin._active_tools_for_turn(s)}
    assert {'mcp__app_office__lookup','mcp__ops__ab'}<=offered
    assert not {'mcp__app_office__write__raw','mcp__ops__a_b','mcp__kirocrew_dashboard__spawn_run'} & offered


@pytest.mark.parametrize('raw',[None,{'ops':'write'},[['ops']], [['ops',5]], [['','write']], ['ops/write']])
def test_malformed_mcp_deny_snapshot_not_silently_dropped(raw):
    from kiro_byo.host.agent_projection import from_session_params
    with pytest.raises(ValueError,match='byoDeniedMcpTools'):
        from_session_params({'_meta':{'kiro':{'customAgents':[{'id':'worker','tools':['*'],'byoDeniedMcpTools':raw}]}}})


def test_exact_mcp_denies_persist_and_fresh_projection_replaces_old():
    from kiro_byo.host.agent_projection import from_session_params
    from kiro_byo.session.session_restore_projection import resolve_restored_agent_projection
    old={'id':'worker','tools':['*'],'tools_declared':True,'byoDeniedMcpTools':[['ops','write__raw']]}
    restored=resolve_restored_agent_projection(AgentProjection(),{'agent':old},crew_reprojected_agents=False)
    assert restored.excludes_mcp(server_name='ops',tool_name='write__raw',public_name='mcp__ops__write__raw')
    new=from_session_params({'_meta':{'kiro':{'customAgents':[{'id':'worker','tools':['*'],'byoDeniedMcpTools':[['ops','other']]}]}}})
    assert resolve_restored_agent_projection(new,{'agent':old},crew_reprojected_agents=True) is new
    assert not new.excludes_mcp(server_name='ops',tool_name='write__raw',public_name='mcp__ops__write__raw')
    assert new.excludes_mcp(server_name='ops',tool_name='other',public_name='mcp__ops__other')


def test_exact_mcp_deny_round_trip_through_real_acp_new_and_load():
    from unittest.mock import patch
    from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
    from test_151_crew_session_options import TestCrewSessionOptions
    case=TestCrewSessionOptions()
    case.setUp()
    try:
        params=case.in_band_params()
        params['_meta']['kiro']['customAgents'][0]['byoDeniedMcpTools']=[['ops','write__raw']]
        params['mcpServers']=[{'name':'ops','type':'stdio','command':'fixture'}]
        with patch.object(McpManager,'start_background'):
            reply=case.request('session/new',params)['result']
            sid=reply['sessionId']
            s=case.server.sessions[sid]
            binding=ToolBinding('mcp__ops__write__raw','ops','write__raw','',{})
            assert not case.server._mcp_visible_to_agent(s,binding)
            record=case.server._load_persisted_record(sid)
            assert record['agent']['byoDeniedMcpTools']==[['ops','write__raw']]
            # Reprojected fresh Crew policy is authoritative, not old local denies.
            params['sessionId']=sid
            params['_meta']['kiro']['customAgents'][0]['byoDeniedMcpTools']=[['ops','other']]
            assert 'result' in case.request('session/load',params)
            restored=case.server.sessions[sid]
            assert case.server._mcp_visible_to_agent(restored,binding)
            assert not case.server._mcp_visible_to_agent(restored,ToolBinding('mcp__ops__other','ops','other','',{}))
            restored.mcp.close()
    finally:
        case.doCleanups()


def test_saved_agent_lookup_uses_session_cwd_not_shared_runtime_cwd():
    from unittest.mock import Mock
    from types import SimpleNamespace
    resolver=Mock(return_value=({'tools':['read']},Path('session')))
    result=extras({},resolver=resolver,work_dir=Path('shared-runtime'),session_cwd=Path('session'))
    assert result.custom_agents
    assert resolver.call_args.args[-1]==Path('session')


def test_actual_crew_disabled_tools_union_is_consumed_without_alias_reparse(monkeypatch):
    import re
    from kiro_byo.host.agent_projection import from_session_params
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive: pytest.skip('Crew source archive not supplied')
    def raw_function(z,filename,name):
        tree=ast.parse(z.read('kiro_crew/'+filename).decode('utf-8-sig'))
        return next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
    with zipfile.ZipFile(archive) as z:
        alias=raw_function(z,'mcp_utils.py','mcp_server_alias')
        function=raw_function(z,'acp/session_mcp.py','session_mcp_disabled_tools')
    mod=types.ModuleType('kiro_crew.mcp_utils')
    mod.__dict__['re']=re
    exec(compile(ast.Module(body=[alias],type_ignores=[]),'<crew-alias>','exec'),mod.__dict__)
    monkeypatch.setitem(sys.modules,mod.__name__,mod)
    # _Unread sentinel and external alias ownership lookup are the only
    # environment boundaries substituted; both sources are supplied directly.
    tree=ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),function],type_ignores=[])
    scope={'_UNREAD':object(),'_Unread':type('_Unread',(),{}),'_alias_held_elsewhere':lambda alias:False}
    exec(compile(ast.fix_missing_locations(tree),'<crew-disabled-tools>','exec'),scope)
    spec={'tools':['*'],'mcpServers':{'npm:@office/mcp':{'disabledTools':['write__raw']}}}
    settings={'mcpServers':{'office-mcp':{'disabledTools':['erase']}}}
    denied=scope['session_mcp_disabled_tools']('ordinary',spec=spec,settings=settings)
    assert denied==frozenset({('npm:@office/mcp','write__raw'),('office-mcp','write__raw'),('office-mcp','erase')})
    descriptor=extras(spec,byo_mirror_snapshot=(spec,None,('office-mcp',),denied)).custom_agents[0]
    agent=from_session_params({'_meta':{'kiro':{'customAgents':[descriptor]}}})
    for server,tool in denied:
        assert agent.excludes_mcp(server_name=server,tool_name=tool,public_name='irrelevant')
    assert agent.allows_mcp(server_name='office-mcp',tool_name='read',public_name='mcp__office_mcp__read')
