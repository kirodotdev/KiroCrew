"""Regression coverage for optional Format and deferred Tool boundaries."""
from pathlib import Path
import os
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError
from kiro_byo.native_specs import NativeRuntimePolicy, available_native_tool_specs
from kiro_byo.config import KiroByoConfig
from kiro_byo.cardinal_modules import catalog
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime import tool_catalog_search
from test_095_crew_document_mode import crew, runtime, office, run


def test_absent_format_advertises_only_text_modes(monkeypatch, tmp_path):
    original = catalog.installed
    monkeypatch.setattr(catalog, 'installed', lambda name: name != 'format_module' and original(name))
    specs = {s.name:s for s in available_native_tool_specs(NativeRuntimePolicy(False, ()), tree_sitter_ok=False, config=KiroByoConfig(()))}
    assert specs['read'].input_schema['properties']['mode']['enum'] == ['snapshot','stream','auto']
    assert 'member' not in specs['read'].input_schema['properties']
    assert 'PDF' not in specs['read_files'].description
    rt = NativeToolRuntime(tmp_path)
    try:
        (tmp_path/'a.txt').write_text('hello')
        assert 'hello' in rt.execute(rt.validate('read', {'path':'a.txt','mode':'auto'})).text
        with pytest.raises(ToolValidationError, match='read mode'):
            rt.validate('read', {'path':'a.txt','mode':'format'})
        (tmp_path/'a.pdf').write_bytes(b'%PDF-1.4')
        invocation = rt.validate('read', {'path':'a.pdf','mode':'auto'})
        with pytest.raises(NativeToolError, match='Format Module is not installed'):
            rt.preflight(invocation)
        invocation = rt.validate('read_files', {'paths':['a.txt','a.pdf'],'mode':'auto'})
        with pytest.raises(NativeToolError, match='Format Module is not installed'):
            rt.preflight(invocation)
    finally:
        rt.close()


def test_document_long_line_can_be_recovered_by_fixed_offsets(runtime,tmp_path,crew):
    path = tmp_path/'long.docx'; office(path)
    content = ''.join(f'{i:04d}' for i in range(1300))
    crew.doc_parser.extract_text = lambda *a,**k: content + '\nLAST'
    # One fragment per response, change output budget without changing offsets.
    import re
    parts=[]; offset=1
    while True:
        text=run(runtime,path.name,offset=offset,limit=1,max_chars=1000 if offset%2 else 1800).text
        assert 'row truncated' not in text and 'line truncated' not in text
        rows=[line for line in text.splitlines() if re.match(r'^\d+: ',line)]
        assert len(rows)==1
        parts.append(rows[0].split(': ',1)[1])
        match=re.search(r'\[use offset=(\d+) to continue\]',text)
        if not match: break
        offset=int(match.group(1))
        assert offset<100
    assert parts[-1]=='LAST'
    assert ''.join(parts[:-1])==content


def test_document_uses_existing_safe_regular_file_open(runtime,tmp_path,crew,monkeypatch):
    path=tmp_path/'guarded.docx'; office(path)
    original=Path.open
    def guarded(self,*args,**kwargs):
        if self==path:
            pytest.fail('document must use the shared regular-file descriptor guard')
        return original(self,*args,**kwargs)
    monkeypatch.setattr(Path,'open',guarded)
    assert '第一段' in run(runtime,path.name).text


def test_search_discards_binding_changed_during_scoring(monkeypatch):
    manager=McpManager([],share_catalog=False)
    old=ToolBinding('mcp__ops__read','ops','read','read file',{'type':'object'})
    other=ToolBinding('mcp__ops__read2','ops','read2','read file',{'type':'object'})
    manager.bindings={old.public_name:old,other.public_name:other}
    original=tool_catalog_search.prepare_score
    def prepare(query):
        score=original(query)
        def racing(*args):
            manager.bindings.pop(old.public_name,None)
            return score(*args)
        return racing
    monkeypatch.setattr(tool_catalog_search,'prepare_score',prepare)
    matches,_=manager.search_tools('read',limit=1,verified_only=True)
    assert matches==[other]


@pytest.mark.parametrize('name,module,args,result', [
    ('analyze_image','specialized_vision',{'file_path':'image.png','prompt':'check'},{'file':'image.png'}),
    ('transcribe_audio','specialized_audio',{'file_path':'audio.wav'},{'file':'audio.wav'}),
    ('generate_image','specialized_images',{'prompt':'draw'},{'path':'image.png'}),
    ('synthesize_speech','specialized_speech',{'text':'hello'},{'path':'audio.wav'}),
    ('video_task','specialized_video',{'action':'status','job_id':'a'*64},{'status':'pending'}),
])
def test_specialist_display_description_stays_at_crew_boundary(runtime, monkeypatch,name,module,args,result):
    import importlib
    from kiro_byo.native_specs import NATIVE_TOOL_SPECS
    from kiro_byo.cardinal_modules.tool_layer import execution
    spec=next(s for s in NATIVE_TOOL_SPECS if s.name==name)
    monkeypatch.setitem(runtime._specs,name,spec)
    invocation=runtime.validate(name,{**args,'description':'Crew activity label'})
    tool_config=KiroByoConfig((),tool_only=True)
    monkeypatch.setattr(execution,'load_tool_config',lambda:tool_config)
    called=[]
    def executor(config,sandbox,**kwargs):
        assert config is tool_config
        assert 'description' not in kwargs
        assert all(kwargs[k]==v for k,v in args.items())
        called.append(kwargs)
        return result
    monkeypatch.setattr(importlib.import_module('kiro_byo.'+module),name,executor)
    out=runtime.execute(invocation)
    import json
    assert json.loads(out.text)==result
    assert len(called)==1 and invocation.arguments['description']=='Crew activity label'
