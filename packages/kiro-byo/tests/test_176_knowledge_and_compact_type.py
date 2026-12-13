"""Offline contract tests: not a live Crew/provider or Windows verification."""
from types import SimpleNamespace
import asyncio
from unittest.mock import AsyncMock
import pytest
from kiro_byo.protocol import parse_type_selection, compact_selection_id, canonical_selection_id
from kiro_byo.host.crew_knowledge_patch import patch_owner, PatchError
from kiro_byo.acp.acp_server import AcpServer
from test_151_crew_session_options import overlay

# Minimal executable fixture matching the public pool's semantic source seam.
SOURCE = '''
ACP_BACKEND_KIRO = "kiro"
class KnowledgeHarnessUnavailable(RuntimeError): pass

def _kiro_fallback(reason):
    return ACP_BACKEND_KIRO

def _get_acp_backend(config=None, *, sessions=None, pick_key=None):
    data = _read_config() if config is None else config
    pick = _extraction_pick.stored_pick(data, pick_key)
    if pick is None:
        selection = backend_from_stored(_section(data, "agent").get("acp_backend"))
    else:
        selection = _extraction_pick.selection(pick, data, sessions)
    resolved = resolve_selected_backend(selection)
    if not capabilities_for(resolved).honors_zero_tool_ban:
        return _kiro_fallback("no tool ban")
    if not capabilities_for(resolved).acp_client_spawnable:
        if _session_path_serves(resolved, sessions):
            return resolved
        return _kiro_fallback("no client")
    return resolved

def _session_path_serves(backend, sessions):
    return sessions == backend
'''

def test_knowledge_pool_guard():
    cfg = {'agent': {'acp_backend': 'kiro-byo'}}
    scope = {'_read_config': lambda: cfg, '_section': lambda d, k: d.get(k, {}),
             'backend_from_stored': lambda x: x, 'resolve_selected_backend': lambda x: x,
             '_extraction_pick': SimpleNamespace(stored_pick=lambda d,k: None),
             'capabilities_for': lambda x: SimpleNamespace(honors_zero_tool_ban=True, acp_client_spawnable=False)}
    rendered = patch_owner(SOURCE)
    assert patch_owner(rendered) == rendered
    exec(rendered, scope)
    assert scope['_get_acp_backend'](sessions='kiro-byo') == 'kiro-byo'
    with pytest.raises(scope['KnowledgeHarnessUnavailable']):
        scope['_get_acp_backend'](sessions='kas')
    with pytest.raises(scope['KnowledgeHarnessUnavailable']):
        scope['_kiro_fallback']('unsafe')
    cfg['agent']['acp_backend'] = 'kiro'
    assert scope['_get_acp_backend']() == 'kiro'
    with pytest.raises(PatchError):
        patch_owner(SOURCE.replace('def _session_path_serves', 'def renamed'))


def test_compact_alias():
    old, short = 'kiro-byo-type:tiga:multi', 'byo:tiga:multi'
    assert parse_type_selection(old) == parse_type_selection(short)
    assert compact_selection_id(old) == short
    assert canonical_selection_id(short) == old
    assert parse_type_selection('byo:multi') is None
    assert compact_selection_id('gpt-5') == 'gpt-5'


def test_knowledge_requires_zero_tools_and_confirmation():
    h = overlay()
    state = {'expected_agent': 'kirocrew-knowledge', 'host_options': {}}
    assert h.session_meta(state, [], zero_tools=True, builtin_tools=())
    with pytest.raises(RuntimeError):
        h.session_meta(state, [], zero_tools=True, builtin_tools=('read',))
    def params(tools, allowed=None):
        return {'_meta': {'kiro': {'customAgents': [{'id': 'kirocrew-knowledge', 'tools': tools, 'allowedTools': allowed}]}}}
    for tools, allowed in [(['*'], None), (None, None), ([], ['read'])]:
        with pytest.raises(RuntimeError):
            h.session_request('session/new', params(tools, allowed), 'kirocrew-knowledge', agent_capabilities={})
        with pytest.raises(ValueError):
            AcpServer._custom_agent_from_params(params(tools, allowed))
    projected, _ = h.session_request('session/new', params([]), 'kirocrew-knowledge', agent_capabilities={})
    assert AcpServer._custom_agent_from_params(projected).explicit_zero_tools
    close = AsyncMock()
    async def check():
        with pytest.raises(RuntimeError, match='zero-tool'):
            await h.after_session_start(state, 'id', {}, send_request=None, close_session=close)
    asyncio.run(check())
    close.assert_awaited_once()


