"""Actual package bytes and main-model management projection regression."""
import zipfile
import stat
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from kiro_byo.models.provider_admin import _safe_provider

@pytest.fixture
def rt(tmp_path):
    pytest.importorskip('kiro_crew.zip_vet')
    r=NativeToolRuntime(tmp_path)
    yield r
    r.close()

def read(rt, path, **args):
    return rt.execute(rt.validate('read', {'path':path,'mode':'package',**args})).text

@pytest.mark.parametrize('name,member,source',[
    ('表格.xlsm','xl/worksheets/sheet1.xml','<c r="A1"><f>SUM(B1:B3)</f><v>12</v></c>'),
    ('文档.docx','word/comments.xml','<w:comment>日本語</w:comment>'),
    ('slides.pptm','ppt/notesSlides/notesSlide1.xml','<notes>原文</notes>'),
    ('book.epub','EPUB/content.xhtml','<p>原文</p>'),
    ('sheet.ods','content.xml','<table:table-cell table:formula="of:=1+2"/>'),
    ('scene.usdz','metadata.json','{"name":"scene"}'),
    ('game.mcworld','manifest.json','{"format_version":2}')])
def test_package_source(tmp_path,rt,name,member,source):
    path=tmp_path/name
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr(member,source)
        z.writestr('vbaProject.bin',b'not executed')
    before=path.read_bytes()
    assert member in read(rt,name)
    assert source in read(rt,name,member=member)
    with pytest.raises(NativeToolError,match='source text'): read(rt,name,member='vbaProject.bin')
    assert path.read_bytes()==before

def test_package_guard(tmp_path,rt):
    with zipfile.ZipFile(tmp_path/'a.zip','w') as z:
        for name in ('../bad.txt','/bad.txt','x/.env','x/providers.json','x/key.pem','x/CON.txt','x/a:stream.txt'):
            z.writestr(name,'sensitive')
        link=zipfile.ZipInfo('link.txt'); link.create_system=3; link.external_attr=(stat.S_IFLNK|0o777)<<16
        z.writestr(link,'../private')
        z.writestr('good.txt','ok')
        z.writestr('large.txt','a'*(1024*1024+1))
        z.writestr('binary.txt',b'\x00\xff')
    out=read(rt,'a.zip')
    assert 'good.txt' in out and 'providers.json' not in out and 'link.txt' not in out and '../bad' not in out
    for name in ('../bad.txt','x/.env','x/providers.json','link.txt','large.txt','binary.txt'):
        with pytest.raises(NativeToolError): read(rt,'a.zip',member=name)

def test_package_duplicate_and_paging(tmp_path,rt):
    with zipfile.ZipFile(tmp_path/'a.zip','w') as z:
        z.writestr('A.txt','a');z.writestr('a.txt','b')
    with pytest.raises(NativeToolError,match='ambiguous'):read(rt,'a.zip')
    with zipfile.ZipFile(tmp_path/'b.zip','w') as z:
        z.writestr('a.txt','a\nb\nc')
    assert 'offset=2' in read(rt,'b.zip',member='a.txt',limit=1)
    assert '2: b' in read(rt,'b.zip',member='a.txt',offset=2,limit=1)

def test_management_uses_chat_gate_and_keeps_raw_legacy():
    from copy import deepcopy
    provider={'id':'p','type':'openai-compatible','base_url':'https://example.invalid/v1','models':[
        {'id':'omni','agent_candidate':True,'task_types':['agent_chat','image_generation'],'output_modalities':['text','image']},
        {'id':'embed','agent_candidate':False,'task_types':['embedding']},
        {'id':'old-tts','agent_candidate':True},
        {'id':'video-generator','task_types':['video_generation'],'output_modalities':['video']},
        'future-model']}
    before=deepcopy(provider)
    row=_safe_provider(provider,None,credential_record='')
    assert {m['id'] for m in row['models']}=={'omni','future-model'}
    assert row['model_count']==2 and row['legacy_excluded_model_count']==3
    assert provider==before


def test_reject_legacy_specialist_default(tmp_path):
    import json
    from kiro_byo.paths import use_app_home
    from kiro_byo.config import ConfigError
    from kiro_byo.credential_store import MemoryCredentialStore
    from kiro_byo.models.provider_admin import set_default_model
    path=tmp_path/'config/providers.json';path.parent.mkdir()
    raw={'credential_schema_version':1,'providers':[{'id':'p','base_url':'https://example.invalid/v1','models':[{'id':'old-tts','agent_candidate':True},{'id':'chat','agent_candidate':True}]}]}
    path.write_text(json.dumps(raw));before=path.read_bytes()
    with use_app_home(tmp_path):
        with pytest.raises(ConfigError,match='not admitted'):
            set_default_model('p','old-tts',store=MemoryCredentialStore())
        assert path.read_bytes()==before
        set_default_model('p','chat',store=MemoryCredentialStore())
    assert json.loads(path.read_text())['default_model']=='p/chat'
