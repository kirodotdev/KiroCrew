"""Current Gemini REST codec and Claude usage; local HTTP, no paid calls."""
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest
from kiro_byo.config import ProviderSpec
from kiro_byo.providers import gemini_generate_content as g, anthropic_messages as a
from kiro_byo.providers.base import ProviderError, ProviderTransportError
from kiro_byo.providers.registry import adapter_for

@pytest.fixture
def endpoint():
    requests, outputs = [], []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            ctype, raw = outputs.pop(0)
            self.send_response(200); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self, *args): pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield ProviderSpec('g', 'Gemini', 'gemini-generate-content', f'http://127.0.0.1:{server.server_port}/v1beta', 'fixture', (), stream=False), requests, outputs
    finally:
        server.shutdown(); server.server_close(); thread.join()

def payload(parts, stop='STOP', **kw):
    return {'candidates':[{'content':{'role':'model','parts':parts}, **({'finishReason': stop} if stop else {})}], **kw}

def unary(outputs, data):
    outputs.append(('application/json', json.dumps(data).encode()))

def stream(outputs, *chunks):
    outputs.append(('text/event-stream', ''.join('data: '+json.dumps(c)+'\n\n' for c in chunks).encode()))

def test_native_roundtrip(endpoint):
    p, requests, outputs = endpoint
    native = {'functionCall':{'name':'read','args':{'path':'x'},'id':'native-id'},'thoughtSignature':'opaque-bytes'}
    unary(outputs, payload([{'text':'think','thought':True,'thoughtSignature':'other'},native], usageMetadata={'promptTokenCount':10,'cachedContentTokenCount':2,'candidatesTokenCount':4,'thoughtsTokenCount':3}))
    seen = []
    history = [{'role':'system','content':'system'}, {'role':'user','content':'hello'}]
    turn = adapter_for(p).completion_turn(p,'models/gemini-4-test',history,seen.append,tools=[{'type':'function','function':{'name':'read','parameters':{'type':'object'}}}])
    assert requests[0][0]=='/v1beta/models/gemini-4-test:generateContent'
    assert requests[0][1]['X-Goog-Api-Key']=='fixture'
    assert requests[0][2]['tools'][0]['functionDeclarations'][0]['parametersJsonSchema']=={'type':'object'}
    assert seen==[] and turn.usage.output_tokens==7 and turn.usage.reasoning_tokens==3 and turn.usage.cached_tokens==2
    call=turn.tool_calls[0]; assert call.call_id=='native-id' and call.validated_arguments()=={'path':'x'}
    history += [{'role':'assistant','content':'','tool_calls':[{'id':call.call_id,'function':{'name':call.name,'arguments':call.arguments_text}}], '_kiro_provider_context':turn.provider_context}, {'role':'tool','tool_call_id':call.call_id,'content':'done','_kiro_inline_mcp_images':(('application/pdf','JVBERg=='),)}]
    unary(outputs, payload([{'text':'finished'}]))
    final=g.chat_completion_turn(p,'gemini-4-test',history,seen.append)
    assert final.text=='finished'
    contents=requests[1][2]['contents']
    assert contents[1]['parts'][1]==native
    result=contents[2]['parts'][0]['functionResponse']
    assert result['id']=='native-id' and result['parts'][0]['inlineData']['data']=='JVBERg=='
    assert result['response']['media']==[{'$ref':'media_0'}]

def test_stream_usage_and_thought_signature(endpoint):
    p, requests, outputs = endpoint; p=replace(p,stream=True)
    stream(outputs,payload([{'text':'A'}],stop=''),payload([{'text':'B','thoughtSignature':'sig'}],usageMetadata={'promptTokenCount':8,'candidatesTokenCount':2,'thoughtsTokenCount':4,'cachedContentTokenCount':0}))
    seen=[]; turn=g.chat_completion_turn(p,'gemini-4-test',[{'role':'user','content':'hi'}],seen.append)
    assert requests[0][0]=='/v1beta/models/gemini-4-test:streamGenerateContent?alt=sse'
    assert seen==['A','B'] and turn.text=='AB' and turn.usage.output_tokens==6 and turn.usage.cached_tokens_reported
    assert turn.provider_context['data']['parts'][1]['thoughtSignature']=='sig'

@pytest.mark.parametrize('stop,error',[('',ProviderTransportError),('CONTINUATION',ProviderError),('MAX_TOKENS',ProviderError)])
def test_incomplete_never_returns_tools(endpoint,stop,error):
    p,_,outputs=endpoint; p=replace(p,stream=True)
    stream(outputs,payload([{'functionCall':{'name':'read','args':{}}}],stop=stop))
    with pytest.raises(error): g.chat_completion_turn(p,'gemini-4-test',[{'role':'user','content':'hi'}],lambda _:None)

def test_claude_usage_thinking_subset():
    u=a._usage({'input_tokens':2,'cache_read_input_tokens':8,'output_tokens':19,'output_tokens_details':{'thinking_tokens':9}})
    assert (u.input_tokens,u.output_tokens,u.reasoning_tokens,u.reasoning_tokens_reported)==(10,19,9,True)
    assert not a._usage({'output_tokens':19}).reasoning_tokens_reported
