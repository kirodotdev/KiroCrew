"""Actual local HTTP and durable disk boundaries; no external charges."""
import http.server
import socket
import threading
import uuid
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

import pytest
from kiro_byo.resource_contracts import ProviderSpec
from kiro_byo.providers import registry
from kiro_byo.providers.base import ProviderError
from kiro_byo.providers.admission import admitted_dispatch
from kiro_byo.paths import use_app_home
from kiro_byo.session.durable_runs import DurableRunStore
from kiro_byo.cardinal.recovery_policy import RecoveryPolicy
from kiro_byo import provider_products, specialized_transport


@pytest.fixture(autouse=True)
def enforce_commercial_scope(monkeypatch):
    monkeypatch.setattr(provider_products, "COMMERCIAL_SCOPE_ENFORCED", True)
    monkeypatch.setattr(specialized_transport, "COMMERCIAL_SCOPE_ENFORCED", True)


@contextmanager
def endpoint(status):
    calls=[]
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_POST(self):
            calls.append(self.rfile.read(int(self.headers['Content-Length'])))
            if status=='disconnect':
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close(); return
            if status=='truncated':
                self.send_response(200); self.send_header('Content-Length','1000'); self.end_headers()
                self.wfile.write(b'{'); return
            if status=='stream':
                body=b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
                self.send_response(200); self.send_header('Content-Type','text/event-stream'); self.end_headers(); self.wfile.write(body); return
            self.send_response(status); self.end_headers(); self.wfile.write(b'{}')
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try: yield f'http://127.0.0.1:{server.server_port}/v1',calls
    finally: server.shutdown(); server.server_close(); thread.join()


@pytest.mark.parametrize('status',['disconnect','truncated','stream',503,429])
def test_real_post_uncertainty(tmp_path,status):
    with endpoint(status) as (url,calls), use_app_home(tmp_path):
        p=ProviderSpec('p','fixture','openai-compatible',url,'fake',(),stream=status=='stream')
        with pytest.raises(ProviderError) as err:
            registry.chat_completion_turn(p,'model',[{'role':'user','content':'test'}],lambda _:None)
        assert len(calls)==1
        assert err.value.outcome_unknown is (status!=429)
        if status!=429:
            assert not err.value.retryable and not err.value.failover_allowed
            assert RecoveryPolicy.live_provider_failure(err.value,pristine=True,side_effect_risk=False,same_model_retries=0,has_fallback=True,can_replan=True).action=='fail_closed'


def active_run(store):
    run=store.create_run('s'); rid=run['run_id']
    step=store.start_step(rid,kind='turn')['step_id']
    attempt=store.start_attempt(rid,step)['attempt_id']
    return rid,step,attempt


def test_unknown_receipt_survives_checkpoint_rotation_and_restart(tmp_path):
    store=DurableRunStore(tmp_path)
    rid,step,attempt=active_run(store); receipt=uuid.uuid4().hex
    kw=dict(step_id=step,attempt_id=attempt)
    store.checkpoint(rid,name='provider_round_admitted',data={'round_id':receipt},**kw)
    for _ in range(70): store.checkpoint(rid,name='observation',**kw)
    fresh=DurableRunStore(tmp_path); record=fresh.get(rid)
    assert all(cp['name']!='provider_round_admitted' for cp in record['checkpoints'])
    assert fresh.restart_recovery_state(record)=='unknown_side_effect'
    assert fresh.recovery_rejection(record,strategy='resume')
    with pytest.raises(ValueError): fresh.checkpoint(rid,name='provider_round_admitted',data={'round_id':uuid.uuid4().hex},**kw)
    with pytest.raises(ValueError): fresh.finalize_turn(rid,status='completed',**kw)
    fresh.finalize_turn(rid,status='failed',**kw)
    assert fresh.get(rid)['recovery_state']=='unknown_side_effect'
    from kiro_byo.diagnostics.run_diagnostics import diagnose_run
    assert diagnose_run(fresh.get(rid))['provider_execution']=={'response':0,'rejected_or_unsent':0,'unconfirmed':1,'uncertain':True}
    assert fresh.recovery_rejection(fresh.get(rid),strategy='replan')


def test_settled_round_can_complete_but_not_settle_twice(tmp_path):
    store=DurableRunStore(tmp_path); rid,step,attempt=active_run(store)
    kw=dict(step_id=step,attempt_id=attempt,data={'round_id':uuid.uuid4().hex,'result':'response'})
    store.checkpoint(rid,name='provider_round_admitted',**kw)
    store.checkpoint(rid,name='provider_round_settled',**kw)
    with pytest.raises(ValueError): store.checkpoint(rid,name='provider_round_settled',**kw)
    store.finalize_turn(rid,status='completed',step_id=step,attempt_id=attempt)
    assert store.get(rid)['status']=='completed'


