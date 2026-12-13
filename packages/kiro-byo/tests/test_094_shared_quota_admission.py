"""Explicit quota groups: real OS leases, no network or account credentials."""
import json
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from kiro_byo.paths import use_app_home
from kiro_byo.runtime.provider_admission import (LocalAdmissionError, provider_admission,
                                        admitted_dispatch)
from kiro_byo.providers.base import ProviderInterrupted, ChatTurn


def policy(home, *, limit=3, reserve=1):
    path = home / 'data' / 'provider_admission_policy.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'version': 1, 'groups': [
        {'id': 'account-a', 'connections': ['p', 'q'], 'max_in_flight': limit,
         'foreground_reserved': reserve}]}), encoding='utf-8')
    return path


def provider(id='p'):
    return SimpleNamespace(id=id, api_key='never-write-this')


def lease(p='p', utility=False, interrupt=lambda: False, max_wait=0, **kw):
    return provider_admission(provider(p), utility=utility, interrupt=interrupt, max_wait=max_wait, **kw)


def test_unconfigured_does_not_throttle_foreground(tmp_path):
    with use_app_home(tmp_path), ExitStack() as stack:
        for _ in range(40):
            assert stack.enter_context(lease()) is None
        assert not list(tmp_path.iterdir())


def test_shared_account_and_foreground_reservation(tmp_path):
    policy(tmp_path)
    with use_app_home(tmp_path), ExitStack() as stack:
        for p in ('p', 'q'):
            a = stack.enter_context(lease(p, True))
            assert a.scope == 'explicit_quota_group' and a.slots == 2
        with pytest.raises(LocalAdmissionError):
            with lease('q', True):
                pytest.fail('utility consumed reserved slot')
        stack.enter_context(lease('q'))
        with pytest.raises(LocalAdmissionError):
            with lease('p'):
                pytest.fail('account total exceeded')
        assert stack.enter_context(lease('other')) is None
    with use_app_home(tmp_path), lease('q'):
        pass
    assert all(b'never-write-this' not in p.read_bytes() for p in tmp_path.rglob('*.lock'))


def test_foreground_can_use_all_capacity(tmp_path):
    policy(tmp_path, limit=3, reserve=2)
    with use_app_home(tmp_path), ExitStack() as stack:
        stack.enter_context(lease('p', True))
        with pytest.raises(LocalAdmissionError):
            with lease('q', True):
                pytest.fail('reserve bypassed')
        stack.enter_context(lease('p'))
        stack.enter_context(lease('q'))
        with pytest.raises(LocalAdmissionError):
            with lease('q'):
                pytest.fail('total exceeded')


def test_single_slot_and_cancelled_wait(tmp_path):
    policy(tmp_path, limit=1, reserve=0)
    stopped = threading.Event()
    with use_app_home(tmp_path), lease('p', True):
        timer = threading.Timer(.05, stopped.set)
        timer.start()
        try:
            with pytest.raises(ProviderInterrupted):
                with lease('q', interrupt=stopped.is_set, max_wait=2):
                    pytest.fail('cancelled request dispatched')
        finally:
            timer.join()
    with use_app_home(tmp_path), lease('q', True):
        pass


@pytest.mark.parametrize('bad', [
    {'version':1,'groups':[{'id':'a','connections':['p'],'max_in_flight':True,'foreground_reserved':0}]},
    {'version':1,'groups':[{'id':'a','connections':['p'],'max_in_flight':2,'foreground_reserved':2}]},
    {'version':1,'groups':[{'id':'a','connections':['p'],'max_in_flight':2,'foreground_reserved':0},
                           {'id':'b','connections':['p'],'max_in_flight':2,'foreground_reserved':0}]},
    {'version':2,'groups':[]},
])
def test_invalid_policy_fails_locally(tmp_path, bad):
    path = policy(tmp_path); path.write_text(json.dumps(bad))
    events=[]
    with use_app_home(tmp_path), pytest.raises(LocalAdmissionError) as err:
        with lease(observe_group=lambda status, ms, group: events.append(status)):
            pytest.fail('invalid explicit policy silently bypassed')
    assert err.value.category == 'local_capacity' and not err.value.retryable
    assert events == ['local_policy_invalid']


