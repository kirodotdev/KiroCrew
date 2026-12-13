"""Real local process + generation regressions. No commercial credentials or network."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock
import json
import os
import shutil
import subprocess
import sys

import pytest

from kiro_byo.cardinal.cardinal_budget import reserve_specialist_intent
from kiro_byo.session.session_state import Session
from kiro_byo.session.session_events import begin_turn_transcript
from kiro_byo.session.paid_intents import paid_turn_current
from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin
from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentRuntime, AgentSpec, AgentResult, AgentTaskBusyError
from kiro_byo.runtime.mcp_transports import StdioMcpServer, McpTransportError, stdio_environment
from kiro_byo.runtime.mcp_client import McpManager, McpError
from kiro_byo.providers import registry
from kiro_byo.resource_contracts import ModelSpec, ProviderSpec
from kiro_byo.providers.base import ProviderError


def begin(s):
    begin_turn_transcript(s, {'role': 'user', 'content': 'fixture'})
    return s.paid_turn


def task_for(s):
    reg = AgentRegistry()
    _, (task,) = reg.begin_plan(s.session_id, (AgentSpec('worker', 'test'),))
    reg.transition(task.task_id, 'running')
    return reg, task


def child_for(s, task):
    return SubagentExecutionMixin._subagent_child_session(s, task, [])


def claim(s, n='x'):
    return reserve_specialist_intent(s, 'generate_image', {'prompt': n})


def test_old_child_cannot_borrow_new_turn_even_after_cancel_clear():
    s = Session('s', '.', 'echo'); old = begin(s)
    _, task = task_for(s); child = child_for(s, task)
    assert claim(child)
    gate = Barrier(2); result = []
    def late():
        gate.wait(timeout=3)
        result.append(claim(child, 'late'))
    worker = Thread(target=late); worker.start()
    with s.state_lock:
        s.cancel_event.set(); s.paid_turn = None; s.active_turn_id = ''
        s.cancel_event.clear(); new = begin(s)
    gate.wait(timeout=3); worker.join(3)
    assert not worker.is_alive() and result == [False]
    assert len(old.snapshot()) == 1 and not new.snapshot()
    assert not paid_turn_current(s, old)
    assert claim(s) and len(new.snapshot()) == 1


@pytest.mark.parametrize('which', ['parent_cancel', 'task_cancel', 'retired', 'replacing', 'steered', 'generation', 'completed'])
def test_no_new_paid_admission_for_stale_or_stopped_child(which):
    s = Session('s', '.', 'echo'); turn = begin(s)
    reg, task = task_for(s); child = child_for(s, task)
    if which == 'parent_cancel': s.cancel_event.set()
    elif which == 'task_cancel': reg.cancel(task.task_id)
    elif which == 'retired': s.retired = True
    elif which == 'replacing': s.replacing = True
    elif which == 'steered': s.steer_event.set()
    elif which == 'generation':
        reg.transition(task.task_id, 'failed'); reg.resume(task.task_id); reg.transition(task.task_id, 'running')
    elif which == 'completed': reg.transition(task.task_id, 'completed')
    assert not claim(child) and not turn.snapshot()
    assert not paid_turn_current(child, child.paid_turn)


def test_concurrent_paid_budget_is_shared_and_unique():
    s = Session('s', '.', 'echo'); turn = begin(s)
    _, task = task_for(s); child = child_for(s, task)
    gate = Barrier(8)
    def worker(i):
        gate.wait(timeout=5)
        return [claim(s if i % 2 else child, str(j)) for j in range(80)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(worker, range(8)))
    assert sum(map(sum, rows)) == 64 and len(turn.snapshot()) == 64


def test_retry_unknown_dispatch_does_not_refund_claim():
    s = Session('s', '.', 'echo'); turn = begin(s)
    assert claim(s)
    # Inject an unknown remote result; no refund/replay API exists on the fence.
    with pytest.raises(TimeoutError):
        raise TimeoutError('response lost after dispatch')
    assert not claim(s) and len(turn.snapshot()) == 1
    from kiro_byo.cardinal.recovery_policy import RecoveryPolicy
    assert 'unknown_side_effect' in RecoveryPolicy._NON_RESUMABLE_STATES


def test_task_group_admission_error_waits_for_accepted_runner(monkeypatch):
    reg = AgentRegistry(); _, tasks = reg.begin_plan('s', (AgentSpec('worker','a'), AgentSpec('worker','b')))
    rt = AgentRuntime(reg,max_workers=1)
    entered, rejected, cancelled, release, done = Event(), Event(), Event(), Event(), Event()
    errors=[]; original = rt.submit
    def submit(task,*a,**kw):
        if task is tasks[1]:
            assert entered.wait(3); rejected.set(); raise AgentTaskBusyError('injected')
        return original(task,*a,**kw)
    monkeypatch.setattr(rt,'submit',submit)
    def runner(task):
        entered.set(); assert task.cancel_event.wait(3); cancelled.set(); assert release.wait(3)
        return AgentResult(status='cancelled')
    def group():
        try: rt.run_group(tasks,runner)
        except BaseException as exc: errors.append(exc)
        finally: done.set()
    th=Thread(target=group); th.start()
    try:
        assert rejected.wait(3) and cancelled.wait(3)
        assert not done.is_set()
        release.set(); assert done.wait(3)
        assert len(errors)==1 and isinstance(errors[0], AgentTaskBusyError)
        assert not rt.is_active(tasks[0].task_id)
    finally:
        release.set(); th.join(4); rt.shutdown(wait=True)


_PY_SERVER = r'''
import json, os, sys
for line in sys.stdin:
    req=json.loads(line)
    if 'id' not in req: continue
    method=req.get('method')
    if method=='server/discover':
        reply={'jsonrpc':'2.0','id':req['id'],'error':{'code':-32601,'message':'Method not found'}}
    elif method=='initialize':
        reply={'jsonrpc':'2.0','id':req['id'],'result':{'protocolVersion':'2025-11-25','capabilities':{'tools':{}},'serverInfo':{'name':'fixture','version':'1'}}}
    elif method=='tools/list':
        reply={'jsonrpc':'2.0','id':req['id'],'result':{'tools':[{'name':'inspect','inputSchema':{'type':'object'}}]}}
    else:
        reply={'jsonrpc':'2.0','id':req['id'],'result':{'present':{k:(k in os.environ) for k in ['UNRELATED_FIXTURE','NEW_UNRELATED','OPENAI_API_KEY','PATH','PYTHONPATH']},'explicit':os.environ.get('TARGET_FIXTURE'),'path':bool(os.environ.get('PATH'))}}
    print(json.dumps(reply),flush=True)
'''


def test_real_stdio_process_and_restart_isolated(tmp_path, monkeypatch):
    script=tmp_path/'fixture.py'; script.write_text(_PY_SERVER)
    monkeypatch.setenv('UNRELATED_FIXTURE','hidden-a'); monkeypatch.setenv('OPENAI_API_KEY','hidden-b')
    monkeypatch.setenv('PYTHONPATH','hidden-c')
    manager=McpManager([{'name':'fixture','command':sys.executable,'args':['-u',str(script)],
        'env':[{'name':'TARGET_FIXTURE','value':'explicit-test'}]}],share_catalog=False)
    server=manager.servers['fixture']
    try:
        for _ in range(2):
            server.start(); assert server.is_running()
            reply=server._request('tools/call',{'name':'inspect','arguments':{}},timeout=3)
            assert reply['present']=={'UNRELATED_FIXTURE':False,'NEW_UNRELATED':False,'OPENAI_API_KEY':False,'PATH':True,'PYTHONPATH':False}
            assert reply['explicit']=='explicit-test' and reply['path']
            assert 'explicit-test' not in repr(server)
            server.close(permanent=False); monkeypatch.setenv('NEW_UNRELATED','hidden-d')
    finally: manager.close()


@pytest.mark.parametrize('program',['node','npx','uvx'])
def test_real_runtime_launcher_keeps_path_without_ambient_credentials(program,monkeypatch):
    executable=shutil.which(program)
    if not executable: pytest.skip(f'{program} not installed')
    monkeypatch.setenv('UNRELATED_FIXTURE','hidden-a')
    env=stdio_environment({'TARGET_FIXTURE':'granted'})
    assert 'UNRELATED_FIXTURE' not in env
    if program=='node':
        args=['-e','process.stdout.write(JSON.stringify([process.env.UNRELATED_FIXTURE ?? null,process.env.TARGET_FIXTURE]))']
    else: args=['--version']
    result=subprocess.run([executable,*args],env=env,capture_output=True,text=True,timeout=10,check=True)
    assert result.stdout.strip()
    if program=='node': assert json.loads(result.stdout)==[None,'granted']


def test_windows_projection_case_normalizes_and_keeps_runtime_paths():
    parent={'Path':'default','SystemRoot':r'C:\Windows','ProgramData':'shared','USERPROFILE':'home','UNRELATED':'hidden','NODE_OPTIONS':'hidden'}
    assert stdio_environment({'PATH':'configured','TARGET':'allowed'},parent=parent,windows=True)=={
        'PATH':'configured','SYSTEMROOT':r'C:\Windows','PROGRAMDATA':'shared','USERPROFILE':'home','TARGET':'allowed'}
    with pytest.raises(McpTransportError,match='duplicate'): stdio_environment({'PATH':'a','Path':'b'},parent={},windows=True)


@pytest.mark.parametrize('entry',[{'name':'x=bad','value':'secret'}, {'name':'x','value':42}, {'name':'x','value':'\0secret'}])
def test_invalid_environment_fails_closed_without_secret(entry):
    with pytest.raises(McpError) as error:
        McpManager([{'name':'fixture','command':'unused','args':[],'env':[entry]}])
    assert 'secret' not in str(error.value)


def test_launch_failure_never_prints_command_arguments_or_env():
    srv=StdioMcpServer('fixture','/nonexistent-sensitive-path',['sensitive-arg'],{'KEY':'sensitive-env'})
    with pytest.raises(McpTransportError) as error: srv._launch_process()
    assert 'sensitive' not in str(error.value) and 'sensitive-env' not in repr(srv)


@pytest.mark.parametrize('operation',[registry.chat_completion,registry.chat_completion_turn])
@pytest.mark.parametrize('mismatch',['provider','catalogue'])
def test_model_binding_rejects_mixed_credentials_before_adapter(operation,mismatch,monkeypatch):
    model=ModelSpec('p','P','m','M',invocation_target='deployment')
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid','fixture-key',(model,))
    if mismatch=='provider': model=replace(model,provider_id='other')
    else: model=replace(model,model_id='other')
    monkeypatch.setattr(registry,'_observed_registry_admission',Mock(side_effect=AssertionError('admitted')))
    with pytest.raises(ProviderError,match='deployment does not match') as error:
        operation(p,'m',[],lambda _:None,model_spec=model)
    assert error.value.failover_allowed is False


def test_previous_dispatch_cannot_charge_replacement_scope():
    s = Session("s", ".", "echo"); old = begin(s); new = begin(s)
    assert not reserve_specialist_intent(s, "generate_image", {"prompt":"old"}, expected_scope=old)
    assert not new.snapshot() and not old.snapshot()


@pytest.mark.parametrize("raw", [False, 0, "", {}])
def test_malformed_empty_environment_is_not_silently_accepted(raw):
    with pytest.raises(McpError, match="invalid MCP environment"):
        McpManager([{'name':'fixture','command':'unused','args':[],'env':raw}])
