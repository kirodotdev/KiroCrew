"""Provider ownership and task continuation admission regressions."""
from types import SimpleNamespace
from unittest.mock import Mock

from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentSpec, AgentResult
from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin


def test_unavailable_runtime_does_not_erase_completed_child():
    registry = AgentRegistry()
    _, (task,) = registry.begin_plan('session', (AgentSpec(role='worker', objective='read', tool_policy='read_only'),))
    prior = AgentResult(status='completed', summary='retained result')
    registry.transition(task.task_id, 'running')
    registry.transition(task.task_id, 'completed', result=prior)
    generation = task.generation
    host = SubagentExecutionMixin()
    host._agent_runtime_for_session = Mock(return_value=None)
    session = SimpleNamespace(agent_registry=registry)
    result = host._resume_agent_task_once(session, task.task_id, message='continue')
    assert result.status == 'failed'
    assert task.status == 'completed'
    assert task.result is prior
    assert task.generation == generation
    assert not task.inbox


def test_provider_admission_legacy_import_shares_module_and_dispatch_ticket():
    from kiro_byo.providers import admission
    from kiro_byo.runtime import provider_admission
    assert admission is provider_admission
    assert admission.LocalAdmissionError is provider_admission.LocalAdmissionError
    assert admission._DISPATCH_TICKET is provider_admission._DISPATCH_TICKET


def test_resume_driver_rejects_crew_owned_graph_without_touching_ports():
    from dataclasses import fields
    from kiro_byo.runtime.task_resume import ResumeTaskPorts, resume_agent_task_in_session
    ports = ResumeTaskPorts(**{f.name: Mock(side_effect=AssertionError(f.name)) for f in fields(ResumeTaskPorts)})
    result = resume_agent_task_in_session(ports, SimpleNamespace(crew_graph_owned_seen=True), 't', message='continue')
    assert result.status == 'failed'
    assert 'Crew owns' in result.unresolved[0]
    for f in fields(ports):
        getattr(ports, f.name).assert_not_called()
