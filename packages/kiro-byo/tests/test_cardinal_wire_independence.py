"""Independent tool wire execution with BYOM physically absent, no paid API."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

CORE = Path(__file__).resolve().parents[1]


def test_tool_wire_without_byom(tmp_path):
    src = tmp_path / 'src'
    shutil.copytree(CORE/'src', src, ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.rmtree(src/'kiro_byo/cardinal_modules/byom')
    script = r'''
import json, threading, base64
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from kiro_byo.config import load_config, ProviderSpec
from kiro_byo.providers.registry import adapter_for, _ADAPTERS
from kiro_byo.providers.base import ProviderError
from kiro_byo.native_tools import NativeToolRuntime, NativePermissionEngine, PermissionDecision
from kiro_byo.native_specs import available_native_tool_specs, NativeRuntimePolicy
from kiro_byo.paths import app_home
from kiro_byo.models.model_manual_overrides import _model_binding
requests = []
class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        requests.append(payload)
        if payload['model'] == 'extract':
            text = '{"label":"ok"}'
        else:
            text = 'observed'
        data = json.dumps({'id':'local','object':'chat.completion','model':payload['model'],'choices':[{'index':0,'message':{'role':'assistant','content':text},'finish_reason':'stop'}]}).encode()
        self.send_response(200); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
    def log_message(self,*args): pass
server = HTTPServer(('127.0.0.1',0), Endpoint)
thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
path = app_home()/'config/tool_layer/providers.json'; path.parent.mkdir(parents=True)
models = [{'id':'consult','agent_candidate':False,'task_types':['text_generation'],'input_modalities':['text'],'output_modalities':['text']},
          {'id':'vision','agent_candidate':False,'task_types':['multimodal_understanding'],'input_modalities':['text','image'],'output_modalities':['text']},
          {'id':'extract','agent_candidate':False,'task_types':['information_extraction'],'input_modalities':['text'],'output_modalities':['text'],'active_profile':{'structured_outputs':True}}]
# Use explicit known chat transport and no credentials.
provider = {'id':'tool','type':'openai-compatible','base_url':f'http://127.0.0.1:{server.server_port}/v1','stream':False,'models':models}
models[2]['profile_notes'] = {'schema_version':1,'fields':{'structured_outputs':{'value':True,'binding':_model_binding(provider,models[2],'openai-compatible','')}}}
path.write_text(json.dumps({'credential_schema_version':1,'providers':[provider]}))
assert not load_config().models and not _ADAPTERS
try: adapter_for(ProviderSpec('p','P','openai-compatible','https://example.invalid','',()))
except ProviderError: pass
else: raise AssertionError('main adapter available without BYOM')
workspace=Path.cwd()/'workspace'; workspace.mkdir()
(workspace/'tiny.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR1sAAAAASUVORK5CYII='))
runtime=NativeToolRuntime(workspace)
try:
    specs={s.name for s in available_native_tool_specs(NativeRuntimePolicy(False,()),tree_sitter_ok=False)}
    assert {'consult_text','analyze_image','extract_structured'} <= specs, specs
    cases=[('consult_text',{'prompt':'hello','model':'tool/consult'}),('analyze_image',{'file_path':'tiny.png','prompt':'describe','model':'tool/vision'}),('extract_structured',{'text':'ok','model':'tool/extract','schema':{'type':'object','properties':{'label':{'type':'string'}},'required':['label'],'additionalProperties':False}})]
    for name,args in cases:
        inv=runtime.validate(name,args)
        assert NativePermissionEngine(runtime.policy).evaluate(inv) is PermissionDecision.HOST_GATE
        result=runtime.execute(inv)
        payload=json.loads(result.text)
        assert payload.get('text')=='observed' or payload.get('value')=={'label':'ok'}, payload
    assert [r['model'] for r in requests]==['consult','vision','extract'],requests
    assert all('tools' not in r and 'functions' not in r for r in requests)
    assert not load_config().models and not _ADAPTERS
finally:
    runtime.close(); server.shutdown(); server.server_close(); thread.join()
'''
    result = subprocess.run([sys.executable,'-S','-c',script], cwd=tmp_path,
        env={**os.environ,'PYTHONPATH':str(src),'KIRO_BYO_HOME':str(tmp_path/'home')},
        capture_output=True,text=True,timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr
