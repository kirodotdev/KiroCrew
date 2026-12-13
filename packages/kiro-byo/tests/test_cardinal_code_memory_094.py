import json
import threading
from pathlib import Path
import pytest
from kiro_byo.code_intelligence import CodeIntelligenceEngine, CodeIntelligenceError
from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError

@pytest.fixture
def rt(tmp_path):
    runtime = NativeToolRuntime(tmp_path)
    yield runtime
    runtime.close()

def call(rt, tool, **args):
    return rt.execute(rt.validate(tool, args))

def test_large_file_rejected_before_open(rt, monkeypatch):
    path = rt.workspace_root / 'large.py'
    with path.open('wb') as f:
        f.truncate(32 * 1024 * 1024)
    original = Path.open
    def guarded(self, *args, **kwargs):
        if self == path:
            pytest.fail('oversized source was opened')
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded)
    with pytest.raises(CodeIntelligenceError, match='too large'):
        rt._code.symbols('large.py')

def test_windows_bom_unicode_and_crlf(rt):
    rt._code._ts = None
    path = rt.workspace_root / '日本語.PY'
    path.write_bytes('class 試験:\r\n    async def 関数(self):\r\n        pass\r\n'.encode('utf-16'))
    result = json.loads(call(rt, 'code_symbols', path=path.name).text)
    assert [s['name'] for s in result['symbols']] == ['試験', '関数']
    assert result['symbols'][1]['start_line'] == 2
    assert result['symbols'][1]['parent'] == '試験'

def test_symbol_paging_filter_and_exact_end(rt):
    (rt.workspace_root/'a.py').write_text('def a(): pass\ndef b(): pass\ndef c(): pass\n')
    first=json.loads(call(rt,'code_symbols',path='a.py',name='[abc]',max_results=2).text)
    last=json.loads(call(rt,'code_symbols',path='a.py',name='[abc]',max_results=2,offset=3).text)
    assert first['next_offset']==3 and first['truncated']
    assert [s['name'] for s in last['symbols']]==['c'] and last['next_offset'] is None

def test_symbol_budget(rt):
    (rt.workspace_root/'a.py').write_text(''.join(f'def function_{i}(): pass\n' for i in range(200)))
    result=json.loads(call(rt,'code_symbols',path='a.py',max_chars=2000).text)
    assert result['truncated'] and 0 < result['symbol_count'] < 200
    assert len(json.dumps(result['symbols'],ensure_ascii=False))+len(result['overview']) <= 2000

def test_code_cancel(rt):
    (rt.workspace_root/'a.py').write_text('def a(): pass\n')
    cancel=threading.Event(); cancel.set()
    result=rt.execute(rt.validate('code_symbols',{'path':'a.py'}),cancel_event=cancel)
    assert result.interruption=='cancelled' and result.exit_code==130

def test_python_encoding_cookie(rt):
    rt._code._ts=None
    (rt.workspace_root/'a.py').write_bytes('# coding: cp1252\ndef café(): pass\n'.encode('cp1252'))
    assert rt._code.symbols('a.py')['symbols'][0]['name']=='café'

def test_symbol_traversal_stops_after_page(rt,monkeypatch):
    from kiro_byo.code_intelligence import CodeSymbol
    rt._code._ts=None
    (rt.workspace_root/'a.py').write_text('def a(): pass\n')
    def generate(source, *, check):
        for i in range(4):
            if i>2: pytest.fail('materialized more than one page plus lookahead')
            yield CodeSymbol(str(i),'function',1,1)
    monkeypatch.setattr(rt._code,'_python_ast_symbols',generate)
    assert rt._code.symbols('a.py',max_results=2)['next_offset']==3

def test_query_budget_and_offset_with_adapter_stub(rt):
    class Adapter:
        def query(self, language, source, query_text, *, start_line, end_line):
            assert (start_line,end_line)==(2,3)
            for i in range(10):
                yield {'capture':'name','node_type':'identifier','start_line':2,'end_line':3,'text':'x'*10000,'i':i}
    (rt.workspace_root/'a.py').write_text('a=1\nb=2\nc=3\n')
    rt._code._ts=Adapter()
    result=rt._code.query('a.py','(identifier) @name',start_line=2,end_line=3,offset=2,max_results=1,max_chars=2000)
    assert result['next_offset']==3 and result['matches'][0]['i']==1
    assert result['matches'][0]['text_truncated'] and len(result['matches'][0]['text'])<=2048

def test_real_tree_sitter_query_if_installed(rt):
    if not rt._code.tree_sitter_available:
        pytest.skip('optional Tree-sitter grammars not installed')
    (rt.workspace_root/'a.py').write_text('a=1\nb=2\nc=3\n')
    result=json.loads(call(rt,'code_query',path='a.py',query='(identifier) @id',start_line=2,end_line=2).text)
    assert [m['text'] for m in result['matches']]==['b']

def test_shared_adapter_initialized_once(monkeypatch):
    import kiro_byo.code_intelligence as ci
    monkeypatch.setattr(ci,'_adapter_snapshot',None)
    calls=[]
    class Stub:
        def __init__(self): calls.append(1)
    monkeypatch.setattr(ci,'_TreeSitterAdapter',Stub)
    a=ci.CodeIntelligenceEngine(None); b=ci.CodeIntelligenceEngine(None)
    assert a._ts is b._ts and ci.tree_sitter_runtime_available() and calls==[1]

def test_query_without_optional_runtime(rt):
    rt._code._ts=None
    with pytest.raises(CodeIntelligenceError,match='requires Tree-sitter'):
        rt._code.query('a.py','(identifier) @id')

def test_query_adapter_limits_capture_before_decode():
    from kiro_byo.code_intelligence import _TreeSitterAdapter
    from types import SimpleNamespace
    adapter=_TreeSitterAdapter.__new__(_TreeSitterAdapter)
    adapter.parse=lambda language, source: (object(),SimpleNamespace(root_node=object()))
    adapter.Query=lambda lang,text: object()
    ranges=[]
    node=SimpleNamespace(start_byte=0,end_byte=10000,start_point=(1,0),end_point=(1,10000),type='string')
    class Cursor:
        def __init__(self,query): pass
        def set_point_range(self,start,end): ranges.append((start,end))
        def captures(self,root): return {'string':[node]}
    adapter.QueryCursor=Cursor
    rows=list(adapter.query('python',b'x'*10000,'(string) @string',start_line=2,end_line=3))
    assert ranges==[((1,0),(3,0))]
    assert len(rows[0]['text'])==2048 and rows[0]['text_truncated']

def test_cancel_during_symbol_free_traversal(rt):
    rt._code._ts=None
    (rt.workspace_root/'a.py').write_text('x=1\n'*5000)
    calls=0
    def probe():
        nonlocal calls
        calls+=1
        return 'steered' if calls>5 else None
    result=rt.execute(rt.validate('code_symbols',{'path':'a.py'}),interrupt_probe=probe)
    assert result.interruption=='steered' and result.exit_code==130
