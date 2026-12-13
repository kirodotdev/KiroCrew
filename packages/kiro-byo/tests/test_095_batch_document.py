"""Mixed-document batch, same read authorization and output budget."""
import pytest
from kiro_byo.native_tools import NativeToolError, ToolValidationError
from kiro_byo.sandbox import SandboxError
from test_095_crew_document_mode import runtime, crew, office


def batch(runtime, paths, **kwargs):
    return runtime.execute(runtime.validate('read_files', {'paths': paths, 'mode': 'auto', **kwargs}))


def test_mixed_batch(runtime,tmp_path,crew):
    office(tmp_path/'報告.docx')
    (tmp_path/'note.txt').write_text('plain text',encoding='utf-8')
    (tmp_path/'a.PDF').write_bytes(b'%PDF-1.4\n')
    result=batch(runtime,['報告.docx','note.txt','a.PDF'],max_chars=3600)
    assert '第一段' in result.text and 'plain text' in result.text and '第一页' in result.text
    assert len(result.text)<=3600
    assert result.touched_paths==('報告.docx','note.txt','a.PDF')


def test_auto_single_read(runtime,tmp_path,crew):
    office(tmp_path/'報告.docx')
    result=runtime.execute(runtime.validate('read',{'path':'報告.docx','mode':'auto'}))
    assert '第一段' in result.text


def test_batch_document_limit_before_parser(runtime,tmp_path,crew):
    names=[f'{i}.docx' for i in range(5)]
    for n in names:office(tmp_path/n)
    crew.doc_parser.extract_text=lambda *a,**k:pytest.fail('must limit before parsing')
    with pytest.raises(NativeToolError,match='four'):
        batch(runtime,names)


def test_batch_scope_all_checked_first(runtime,tmp_path,crew):
    office(tmp_path/'ok.docx')
    (tmp_path.parent/'bad.docx').write_bytes(b'not office')
    crew.doc_parser.extract_text=lambda *a,**k:pytest.fail('must check paths before parsing')
    with pytest.raises((NativeToolError,SandboxError)):
        batch(runtime,['ok.docx',str(tmp_path.parent/'bad.docx')])


def test_tight_document_budget_refused(runtime,tmp_path,crew):
    for n in ['a.docx','b.docx']:office(tmp_path/n)
    crew.doc_parser.extract_text=lambda *a,**k:pytest.fail('must check budget before parsing')
    with pytest.raises(NativeToolError,match='budget'):
        batch(runtime,['a.docx','b.docx'],max_chars=1000)


def test_auto_fingerprint_rejected_and_text_encoding_allowed(runtime,tmp_path):
    with pytest.raises(ToolValidationError):
        runtime.validate('read',{'path':'a.txt','mode':'auto','include_sha256':True})
    (tmp_path/'a.txt').write_bytes('日本語'.encode('cp932'))
    assert '日本語' in runtime.execute(runtime.validate('read',{'path':'a.txt','mode':'auto','encoding':'cp932'})).text
    (tmp_path/'a.pdf').write_bytes(b'%PDF-1.4')
    with pytest.raises(NativeToolError,match='does not accept a text encoding'):
        runtime.execute(runtime.validate('read',{'path':'a.pdf','mode':'auto','encoding':'cp932'}))
