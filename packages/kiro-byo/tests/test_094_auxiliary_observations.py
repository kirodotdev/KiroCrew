"""Auxiliary calls reuse the host-scoped trace without changing execution."""
from contextlib import contextmanager
from types import SimpleNamespace
import json

import pytest

from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.paths import use_app_home
from kiro_byo.providers import registry
from kiro_byo.providers.base import ChatTurn, ProviderInterrupted, ProviderTransportError
from kiro_byo.runtime.provider_admission import LocalAdmissionError
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore


class Harness(AgentPlanLifecycleMixin):
    pass


def setup(tmp_path, options=None):
    m = ModelSpec('p', 'P', 'm', 'M')
    p = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', '', (m,))
    h = Harness()
    h.runtime_trace = RuntimeTraceStore()
    s = Session('s', '.', 'm', host_options=options or CrewSessionOptions())
    return h, s, p, m


def call(h, s, p, m, *, role='review', observed=True):
    from kiro_byo.diagnostics.runtime_observations import auxiliary_observer
    return registry.chat_completion_turn(p, m.model_id, [], lambda _: None,
        model_spec=m, observation=auxiliary_observer(h, s, p, m, role) if observed else None)


@pytest.mark.parametrize('role', ['subagent', 'review', 'compaction'])
def test_actual_registry_observation_is_single_and_separates_queue(tmp_path, monkeypatch, role):
    from kiro_byo.diagnostics.runtime_observations import retained_execution_evidence
    @contextmanager
    def admit(*args):
        yield SimpleNamespace(wait_ms=250)
    monkeypatch.setattr('kiro_byo.runtime.provider_admission.registry_admission', admit)
    result = ChatTurn('secret response')
    monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=lambda *a, **k: result))
    with use_app_home(tmp_path):
        h, s, p, m = setup(tmp_path, CrewSessionOptions(crew_managed=True, confirmed=True, orchestration_role='worker'))
        assert call(h, s, p, m, role=role) is result
        rows = h.runtime_trace.retained_snapshot()
        assert len(rows) == 1 and rows[0]['event'] == 'provider.auxiliary.completed'
        data = rows[0]['data']
        assert data['role'] == role and data['host_role'] == 'worker'
        assert data['local_queue_ms'] == 250 and data['adapter_entered'] is True
        assert 0 <= data['upstream_elapsed_ms'] < 250
        projection = retained_execution_evidence(rows, [])
        assert projection['models'][0]['outcomes'] == {'adapter_returned': 1}
        assert projection['models'][0]['host_role'] == 'worker'
        assert 'secret response' not in json.dumps(rows)
        call(h, s, p, m, observed=False)
        assert len(h.runtime_trace.retained_snapshot()) == 1


@pytest.mark.parametrize('kind', ['transport', 'interrupted', 'host_race', 'local_capacity'])
def test_auxiliary_failure_keeps_original_exception_and_classification(tmp_path, monkeypatch, kind):
    from kiro_byo.diagnostics.runtime_observations import retained_execution_evidence
    exc = LocalAdmissionError('secret', 123) if kind == 'local_capacity' else ProviderInterrupted('secret') if kind == 'interrupted' else ProviderTransportError('secret')
    with use_app_home(tmp_path):
        h, s, p, m = setup(tmp_path)
        @contextmanager
        def admit(*args):
            if kind == 'local_capacity': raise exc
            yield None
        def fail(*a, **k):
            if kind == 'host_race':
                s.cancel_source = 'client_session_close'
                s.cancel_event.set()
            raise exc
        monkeypatch.setattr('kiro_byo.runtime.provider_admission.registry_admission', admit)
        monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=fail))
        with pytest.raises(type(exc)) as caught: call(h, s, p, m)
        assert caught.value is exc
        rows = h.runtime_trace.retained_snapshot()
        assert len(rows)==1 and 'secret' not in json.dumps(rows)
        item = retained_execution_evidence(rows, [])['models'][0]
        expected = {'transport':'transport', 'interrupted':'control_interrupted', 'host_race':'host_control', 'local_capacity':'local_capacity'}[kind]
        assert item['outcomes'] == {expected:1}
        assert item['adapter_samples'] == (0 if kind=='local_capacity' else 1)
        if kind=='local_capacity': assert item['median_local_queue_ms']==123 and item['median_adapter_elapsed_ms'] is None


