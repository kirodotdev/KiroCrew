"""Provider-neutral discovery and deployment-bound eligibility, offline only."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.acp.acp_session_state import Session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime.mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME
from kiro_byo.native_specs import NATIVE_TOOL_SPECS
from kiro_byo.native_tools import NativeToolRuntime
from kiro_byo.specialist_router import specialist_candidates, specialist_protocol, choose_task_specialist
from kiro_byo.runtime.turn_runner import TurnRunnerMixin


def _provider(pid, *, binding=True, transport='openai-compatible'):
    profile = (('api_mode', 'chat'), ('speech_protocol', 'chat_assistant_audio')) if binding else (('api_mode', 'chat'),)
    model = ModelSpec(pid, pid, 'same-id', 'Same display name', task_types=('speech_synthesis',),
                      input_modalities=('text',), output_modalities=('audio',),
                      agent_candidate=False, active_profile=profile)
    return ProviderSpec(pid, pid, transport, f'https://{pid}.invalid/v1', '', (model,))


def _native_session(tmp_path, monkeypatch):
    first, second = _provider('first'), _provider('second')
    config = KiroByoConfig((first, second), tool_only=True)
    monkeypatch.setattr('kiro_byo.config.load_config', lambda: KiroByoConfig(()))
    s = Session('fixture', str(tmp_path), 'offline')
    s.native = NativeToolRuntime(tmp_path)
    s.native.refresh_catalogue(config)
    runner = TurnRunnerMixin()
    runner._runtime_event = Mock()
    runner._prepare_native_tool_intents(s, '继续')
    return s, runner, config


def _host(s, bindings):
    manager = McpManager([], share_catalog=False)
    manager.servers = {'fixture': SimpleNamespace()}
    manager.bindings = {row.public_name: row for row in bindings}
    manager.catalog_ready = lambda: True
    s.mcp = manager
    return manager


def _names(result):
    return [row['name'] for row in json.loads(result[0])['loaded']]


def test_same_wire_multiple_providers_no_name_inference():
    a, b, c = _provider('a'), _provider('b'), _provider('c', binding=False)
    cfg = KiroByoConfig((a, b, c))
    assert specialist_candidates(cfg, 'speech_synthesis') == [(a, a.models[0]), (b, b.models[0])]
    assert specialist_protocol(c, c.models[0], 'speech_synthesis') is None
    assert choose_task_specialist(cfg, 'speech_synthesis', model='b/same-id')[0] is b
    with pytest.raises(ValueError):
        choose_task_specialist(cfg, 'speech_synthesis', model='c/same-id')


def test_catalogue_refresh_and_compact_discovery_hint(tmp_path, monkeypatch):
    s, runner, config = _native_session(tmp_path, monkeypatch)
    try:
        tools = {row['function']['name']: row['function'] for row in runner._active_tools_for_turn(s)}
        assert 'synthesize_speech' in tools  # qualified definitions no longer deferred
        assert 'synthesize_speech' in tools[DEFERRED_TOOL_SEARCH_NAME]['description']
        assert 'generate_image' not in tools[DEFERRED_TOOL_SEARCH_NAME]['description'].split('Configured, agent-visible')[-1]
        assert _names(runner._deferred_tool_search_result(s, {'query':'音频'})) == ['synthesize_speech']
        assert 'synthesize_speech' in {row['function']['name'] for row in runner._active_tools_for_turn(s)}
        s.native.refresh_catalogue(replace(config, providers=()))
        runner._prepare_native_tool_intents(s, '继续')
        assert 'synthesize_speech' not in {row['function']['name'] for row in runner._active_tools_for_turn(s)}
        assert _names(runner._deferred_tool_search_result(s, {'query':'synthesize_speech'})) == []
    finally:
        s.native.close()


def test_exact_native_search_does_not_wait_for_mcp(tmp_path, monkeypatch):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        manager = _host(s, [])
        manager.search_tools = Mock(side_effect=AssertionError('unnecessary MCP startup'))
        assert _names(runner._deferred_tool_search_result(s, {'query':'ＳＹＮＴＨＥＳＩＺＥ＿ＳＰＥＥＣＨ'})) == ['synthesize_speech']
        manager.search_tools.assert_not_called()
    finally:
        s.native.close()


def test_both_catalogues_share_limit_and_respect_explicit_filter(tmp_path, monkeypatch):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        b = ToolBinding('mcp__fixture__voice', 'fixture', 'voice', 'Speech synthesis', {'type':'object'})
        _host(s, [b])
        both = runner._deferred_tool_search_result(s, {'query':'speech', 'limit':2})
        assert set(_names(both)) == {'synthesize_speech', b.public_name}
        assert json.loads(both[0])['loaded_count'] == 2
        runner._prepare_native_tool_intents(s, '继续')
        s.loaded_tool_names.clear()
        assert _names(runner._deferred_tool_search_result(s, {'query':'voice', 'limit':1})) == [b.public_name]
        assert not s.active_native_specialists
        assert _names(runner._deferred_tool_search_result(s, {'query':'speech', 'server':'fixture'})) == [b.public_name]
        assert not s.active_native_specialists
    finally:
        s.native.close()


def test_host_tool_visibility_still_blocks_discovery(tmp_path, monkeypatch):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        s.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('read',))
        assert _names(runner._deferred_tool_search_result(s, {'query':'synthesize_speech'})) == []
        assert 'synthesize_speech' not in s.active_native_specialists
        s.agent = replace(s.agent, tools=())
        assert runner._active_tools_for_turn(s) == []
    finally:
        s.native.close()


@pytest.mark.parametrize("tools,excluded,expected", [
    (("read",), (), False),
    (("*",), ("synthesize_speech",), False),
    ((), (), False),
    (("*",), (), True),
])
def test_intent_priming_respects_crew_projection(tmp_path, monkeypatch, tools, excluded, expected):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        s.agent = AgentProjection(agent_id="restricted", tools_declared=True, tools=tools, excluded_tools=excluded)
        runner._prepare_native_tool_intents(s, "Please synthesize speech with text to speech")
        assert ("synthesize_speech" in s.active_native_specialists) is expected
    finally:
        s.native.close()
