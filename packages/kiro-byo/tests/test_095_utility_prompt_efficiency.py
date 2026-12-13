"""Keep Crew's actual task intact while omitting irrelevant utility UI guidance."""
from types import SimpleNamespace
import pytest
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.host.crew_turn_context import extend_crew_context
from kiro_byo.cardinal.context_budget import _token_estimate


@pytest.mark.parametrize('text', ['Name the conversation: 你好', 'Generate a dashboard chart widget', 'Summarize the memory about browser and artifact tools'])
def test_explicit_tool_free_utility_omits_interactive_guidance(text):
    s = SimpleNamespace(agent=AgentProjection(agent_id='kirocrew-lite', tools_declared=True),
                        active_workload='background', messages=[], crew_artifact_tools_requested=True,
                        crew_subagent_tools_requested=True, crew_subagent_status_requested=True)
    result = extend_crew_context('EXPLICIT POLICY CONTEXT', s, SimpleNamespace(mode_pack='dyna'), None, text, lambda *_: True)
    assert 'EXPLICIT POLICY CONTEXT' in result
    assert 'KiroCrew' in result and 'Kiro BYO' in result
    assert 'kirocrew-lite' in result
    assert 'host task' in result.lower()
    assert 'mcwidget' not in result and 'subagents rather' not in result
    assert not s.crew_artifact_tools_requested and not s.crew_subagent_tools_requested and not s.crew_subagent_status_requested
    assert len(result) < 550


@pytest.mark.parametrize('agent,workload', [
    (AgentProjection(agent_id='kirocrew-lite', tools_declared=True), 'knowledge.extract'),
    (AgentProjection(agent_id='kirocrew-lite', tools_declared=False), 'background'),
    (AgentProjection(agent_id='kirocrew-lite', tools_declared=True, tools=('read',)), 'background'),
    (AgentProjection(agent_id='kirocrew-lite', tools_declared=True, allowed_tools=('read',)), 'background'),
    (AgentProjection(agent_id='custom', tools_declared=True), 'background'),
    (AgentProjection(agent_id='kirocrew-lite', tools_declared=True), 'chat'),
])
def test_nonutility_keeps_full_context(agent, workload):
    s = SimpleNamespace(agent=agent, active_workload=workload, messages=[])
    result = extend_crew_context('', s, SimpleNamespace(), None, '普通对话', lambda *_: True)
    assert 'subagents rather' in result and 'interactive UI' in result
