"""Prove removals are real while preserving host ownership and local execution."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.cardinal import management_composition as management
from kiro_byo.cardinal import module_manager
from kiro_byo.cardinal.plan_contracts import AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
from kiro_byo.runtime.agent_runtime import AgentRegistry
from kiro_byo.runtime.agent_team import AgentTeamRegistry
from kiro_byo.tooling import format_access


def test_stateless_operations_do_not_instantiate_a_manager(monkeypatch, tmp_path):
    from kiro_byo.cardinal_modules.format_module import formats
    def forbidden(*args, **kwargs):
        pytest.fail('stateless operation instantiated a manager')
    monkeypatch.setattr(module_manager.ModuleManager, '__init__', forbidden)
    store = object()
    providers = [{'id': 'enabled'}, {'id': 'disabled', 'enabled': False}]
    ports = management.ConnectionReadPorts(Mock(return_value=store), Mock(return_value=providers))
    assert management.read_connections(ports, Mock()) == providers
    query = Mock(return_value=['receipt'])
    assert management.read_accounts(local_only=False, local_usage=Mock(), project=lambda p, a: a,
        query=query, connections=ports) == ['receipt']
    query.assert_called_once_with(providers[:1], store)
    assert management.read_accounts(local_only=True, local_usage=lambda: 'local', project=Mock(), query=Mock()) == 'local'
    operation = Mock(return_value='installed')
    assert management.run_mode_operation('tiga', operation, 'fixture') == 'installed'
    operation.assert_called_once_with('tiga', 'fixture')
    monkeypatch.setattr(format_access.catalog, 'installed', lambda _: True)
    inspect = Mock(return_value={'format': 'text'})
    monkeypatch.setattr(formats, 'inspect', inspect)
    path = tmp_path / 'fixture.txt'
    check = Mock()
    assert format_access.read_format('inspect', path, check) == {'format': 'text'}
    inspect.assert_called_once_with(path, check)
    inspect.side_effect = OSError('read denied')
    with pytest.raises(format_access.FormatAccessError, match='read denied'):
        format_access.read_format('inspect', path, check)


class Harness(AgentPlanLifecycleMixin):
    def _project_agent_state(self, *args, **kwargs):
        pass


def local_plan():
    return ExecutionPlan(None, 'review_then_answer', None, (),
        TaskProfile(.8,.8,.9,.2,.2,.0,.2,.8,.3),
        (AgentSpec('lead', 'answer', required=True), AgentSpec('worker', 'research'),
         AgentSpec('review', 'verify', required=True)), max_agents=3, max_parallel=2)


@pytest.mark.parametrize('managed', [False, True])
def test_local_plan_keeps_tasks_but_crew_does_not_create_shadow_board(managed):
    session = SimpleNamespace(session_id='s', events=[], agent_registry=AgentRegistry(),
        team_registry=AgentTeamRegistry(), host_options=CrewSessionOptions(crew_managed=managed, confirmed=managed))
    h = Harness()
    plan = local_plan()
    assert h._begin_agent_plan(session, plan) == plan
    pid = session.active_agent_plan_id
    assert len(session.agent_registry.list(plan_id=pid)) == 3
    assert bool(session.team_registry.for_plan(pid)) is (not managed)
    h._agent_transition(session, 'lead', 'running')
    h._agent_transition(session, 'worker', 'completed')
    h._agent_transition(session, 'review', 'completed')
    h._finalize_agent_plan(session, 'success')
    assert session.active_agent_join_status == 'completed'
    assert session.events[-1]['data']['required_unmet'] == 0


def test_crew_personal_required_review_cannot_be_hidden_by_absent_team():
    session = SimpleNamespace(session_id='s', events=[], agent_registry=AgentRegistry(),
        team_registry=AgentTeamRegistry(), host_options=CrewSessionOptions(crew_managed=True, confirmed=True))
    h = Harness()
    h._begin_agent_plan(session, local_plan())
    assert not session.team_registry.list(session_id='s')
    h._agent_transition(session, 'lead', 'running')
    h._finalize_agent_plan(session, 'success')
    assert session.active_agent_join_status == 'failed'
    assert session.events[-1]['data']['required_unmet'] == 1


def test_crew_session_composition_omits_legacy_board_registry(monkeypatch):
    from kiro_byo.cardinal import session_composition
    monkeypatch.setattr(session_composition, 'new_team_registry', Mock(side_effect=AssertionError('shadow allocation')))
    state = session_composition.session_task_state(crew_managed=True)
    assert state['team_registry'] is None
    session = SimpleNamespace(session_id='s', events=[], **state,
        host_options=CrewSessionOptions(crew_managed=True, confirmed=True))
    assert Harness()._begin_agent_plan(session, local_plan()) == local_plan()
    assert len(session.agent_registry.list()) == 3


@pytest.mark.parametrize('bad_plan', [
    lambda p: replace(p, max_agents=1),
    lambda p: replace(p, agents=(replace(p.agents[0], objective='x'*1025), *p.agents[1:])),
])
def test_plan_bounds_survive_board_removal_without_partial_registration(bad_plan):
    session = SimpleNamespace(session_id='s', events=[], agent_registry=AgentRegistry(),
        team_registry=None, host_options=CrewSessionOptions(crew_managed=True, confirmed=True))
    with pytest.raises(ValueError, match='exceed budget'):
        Harness()._begin_agent_plan(session, bad_plan(local_plan()))
    assert not session.agent_registry.list()
    assert not session.events
