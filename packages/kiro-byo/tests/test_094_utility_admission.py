"""Actual cross-process utility admission; no live provider or user state."""
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from kiro_byo.paths import use_app_home
from kiro_byo.providers.base import ProviderInterrupted


def provider(id='p'):
    return SimpleNamespace(id=id, api_key='secret-never-persist')


def utility_session(**kw):
    agent = SimpleNamespace(agent_id='kirocrew-lite', explicit_zero_tools=True, allowed_tools=())
    return SimpleNamespace(**({'agent': agent, 'active_workload': 'background'} | kw))


def test_scope_and_disabled_path(tmp_path):
    from kiro_byo.runtime.provider_admission import is_utility_round, utility_admission
    assert is_utility_round(utility_session(), role='lead', tools=[])
    assert not is_utility_round(utility_session(), role='worker', tools=[])
    assert not is_utility_round(utility_session(), role='lead', tools=[{}])
    assert not is_utility_round(utility_session(active_workload='knowledge.extract'), role='lead', tools=[])
    assert not is_utility_round(utility_session(agent=None), role='lead', tools=[])
    with use_app_home(tmp_path), utility_admission(provider(), enabled=False, interrupt=lambda: False) as result:
        assert result is None
    assert not list(tmp_path.iterdir())


def test_shared_two_slots_cancel_and_release(tmp_path):
    from kiro_byo.runtime.provider_admission import utility_admission, LocalAdmissionError
    with use_app_home(tmp_path), ExitStack() as stack:
        stack.enter_context(utility_admission(provider(), enabled=True, interrupt=lambda: False))
        stack.enter_context(utility_admission(provider(), enabled=True, interrupt=lambda: False))
        with pytest.raises(LocalAdmissionError) as exc:
            with utility_admission(provider(), enabled=True, interrupt=lambda: False, max_wait=0):
                pytest.fail('third request dispatched')
        assert exc.value.category == 'local_capacity'
        assert exc.value.failover_allowed is False
        assert exc.value.retryable is False
        with utility_admission(provider('other'), enabled=True, interrupt=lambda: False, max_wait=0):
            pass
        cancelled = threading.Event()
        timer = threading.Timer(.08, cancelled.set)
        timer.start()
        try:
            with pytest.raises(ProviderInterrupted):
                with utility_admission(provider(), enabled=True, interrupt=cancelled.is_set):
                    pytest.fail('cancelled request dispatched')
        finally:
            timer.join()
    with use_app_home(tmp_path), utility_admission(provider(), enabled=True, interrupt=lambda: False, max_wait=0):
        pass
    assert all(b'secret-never-persist' not in p.read_bytes() for p in tmp_path.rglob('*.lock'))


def test_cross_process_crash_releases_slot(tmp_path):
    from kiro_byo.runtime.provider_admission import utility_admission, LocalAdmissionError
    child = subprocess.Popen([sys.executable, '-c', """
import sys, time
from types import SimpleNamespace
from pathlib import Path
from kiro_byo.paths import use_app_home
from kiro_byo.runtime.provider_admission import utility_admission
with use_app_home(sys.argv[1]), utility_admission(SimpleNamespace(id='p'), enabled=True, interrupt=lambda: False):
    Path(sys.argv[1], 'ready').touch()
    time.sleep(60)
""", str(tmp_path)])
    try:
        deadline = time.monotonic() + 8
        while not (tmp_path / 'ready').exists() and time.monotonic() < deadline and child.poll() is None:
            time.sleep(.02)
        assert (tmp_path / 'ready').exists()
        with use_app_home(tmp_path), utility_admission(provider(), enabled=True, interrupt=lambda: False):
            with pytest.raises(LocalAdmissionError):
                with utility_admission(provider(), enabled=True, interrupt=lambda: False, max_wait=0):
                    pytest.fail('process slot ignored')
            child.kill(); child.wait(timeout=5)
            with utility_admission(provider(), enabled=True, interrupt=lambda: False, max_wait=1):
                pass
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_release_on_provider_exception_and_no_dispatch_when_cancelled(tmp_path):
    from kiro_byo.runtime.provider_admission import utility_admission
    with use_app_home(tmp_path):
        with pytest.raises(RuntimeError, match='provider failed'):
            with utility_admission(provider(), enabled=True, interrupt=lambda: False):
                raise RuntimeError('provider failed')
        with ExitStack() as stack:
            for _ in range(2):
                stack.enter_context(utility_admission(provider(), enabled=True, interrupt=lambda: False, max_wait=0))
        with pytest.raises(ProviderInterrupted):
            with utility_admission(provider(), enabled=True, interrupt=lambda: True):
                pytest.fail('cancelled request dispatched')


