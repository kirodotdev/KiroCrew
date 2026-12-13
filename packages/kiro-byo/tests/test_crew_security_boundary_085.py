from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_byo.native_tools import NativeToolRuntime
from kiro_byo.runtime.native_tool_dispatch import _native_autoapproved
from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
from kiro_byo.sandbox import SandboxError, create_sandbox
from kiro_byo.web_tools import SafeWebClient, WebToolError


def test_legacy_native_grant_cannot_skip_crew():
    session = SimpleNamespace(host_tool_approval_required=False,
                              agent=SimpleNamespace(auto_approves_native=lambda name: True))
    inv = SimpleNamespace(spec=SimpleNamespace(name='write'))
    assert not _native_autoapproved(session, inv)


def test_legacy_mcp_grant_cannot_skip_crew():
    from kiro_byo.runtime.mcp_client import ToolBinding
    binding = ToolBinding('mcp__test__write', 'test', 'write', 'test',
                          {'type': 'object', 'properties': {}}, {})
    class Harness(McpToolDispatchMixin):
        def _runtime_event(self, *a, **kw): pass
        def _emit_tool_status(self, *a, **kw): pass
        def _mcp_visible_to_agent(self, *a, **kw): return True
        def _emit_tool_call(self, *a, **kw): pytest.fail('host bypass')
        def _request_tool_permission(self, *a, **kw): return False
    session = SimpleNamespace(mcp=SimpleNamespace(bindings={binding.public_name: binding},
                      is_live_binding=lambda name: True), host_tool_approval_required=False,
                      agent=SimpleNamespace(auto_approves_mcp=lambda **kw: True))
    result, _, _ = Harness()._execute_mcp_tool(session, SimpleNamespace(call_id='c', name=binding.public_name), {})
    assert 'Permission denied' in result


def test_partial_scope_grant_rolled_back(tmp_path):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    other = tmp_path / 'other'; other.mkdir()
    runtime = NativeToolRuntime(workspace)
    try:
        with pytest.raises(SandboxError):
            runtime.grant_scope_roots((other, tmp_path / 'missing'))
        assert runtime.sandbox.allowed_roots == (workspace,)
    finally:
        runtime.close()


def test_revoke_missing_directory(tmp_path):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    other = tmp_path / 'other'; other.mkdir()
    box = create_sandbox(workspace)
    granted, added = box.grant_root(other)
    assert added
    other.rmdir()
    box.revoke_root(granted)
    other.mkdir()
    assert not box.root_is_allowed(other)


@pytest.mark.parametrize('relative', ['.git/config', '.git/hooks/pre-commit', '.ssh/.env.example'])
def test_sensitive_paths_independent_of_allowed_roots(tmp_path, relative):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    nested = workspace / 'nested'; nested.mkdir()
    path = nested / relative; path.parent.mkdir(parents=True); path.write_text('fixture')
    box = create_sandbox(workspace, allowed_roots=(path.parent,))
    with pytest.raises(SandboxError):
        box.resolve_read_path(path)


@pytest.mark.parametrize('address', ['224.0.0.1', 'ff02::1'])
def test_multicast_never_public(address):
    assert SafeWebClient._dns_address_kind(address) == 'multicast'
    host = f'[{address}]' if ':' in address else address
    with pytest.raises(WebToolError):
        SafeWebClient()._resolve_public_url(f'http://{host}/')


@pytest.mark.parametrize('mode', ['normal', 'trust_reads', 'trust', 'yolo'])
def test_real_native_dispatch_obeys_crew_verdict(tmp_path, mode, monkeypatch):
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.agent_projection import AgentProjection
    from kiro_byo.providers.base import ToolCall
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin

    class Harness(TurnRunnerMixin, AcpToolBridgeMixin):
        def notify(self, method, params):
            self.events.append((method, params))
        def _runtime_event(self, *args, **kwargs): pass
        def _interrupt_requested(self, session): return False
        def _request_client(self, method, params, **kwargs):
            self.requests.append((method, params))
            return {'outcome': {'outcome': 'selected', 'optionId': self.choice}}
    h = Harness(); h.events = []; h.requests = []; h.choice = 'reject_once'
    session = Session(session_id='s', cwd=str(tmp_path), model='offline')
    session.native = NativeToolRuntime(tmp_path)
    session.agent = AgentProjection(agent_id='agent', tools=('write',), tools_declared=True, allowed_tools=('*',))
    session.host_options = CrewSessionOptions(permission_mode=mode, crew_managed=True, confirmed=True)
    session.host_tool_approval_required = False  # obsolete hint must not weaken gate
    monkeypatch.setattr(session.native.audit, 'record', lambda **kw: None)
    try:
        args = {'path': 'result.txt', 'content': 'fixture'}
        result, _, _ = h._execute_native_tool(session, ToolCall('deny', 'write', '{}'), args)
        assert 'Permission denied' in result
        assert not (tmp_path / 'result.txt').exists()
        assert h.requests[0][0] == 'session/request_permission'
        sent = h.requests[0][1]['toolCall']
        assert sent['rawInput']['path'] == 'result.txt'
        assert sent['rawInput']['content'] == 'fixture'
        assert sent['_meta']['kiro']['toolId'] == 'write'
        h.choice = 'allow_always'
        result, _, _ = h._execute_native_tool(session, ToolCall('allow', 'write', '{}'), args)
        assert (tmp_path / 'result.txt').read_text() == 'fixture'
        h.choice = 'reject_once'
        h._execute_native_tool(session, ToolCall('deny-again', 'write', '{}'), {**args, 'content': 'changed'})
        assert (tmp_path / 'result.txt').read_text() == 'fixture'
        assert len(h.requests) == 3
    finally:
        session.native.close()


def test_previous_owned_mirror_upgrades_without_changing_crew_authority():
    from kiro_byo.host import crew_shared_patch as shared
    old = shared._KIRO_BYO_MIRROR_LEGACY_SHARED
    new = shared._upgrade_owned_mirror_rulings(old)
    assert new == shared._KIRO_BYO_MIRROR_SHARED
    assert 'Crew alone resolves auto-approval' in new
    assert 'every executable native/MCP call reaches Crew' in new
    assert shared._upgrade_owned_mirror_rulings(new) == new
