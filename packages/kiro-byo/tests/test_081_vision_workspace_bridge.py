"""Real existing Chat wire path for workspace image/visual OCR, mocked offline."""
from __future__ import annotations
import base64
import json
import struct
import zlib
from types import SimpleNamespace

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.native_tools import NativeToolRuntime, NativePermissionEngine, PermissionDecision, ToolValidationError
from kiro_byo.runtime.native_tool_dispatch import _SPECIALIST_TOOLS, _native_autoapproved
from kiro_byo.specialized_vision import image_input, VisionError, analyze_image, vision_candidates
from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.providers.base import ChatTurn, ProviderInterrupted
from kiro_byo.models.model_delegation_readiness import delegation_readiness
from kiro_byo.specialist_tool_evidence import specialist_tool_observation
from kiro_byo.cardinal.mode_router import requested_specialist_tools


def png(w=30,h=20):
    def chunk(name, value):
        return struct.pack('>I',len(value))+name+value+struct.pack('>I', zlib.crc32(name+value)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))+chunk(b'IDAT',zlib.compress((b'\x00'+b'\xff\x00\x00'*w)*h))+chunk(b'IEND',b'')


def config(transport='openai-compatible', inputs=('text','image'), outputs=('text',), *, agent=True):
    m=ModelSpec(provider_id='p',provider_name='vision',model_id='vl',name='vl',
                task_types=('agent_chat',) if agent else ('image_generation',),
                input_modalities=inputs, output_modalities=outputs,agent_candidate=agent)
    p=ProviderSpec(id='p',name='vision',type=transport,base_url='https://notcalled.invalid/v1',api_key='secret',models=(m,))
    return KiroByoConfig(providers=(p,), tool_only=True)


@pytest.mark.parametrize('transport',["openai-compatible","openai-responses","anthropic-messages","gemini-interactions","cohere-v2"])
def test_vision_reuses_existing_chat_protocol_families(transport):
    assert len(vision_candidates(config(transport)))==1


def test_candidate_requires_explicit_image_and_non_generation_output():
    assert vision_candidates(config(inputs=('text',)))==[]
    assert vision_candidates(config(outputs=('image',)))==[]
    assert vision_candidates(config(agent=False))==[]
    assert vision_candidates(config('invalid-transport'))==[]


def test_approved_vision_call_is_existing_registry_and_no_duplicate_runtime(monkeypatch,tmp_path):
    (tmp_path/'frame.png').write_bytes(png())
    sandbox=WorkspaceSandboxBackend(tmp_path)
    captured=[]
    def fake(provider, model_id, messages, on_text, **kwargs):
        captured.append((provider,model_id,messages,kwargs))
        return ChatTurn(text='Visible: CAT')
    monkeypatch.setattr('kiro_byo.providers.registry.chat_completion_turn',fake)
    result=analyze_image(config(),sandbox,'frame.png',prompt='识别文字',mode='ocr',model='vl')
    assert result['text']=='Visible: CAT' and result['status']=='text_reported_not_accuracy_verified'
    assert result['task']=='ocr_document_understanding'
    assert result['image_sha256'] and 'secret' not in json.dumps(result)
    parts=captured[0][2][0]['content']
    assert parts[0]['type']=='text' and 'Transcribe visible text' in parts[0]['text']
    assert base64.b64decode(parts[1]['image_url']['url'].split(',',1)[1])==png()
    assert captured[0][3]['tools'] is None
    assert captured[0][3]['should_interrupt'] is None


def test_invalid_files_blocked_before_paid_call(tmp_path,monkeypatch):
    s=WorkspaceSandboxBackend(tmp_path)
    (tmp_path/'x.txt').write_text('secret')
    (tmp_path/'bad.png').write_bytes(b'not an image')
    with pytest.raises(VisionError,match='only PNG'): image_input(s,'x.txt')
    with pytest.raises(VisionError,match='safely read'): image_input(s,'bad.png')
    with pytest.raises(VisionError,match='workspace'): image_input(s,str(tmp_path.parent/'outside.png'))
    (tmp_path/'alias.png').symlink_to(tmp_path/'bad.png')
    with pytest.raises(VisionError,match='linked'): image_input(s,'alias.png')
    (tmp_path/'x.png').write_bytes(png())
    monkeypatch.setattr('kiro_byo.providers.registry.chat_completion_turn',lambda *a,**k: pytest.fail('must not call'))
    with pytest.raises(VisionError,match='invalid'): analyze_image(config(),s,'x.png',prompt='?',mode='unsupported')
    with pytest.raises(ProviderInterrupted): analyze_image(config(),s,'x.png',prompt='describe',should_interrupt=lambda: True)


