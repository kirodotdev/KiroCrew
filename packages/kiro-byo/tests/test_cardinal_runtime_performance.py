"""Runtime startup and route-scoped connection evidence; no provider network."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

from kiro_byo.models import connection_health_store as store
from kiro_byo.models.connection_health import ConnectionHealth
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.paths import use_app_home
from kiro_byo.cardinal import mode_router

CORE = Path(__file__).resolve().parents[1]


def provider(i):
    name = f'p{i}'
    return ProviderSpec(name, name, 'openai-compatible', 'https://example.invalid/v1', '',
                        (ModelSpec(name, name, 'm', 'M'),))


def test_acp_import_does_not_eagerly_load_protocol_codecs(tmp_path):
    code = '''import sys
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.providers.registry import adapter_for
from kiro_byo.config import ProviderSpec
prefix = 'kiro_byo.providers.'
module_prefix = 'kiro_byo.providers.wire.'
for name in ('anthropic_messages','cohere_v2','gemini_interactions','responses_api','openai_compatible'):
    assert prefix+name not in sys.modules, name
    assert module_prefix+name not in sys.modules, name
p = ProviderSpec('p','P','anthropic-messages','https://example.invalid','',())
a = adapter_for(p)
assert a.module.__name__ == module_prefix+'anthropic_messages'
assert prefix+'gemini_interactions' not in sys.modules
assert module_prefix+'gemini_interactions' not in sys.modules
from kiro_byo.providers import OpenAICompatibleError
from kiro_byo.providers.openai_compatible import OpenAICompatibleError as Direct
assert OpenAICompatibleError is Direct
from kiro_byo.providers.registry import anthropic_messages
assert anthropic_messages is a.module
'''
    result = subprocess.run([sys.executable, '-S', '-c', code], env={**os.environ,
                            'PYTHONPATH': str(CORE/'src'), 'KIRO_BYO_HOME': str(tmp_path)},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_real_router_reads_health_once(tmp_path):
    providers = tuple(provider(i) for i in range(8))
    config = KiroByoConfig(providers=providers)
    with use_app_home(tmp_path), patch.object(store, '_load', wraps=store._load) as load:
        mode_router.route_model(config, prompt='hello', history=[], has_image=False)
        assert load.call_count == 1
    with use_app_home(tmp_path), patch.object(store, '_load', side_effect=AssertionError('private read')):
        mode_router.route_model(config, prompt='hello', history=[], has_image=False, use_runtime_evidence=False)


def test_batch_matches_single_read_and_refreshes(tmp_path):
    h = ConnectionHealth(durable=True)
    p, q = provider(0), provider(1)
    error = SimpleNamespace(category='timeout', retryable=True)
    with use_app_home(tmp_path), patch.object(store.time, 'time', return_value=1000):
        h.failure(p, error); h.failure(p, error)
        assert h.remaining_many((p,q,p)) == (30.0,0.0,30.0)
        assert h.remaining_many((p,q)) == tuple(h.remaining(x) for x in (p,q))
        h.success(p)
        assert h.remaining_many((p,q)) == (0.0,0.0)
    assert h.remaining_many(()) == ()


def test_batch_isolates_connection_revision_credentials_and_home(tmp_path):
    h = ConnectionHealth(durable=True)
    p = provider(0)
    peers = (p, replace(p, api_key='other'), replace(p, connection_revision='new'),
             replace(p, type='cohere-v2'), replace(p, chat_completions_path='/other'))
    err = SimpleNamespace(category='timeout', retryable=True)
    with patch.object(store.time, 'time', return_value=1000):
        with use_app_home(tmp_path/'a'):
            h.failure(p, err); h.failure(p, err)
            assert h.remaining_many(peers) == (30.0,0.0,0.0,0.0,0.0)
        with use_app_home(tmp_path/'b'):
            assert h.remaining_many(peers) == (0.0,)*5
        with use_app_home(tmp_path/'a'):
            assert h.remaining_many(peers) == (30.0,0.0,0.0,0.0,0.0)
    with use_app_home(tmp_path/'a'), patch.object(store.time, 'time', return_value=1130):
        assert h.remaining_many(peers) == (0.0,)*5


@pytest.mark.parametrize('error', [OSError, ValueError, TimeoutError])
def test_batch_failure_uses_existing_local_fallback_once(tmp_path,error):
    h = ConnectionHealth(durable=True)
    p,q = provider(0),provider(1)
    err = SimpleNamespace(category='timeout', retryable=True)
    with use_app_home(tmp_path):
        h.failure(p,err,now=100); h.failure(p,err,now=101)
        with patch.object(store,'remaining_many',side_effect=error) as read, \
                patch('kiro_byo.models.connection_health.time.monotonic',return_value=102):
            assert h.remaining_many((p,q,p)) == (29.0,0.0,29.0)
            assert read.call_count == 1


def test_non_durable_and_empty_batches_never_read_disk(tmp_path):
    with use_app_home(tmp_path), patch.object(store,'_load',side_effect=AssertionError('disk read')):
        assert ConnectionHealth(durable=True).remaining_many(()) == ()
        assert ConnectionHealth().remaining_many((provider(0),)) == (0.0,)
        assert ConnectionHealth(durable=True).remaining_many((provider(0),), now=1) == (0.0,)


def test_route_keeps_exclusion_and_rechecks_next_pass(tmp_path):
    p,q = provider(0),provider(1)
    config = KiroByoConfig(providers=(p,q))
    h = mode_router.connection_health
    err = SimpleNamespace(category='timeout',retryable=True)
    with use_app_home(tmp_path), patch.object(store.time,'time',return_value=1000):
        h.failure(p,err); h.failure(p,err)
        route = mode_router.route_model(config,prompt='hello',history=[],has_image=False)
        assert route.provider.id == q.id
        assert any(row[0]==p.id and 'cooling' in row[2] for row in route.exclusions)
        assert all(row.provider.id!=p.id for row in route.execution_fallbacks)
        h.success(p)
        route = mode_router.route_model(config,prompt='hello',history=[],has_image=False)
        assert any(row.provider.id==p.id for row in route.candidates)


def test_lazy_registry_keeps_all_transport_bindings():
    from kiro_byo.providers.registry import _ADAPTERS, adapter_for
    from kiro_byo.config import _ALLOWED_TRANSPORTS
    from kiro_byo.providers.base import ProviderError
    assert set(_ADAPTERS)==set(_ALLOWED_TRANSPORTS)
    for transport in _ADAPTERS:
        adapter = adapter_for(replace(provider(0),type=transport))
        assert callable(adapter.module.chat_completion_turn)
        assert callable(adapter.module.chat_completion)
    assert _ADAPTERS['openai-compatible'] is _ADAPTERS['openai-chat-completions']
    assert _ADAPTERS['anthropic-messages'].module is _ADAPTERS['minimax-messages'].module
    with pytest.raises(ProviderError) as raised:
        adapter_for(replace(provider(0),type='unknown'))
    assert not raised.value.failover_allowed


# Exercise the real Lead recovery edge, replacing only Provider I/O and the
# outward ACP/trace sinks. The existing shared counter and TurnPhase remain live.
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.cardinal.cardinal_budget import reserve_provider_round
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.providers.base import ProviderError, ProviderTransportError, ChatTurn
from kiro_byo.runtime.turn_loop_types import _LoopDirective, _ProviderLoopState, _ProviderRoundContext
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.runtime.turn_state import TurnPhase


class _LeadRecoveryHarness(TurnRunnerMixin):
    def __init__(self, failure):
        self.failure = failure
        self.calls = []
        self.events = []
        self.cardinal = SimpleNamespace(reserve_provider_round=reserve_provider_round,
                                        invoke_provider=self.invoke)

    def _cardinal(self):
        return self.cardinal

    def invoke(self, session, **kwargs):
        self.calls.append(kwargs['round_provider'].id)
        if len(self.calls) == 1:
            raise self.failure
        return SimpleNamespace(turn=ChatTurn('fixture result'), elapsed_ms=0.0)

    def _runtime_event(self, event, session, *, data=None, **kwargs):
        self.events.append((event, data))

    def _interrupt_requested(self, session):
        return session.cancel_event.is_set() or session.steer_event.is_set()

    def _finish_interrupted_provider_round(self, *args, **kwargs):
        return _LoopDirective.RETURN


def _lead_round(harness, session, state):
    ctx = _ProviderRoundContext(state.provider, state.model, 'lead', 'planning', '', '', None, [])
    return harness._invoke_provider_loop_round(1, session.session_id, session, state, ctx,
        history_start=0, t_prompt=0.0, routing_decision=None, runtime_mode_context='')


def _lead_fixture(*, failure=None, options=None, candidates=True):
    a, b, c = (provider(i) for i in range(3))
    session = Session('recovery', '.', 'multi', host_options=options or CrewSessionOptions(memory_mode='temporary'))
    state = _ProviderLoopState(a, a.models[0], [(p, p.models[0]) for p in (b,c)] if candidates else [],
                               None, '', '', '', '', step=1)
    harness = _LeadRecoveryHarness(failure or ProviderTransportError('fixture failure'))
    harness._advance_turn_phase(session, state.turn_state, TurnPhase.ROUTE, reason='fixture ready')
    return harness, session, state, a, b, c


@pytest.mark.parametrize('cooled', ['first', 'all', 'none'])
def test_pristine_lead_handoff_refreshes_frozen_candidates(tmp_path, cooled):
    harness, session, state, a, b, c = _lead_fixture()
    h = session.private_connection_health
    with use_app_home(tmp_path), patch.object(store, '_load', side_effect=AssertionError('private shared read')):
        for p in ((b,c) if cooled == 'all' else (b,) if cooled == 'first' else ()):
            h.failure(p, harness.failure); h.failure(p, harness.failure)
        if cooled == 'all':
            with pytest.raises(ProviderTransportError):
                _lead_round(harness, session, state)
            assert state.fallbacks_total == 0
            assert state.provider is a
            assert harness.calls == [a.id]
            assert state.provider_rounds_total == 1
        else:
            expected = c if cooled == 'first' else b
            directive, result = _lead_round(harness, session, state)
            assert directive is _LoopDirective.PRISTINE_FALLBACK and result is None
            assert state.provider is expected
            assert state.fallbacks_total == 1
            assert state.provider_rounds_total == 1
            directive, result = _lead_round(harness, session, state)
            assert directive is _LoopDirective.NONE and result.turn.text == 'fixture result'
            assert harness.calls == [a.id, expected.id]
            assert state.provider_rounds_total == 2


@pytest.mark.parametrize('boundary', ['text','reasoning','tools','side_effect','concrete','nonretryable'])
def test_lead_handoff_does_not_expand_existing_recovery_authority(tmp_path, boundary):
    failure = ProviderError('not recoverable', failover_allowed=False) if boundary == 'nonretryable' else None
    harness, session, state, a, b, c = _lead_fixture(failure=failure, candidates=boundary!='concrete')
    if boundary == 'text': state.round_text_parts.append('visible')
    if boundary == 'reasoning': state.round_reasoning_emitted = True
    if boundary == 'tools': state.tool_calls_total = 1
    if boundary == 'side_effect': state.side_effect_risk_seen = True
    with use_app_home(tmp_path), patch.object(session.private_connection_health, 'remaining_many',
            side_effect=AssertionError('unexpected new fallback observation')):
        if boundary == 'concrete':
            with patch('kiro_byo.runtime.turn_runner.RecoveryPolicy.wait_to_retry', return_value=True):
                directive, _ = _lead_round(harness, session, state)
            assert directive is _LoopDirective.RETRY_SAME_MODEL
        else:
            with pytest.raises(ProviderError):
                _lead_round(harness, session, state)
    assert state.provider is a and state.fallbacks_total == 0
    assert harness.calls == [a.id] and state.provider_rounds_total == 1


@pytest.mark.parametrize('invalid', [(), (30,), (30, float('nan')), (30, -1), (30, False), (30, '0'), TimeoutError('busy')])
def test_handoff_unknown_observation_retains_original_eligible_order(tmp_path, invalid):
    harness, session, state, a, b, c = _lead_fixture()
    kwargs = {'side_effect': invalid} if isinstance(invalid, Exception) else {'return_value': invalid}
    with use_app_home(tmp_path), patch.object(session.private_connection_health, 'remaining_many', **kwargs) as read:
        directive, _ = _lead_round(harness, session, state)
    assert directive is _LoopDirective.PRISTINE_FALLBACK
    assert state.provider is b
    read.assert_called_once_with((b,c), lock_timeout=0.0)


@pytest.mark.parametrize('control', ['cancel_event', 'steer_event'])
def test_handoff_control_arriving_during_observation_prevents_rebinding(tmp_path, control):
    harness, session, state, a, b, c = _lead_fixture()
    def interrupt(*args, **kwargs):
        getattr(session, control).set()
        return (30.0, 0.0)
    with use_app_home(tmp_path), patch.object(session.private_connection_health, 'remaining_many', side_effect=interrupt):
        directive, _ = _lead_round(harness, session, state)
    assert directive is _LoopDirective.RETURN
    assert state.provider is a and state.fallbacks_total == 0
    assert state.provider_rounds_total == 1
    assert not any(event['type'] == 'model/fallback' for event in session.events)
    assert state.mode_fallbacks == [(b, b.models[0]), (c, c.models[0])]


def test_handoff_observes_current_persistent_store_once(tmp_path):
    from kiro_byo.models.connection_health import connection_health
    harness, session, state, a, b, c = _lead_fixture(options=CrewSessionOptions())
    with use_app_home(tmp_path):
        connection_health.failure(b, harness.failure); connection_health.failure(b, harness.failure)
        with patch.object(store, 'remaining_many', wraps=store.remaining_many) as read:
            directive, _ = _lead_round(harness, session, state)
        assert directive is _LoopDirective.PRISTINE_FALLBACK and state.provider is c
        read.assert_called_once_with((b,c), lock_timeout=0.0)


def test_handoff_discards_shared_observation_after_privacy_change(tmp_path):
    from kiro_byo.models.connection_health import connection_health
    harness, session, state, a, b, c = _lead_fixture(options=CrewSessionOptions())
    def restrict(*args, **kwargs):
        session.host_options = CrewSessionOptions(memory_mode='incognito')
        return (30.0, 0.0)
    with use_app_home(tmp_path), patch.object(connection_health, 'remaining_many', side_effect=restrict):
        directive, _ = _lead_round(harness, session, state)
    assert directive is _LoopDirective.PRISTINE_FALLBACK and state.provider is b


def test_handoff_pending_host_options_does_not_add_health_observation(tmp_path):
    harness, session, state, a, b, c = _lead_fixture()
    session.host_options_pending = True
    with use_app_home(tmp_path), patch.object(session.private_connection_health, 'remaining_many',
                                              side_effect=AssertionError('pending observation')):
        directive, _ = _lead_round(harness, session, state)
    assert directive is _LoopDirective.PRISTINE_FALLBACK and state.provider is b


def test_handoff_keeps_existing_auth_exclusion(tmp_path):
    class CredentialError(ProviderError):
        category = 'auth'
        credential_failover_allowed = True
    harness, session, state, a, b, c = _lead_fixture(failure=CredentialError('fixture rejection'))
    state.mode_fallbacks.insert(0, (a, replace(a.models[0], model_id='other')))
    with use_app_home(tmp_path), patch.object(session.private_connection_health, 'remaining_many', return_value=(0.0,0.0)) as read:
        directive, _ = _lead_round(harness, session, state)
    assert directive is _LoopDirective.PRISTINE_FALLBACK and state.provider is b
    read.assert_called_once_with((b,c), lock_timeout=0.0)


def test_handoff_preserves_provider_rank_on_rate_limit(tmp_path):
    class RateLimit(ProviderTransportError):
        category = 'rate_limit'
    harness, session, state, a, b, c = _lead_fixture(failure=RateLimit('fixture limit'))
    state.mode_fallbacks.insert(0, (a, replace(a.models[0], model_id='other')))
    with use_app_home(tmp_path), patch.object(session.private_connection_health, 'remaining_many', return_value=(0.0,0.0,0.0)) as read:
        directive, _ = _lead_round(harness, session, state)
    assert directive is _LoopDirective.PRISTINE_FALLBACK and state.provider is b
    read.assert_called_once_with((b,c,a), lock_timeout=0.0)