def test_knowledge_default_does_not_use_echo():
    assert AcpServer._knowledge_model_selection(SimpleNamespace(models=[]), '') is None


def test_080_knowledge_pin_is_authoritative_even_when_auto(monkeypatch):
    from kiro_byo.host.crew_linkage import BACKGROUND_MODEL_META
    monkeypatch.setattr(AcpServer, '_background_model_hint', staticmethod(lambda _: 'generic-chat-model'))
    assert AcpServer._knowledge_model_hint({'_meta': {BACKGROUND_MODEL_META: 'knowledge-model'}}) == 'knowledge-model'
    assert AcpServer._knowledge_model_hint({'_meta': {BACKGROUND_MODEL_META: 'auto'}}) == ''
    assert AcpServer._knowledge_model_hint({}) == 'generic-chat-model'
    with pytest.raises(ValueError, match='malformed'):
        AcpServer._knowledge_model_hint({'_meta': {BACKGROUND_MODEL_META: []}})


def test_080_knowledge_rejects_mcp_mount_at_both_boundaries():
    h = overlay()
    state = {'expected_agent': 'kirocrew-knowledge', 'host_options': {}}
    servers = [{'name': 'unexpected', 'command': 'never-run'}]
    with pytest.raises(RuntimeError, match='MCP'):
        h.session_meta(state, servers, zero_tools=True)
    params = {'mcpServers': servers, '_meta': {'kiro': {'customAgents': [{'id': 'kirocrew-knowledge', 'tools': []}]}}}
    with pytest.raises(RuntimeError):
        h.session_request('session/new', params, 'kirocrew-knowledge', agent_capabilities={})
    with pytest.raises(ValueError):
        AcpServer._custom_agent_from_params(params)


def test_080_knowledge_required_inventory():
    import json
    from pathlib import Path
    from kiro_byo.host.crew_knowledge_patch import OWNER, SESSION_OWNER
    root=Path(__file__).resolve().parents[1]/'integration/kiro_crew/current'
    manifest=json.loads((root/'manifest.json').read_text())
    compat=json.loads((root/'compatibility.json').read_text())
    assert {OWNER, SESSION_OWNER} <= set(manifest['files']) & set(compat['generated_files'])


def test_080_knowledge_catalogue_concrete_only_and_no_echo():
    from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
    model = ModelSpec('local', 'Local', 'test-model', 'Test model')
    provider = ProviderSpec('local', 'Local', 'openai-compatible', 'http://127.0.0.1:1/v1', '', (model,))
    cfg = KiroByoConfig((provider,))
    session = SimpleNamespace(agent=SimpleNamespace(agent_id='kirocrew-knowledge'), model='Test model')
    payload = AcpServer._session_models_payload(session, cfg)
    assert [row['modelId'] for row in payload['availableModels']] == ['Test model']
    assert AcpServer._session_models_payload(session, KiroByoConfig(()))['availableModels'] == []


def test_080_compact_current_id_resolves_to_advertised_wire(monkeypatch):
    from kiro_byo.config import KiroByoConfig
    monkeypatch.setattr(AcpServer, '_type_model_entries', classmethod(lambda cls, cfg: [('kiro-byo-type:tiga:multi', 'Multi', 'Multi')]))
    payload = AcpServer.models_payload('byo:tiga:multi', KiroByoConfig(()), include_types=True)
    assert payload['currentModelId'] == 'kiro-byo-type:tiga:multi'
