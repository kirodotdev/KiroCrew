"""Type route annotations cannot erase already-reported model usage."""
from dataclasses import replace
from types import SimpleNamespace
from dataclasses import asdict
import json

from kiro_byo.runtime import turn_telemetry_builder as builder
from kiro_byo.diagnostics.resource_attribution import record_form
from kiro_byo.cardinal.mode_router import RouteDecision
from kiro_byo.policy_packs import ExecutionPolicy, PolicyDefinition, RoutingProfile, UserPolicySemantics


def _route():
    definition = PolicyDefinition('multi', UserPolicySemantics('Multi', 'Multi', 'desc', 'short'),
                                  ExecutionPolicy(RoutingProfile(0.50, 0.25, 0.25)))
    return RouteDecision('tiga', 'Tiga', 'multi', 'Multi', definition, None,
                         None, None, SimpleNamespace(), (), ())


def _run():
    class State:
        served_provider_id = 'provider'
        served_model_id = 'mimo'
        model = SimpleNamespace(thinking_preference='auto')
        observed_efforts = set()
        observed_thinking_modes = set()
        input_tokens = 5578
        output_tokens = 19
        cached_tokens = 0
        cache_usage_reported = False
        def __getattr__(self, key): return 0
    session = SimpleNamespace(session_id='turn-1', model='tiga:multi',
                              agent=SimpleNamespace(agent_id='kirocrew'))
    return session, State()


def test_type_route_drawer_exception_does_not_discard_paid_token_accounting(monkeypatch):
    def broken_drawer(*a, **kw):
        raise RuntimeError('private prompt not in diagnostic')
    monkeypatch.setattr(builder, 'route_diagnostics', broken_drawer)
    session, state = _run()
    t = builder.build_turn_telemetry(session, state, outcome='success',
                  completed_at=1795139560.0, total_ms=3000, first_ms=1.0,
                  routing_decision=_route(), reasoning_summary=lambda _: 'auto')
    assert (t.input_tokens, t.output_tokens, t.requested_model) == (5578, 19, 'tiga:multi')
    assert t.route_diagnostics == {'status': 'projection_failed', 'error_type': 'RuntimeError'}
    assert record_form(asdict(t)) == {'kind':'form','pack':'tiga','policy':'multi','basis':'turn_route'}
    assert 'private prompt' not in json.dumps(asdict(t))
    assert isinstance(json.dumps(asdict(t)), str)


def test_type_policy_digest_exception_does_not_discard_paid_tokens(monkeypatch):
    def broken_sha(*a, **kw):
        raise ValueError('private string should never appear')
    monkeypatch.setattr(builder, 'execution_policy_sha256', broken_sha)
    monkeypatch.setattr(builder, 'route_diagnostics', lambda *a, **kw: {'status':'ok'})
    session, state = _run()
    t = builder.build_turn_telemetry(session, state, outcome='success',
                  completed_at=1795139560.0, total_ms=3000, first_ms=1.0,
                  routing_decision=_route(), reasoning_summary=lambda _: 'auto')
    assert t.policy_execution_sha256 == ''
    assert t.route_diagnostics == {'status': 'ok'}
    assert t.input_tokens == 5578 and t.output_tokens == 19


def test_retired_replay_does_not_discard_paid_usage(monkeypatch):
    monkeypatch.setattr(builder, 'route_diagnostics', lambda *a, **kw: {'status': 'ok'})
    session, state = _run()
    t = builder.build_turn_telemetry(session, state, outcome='success',
        completed_at=1795139560.0, total_ms=3000, first_ms=1.0,
        routing_decision=_route(), reasoning_summary=lambda _: 'auto')
    assert (t.input_tokens, t.output_tokens) == (5578, 19)
    assert t.route_replay_snapshot is None
    assert 'private replay payload' not in json.dumps(asdict(t))
