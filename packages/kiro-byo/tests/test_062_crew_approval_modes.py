"""Crew approval modes remain host-owned, distinct from Conductor ownership."""
from types import SimpleNamespace

import pytest

from kiro_byo.acp.acp_session_state import Session
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph
from kiro_byo.runtime.native_tool_dispatch import _native_autoapproved
from kiro_byo.native_tools import NativePermissionEngine, PermissionDecision
from kiro_byo.native_specs import NativeRuntimePolicy


@pytest.mark.parametrize('crew_mode', ['normal', 'trust_reads', 'trust', 'yolo'])
def test_crew_mode_never_becomes_local_autoapproval(crew_mode):
    """Before fix: a saved-agent grant could skip Crew under any UI mode."""
    session = Session(session_id='s', cwd='.', model='demo')
    # The host chooses its mode and resolves it at the real tool-approval gate.
    # A forged UI label is deliberately not an authorization credential.
    session.host_mode_label = crew_mode
    session.agent = SimpleNamespace(auto_approves_native=lambda tool: True)
    call = SimpleNamespace(spec=SimpleNamespace(name='write', capability='fs_write'))
    assert session.host_tool_approval_required is True
    assert _native_autoapproved(session, call) is False


def test_conductor_mode_is_not_an_approval_level():
    session = SimpleNamespace(agent=SimpleNamespace(agent_id='default'),
                              host_work_link={}, mcp=None, crew_graph_owned_seen=False)
    session.conductor_mode = True  # appearance without Crew ownership evidence
    assert not crew_owns_task_graph(session)
    session.agent.agent_id = 'kirocrew-conductor'
    assert crew_owns_task_graph(session)


def test_acp_host_gate_option_does_not_advertise_legacy_bypass():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.config import KiroByoConfig
    session = Session(session_id='s', cwd='.', model='demo')
    options = AcpServer._config_options(session, KiroByoConfig(providers=()))
    gate = next(option for option in options if option['id'] == 'host_tool_approval')
    assert gate['currentValue'] == 'required'
    assert {option['value'] for option in gate['options']} == {'required'}
