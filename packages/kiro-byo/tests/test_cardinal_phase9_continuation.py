"""Continuation transactions and cross-owner contract identity."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentResult, AgentRuntime, AgentSpec
from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin


def setup_child():
    registry = AgentRegistry()
    _, (task,) = registry.begin_plan('s', (AgentSpec(role='worker', objective='read', tool_policy='read_only'),))
    registry.pin_model(task.task_id, 'p', 'm')
    runtime = AgentRuntime(registry, max_workers=1)
    prior = AgentResult(status='completed', summary='last confirmed result')
    runtime.submit(task, lambda row: prior).result(timeout=5)
    return registry, task, runtime, prior


def test_resume_rejected_when_shutdown_occurs_during_configuration_lookup():
    registry, task, runtime, prior = setup_child()
    host = SubagentExecutionMixin()
    host._agent_runtime_for_session = Mock(return_value=runtime)
    def config():
        runtime.shutdown(wait=True)
        return SimpleNamespace(providers=[SimpleNamespace(id='p', models=[SimpleNamespace(model_id='m')])])
    host._config = config
    host._run_isolated_subagent = Mock(side_effect=AssertionError('closed executor invoked'))
    before = task.public_dict()
    result = host._resume_agent_task_once(SimpleNamespace(agent_registry=registry), task.task_id, message='continue')
    assert result.status == 'failed'
    assert task.public_dict() == before
    assert task.result is prior


def test_executor_rejects_future_without_consuming_previous_generation(monkeypatch):
    registry, task, runtime, prior = setup_child()
    before = task.public_dict()
    try:
        with monkeypatch.context() as m:
            m.setattr(runtime._executor, 'submit', Mock(side_effect=RuntimeError('injected executor rejection')))
            with pytest.raises(RuntimeError, match='injected executor rejection'):
                runtime.submit(task, Mock(side_effect=AssertionError('not admitted')), continuation_message='new')
        assert task.public_dict() == before
        assert task.result is prior
        assert not task.inbox
    finally:
        runtime.shutdown(wait=True)


def test_continuation_commits_before_worker_observes_generation_and_mailbox():
    registry, task, runtime, prior = setup_child()
    try:
        def runner(row):
            assert row.generation == 1
            assert row.result is None
            assert registry.consume_messages(row.task_id) == ('next',)
            return AgentResult(status='completed', summary='new confirmed result')
        result = runtime.submit(task, runner, continuation_message='next').result(timeout=5)
        assert result.summary == 'new confirmed result'
        assert task.result is result
    finally:
        runtime.shutdown(wait=True)


def test_missing_pinned_model_does_not_discard_previous_result():
    registry, task, runtime, prior = setup_child()
    host = SubagentExecutionMixin()
    host._agent_runtime_for_session = Mock(return_value=runtime)
    host._config = Mock(return_value=SimpleNamespace(providers=[]))
    before = task.public_dict()
    try:
        result = host._resume_agent_task_once(SimpleNamespace(agent_registry=registry), task.task_id, message='continue')
        assert result.status == 'failed'
        assert task.public_dict() == before
        assert task.result is prior
    finally:
        runtime.shutdown(wait=True)


def test_compatibility_imports_preserve_shared_contract_identity():
    from kiro_byo import agent_projection, presentation_language
    from kiro_byo.host import agent_projection as host_projection, crew_workload
    from kiro_byo.runtime import tool_transcript_repair as old_repair
    from kiro_byo.session import tool_transcript_repair as session_repair
    assert agent_projection is host_projection
    assert old_repair is session_repair
    assert presentation_language.background_workload is crew_workload.background_workload
    assert presentation_language.knowledge_source_text is crew_workload.knowledge_source_text


def test_provider_usage_receipt_is_shared_with_account_projection():
    from kiro_byo.accounts import usage
    from kiro_byo.providers import usage_receipt as provider_receipt
    assert usage.usage_receipt is provider_receipt.usage_receipt
    assert usage.merge_receipt is provider_receipt.merge_receipt
    facts = provider_receipt.usage_receipt({'input_tokens': 8, 'cached_tokens': 0, 'cached_tokens_reported': True})
    assert facts['input_tokens'] == 8 and facts['cached_tokens'] == 0
    assert 'output_tokens' not in facts
    totals = {}
    provider_receipt.merge_receipt(totals, facts)
    assert totals['completed_rounds'] == 1 and totals['reported_rounds']['cached_tokens'] == 1
