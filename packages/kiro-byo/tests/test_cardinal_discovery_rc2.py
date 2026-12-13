import json
from types import SimpleNamespace
import pytest
from kiro_byo.host.crew_model_ui_contract import patch_editor_labels, EDITOR_LABEL_MARK
from kiro_byo.host.crew_dashboard_patch import DashboardPatchError
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.turn_runner import TurnRunnerMixin

@pytest.mark.parametrize('picked,model',[('M','H'),('k','B'),('M','U')])
def test_editor_variants(picked,model):
    source = f'/* next-model-uses-line model_runs_instead */ f({{harness:Tt,picked:{picked}?.model,model:{model}.model}}); f({{harness:Tt,picked:{picked}?.model}}); t(`model_uses`,{{model:{model}.model}});'
    patched = patch_editor_labels(source,{})
    assert EDITOR_LABEL_MARK in patched
    assert f'picked:_kiroByoDisplay({picked}?.model)' in patched
    assert patched.count(f'_kiroByoDisplay({model}.model)') == 2
    assert patch_editor_labels(patched,{}) == patched
    with pytest.raises(DashboardPatchError):
        patch_editor_labels(source+source,{})

def binding(name,desc,server='fixture'):
    return ToolBinding(f'mcp__{server}__{name}',server,name,desc,{'type':'object'})

def test_unicode_and_exact_name_and_no_fuzzy_false_positive():
    m=McpManager([],share_catalog=False)
    rows=[binding('read_document','日本語の文書検索'),binding('read','read a file'),binding('read_file','read'),binding('other','中文网页搜索')]
    m.bindings={r.public_name:r for r in rows}
    assert m.search_tools('文書検索')[0]==[rows[0]]
    assert m.search_tools('中文网页搜索')[0]==[rows[3]]
    assert m.search_tools('ＲＥＡＤ')[0][0]==rows[1]
    assert m.search_tools('reaad')[0]==[]
    assert m.search_tools('read',allowed=lambda b:b!=rows[1])[0][0]!=rows[1]

def test_native_multilingual_discovery():
    s=Session('test','.','fixture')
    s.native=SimpleNamespace(specs=lambda:[SimpleNamespace(name='transcribe_audio',description='Audio transcription'),SimpleNamespace(name='analyze_image',description='Analyze image')])
    s.active_native_specialists=set()
    r=TurnRunnerMixin()
    for q in ('音声文字起こし','语音转录','transcribe audio'):
        result,_,_=r._search_native_specialists(s,{'query':q})
        assert [x['name'] for x in json.loads(result)['loaded']]==['transcribe_audio']
