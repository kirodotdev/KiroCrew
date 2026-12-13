import io
import json
from pathlib import Path
import hashlib
from types import SimpleNamespace
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialized_speech import synthesize_speech, SpeechSynthesisError
from kiro_byo.specialized_text import consult_text
from kiro_byo.providers.base import ProviderError, ProviderInterrupted
from kiro_byo import specialist_router
from test_082_shared_media_artifact_contract import providers, wav
from test_cardinal_text_consult import expert, cfg_for, _packs, FORMS
from kiro_byo.paths import use_app_home

class Reply(io.BytesIO):
    def __init__(self, data, declared=None):
        super().__init__(data)
        self.headers = {} if declared is None else {'Content-Length': str(declared)}
    def read(self, size=-1):
        assert 0 < size <= 65536
        return super().read(size)

def test_speech_stream_and_digest(tmp_path):
    data = wav() + b'x' * 200000
    out = synthesize_speech(providers(), WorkspaceSandboxBackend(tmp_path), 'hello', voice='demo', format='wav', opener=lambda *a, **k: Reply(data,len(data)))
    assert out['bytes'] == len(data) and out['sha256'] == hashlib.sha256(data).hexdigest()
    assert Path(out['path']).read_bytes() == data

@pytest.mark.parametrize('data,declared', [(wav(), 1000), (b'x'*100,100)])
def test_speech_failed_response_cleanup(tmp_path,data,declared):
    with pytest.raises(SpeechSynthesisError):
        synthesize_speech(providers(), WorkspaceSandboxBackend(tmp_path), 'hello', voice='demo', format='wav', opener=lambda *a, **k: Reply(data,declared))
    assert not list((tmp_path/'byo-media').glob('*'))

def test_plan_revision(tmp_path):
    rt = NativeToolRuntime(tmp_path)
    def call(**args):
        return json.loads(rt.execute(rt.validate('update_plan',args)).text)
    assert call(operation='get')['revision'] == 0
    steps=[{'id':'a','title':'compile','status':'pending'}]
    assert call(operation='replace',steps=steps,expected_revision=0)['revision'] == 1
    assert call(operation='replace',steps=steps,expected_revision=1)['revision'] == 1
    with pytest.raises(NativeToolError,match='revision conflict'):
        call(operation='replace',steps=[],expected_revision=0)
    assert call(operation='get')['steps'] == steps

def test_text_consult_early_limit(monkeypatch):
    from kiro_byo.providers import registry
    cfg=cfg_for(expert())
    monkeypatch.setattr(specialist_router,'get_policy_pack',_packs().get)
    def fake(*args,**kwargs):
        args[3]('x'*16000)
        args[3]('x')
        pytest.fail('continued after output limit')
    monkeypatch.setattr(registry,'chat_completion_turn',fake)
    with pytest.raises(ProviderError,match='bounded text'):
        consult_text(cfg,'hello',pack=FORMS[0][0],policy=FORMS[0][1])


def test_structured_deep_json_rejected():
    from kiro_byo.providers.structured_output import validate_result, StructuredOutputError
    from test_078_structured_output_contract import SCHEMA
    with pytest.raises(StructuredOutputError):
        validate_result('['*3000 + '0' + ']'*3000, SCHEMA)

def test_structured_deep_schema_rejected():
    from kiro_byo.providers.structured_output import validate_schema, StructuredOutputError
    schema = {'type':'object'}
    row = schema
    for _ in range(3000):
        row['items'] = {}; row = row['items']
    with pytest.raises(StructuredOutputError):
        validate_schema(schema)

def test_speech_oversized_cleanup(tmp_path,monkeypatch):
    import kiro_byo.specialized_speech as speech
    monkeypatch.setattr(speech,'_MAX_BYTES',100000)
    data = wav() + b'x'*100000
    with pytest.raises(SpeechSynthesisError):
        synthesize_speech(providers(), WorkspaceSandboxBackend(tmp_path), 'hello', voice='demo', format='wav', opener=lambda *a, **k: Reply(data))
    assert not list((tmp_path/'byo-media').glob('*'))