def test_no_false_approval_and_tool_preflight(monkeypatch,tmp_path):
    (tmp_path/'x.png').write_bytes(png())
    monkeypatch.setattr('kiro_byo.native_specs._vision_tool_available',lambda _config:True)
    native=NativeToolRuntime(tmp_path)
    inv=native.validate('analyze_image',{'file_path':'x.png','prompt':'Read the text','mode':'ocr'})
    assert inv.arguments['mode']=='ocr'
    assert native.preflight(inv)==('x.png',)
    assert 'analyze_image' in _SPECIALIST_TOOLS
    assert NativePermissionEngine(native.policy).evaluate(inv) is PermissionDecision.HOST_GATE
    fake=SimpleNamespace(host_tool_approval_required=False,agent=SimpleNamespace(auto_approves_native=lambda name:True))
    assert _native_autoapproved(fake, inv) is False
    with pytest.raises(ToolValidationError): native.validate('analyze_image',{'file_path':'x.png','prompt':'read','remote_url':'https://bad.invalid'})


def test_native_execution_and_cancel(monkeypatch,tmp_path):
    monkeypatch.setattr('kiro_byo.native_specs._vision_tool_available',lambda _config:True)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config', lambda *a, **kw: config())
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config', lambda *a, **kw: config())
    native=NativeToolRuntime(tmp_path)
    inv=native.validate('analyze_image',{'file_path':'image.png','prompt':'read'})
    got=[]
    def fake(*args,**kwargs):
        got.append(kwargs)
        return {'file':'image.png','text':'ok','status':'text_reported_not_accuracy_verified'}
    monkeypatch.setattr('kiro_byo.specialized_vision.analyze_image',fake)
    out=native.execute(inv,specialist_route=('tiga','multi'),interrupt_probe=lambda:None)
    assert json.loads(out.text)['text']=='ok'
    assert got[0]['pack']=='tiga' and got[0]['policy']=='multi'
    assert callable(got[0]['should_interrupt'])
    def stopped(*a,**k): raise ProviderInterrupted('')
    monkeypatch.setattr('kiro_byo.specialized_vision.analyze_image',stopped)
    out=native.execute(inv,interrupt_probe=lambda:'steered')
    assert out.exit_code==130 and out.interruption=='steered'


def test_five_language_title_and_evidence_without_content():
    from kiro_byo.i18n import locale_messages
    for locale in ['en','zh-CN','zh-TW','ja','ko']:
        assert locale_messages(locale)['tool.title.analyze_image']
    payload=json.dumps({'status':'text_reported_not_accuracy_verified','text':'private OCR text'})
    obs=specialist_tool_observation('analyze_image',payload,arguments={'mode':'ocr'})
    assert obs['task']=='ocr_document_understanding' and obs['state']=='text_reported_returned'
    assert 'private' not in json.dumps(obs)
    obs2=specialist_tool_observation('analyze_image',payload,arguments={'mode':'describe'})
    assert obs2['task']=='multimodal_understanding'
    rows={row['task']:row for row in delegation_readiness(config(),config().providers[0].models[0])['tasks']}
    assert rows['ocr_document_understanding']['configured_candidates']==1
    assert rows['multimodal_understanding']['configured_candidates']==1


def test_workspace_ocr_intent_only_if_visible():
    tool={'type':'function','function':{'name':'analyze_image'}}
    assert requested_specialist_tools('请识别工作区截图里的文字',tools=(tool,))==('analyze_image',)
    assert requested_specialist_tools('请识别工作区截图里的文字',tools=())==()
    assert requested_specialist_tools('如何识别工作区截图里的文字',tools=(tool,))==()


def test_vision_handoff_pins_previous_image_receipt(tmp_path, monkeypatch):
    import hashlib
    path = tmp_path / 'frame.png'
    path.write_bytes(png())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    sandbox = WorkspaceSandboxBackend(tmp_path)
    calls = []
    def fake(*args, **kwargs):
        calls.append(args)
        return ChatTurn(text='ok')
    monkeypatch.setattr('kiro_byo.providers.registry.chat_completion_turn', fake)
    result = analyze_image(config(), sandbox, 'frame.png', expected_sha256=digest)
    assert result['image_sha256'] == digest and len(calls) == 1
    path.write_bytes(png(w=31))
    with pytest.raises(VisionError, match='SHA-256 mismatch'):
        analyze_image(config(), sandbox, 'frame.png', expected_sha256=digest)
    assert len(calls) == 1


def test_vision_pin_validation_and_host_gate(tmp_path, monkeypatch):
    monkeypatch.setattr('kiro_byo.native_specs._vision_tool_available', lambda _config: True)
    native = NativeToolRuntime(tmp_path)
    args = {'file_path': 'frame.png', 'prompt': 'describe'}
    inv = native.validate('analyze_image', {**args, 'expected_sha256': 'a'*64})
    assert inv.arguments['expected_sha256'] == 'a'*64
    assert NativePermissionEngine(native.policy).evaluate(inv) is PermissionDecision.HOST_GATE
    for value in ('A'*64, 'x', 1, None, ''):
        with pytest.raises(ToolValidationError):
            native.validate('analyze_image', {**args, 'expected_sha256': value})
