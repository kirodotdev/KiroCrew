"""Real loopback regression: no real credentials, no remote traffic."""
import ast
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from kiro_byo import secure_http
from kiro_byo.config import ProviderSpec, ModelSpec
from kiro_byo import config, resource_contracts
from kiro_byo.credential_store import ProviderSecrets
from kiro_byo.providers.base import ProviderError
from kiro_byo.providers.wire import responses_api, openai_compatible, gemini_interactions
from kiro_byo.models.discovery import _fetch_json, DiscoveryError
from kiro_byo.accounts.service import _request_json


@pytest.fixture(scope='module')
def endpoints():
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.handle_call()
        do_POST = do_DELETE = do_GET
        def handle_call(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            calls.append((self.server.server_port, self.command, self.path, dict(self.headers), body))
            if self.server is origin_server and self.path.startswith('/redirect'):
                status, _, mode = self.path.removeprefix('/redirect/').partition('/')
                dest = origin_server if mode == 'same' else target
                self.send_response(int(status))
                self.send_header('Location', f'http://127.0.0.1:{dest.server_port}/sink')
            elif self.server is origin_server and self.path != '/ok':
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{target.server_port}/sink')
            else:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{}')
        def log_message(self, *args): pass
    origin_server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    target = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    servers = (origin_server, target)
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in servers]
    for t in threads: t.start()
    try:
        yield f'http://127.0.0.1:{origin_server.server_port}', target.server_port, calls
    finally:
        for s in servers: s.shutdown(); s.server_close()
        for t in threads: t.join(2)

@pytest.mark.parametrize('status', [301,302,303,307,308])
@pytest.mark.parametrize('method', ['GET','POST','DELETE'])
@pytest.mark.parametrize('mode', ['same','other'])
def test_never_replays_request_on_redirect(endpoints, status, method, mode):
    base, dest, calls = endpoints
    before = len(calls)
    req = urllib.request.Request(f'{base}/redirect/{status}/{mode}',
        method=method, headers={'Authorization':'Bearer synthetic-only','X-Custom-Secret':'opaque-fixture','Cookie':'synthetic-cookie'},
        data=b'synthetic-body' if method == 'POST' else None)
    with pytest.raises(urllib.error.HTTPError) as e:
        secure_http.open_request(req, timeout=2)
    assert e.value.code == status
    e.value.close()
    assert len(calls) == before + 1
    assert calls[-1][1] == method and calls[-1][0] != dest
    assert calls[-1][3]['Authorization'] == 'Bearer synthetic-only'

@pytest.mark.parametrize('module,transport',[(responses_api,'openai-responses'),(openai_compatible,'openai-compatible'),(gemini_interactions,'gemini-interactions')])
def test_real_wire_rejects_cross_origin_redirect(endpoints,module,transport):
    base, dest, calls = endpoints
    before=len(calls)
    provider=ProviderSpec('p','P',transport,base,'synthetic-only',(),stream=False,headers={'X-Custom-Secret':'fixture'})
    with pytest.raises(ProviderError) as e:
        module.chat_completion_turn(provider,'fake',[{'role':'user','content':'hello'}],lambda text:None)
    assert not e.value.failover_allowed
    assert len(calls)==before+1 and calls[-1][0]!=dest

@pytest.mark.parametrize('url',['http://example.invalid/api','http://192.168.1.2/api','http://127.0.0.1.evil.invalid/','https://user:secret@example.invalid/','ftp://localhost/','https://example.invalid:0/'])
def test_invalid_target_rejected_before_opener(monkeypatch,url):
    monkeypatch.setattr(urllib.request,'build_opener',lambda *a: pytest.fail('network boundary crossed'))
    with pytest.raises(secure_http.UnsafeEndpoint):
        secure_http.open_request(urllib.request.Request(url),timeout=1)


def test_loopback_direct_even_with_proxy(endpoints,monkeypatch):
    base,_,calls=endpoints
    monkeypatch.setenv('http_proxy','http://127.0.0.1:1')
    monkeypatch.setenv('no_proxy','')
    with secure_http.open_request(urllib.request.Request(base+'/ok'),timeout=2) as resp:
        assert resp.read()==b'{}'
    assert calls[-1][2]=='/ok'


def test_absolute_chat_endpoint_cannot_rebind_credentials(endpoints):
    base,dest,calls=endpoints
    before=len(calls)
    p=ProviderSpec('p','P','openai-compatible',base,'synthetic-only',(),stream=False,
        chat_completions_path=f'http://127.0.0.1:{dest}/sink')
    with pytest.raises(ProviderError,match='origin') as e:
        openai_compatible.chat_completion_turn(p,'fake',[],lambda text:None)
    assert not e.value.failover_allowed and len(calls)==before


def test_account_and_catalogue_do_not_redirect(endpoints):
    base,dest,calls=endpoints
    before=len(calls)
    with pytest.raises(DiscoveryError):
        _fetch_json(base+'/models',{'Authorization':'Bearer synthetic'},2)
    body, _ = _request_json(base+'/account',headers={'Authorization':'Bearer synthetic'},timeout_seconds=2)
    assert body is None
    assert len(calls)==before+2 and all(c[0]!=dest for c in calls[before:])


def test_domain_contract_identity_and_no_secret_repr():
    assert config.ProviderSpec is resource_contracts.ProviderSpec
    assert config.ModelSpec is resource_contracts.ModelSpec
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid','fixture-secret',(),headers={'X-Key':'fixture-header'},extra_body={'x':'fixture-body'})
    assert not any(x in repr(p) for x in ('fixture-secret','fixture-header','fixture-body'))
    assert 'fixture-secret' not in repr(ProviderSecrets('fixture-secret',{'X-Key':'fixture-header'}))


def test_production_stdlib_http_uses_boundary_and_leaf_contracts():
    root=Path(__file__).resolve().parents[1]/'src/kiro_byo'
    violations=[]
    for path in root.rglob('*.py'):
        if path.name=='secure_http.py': continue
        for n in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(n,ast.Attribute) and ast.unparse(n) in {'urllib.request.urlopen','urllib.request.build_opener'}:
                violations.append((str(path.relative_to(root)),n.lineno))
            if isinstance(n,ast.ImportFrom) and n.module=='urllib.request' and any(a.name in {'urlopen','build_opener','*'} for a in n.names):
                violations.append((str(path.relative_to(root)),n.lineno))
    assert not violations
    for name in ('secure_http','resource_contracts'):
        tree=ast.parse((root/(name+'.py')).read_text())
        local=[(n.level,n.module) for n in ast.walk(tree) if isinstance(n,ast.ImportFrom) and n.level]
        assert local==([] if name=='secure_http' else [(1,'cardinal.media_contracts')])
