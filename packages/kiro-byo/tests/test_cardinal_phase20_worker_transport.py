"""Focused worker identity, approved transport and multi-source coverage tests."""
import json
from pathlib import Path
from unittest.mock import Mock
import ast
import sys
import types
from types import SimpleNamespace

import pytest
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime.mcp_transports import StdioMcpServer, HttpMcpServer, McpJsonRpcError
from kiro_byo.tooling.web_tools import SafeWebClient
from test_cardinal_phase19_worker_search import mirror_scope, OVERLAY


def test_worker_mirror_refuses_missing_execution_key():
    project = Mock(return_value=SimpleNamespace(servers=[], disabled_servers=(), disabled_tools=(),
        allowlist=SimpleNamespace(grants=lambda n: True), agent_spec={'tools':['read']},
        zero_tools=False, derived_spec_snapshot=None))
    with pytest.raises(RuntimeError, match='session key'):
        mirror_scope(project).session_projection('kirocrew-mate-worker')
    project.assert_not_called()


def test_worker_descriptor_refuses_missing_execution_key(monkeypatch):
    tree = ast.parse(OVERLAY.read_text())
    fn = next(x for x in tree.body if isinstance(x, ast.FunctionDef) and x.name == '_project_worker_for_byo')
    mod = types.ModuleType('kiro_crew.mate_worker')
    def worker_session_spec(base, session_key, *, refuse_spec_policy=False, refuse_tool_limits=False, mounted=None):
        return base
    mod.worker_session_spec = worker_session_spec
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    scope = {'Path': Path, 'MATE_WORKER_AGENT': 'kirocrew-mate-worker',
             'kas_agents': SimpleNamespace(resolve_prompt=lambda *a, **kw: 'prompt')}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), '<worker>', 'exec'), scope)
    with pytest.raises(RuntimeError, match='session key'):
        scope[fn.name]({}, Path('.'), '', mounted=False)


@pytest.mark.parametrize('transport', ['stdio', 'http'])
@pytest.mark.parametrize('changed', [True, False])
def test_approved_call_rechecks_catalogue_after_transport_start(monkeypatch, transport, changed):
    schema = {'type': 'object', 'properties': {'url': {'type': 'string'}}}
    manager = McpManager([], share_catalog=False)
    server = StdioMcpServer('sample', 'fixture', [], {}) if transport == 'stdio' else HttpMcpServer('sample', 'https://example.org/mcp', {})
    name = 'mcp__sample__fetch'
    manager.servers['sample'] = server
    manager.bindings[name] = ToolBinding(name, 'sample', 'fetch', 'fetch', schema)
    manager._live_verified_servers.add('sample')
    monkeypatch.setattr(server, 'is_running', lambda: False)
    def start():
        server._era = 'legacy'
        server.tools = [{'name': 'fetch', 'inputSchema': {'type': 'object', 'properties': {'url': {'type': 'integer'}}} if changed else schema}]
    monkeypatch.setattr(server, 'start', start)
    request = Mock(return_value={'content': [{'type': 'text', 'text': 'ok'}]})
    monkeypatch.setattr(server, '_request', request)
    monkeypatch.setattr(manager, '_remember_tools', lambda s: None)
    args = {'url': 'https://example.org/a%2Fb?q=%252F&x=a+b'}
    out = manager.call_with_status(name, args, approved_binding=('sample', 'fetch', schema))
    if changed:
        assert out.is_error and not out.dispatched
        request.assert_not_called()
    else:
        assert not out.is_error and out.dispatched
        assert request.call_args.args[1]['arguments'] == args


def test_http_header_mismatch_does_not_retry_changed_schema(monkeypatch):
    schema = {'type': 'object'}
    manager = McpManager([], share_catalog=False)
    server = HttpMcpServer('sample', 'https://example.org/mcp', {})
    name = 'mcp__sample__fetch'
    manager.servers['sample'] = server
    manager.bindings[name] = ToolBinding(name, 'sample', 'fetch', '', schema)
    server.tools = [{'name': 'fetch', 'inputSchema': schema}]
    server._era = 'modern'
    monkeypatch.setattr(server, 'start', lambda: None)
    monkeypatch.setattr(server, 'is_running', lambda: True)
    monkeypatch.setattr(server, '_tool_param_headers', lambda *a: {})
    request = Mock(side_effect=[McpJsonRpcError(-32020, 'HeaderMismatch'), {'content': []}])
    monkeypatch.setattr(server, '_modern_request', request)
    def refresh():
        server.tools = [{'name': 'fetch', 'inputSchema': {'type':'object','required':['new']}}]
    monkeypatch.setattr(server, '_refresh_modern_tools', refresh)
    result = manager.call_with_status(name, {}, approved_binding=('sample', 'fetch', schema))
    assert result.is_error and request.call_count == 1


def test_multi_source_duplicate_page_does_not_satisfy_coverage(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', 'fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT', 'https://example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT', raising=False)
    client = SafeWebClient()
    calls = []
    def rows(provider, *args):
        calls.append(provider)
        url = 'https://independent.example/report' if provider == 'duckduckgo' else 'https://example.org/report'
        return [{'title':'relevant query', 'url':url}], {}
    monkeypatch.setattr(client, '_search_rows', rows)
    result = json.loads(client.search('relevant query', strategy='multi_source'))
    assert calls == ['brave','searxng','duckduckgo']
    assert len(result['results']) == 2
    assert len(result['results'][0]['provider_matches']) == 2


def test_crew_manager_does_not_publish_partially_discovered_user_server():
    from kiro_byo.acp.acp_server import AcpServer
    manager = AcpServer._mcp_from_params({'mcpServers': [
        {'name':'sample', 'type':'stdio','command':'fixture','args':[],'env':[]},
        {'name':'ready','type':'stdio','command':'fixture','args':[],'env':[]},
    ]}, share_catalog=False)
    try:
        for server in manager.servers.values():
            server.tools = [{'name':'lookup','inputSchema':{'type':'object'}}]
        manager._live_verified_servers.add('ready')
        # One worker completes while the other transport has populated its
        # tools list but not yet completed the manager's startup admission.
        manager._rebuild_bindings()
        assert set(manager.bindings) == {'mcp__ready__lookup'}
        assert not manager.is_live_binding('mcp__sample__lookup')
        assert manager.host_capability_snapshot()['available_tools'] == ['mcp__ready__lookup']
        manager._live_verified_servers.add('sample')
        manager._rebuild_bindings()
        assert manager.is_live_binding('mcp__sample__lookup')
        assert len(manager.tool_specs()) == 2
        manager._live_verified_servers.remove('sample')
        assert not manager.is_live_binding('mcp__sample__lookup')
        assert len(manager.tool_specs()) == 1
        assert manager.host_capability_snapshot()['available_tools'] == ['mcp__ready__lookup']
    finally:
        manager.close()


def test_phase19_owned_mirror_upgrades_without_touching_other_code():
    from kiro_byo.host import crew_shared_patch as shared
    old = shared._KIRO_BYO_MIRROR_PRE_WORKER_KEY
    assert shared._upgrade_owned_mirror_rulings(old) == shared._KIRO_BYO_MIRROR_SHARED
    assert shared._upgrade_owned_mirror_rulings(shared._KIRO_BYO_MIRROR_SHARED) == shared._KIRO_BYO_MIRROR_SHARED
