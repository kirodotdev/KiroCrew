from types import SimpleNamespace
import time

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime.turn_runner import TurnRunnerMixin


@pytest.mark.parametrize('mode,include,verified,expected', [
    ('persistent', True, True, True),
    ('incognito', True, True, True),
    ('temporary', True, True, False),
    ('persistent', False, True, False),
    ('persistent', True, False, False),
])
def test_only_live_and_permitted_crew_recall_is_offered(mode, include, verified, expected):
    session = Session(session_id='s', cwd='.', model='offline')
    session.host_options = CrewSessionOptions(memory_mode=mode, include_memory=include,
                                               crew_managed=True, confirmed=True)
    session.native = None
    manager = McpManager([], share_catalog=False)
    manager.servers['kirocrew-core'] = object()
    name = 'mcp__kirocrew-core__memory_recall'
    manager.bindings[name] = ToolBinding(name, 'kirocrew-core', 'memory_recall', 'Recall', {})
    if verified:
        manager._live_verified_servers.add('kirocrew-core')
    session.mcp = manager
    names = [tool['function']['name'] for tool in TurnRunnerMixin._active_tools_for_turn(session)]
    assert (name in names) is expected
    assert session.host_tool_approval_required is True


def test_memory_guidance_requires_actual_host_tool():
    provider = SimpleNamespace(name='offline')
    model = SimpleNamespace(name='offline', model_id='offline')
    absent = AcpServer._runtime_system_message(provider, model)['content']
    present = AcpServer._runtime_system_message(provider, model, crew_memory_available=True)['content']
    assert 'call the available Crew memory_recall tool' not in absent
    assert 'call the available Crew memory_recall tool' in present
    assert 'host approval' in present
    assert 'do not retry' in present


def test_core_live_wait_does_not_wait_for_unrelated_slow_server():
    manager = McpManager([], share_catalog=False)
    class FakeServer:
        def __init__(self, name, delay):
            self.name, self.delay, self.tools = name, delay, []
        def start(self):
            time.sleep(self.delay)
            self.tools = [{'name': 'memory_recall', 'inputSchema': {}}]
        def close(self):
            pass
    manager.servers = {'kirocrew-core': FakeServer('kirocrew-core', 0.02),
                       'slow-other': FakeServer('slow-other', 0.5)}
    manager._ready_event.clear()
    manager._remember_tools = lambda server: None
    started = time.monotonic()
    assert manager.wait_for_live_crew_catalog('kirocrew-core', timeout=0.2)
    assert time.monotonic() - started < 0.2
    assert not manager._ready_event.is_set()


def test_first_prompt_waits_briefly_for_permitted_crew_memory():
    session = Session(session_id='s', cwd='.', model='offline')
    session.host_options = CrewSessionOptions(memory_mode='persistent', include_memory=True,
                                               crew_managed=True, confirmed=True)
    calls = []
    session.mcp = SimpleNamespace(servers={'kirocrew-core': object()},
                                  wait_for_live_crew_catalog=lambda name, timeout: calls.append((name, timeout)))
    TurnRunnerMixin._prepare_crew_memory_for_turn(session)
    assert calls == [('kirocrew-core', 8.0)]
    session.host_options = CrewSessionOptions(memory_mode='temporary', include_memory=False,
                                               crew_managed=True, confirmed=True)
    TurnRunnerMixin._prepare_crew_memory_for_turn(session)
    assert len(calls) == 1
