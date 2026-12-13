"""Explicit tool-only configuration is isolated from the Agent catalogue."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from kiro_byo.config import ConfigError, load_config
from kiro_byo.paths import use_app_home
from kiro_byo.native_specs import available_native_tool_specs, NativeRuntimePolicy


def test_tool_config_overrides_shared_catalogue_and_fails_closed(tmp_path):
    main = tmp_path / 'config/providers.json'
    tools = tmp_path / 'config/tool_layer/providers.json'
    tools.parent.mkdir(parents=True)
    def write(path, providers):
        path.write_text(json.dumps({'credential_schema_version': 1, 'providers': providers}))
    row = {'id':'tool-image','name':'Tool image','type':'openai-compatible',
           'base_url':'https://example.invalid/v1','models':['chat-model']}
    write(main, [{**row, 'id':'main'}])
    with use_app_home(tmp_path):
        from kiro_byo.cardinal_modules.tool_layer.configuration import load_tool_config
        main_cfg = load_config()
        assert not load_tool_config(main_cfg).providers  # no implicit shared pool
        write(tools, [row])
        tool_cfg = load_tool_config(main_cfg)
        assert [p.id for p in tool_cfg.providers] == ['tool-image']
        assert tool_cfg.public_models == () and tool_cfg.resolve_model('tool-image/chat-model') is None
        assert [p.id for p in load_config().providers] == ['main']
        write(tools, [])
        assert not load_tool_config(main_cfg).providers  # empty means disabled, no fallback
        tools.write_text('{broken')
        with pytest.raises(ConfigError):
            load_tool_config(main_cfg)
        assert not ({s.name for s in available_native_tool_specs(NativeRuntimePolicy(False, ()), tree_sitter_ok=False, config=main_cfg)} & {'generate_image','consult_text','analyze_image'})
        write(tools, [{**row, 'api_key':'must-not-read'}])
        with pytest.raises(ConfigError):
            load_tool_config(main_cfg)


def test_tool_only_without_byom_in_clean_process(tmp_path):
    src = tmp_path / 'src'
    shutil.copytree(Path(__file__).resolve().parents[1]/'src', src, ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.rmtree(src/'kiro_byo/cardinal_modules/byom')
    config = tmp_path/'home/config/tool_layer/providers.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'credential_schema_version':1,'providers':[{
        'id':'tool-p','type':'openai-compatible','base_url':'https://example.invalid/v1',
        'models':[{'id':'embed','task_types':['embedding'],'input_modalities':['text'],'output_modalities':['vector']}]}]}))
    script = '''
from kiro_byo.config import load_config
from kiro_byo.cardinal_modules.tool_layer.configuration import load_tool_config
from kiro_byo.providers.registry import _ADAPTERS
from kiro_byo.specialist_router import specialist_candidates
from kiro_byo.native_specs import available_native_tool_specs, NativeRuntimePolicy
from kiro_byo.cardinal.cardinal_capability import iter_chat_specialists
from kiro_byo.native_tools import NativeToolRuntime, NativePermissionEngine, PermissionDecision
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json, threading
assert not load_config().models and not _ADAPTERS
cfg = load_tool_config()
assert len(specialist_candidates(cfg, 'embedding')) == 1
assert not cfg.public_models and not list(iter_chat_specialists(cfg, 'text'))
specs = {s.name:s for s in available_native_tool_specs(NativeRuntimePolicy(False,()),tree_sitter_ok=False)}
assert specs['semantic_search'].input_schema['properties']['mode']['enum'] == ['auto','embedding']
assert 'consult_text' not in specs and 'analyze_image' not in specs and 'extract_structured' not in specs
# Exercise the real direct HTTP execution path against a local test server.
# NativeToolRuntime.execute is the post-approval boundary; no Crew host here.
requests = []
class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        requests.append((self.path, payload))
        data = json.dumps({'data':[{'index':i,'embedding':v} for i,v in enumerate([[1,0],[1,0],[0,1]])]}).encode()
        self.send_response(200); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
    def log_message(self,*args): pass
server = HTTPServer(('127.0.0.1',0), Endpoint)
thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
from kiro_byo.cardinal_modules.tool_layer.configuration import core_config
path = core_config.config_path().parent / 'tool_layer/providers.json'
raw = json.loads(path.read_text()); raw['providers'][0]['base_url'] = f'http://127.0.0.1:{server.server_port}/v1'; path.write_text(json.dumps(raw))
workspace = Path.cwd() / 'workspace'; workspace.mkdir()
runtime = NativeToolRuntime(workspace)
try:
    inv = runtime.validate('semantic_search', {'query':'q','documents':['same','other'],'mode':'embedding','embedding_model':'tool-p/embed'})
    assert NativePermissionEngine(runtime.policy).evaluate(inv) is PermissionDecision.HOST_GATE
    result = runtime.execute(inv)
    assert len(requests) == 1 and requests[0][0] == '/v1/embeddings'
    assert requests[0][1]['model'] == 'embed'
    assert json.loads(result.text)['method'] == 'embedding' and json.loads(result.text)['results'][0]['text'] == 'same'
finally:
    runtime.close(); server.shutdown(); server.server_close(); thread.join()
print('PASS: independent direct tool catalogue and loopback HTTP; no Agent transport')
'''
    result = subprocess.run([sys.executable,'-S','-c',script], cwd=tmp_path,
        env={**os.environ,'PYTHONPATH':str(src),'KIRO_BYO_HOME':str(tmp_path/'home')},
        text=True,capture_output=True,timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr


def test_tool_credentials_are_explicit_and_metadata_read_is_secret_free(tmp_path):
    from kiro_byo.cardinal_modules.tool_layer.configuration import load_tool_config
    from kiro_byo.credential_store import MemoryCredentialStore
    from kiro_byo.sandbox import WorkspaceSandboxBackend, SandboxError
    file = tmp_path/'config/tool_layer/providers.json'
    file.parent.mkdir(parents=True)
    row = {'id':'tool-p','base_url':'https://example.invalid/v1','credential_ref':'provider:tool-p','models':['embed']}
    file.write_text(json.dumps({'credential_schema_version':1,'providers':[row]}))
    class NoVault(MemoryCredentialStore):
        def get(self, ref):
            pytest.fail('metadata read touched credential store')
    with use_app_home(tmp_path):
        assert load_tool_config(resolve_credentials=False, credential_store=NoVault()).providers[0].api_key == ''
        store = MemoryCredentialStore(); store.set('provider:tool-p','local-test-token')
        assert load_tool_config(credential_store=store).providers[0].api_key == 'local-test-token'
        assert not load_config().providers
        with pytest.raises(ConfigError):
            load_tool_config(credential_store=MemoryCredentialStore())
        with pytest.raises(SandboxError):
            WorkspaceSandboxBackend(tmp_path).resolve_read_path('config/tool_layer/providers.json')


def test_legacy_specialists_are_not_main_runtime_models_and_export_is_explicit(tmp_path):
    from kiro_byo.cardinal_modules.tool_layer.configuration import load_tool_config, export_legacy_tool_config
    from kiro_byo.config import load_catalog_config
    main = tmp_path/'config/providers.json'
    main.parent.mkdir()
    main.write_text(json.dumps({'credential_schema_version':1,'providers':[{
        'id':'mixed','base_url':'https://example.invalid/v1','models':[
            {'id':'omni','task_types':['agent_chat','image_generation'],'output_modalities':['text','image']},
            {'id':'embedding-only','task_types':['embedding'],'output_modalities':['vector']},
            {'id':'translation-only','agent_candidate':False,'task_types':['text_generation']}
        ]}]}))
    original = main.read_bytes()
    with use_app_home(tmp_path):
        assert [m.model_id for m in load_config().models] == ['omni']
        assert [m.model_id for m in load_catalog_config().models] == ['omni']
        assert not load_tool_config().providers
        report = export_legacy_tool_config()
        assert report == {'exported_providers':1,'exported_models':2,'written':True}
        assert main.read_bytes() == original
        tool = load_tool_config()
        assert tool.tool_only and not tool.public_models
        assert [m.model_id for m in tool.models] == ['embedding-only','translation-only']
        with pytest.raises(ConfigError): export_legacy_tool_config()


def test_independent_tool_selection_does_not_consult_type_policy(tmp_path, monkeypatch):
    from kiro_byo.cardinal_modules.tool_layer.configuration import load_tool_config
    from kiro_byo import specialist_router
    target = tmp_path/'config/tool_layer/providers.json'
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({'credential_schema_version':1,'providers':[{
        'id':'tool','base_url':'https://example.invalid/v1','models':[
            {'id':'z-first','task_types':['embedding']}, {'id':'a-second','task_types':['embedding']}
        ]}]}))
    def never(*args): pytest.fail('tool selection must not depend on Type policy')
    monkeypatch.setattr(specialist_router,'get_policy_pack',never)
    with use_app_home(tmp_path):
        cfg=load_tool_config()
        p,m,meta=specialist_router.choose_specialist(cfg, [(p,m) for p in cfg.providers for m in p.models],pack='tiga',policy='power')
        assert m.model_id == 'z-first' and meta['selection_source']=='tool_configuration_order'


def test_tool_only_legacy_missing_credential_cannot_break_main_runtime(tmp_path):
    from kiro_byo.credential_store import MemoryCredentialStore
    main = tmp_path/'config/providers.json'; main.parent.mkdir()
    main.write_text(json.dumps({'credential_schema_version':1,'providers':[
        {'id':'tool-legacy','base_url':'https://example.invalid/v1','credential_ref':'provider:missing',
         'models':[{'id':'embedding-only','task_types':['embedding'],'output_modalities':['vector']}]},
        {'id':'main','base_url':'https://example.invalid/v1','models':['chat']}
    ]}))
    with use_app_home(tmp_path):
        assert [m.model_id for m in load_config(MemoryCredentialStore()).models] == ['chat']


def test_export_rejects_plaintext_without_creating_tool_file(tmp_path):
    from kiro_byo.cardinal_modules.tool_layer.configuration import export_legacy_tool_config
    main=tmp_path/'config/providers.json'; main.parent.mkdir()
    main.write_text(json.dumps({'providers':[{'id':'p','base_url':'https://example.invalid/v1',
                    'api_key':'test-plaintext','models':['embed-only']}]}))
    before=main.read_bytes()
    with use_app_home(tmp_path):
        with pytest.raises(ConfigError): export_legacy_tool_config()
    assert main.read_bytes()==before
    assert not (main.parent/'tool_layer/providers.json').exists()


def test_absent_tool_module_never_projects_main_pool_as_delegation(monkeypatch):
    from kiro_byo.cardinal_modules import catalog
    from kiro_byo.config import KiroByoConfig, ProviderSpec, ModelSpec
    from kiro_byo.models.model_delegation_readiness import delegation_readiness
    main = ModelSpec('p', 'P', 'main', 'Main', tool_use=True)
    image = ModelSpec('p', 'P', 'image', 'Image', task_types=('image_generation',),
                      input_modalities=('text',), output_modalities=('image',),
                      active_profile=(('api_mode','image'),))
    p = ProviderSpec('p', 'P', 'openai-compatible', 'https://fixture.invalid/v1', '', (main, image))
    monkeypatch.setattr(catalog, 'installed', lambda name: name != 'tool_layer')
    view = delegation_readiness(KiroByoConfig((p,)), main)
    assert view['permission'] == 'crew_host_required_for_every_specialist_call'
    assert all(row['configured_candidates'] == 0 for row in view['tasks'])