def test_redirected_state_is_local_failure(tmp_path):
    from kiro_byo.runtime.provider_admission import utility_admission, LocalAdmissionError
    outside = tmp_path / 'outside'
    outside.mkdir()
    home = tmp_path / 'home'
    home.mkdir()
    try:
        (home / 'data').symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('symlink unavailable')
    with use_app_home(home), pytest.raises(LocalAdmissionError):
        with utility_admission(provider(), enabled=True, interrupt=lambda: False):
            pytest.fail('redirected state accepted')
    assert not list(outside.iterdir())


def test_actual_round_queue_cancel_and_foreground_bypass(tmp_path, monkeypatch):
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.agent_projection import AgentProjection
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.providers.base import ChatTurn
    from kiro_byo.runtime.provider_admission import utility_admission
    from kiro_byo.runtime import turn_runner

    model = ModelSpec('p', 'P', 'm', 'M')
    spec = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', '', (model,))
    foreground = Session('fg', '.', 'm')
    background = Session('bg', '.', 'm', active_workload='background',
                         agent=AgentProjection(agent_id='kirocrew-lite', tools_declared=True))
    events, dispatched, errors = [], [], []
    queued = threading.Event()

    class Round(AcpServer):
        def __init__(self):
            pass

        def _runtime_event(self, event, session, *, data=None, **kwargs):
            events.append((session.session_id, event, data or {}))
            if event == 'provider.admission.utility' and data['status'] == 'queued':
                queued.set()

    def adapter(*args, **kwargs):
        dispatched.append(kwargs['cache_key'])
        return ChatTurn(text='ok')

    monkeypatch.setattr(turn_runner, 'chat_completion_turn', adapter)

    def call(session):
        return Round()._invoke_provider_round_impl(
            session, step=1, round_role='lead', round_stage='main', round_provider=spec,
            round_model=model, round_effort='', round_thinking='', round_reasoning_signals=None,
            tools=[], runtime_mode_context='', pending_replan_notice='',
            on_text=lambda _: None, on_reasoning=lambda _: None,
        )

    def waiting():
        try:
            with use_app_home(tmp_path):
                call(background)
        except BaseException as exc:
            errors.append(exc)

    with use_app_home(tmp_path), ExitStack() as stack:
        for _ in range(2):
            stack.enter_context(utility_admission(spec, enabled=True, interrupt=lambda: False))
        t = threading.Thread(target=waiting, daemon=True)
        t.start()
        try:
            assert queued.wait(3)
            assert call(foreground).turn.text == 'ok'
            assert dispatched == ['fg']
        finally:
            background.cancel_event.set()
            t.join(3)
        assert not t.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ProviderInterrupted)
        assert not any(s == 'bg' and e == 'provider.round.started' for s, e, _ in events)
    background.cancel_event.clear()
    with use_app_home(tmp_path):
        assert call(background).turn.text == 'ok'
    assert dispatched == ['fg', 'bg']
    assert any(s == 'bg' and e == 'provider.round.started' and 'local_queue_ms' in d for s, e, d in events)


def test_local_capacity_not_health_or_model_failure(tmp_path):
    from kiro_byo.runtime.provider_admission import LocalAdmissionError
    from kiro_byo.models.connection_health import ConnectionHealth
    from kiro_byo.cardinal.recovery_policy import RecoveryPolicy
    from kiro_byo.adaptive_routing import _model_evidence_outcome
    exc = LocalAdmissionError('local queue full', 1)
    assert ConnectionHealth().failure(provider(), exc) == 0
    assert RecoveryPolicy.live_provider_failure(exc, pristine=True, side_effect_risk=False,
           same_model_retries=0, has_fallback=True, can_replan=True).action == 'fail'
    assert _model_evidence_outcome({'outcome': 'error', 'error_category': exc.category}) is None


def test_observation_failure_does_not_lose_slot(tmp_path):
    from kiro_byo.runtime.provider_admission import utility_admission
    def bad(*args):
        raise RuntimeError('trace unavailable')
    with use_app_home(tmp_path), utility_admission(provider(), enabled=True, interrupt=lambda: False, observe=bad):
        pass
    with use_app_home(tmp_path), ExitStack() as stack:
        for _ in range(2):
            stack.enter_context(utility_admission(provider(), enabled=True, interrupt=lambda: False, max_wait=0))
