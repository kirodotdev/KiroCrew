"""RC3 Bot regression: source patch upgrade and two-sided ACP identity assertion.

No Windows runtime is implied by these seam-level tests.  All assertions are
fail-closed and use the exact adapter source distributed by the Core zip.
"""
from __future__ import annotations

import ast
import asyncio
import sys
import types
from types import SimpleNamespace
from pathlib import Path

import pytest

from kiro_byo.host import crew_current_patch as host_patch
from kiro_byo.host import crew_patch_common as shared


CORE = Path(__file__).resolve().parents[1]
ADAPTER_PATH = CORE / 'integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py'


def _adapter():
    """Extract precisely the three testable seams; no full KiroCrew import."""
    tree = ast.parse(ADAPTER_PATH.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'KiroByoHarness')
    selected = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name in {'prepare_session', 'after_session_start', 'session_request', 'adopt_session_spec', 'bind_session_handle'}]
    assert len(selected) == 5
    sandbox = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0),
                               ast.ClassDef(name='Harness', bases=[], keywords=[], body=selected, decorator_list=[])],
                         type_ignores=[])
    ns = {"asyncio": asyncio}
    exec(compile(ast.fix_missing_locations(sandbox), str(ADAPTER_PATH), 'exec'), ns)
    return ns['Harness']()


def _projection(agent='alice'):
    return {'_meta': {'_kiro.dev/session_file': 'test-transcript', 'kiro': {
        'customAgents': [{'id': agent, 'prompt': 'agent prompt', 'tools': []}]}}}


def _modes(agent='alice'):
    return {'modes': {'currentModeId': agent, 'availableModes': [{'id': agent}]}}


def test_all_three_member_gates_are_owned_by_patch():
    capabilities = host_patch._CAPABILITIES['backends_members.py']
    assert 'ACP_BACKENDS_MEMBER_CAPABILITIES' in capabilities
    assert 'ACP_BACKENDS_MEMBER_DISPATCH' in capabilities
    assert 'ACP_BACKENDS_MATE_WORKER_KIT' in capabilities


@pytest.mark.parametrize('has_worker_kit', [False, True])
def test_previous_owned_member_patch_can_upgrade_in_place(has_worker_kit):
    # A small but source-valid member owner with all four target assignments.
    rel = 'src/kiro_crew/agent_sdk/backends_members.py'
    before = '''from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
)
ACP_BACKENDS_MEMBER_CAPABILITIES = frozenset({ACP_BACKEND_KAS})
ACP_BACKENDS_MEMBER_DISPATCH = frozenset({ACP_BACKEND_KAS})
ACP_BACKENDS_MEMBER_PANEL = frozenset({ACP_BACKEND_KAS})
ACP_BACKENDS_MATE_WORKER_KIT = frozenset({ACP_BACKEND_KAS})
'''
    old = shared._add_import_name(before, 'kiro_crew.agent_sdk.backends', 'ACP_BACKEND_KIRO_BYO')
    for name in ['ACP_BACKENDS_MEMBER_DISPATCH', 'ACP_BACKENDS_MEMBER_PANEL']:
        old = shared._add_collection_expr(old, name, 'ACP_BACKEND_KIRO_BYO')
    if has_worker_kit:
        old = shared._add_collection_expr(old, 'ACP_BACKENDS_MATE_WORKER_KIT', 'ACP_BACKEND_KIRO_BYO')
    result = host_patch.inspect(rel, old)
    assert result.state == 'upgradeable', result
    updated = host_patch.patch_text(rel, old)
    assert host_patch.inspect(rel, updated).state == 'patched'
    assert host_patch.patch_text(rel, updated) == updated


def test_foreign_bot_member_patch_is_not_trusted():
    rel = 'src/kiro_crew/agent_sdk/backends_members.py'
    text = '''from kiro_crew.agent_sdk.backends import (ACP_BACKEND_KIRO_BYO,)
ACP_BACKENDS_MEMBER_CAPABILITIES = frozenset({ACP_BACKEND_KIRO_BYO})
ACP_BACKENDS_MEMBER_DISPATCH = frozenset()
ACP_BACKENDS_MEMBER_PANEL = frozenset({ACP_BACKEND_KIRO_BYO})
ACP_BACKENDS_MATE_WORKER_KIT = frozenset()
'''
    # An arbitrary partial state does not get the historical upgrade verdict.
    assert host_patch.inspect(rel, text).state == 'incompatible'


def test_request_binds_projection_identity_and_preserves_other_metadata():
    harness = _adapter()
    params = _projection()
    result, agent = harness.session_request('session/new', params, 'alice', agent_capabilities={})
    assert agent == 'alice'
    assert result['_meta']['kiro']['modeId'] == 'alice'
    assert result['_meta']['_kiro.dev/session_file'] == 'test-transcript'
    assert 'modeId' not in params['_meta']['kiro']
    loaded, _ = harness.session_request('session/load', _projection(), 'alice', agent_capabilities={})
    assert loaded['_meta']['kiro']['modeId'] == 'alice'