def test_redirected_policy(tmp_path):
    path=policy(tmp_path); outside=tmp_path/'outside.json'
    path.rename(outside)
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip('symlink unavailable')
    with use_app_home(tmp_path), pytest.raises(LocalAdmissionError):
        with lease():
            pytest.fail('redirected policy read')


def test_cross_process_group_and_crash_release(tmp_path):
    policy(tmp_path, limit=1, reserve=0)
    child=subprocess.Popen([sys.executable,'-c', '''
import sys,time
from pathlib import Path
from types import SimpleNamespace
from kiro_byo.paths import use_app_home
from kiro_byo.runtime.provider_admission import provider_admission
with use_app_home(sys.argv[1]), provider_admission(SimpleNamespace(id='p'), utility=False, interrupt=lambda:False):
    Path(sys.argv[1], 'ready').touch(); time.sleep(60)
''',str(tmp_path)])
    try:
        deadline=time.monotonic()+8
        while not (tmp_path/'ready').exists() and time.monotonic()<deadline and child.poll() is None:
            time.sleep(.02)
        assert (tmp_path/'ready').exists()
        with use_app_home(tmp_path), pytest.raises(LocalAdmissionError):
            with lease('q'):
                pytest.fail('other process did not hold shared group slot')
        child.kill(); child.wait(timeout=5)
        with use_app_home(tmp_path), lease('q'):
            pass
    finally:
        if child.poll() is None: child.kill()
        child.wait(timeout=5)


def test_registry_entry_enforces_group_and_no_double_admission(tmp_path, monkeypatch):
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.providers import registry
    policy(tmp_path, limit=1, reserve=0)
    model=ModelSpec('p','P','m','M')
    spec=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','',(model,))
    dispatched=[]
    class Adapter:
        def completion_turn(self,*args,**kwargs):
            dispatched.append('call'); return ChatTurn(text='ok')
    monkeypatch.setattr(registry,'_adapter_for_scope',lambda _, **kw:Adapter())
    def call(interrupt=lambda:False):
        return registry.chat_completion_turn(spec,'m',[],lambda _:None,should_interrupt=interrupt)
    with use_app_home(tmp_path), provider_admission(spec,utility=False,interrupt=lambda:False,max_wait=0):
        with admitted_dispatch(spec):
            assert call().text=='ok'
            # Ticket cannot be reused. A second call is blocked and cancelable.
            start=time.monotonic()
            with pytest.raises(ProviderInterrupted):
                call(lambda:time.monotonic()-start>.05)
        start=time.monotonic()
        with pytest.raises(ProviderInterrupted):
            call(lambda:time.monotonic()-start>.05)
    with use_app_home(tmp_path):
        assert call().text=='ok'
    assert dispatched==['call','call']


def test_real_round_and_registry_share_single_slot(tmp_path, monkeypatch):
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.agent_projection import AgentProjection
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.providers import registry
    policy(tmp_path, limit=1, reserve=0)
    model=ModelSpec('p','P','m','M')
    spec=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','',(model,))
    session=Session('utility','.', 'm', active_workload='background',
                    agent=AgentProjection(agent_id='kirocrew-lite',tools_declared=True))
    events=[]
    class Round(AcpServer):
        def __init__(self): pass
        def _runtime_event(self, event, session, *, data=None, **kwargs):
            events.append((event,data or {}))
    class Adapter:
        def completion_turn(self,*args,**kwargs):
            # The real registry must reuse the existing round lease, and it
            # must be held until the provider adapter finishes.
            with pytest.raises(LocalAdmissionError):
                with lease('q'):
                    pytest.fail('round did not hold shared group slot')
            return ChatTurn(text='ok')
    monkeypatch.setattr(registry,'_adapter_for_scope',lambda _, **kw:Adapter())
    with use_app_home(tmp_path):
        result=Round()._invoke_provider_round_impl(
            session,step=1,round_role='lead',round_stage='main',round_provider=spec,
            round_model=model,round_effort='',round_thinking='',round_reasoning_signals=None,
            tools=[],runtime_mode_context='',pending_replan_notice='',
            on_text=lambda _:None,on_reasoning=lambda _:None)
        assert result.turn.text=='ok'
        with lease('q'): pass
    assert any(e=='provider.admission.group' and d['status']=='admitted' and d['utility'] for e,d in events)
    assert any(e=='provider.round.started' and d['admission_scope']=='explicit_quota_group' for e,d in events)