@pytest.mark.parametrize('url,key,purpose,allowed',[
    ('https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1','sk-sp-fake','unspecified',False),
    ('https://coding.dashscope.aliyuncs.com/v1','sk-sp-fake','interactive_agent',True),
    ('https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1','sk-fake','interactive_agent',False),
    ('https://dashscope.aliyuncs.com/compatible-mode/v1','sk-sp-fake','interactive_agent',False),
    ('https://dashscope.aliyuncs.com/compatible-mode/v1','sk-fake','unspecified',True),
    ('https://relay.invalid/v1','sk-sp-fake','unspecified',True),
    ('https://tokenhub.tencentmaas.com/plan/v3','sk-tp-fake','unspecified',False),
    ('https://tokenhub.tencentmaas.com/plan/v3','sk-tp-fake','interactive_agent',True),
    ('https://tokenhub.tencentmaas.com/v1','sk-usage-fake','unspecified',True),
    ('https://api.kimi.com/coding/v1','sk-kimi-fake','unspecified',False),
    ('https://api.kimi.ai/coding/v1','sk-kimi-fake','interactive_agent',True),
])
def test_commercial_gate_before_adapter(tmp_path,url,key,purpose,allowed):
    from kiro_byo.providers.base import ChatTurn
    p=ProviderSpec('p','fixture','openai-compatible',url,key,(),stream=False)
    with use_app_home(tmp_path), patch.object(registry,'adapter_for') as adapter, admitted_dispatch(p,purpose=purpose):
        adapter.return_value.completion_turn.return_value=ChatTurn('ok',[])
        if allowed:
            registry.chat_completion_turn(p,'model',[],lambda _:None)
            assert adapter.call_count==1
        else:
            with pytest.raises(ProviderError) as err: registry.chat_completion_turn(p,'model',[],lambda _:None)
            assert err.value.category=='policy' and not err.value.failover_allowed
            assert key not in str(err.value)
            adapter.assert_not_called()


def test_received_response_not_replayed_after_local_crash(tmp_path):
    store=DurableRunStore(tmp_path); rid,step,attempt=active_run(store)
    kw=dict(step_id=step,attempt_id=attempt,data={'round_id':uuid.uuid4().hex,'result':'response'})
    store.checkpoint(rid,name='provider_round_admitted',**kw)
    store.checkpoint(rid,name='provider_round_settled',**kw)
    record=DurableRunStore(tmp_path).get(rid)
    assert store.restart_recovery_state(record)=='manual_verification_required'
    assert 'whole-turn replay' in store.recovery_rejection(record)
    store.finalize_turn(rid,step_id=step,attempt_id=attempt,status='failed')
    assert store.get(rid)['recovery_state']=='manual_verification_required'


def test_known_rejection_keeps_existing_recovery_path(tmp_path):
    store=DurableRunStore(tmp_path); rid,step,attempt=active_run(store)
    kw=dict(step_id=step,attempt_id=attempt,data={'round_id':uuid.uuid4().hex,'result':'rejected_or_unsent'})
    store.checkpoint(rid,name='provider_round_admitted',**kw)
    store.checkpoint(rid,name='provider_round_settled',**kw)
    assert store.restart_recovery_state(store.get(rid))=='pending_restart'


def test_process_exit_after_post_leaves_durable_receipt(tmp_path):
    import subprocess, sys, os
    script = r"""
import os,sys,uuid
from pathlib import Path
from kiro_byo.session.durable_runs import DurableRunStore
from kiro_byo.resource_contracts import ProviderSpec
from kiro_byo.providers.registry import chat_completion_turn
from kiro_byo.paths import use_app_home
root=Path(sys.argv[1]); url=sys.argv[2]
store=DurableRunStore(root/'runs'); rid=store.create_run('s')['run_id']
step=store.start_step(rid,kind='turn')['step_id']; attempt=store.start_attempt(rid,step)['attempt_id']
store.checkpoint(rid,name='provider_round_admitted',step_id=step,attempt_id=attempt,data={'round_id':uuid.uuid4().hex})
with use_app_home(root/'app'):
    try: chat_completion_turn(ProviderSpec('p','fixture','openai-compatible',url,'fake',(),stream=False),'model',[],lambda _:None)
    except Exception: os._exit(77)
os._exit(78)
"""
    with endpoint('disconnect') as (url,calls):
        child=subprocess.run([sys.executable,'-c',script,str(tmp_path),url],capture_output=True,timeout=10)
        assert child.returncode==77 and len(calls)==1
    store=DurableRunStore(tmp_path/'runs'); record=store.list()[0]
    assert store.restart_recovery_state(record)=='unknown_side_effect'
    assert store.recovery_rejection(record)


def test_absolute_same_origin_plan_target_is_not_unrestricted(tmp_path):
    p=ProviderSpec('p','fixture','openai-compatible','https://tokenhub.tencentmaas.com/v1','fake',(),stream=False,chat_completions_path='https://tokenhub.tencentmaas.com/plan/v3/chat/completions')
    with use_app_home(tmp_path), patch.object(registry,'adapter_for') as adapter:
        with pytest.raises(ProviderError) as err: registry.chat_completion_turn(p,'model',[],lambda _:None)
        assert err.value.category=='policy'
        adapter.assert_not_called()


@pytest.mark.parametrize('base',['https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1','https://api.kimi.com/coding/v1','https://tokenhub.tencentmaas.com/plan/v3'])
def test_specialist_transport_rejects_unclassified_plan_before_open(base):
    import urllib.request
    from kiro_byo.specialized_transport import read_json_response, read_binary_response, iter_binary_response
    p=ProviderSpec('p','fixture','openai-compatible',base,'sk-sp-fake',())
    req=urllib.request.Request(base+'/images/generations',data=b'{}',method='POST')
    from unittest.mock import Mock
    for reader in (read_json_response, read_binary_response, iter_binary_response):
        opener=Mock(side_effect=AssertionError('must not open network'))
        with pytest.raises(RuntimeError,match='commercial execution not authorized'):
            result=reader(req,timeout=1,max_bytes=10,label='fixture',error_type=RuntimeError,opener=opener,health_provider=p)
            if reader is iter_binary_response: list(result)
        opener.assert_not_called()
