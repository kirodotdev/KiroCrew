"""Turn-scoped handoff and the actual Crew-facing ACP permission envelope."""
import json
from threading import Event
from types import SimpleNamespace

import pytest

from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
from kiro_byo.runtime.execution_guard import ExecutionGuard
from kiro_byo.runtime.tool_batch_execution import ToolBatchExecutionMixin

DIGEST = 'a' * 64
PATH = '/workspace/byo-media/image.png'

def receipt(path=PATH, **extra):
    return json.dumps({'path': path, 'sha256': DIGEST, 'bytes': 123,
                       'integrity_check': 'sha256_verified', **extra})

@pytest.mark.parametrize('name,args', [
    ('analyze_image', {'file_path': PATH}),
    ('transcribe_audio', {'file_path': PATH}),
    ('media_specialist', {'task': 'image_edit', 'file_path': PATH}),
    ('media_specialist', {'task': 'video_edit', 'file_path': PATH}),
    ('video_task', {'action': 'submit', 'reference_image_path': PATH}),
])
def test_automatic_pin_for_exact_previous_receipt(name, args):
    guard = ExecutionGuard()
    guard.remember_specialist_artifact('generate_image', {}, receipt())
    assert guard.pin_specialist_input(name, args) == {**args, 'expected_sha256': DIGEST}
    assert 'expected_sha256' not in args
    assert ExecutionGuard().pin_specialist_input(name, args) == args
    assert guard.pin_specialist_input(name, {**args, 'expected_sha256': 'b'*64})['expected_sha256'] == 'b'*64

@pytest.mark.parametrize('name,result,args', [
    ('read', receipt(), {}),
    ('generate_image', receipt(integrity_check='legacy_size_only'), {}),
    ('generate_image', receipt(error='failed'), {}),
    ('media_specialist', receipt(task='music_generation'), {'task':'image_edit'}),
    ('video_task', receipt(local_id='c'*64, remote_id='remote', status='completed'), {'action':'status', 'job_id':'c'*64}),
])
def test_untrusted_or_nonverified_receipt_cannot_supply_pin(name,result,args):
    guard = ExecutionGuard()
    guard.remember_specialist_artifact(name,args,result)
    assert guard.pin_specialist_input('analyze_image',{'file_path':PATH}) == {'file_path':PATH}


def test_receipt_index_is_bounded_and_does_not_schedule_or_resolve_paths():
    guard = ExecutionGuard()
    for i in range(270):
        guard.remember_specialist_artifact('generate_image', {}, receipt(path=f'/x/{i}'))
    assert len(guard._artifact_pins) == 256
    assert guard.pin_specialist_input('analyze_image', {'file_path':'/x/0'})['expected_sha256'] == DIGEST
    assert guard.pin_specialist_input('analyze_image', {'file_path':'/x/269'}) == {'file_path':'/x/269'}
    assert guard.pin_specialist_input('analyze_image', {'file_path':'/x/./0'}) == {'file_path':'/x/./0'}
    assert guard.pin_specialist_input('video_task', {'action':'status','reference_image_path':'/x/0'}) == {'action':'status','reference_image_path':'/x/0'}


def test_batch_handoff_reaches_normal_dispatch_in_next_provider_round():
    class Harness(ToolBatchExecutionMixin):
        def __init__(self): self.calls=[]
        def _tool_effect_class(self,*a): return 'network-read'
        def _runtime_event(self,*a,**kw): pass
        def _append_tool_result(self,*a): pass
        def _execute_native_tool(self,session,call,args):
            self.calls.append((call.name,args))
            return (receipt() if call.name=='generate_image' else 'Permission denied by Crew',1.0,'')
    from kiro_byo.providers.base import ToolCall
    from kiro_byo.config import ModelSpec, ProviderSpec
    model=ModelSpec(provider_id='p',provider_name='P',model_id='chat',name='Chat')
    provider=ProviderSpec(id='p',name='P',type='openai-compatible',base_url='https://test.invalid/v1',api_key='x',models=(model,))
    h=Harness(); guard=ExecutionGuard()
    session=SimpleNamespace(events=[],native=SimpleNamespace(has_tool=lambda n:True,canonical_name=lambda n:n),cancel_event=Event(),steer_event=Event())
    for step, (name,args) in enumerate([('generate_image',{'prompt':'image'}),('analyze_image',{'file_path':PATH,'prompt':'check'})],1):
        h._execute_tool_batch_impl(session,tool_calls=[ToolCall(f'id-{step}',name,json.dumps(args))],round_role='lead',round_provider=provider,round_model=model,step=step,execution_guard=guard,provider_rounds_total=step)
    assert len(h.calls)==2
    assert h.calls[1][1]['expected_sha256']==DIGEST


def test_native_permission_envelope_uses_crew_identity_and_path_and_preserves_result():
    class Host(AcpToolBridgeMixin):
        def __init__(self): self.events=[]; self.request=None
        def notify(self,method,params): self.events.append(params)
        def _request_client(self,method,params,**kw): self.request=params; return {'outcome':{'outcome':'selected','optionId':'reject_once'}}
    h=Host()
    native=SimpleNamespace(has_tool=lambda n:True,canonical_name=lambda n:'video_task',kind_for=lambda n:'other',capability_for=lambda n:'fs_write')
    session=SimpleNamespace(session_id='s',cwd='/workspace',native=native,mcp=None,cancel_event=Event())
    args={'action':'submit','reference_image_path':PATH,'expected_sha256':DIGEST}
    assert h._request_tool_permission_choice(session,'c','videoTask',args)==''
    assert h.request['_meta']['kiro']['toolId']=='video_task'
    assert h.request['_meta']['kiro']['consent']['resource']==PATH
    assert h.request['toolCall']['rawInput']['file_path']==PATH
    assert h.events[0]['update']['rawInput']==h.request['toolCall']['rawInput']
    assert 'file_path' not in args
    h._emit_tool_status(session,'c',status='failed',text='refused')
    assert h.events[-1]['update']['content']==[{'type':'text','text':'refused'}]


def test_native_batch_read_projects_all_paths_without_changing_execution_args():
    h = AcpToolBridgeMixin()
    native = SimpleNamespace(has_tool=lambda n: True, canonical_name=lambda n: 'read_files', kind_for=lambda n: 'read')
    session = SimpleNamespace(native=native,mcp=None)
    args={'paths':['/workspace/a.txt','/workspace/b.txt']}
    frame=h._tool_call_payload(session,'batch','read_files',args)
    assert frame['rawInput']['path']==args['paths']
    assert 'path' not in args
    assert frame['rawInput']['paths']==args['paths']
    conflict=h._tool_call_payload(session,'bad','read_files',{**args,'path':'/workspace/c.txt'})
    assert conflict['rawInput']['path']==['/workspace/c.txt',args['paths']]