@pytest.mark.parametrize('mode', ['temporary','incognito','off','unconfirmed'])
def test_auxiliary_obeys_host_privacy_and_trace_off(tmp_path, monkeypatch, mode):
    options = CrewSessionOptions(memory_mode=mode) if mode in ('temporary','incognito') else CrewSessionOptions(crew_managed=True, confirmed=False) if mode=='unconfirmed' else CrewSessionOptions()
    if mode == 'off': monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','off')
    monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=lambda *a, **k: ChatTurn('ok')))
    with use_app_home(tmp_path):
        h, s, p, m = setup(tmp_path, options)
        assert call(h, s, p, m).text == 'ok'
        assert not h.runtime_trace.path.exists()


def test_trace_failure_does_not_change_adapter_result(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=lambda *a, **k: ChatTurn('ok')))
    with use_app_home(tmp_path):
        h, s, p, m = setup(tmp_path)
        def fail(*a, **k): raise RuntimeError('trace failed')
        monkeypatch.setattr(h, '_runtime_event', fail)
        assert call(h, s, p, m).text == 'ok'


def test_unattributed_cancel_race_is_not_network_failure(tmp_path, monkeypatch):
    from kiro_byo.diagnostics.runtime_observations import retained_execution_evidence
    with use_app_home(tmp_path):
        h, s, p, m = setup(tmp_path)
        def fail(*a, **k):
            s.cancel_event.set()
            raise ProviderTransportError('socket closed')
        monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=fail))
        with pytest.raises(ProviderTransportError): call(h, s, p, m)
        assert retained_execution_evidence(h.runtime_trace.retained_snapshot(), [])['models'][0]['outcomes'] == {'control_interrupted':1}


def test_late_privacy_restriction_blocks_receipt(tmp_path, monkeypatch):
    from dataclasses import replace
    with use_app_home(tmp_path):
        h, s, p, m = setup(tmp_path)
        def finish(*a, **k):
            s.host_options = replace(s.host_options, memory_mode='temporary')
            return ChatTurn('ok')
        monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=finish))
        assert call(h, s, p, m).text == 'ok'
        assert not h.runtime_trace.path.exists()


@pytest.mark.parametrize('role', ['compaction', 'review', 'subagent'])
def test_real_auxiliary_call_sites_emit_one_receipt(tmp_path, monkeypatch, role):
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.runtime.agent_runtime import AgentSpec
    from kiro_byo.cardinal.system import CardinalSystem
    from kiro_byo.cardinal.mode_router import ReviewTarget
    from kiro_byo.session.session_events import append_message
    monkeypatch.setattr(CardinalSystem, 'configured_context_limit', staticmethod(lambda: None))
    monkeypatch.setattr(registry, '_adapter_for_scope', lambda _, *, tool_scope: SimpleNamespace(completion_turn=lambda *a, **k: ChatTurn('result')))
    with use_app_home(tmp_path):
        _, s, p, m = setup(tmp_path)
        server = AcpServer()
        try:
            monkeypatch.setattr(server, '_agent_transition', lambda *a, **kw: None)
            monkeypatch.setattr(server, '_project_agent_state', lambda *a, **kw: None)
            monkeypatch.setattr(server, '_active_tools_for_turn', lambda *a, **kw: [])
            append_message(s, {'role':'user','content':'task'})
            append_message(s, {'role':'assistant','content':'draft'})
            if role == 'compaction':
                assert server._compact_session(s, p, m, '', commit=False) == 'result'
            elif role == 'review':
                out = server._execute_post_stage_impl(s, history_start=0, primary_provider=p, primary_model=m,
                    post_stage=ReviewTarget(p,m,'review'), final_text='draft', tool_calls_total=1, output_tokens=300,
                    execution_guard_halted=False, reasoning_profile=None, routing_signals=None,
                    runtime_mode_context='', on_reasoning=lambda _:None)
                assert out is not None and out.applied
            else:
                _, (task,) = s.agent_registry.begin_plan('s', (AgentSpec(role='worker', objective='Gather', max_turns=2),))
                out = server._run_isolated_subagent(s, task, p, m, reasoning_profile=None,
                    reasoning_signals=None, runtime_mode_context='')
                assert out.status == 'completed'
            rows = [r for r in server.runtime_trace.retained_snapshot() if r['event'].startswith('provider.auxiliary.')]
            assert len(rows)==1 and rows[0]['event']=='provider.auxiliary.completed' and rows[0]['data']['role']==role
        finally:
            server._executor.shutdown()