@pytest.mark.parametrize('bad', [
    {'_meta': {}},
    {'_meta': {'kiro': {'customAgents': []}}},
    {'_meta': {'kiro': {'customAgents': [{'id': 'a'}, {'id': 'b'}]}}},
    {'_meta': {'kiro': {'customAgents': [{'id': ''}]}}},
])
def test_request_refuses_absent_ambiguous_or_invalid_projection(bad):
    with pytest.raises(RuntimeError):
        _adapter().session_request('session/new', bad, 'alice', agent_capabilities={})


def test_request_refuses_wrong_agent():
    with pytest.raises(RuntimeError, match='differs'):
        _adapter().session_request('session/new', _projection('alice'), 'bob', agent_capabilities={})


@pytest.mark.parametrize('method', ['session/new', 'session/load'])
def test_attested_session_starts_with_right_identity(method):
    del method
    harness = _adapter()
    closed = []
    async def close():
        closed.append(True)
    async def run():
        state = await harness.prepare_session(work_dir='.', agent='alice', model='x', session_key='x',
                                               channel_id='x', memory_mode='x')
        await harness.after_session_start(state, 'session-id', _modes('alice'),
                                         send_request=None, close_session=close)
    asyncio.run(run())
    assert not closed


@pytest.mark.parametrize('response', [
    _modes('bob'),
    {'modes': {'currentModeId': 'alice', 'availableModes': [{'id': 'bob'}]}},
    {'modes': {'currentModeId': 'alice'}},
    {},
])
def test_attestation_closes_invalid_session_before_first_prompt(response):
    harness = _adapter()
    closed = []
    async def close():
        closed.append(True)
    async def run():
        state = await harness.prepare_session(work_dir='.', agent='alice', model='x', session_key='x',
                                               channel_id='x', memory_mode='x')
        with pytest.raises(RuntimeError, match='refused unverified session'):
            await harness.after_session_start(state, 'session-id', response,
                                              send_request=None, close_session=close)
    asyncio.run(run())
    assert closed == [True]


def _mock_crew_spec_verifier(monkeypatch, confirmation):
    """Replace only Crew's digest verifier, not BYO's real adapter source."""
    package = types.ModuleType('kiro_crew')
    package.__path__ = []
    caps = types.ModuleType('kiro_crew.agent_capabilities')
    consumed = types.ModuleType('kiro_crew.agent_capabilities_consumed')
    class CapabilityError(Exception):
        def __init__(self, code):
            self.code = code
            super().__init__(code)
    caps.CapabilityError = CapabilityError
    consumed.confirm_consumed_projection = confirmation
    monkeypatch.setitem(sys.modules, 'kiro_crew', package)
    monkeypatch.setitem(sys.modules, 'kiro_crew.agent_capabilities', caps)
    monkeypatch.setitem(sys.modules, 'kiro_crew.agent_capabilities_consumed', consumed)
    return CapabilityError


def test_saved_member_digest_confirmation_reaches_host_loaded_stamp(monkeypatch):
    seen = []
    def confirm(agent, spec):
        seen.append((agent,spec))
        return ('native_tools',)
    _mock_crew_spec_verifier(monkeypatch, confirm)
    harness = _adapter()
    async def run():
        state = await harness.prepare_session(work_dir='.', agent='alice', model='x',
                                              session_key='x', channel_id='x', memory_mode='x')
        snapshot = {'prompt': 'saved', 'tools': []}
        await harness.adopt_session_spec(state, snapshot)
        handle = SimpleNamespace(confirmed_projection_template='', capability_projection_gaps=())
        harness.bind_session_handle(state, handle)
        return state, handle, snapshot
    state, handle, snapshot = asyncio.run(run())
    assert seen == [('alice', snapshot)]
    assert state['confirmed_template'] == 'alice'
    assert handle.confirmed_projection_template == 'alice'
    assert handle.capability_projection_gaps == ('native_tools',)


def test_saved_member_digest_mismatch_refuses_session(monkeypatch):
    class Failure(Exception):
        code = 'capability_runtime_unverified'
    def confirm(agent, spec):
        raise Failure()
    capability_error = _mock_crew_spec_verifier(monkeypatch, confirm)
    # Raise Crew's actual CapabilityError class (same contract).
    def failing(agent, spec):
        raise capability_error('capability_runtime_unverified')
    sys.modules['kiro_crew.agent_capabilities_consumed'].confirm_consumed_projection = failing
    async def run():
        with pytest.raises(RuntimeError, match='capability_runtime_unverified'):
            await _adapter().adopt_session_spec({'expected_agent': 'alice'}, None)
    asyncio.run(run())


def test_nonmember_spec_does_not_fabricate_loaded_template(monkeypatch):
    _mock_crew_spec_verifier(monkeypatch, lambda agent, spec: None)
    harness = _adapter()
    async def run():
        state = {'expected_agent': 'alice'}
        await harness.adopt_session_spec(state, None)
        handle = SimpleNamespace(confirmed_projection_template='', capability_projection_gaps=())
        harness.bind_session_handle(state, handle)
        return handle
    assert asyncio.run(run()).confirmed_projection_template == ''


def test_missing_requested_agent_is_refused():
    with pytest.raises(RuntimeError, match='identity'):
        asyncio.run(_adapter().prepare_session(work_dir='.', agent=None, model='x',
                                               session_key='x', channel_id='x', memory_mode='x'))
