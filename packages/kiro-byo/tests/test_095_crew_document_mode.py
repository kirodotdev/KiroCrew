import sys
import threading
import zipfile
from types import ModuleType, SimpleNamespace

import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError

@pytest.fixture
def runtime(tmp_path):
    rt = NativeToolRuntime(tmp_path)
    yield rt
    rt.close()

@pytest.fixture
def crew(monkeypatch):
    package = ModuleType('kiro_crew'); package.__path__ = []
    doc = ModuleType('kiro_crew.doc_parser')
    pdf = ModuleType('kiro_crew.pdf_extract')
    package.doc_parser = doc; package.pdf_extract = pdf
    vet=ModuleType('kiro_crew.zip_vet'); vet.TAIL_WINDOW=65557; vet.vet_zip_inventory_bytes=lambda *a, **k:None
    vet.ZipInventoryRejected=type('ZipInventoryRejected',(ValueError,),{})
    monkeypatch.setitem(sys.modules, vet.__name__, vet)
    security=ModuleType('kiro_crew.security'); security.is_sensitive_path=lambda path: False
    monkeypatch.setitem(sys.modules, security.__name__, security)
    monkeypatch.setitem(sys.modules, 'kiro_crew', package)
    monkeypatch.setitem(sys.modules, doc.__name__, doc)
    monkeypatch.setitem(sys.modules, pdf.__name__, pdf)
    doc.extract_text = lambda path, *, max_chars, fileobj: '第一段\n第二段\n第三段'
    doc.extract_slides = lambda path, *, max_chars, fileobj, strict: [(1, '首页'), (3, '第三页')]
    pdf.extract_pdf_segments = lambda source, *, max_chars, deadline, max_pages: SimpleNamespace(segments=(('page 00001','第一页'),), truncated=False, failure=None, pages=1)
    return package

def office(path):
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('word/document.xml', '<x/>')


def run(runtime, path, **kwargs):
    return runtime.execute(runtime.validate('read', {'path':path, 'mode':'document', **kwargs}))

def test_docx_uses_open_file_and_bounds(runtime,tmp_path,crew):
    p=tmp_path/'报告.docx'; office(p)
    def extract(path, *, max_chars, fileobj):
        assert path == str(p) and fileobj.read(4)==b'PK\x03\x04'
        assert 0 < max_chars <= 256001
        return '第一段\n第二段\n第三段'
    crew.doc_parser.extract_text=extract
    result=run(runtime,p.name,offset=2,limit=1)
    assert '第二段' in result.text and 'offset=3' in result.text
    assert result.touched_paths == (p.name,)

def test_pdf_page_labels_and_truncation(runtime,tmp_path,crew):
    p=tmp_path/'a.pdf'; p.write_bytes(b'%PDF-1.4\n')
    def extract(source, *, max_chars, deadline, max_pages):
        assert source.read(5)==b'%PDF-' and max_pages<=200 and max_chars<=256001
        return SimpleNamespace(segments=(('page 00003','正文'),),truncated=True,failure=None,pages=3)
    crew.pdf_extract.extract_pdf_segments=extract
    result=run(runtime,p.name)
    assert 'page 00003' in result.text and '正文' in result.text and 'truncated' in result.text

def test_pptx_slide_labels(runtime,tmp_path,crew):
    p=tmp_path/'a.pptx'; office(p)
    assert 'Slide 3' in run(runtime,p.name).text

def test_failure_and_no_text(runtime,tmp_path,crew):
    p=tmp_path/'a.pdf'; p.write_bytes(b'%PDF-1.4\n')
    crew.pdf_extract.extract_pdf_segments=lambda *a,**k: SimpleNamespace(segments=(),truncated=True,failure='memory',pages=0)
    with pytest.raises(NativeToolError,match='memory'):
        run(runtime,p.name)
    crew.pdf_extract.extract_pdf_segments=lambda *a,**k: SimpleNamespace(segments=(),truncated=False,failure=None,pages=1)
    with pytest.raises(NativeToolError,match='no extractable text'):
        run(runtime,p.name)

def test_bad_format_and_options(runtime,tmp_path,crew):
    p=tmp_path/'a.pdf'; p.write_bytes(b'not pdf')
    with pytest.raises(NativeToolError,match='format'):
        run(runtime,p.name)
    for opts in ({'include_sha256':True},{'encoding':'cp932'}):
        with pytest.raises(ToolValidationError):
            runtime.validate('read', {'path':p.name,'mode':'document',**opts})

def test_cancel_before_parser(runtime,tmp_path,crew):
    p=tmp_path/'a.pdf'; p.write_bytes(b'%PDF-1.4\n')
    crew.pdf_extract.extract_pdf_segments=lambda *a,**k: pytest.fail('cancelled before parser')
    ev=threading.Event(); ev.set()
    assert runtime.execute(runtime.validate('read',{'path':p.name,'mode':'document'}),cancel_event=ev).exit_code==130


def test_office_xml_budget(runtime,tmp_path,crew):
    p=tmp_path/'huge.docx'
    with zipfile.ZipFile(p,'w',compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('word/document.xml', b'x'*(8*1024*1024+1))
    crew.doc_parser.extract_text=lambda *a,**k: pytest.fail('must refuse before parser')
    with pytest.raises(NativeToolError,match='expansion budget'):
        run(runtime,p.name)


def test_outside_workspace_rejected(runtime,tmp_path,crew):
    p=tmp_path.parent/'external.pdf'; p.write_bytes(b'%PDF-1.4\n')
    from kiro_byo.sandbox import SandboxError
    crew.pdf_extract.extract_pdf_segments=lambda *a,**k: pytest.fail('must refuse before parser')
    with pytest.raises((NativeToolError,SandboxError)):
        run(runtime,str(p))


def test_office_nonxml_expansion_budget(runtime,tmp_path,crew):
    p=tmp_path/'huge.pptx'
    with zipfile.ZipFile(p,'w',compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('ppt/part.bin', b'x'*(16*1024*1024+1))
    crew.doc_parser.extract_slides=lambda *a,**k: pytest.fail('must refuse before parser')
    with pytest.raises(NativeToolError,match='expansion budget'):
        run(runtime,p.name)


def test_missing_parser_does_not_fall_back(runtime,tmp_path,crew,monkeypatch):
    p=tmp_path/'a.pdf'; p.write_bytes(b'%PDF-1.4\n')
    monkeypatch.setitem(sys.modules,'kiro_crew.pdf_extract',None)
    with pytest.raises(NativeToolError,match='dependency unavailable'):
        run(runtime,p.name)
