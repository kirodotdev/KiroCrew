"""Regression for 0.10.2. Windows error branches are simulated on Linux."""
import base64
import codecs
import hashlib
import os
import subprocess
import sys
import zipfile
from unittest.mock import patch
from dataclasses import replace
from types import ModuleType, SimpleNamespace
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError
from kiro_byo.process_manager import ByteRingBuffer, ProcessManager, ProcessError
from test_095_crew_document_mode import crew, runtime, run


def call(rt, name, **args):
    return rt.execute(rt.validate(name, args)).text


@pytest.mark.parametrize('bom,codec', [(codecs.BOM_UTF8,'utf-8'), (codecs.BOM_UTF16_LE,'utf-16-le'), (codecs.BOM_UTF16_BE,'utf-16-be'), (codecs.BOM_UTF32_LE,'utf-32-le'), (codecs.BOM_UTF32_BE,'utf-32-be')])
def test_terminal_tail_keeps_bom_when_evicted(bom, codec):
    text = '中文日本語🌱' * 1200 + 'END'
    raw = bom + text.encode(codec)
    buf = ByteRingBuffer(4097)
    for pos in range(0, len(raw), 173):
        buf.append(raw[pos:pos+173])
    assert buf.stats()['discarded_bytes'] > 0
    tail = buf.tail_text(256)
    assert tail.endswith(text[-256:]) and '\ufffd' not in tail


def test_actual_short_shell_utf16_truncated(runtime, monkeypatch):
    runtime.policy = replace(runtime.policy, shell_max_output_bytes=4096)
    script = "import sys,codecs; sys.stdout.buffer.write(codecs.BOM_UTF16_LE+('日本語🌱'*3000+'OUTEND').encode('utf-16-le')); sys.stderr.buffer.write(codecs.BOM_UTF16_BE+('中文🌱'*3000+'ERREND').encode('utf-16-be'))"
    monkeypatch.setattr(runtime, '_shell_argv', lambda _: [sys.executable, '-c', script])
    out = call(runtime, 'shell', command='test')
    assert '日本語🌱OUTEND' in out and '中文🌱ERREND' in out and '\ufffd' not in out
    assert '[output truncated' in out and '[exit_code=0]' in out


def test_windows_command_limit():
    with patch('kiro_byo.tooling.native_tools.os.name','nt'), patch('kiro_byo.tooling.native_tools.shutil.which',return_value='pwsh.exe'):
        command = 'Write-Output "' + '語'*15000 + '"'
        argv = NativeToolRuntime._shell_argv(command)
        assert argv[-2:] == ['-Command', command]
        assert len(subprocess.list2cmdline(argv).encode('utf-16-le'))//2+1<=32767
        with pytest.raises(NativeToolError, match='command-line limit'):
            NativeToolRuntime._shell_argv('🌱'*20000)


def test_process_stdin_complete_and_limit(tmp_path):
    pm=ProcessManager()
    try:
        raw = ('日本語🌱'*3000).encode('utf-8')
        h=pm.start([sys.executable,'-u','-c',f'import sys; data=sys.stdin.buffer.read({len(raw)}); print(len(data),flush=True)'],command='test',cwd=tmp_path,initial_wait_ms=0)
        with pytest.raises(ProcessError,match='64 KiB'):
            pm.send_stdin(h.process_id, 'a'*65537)
        pm.send_stdin(h.process_id, raw.decode('utf-8'))
        h.proc.wait(timeout=5)
        for reader in h._readers: reader.join(timeout=5)
        assert str(len(raw)) in pm.snapshot(h.process_id)['stdout']
    finally:
        pm.close()


def test_process_stdin_blocked_bounded(tmp_path):
    import time
    pm=ProcessManager()
    try:
        h=pm.start([sys.executable,'-c','import time; time.sleep(20)'],command='test',cwd=tmp_path,initial_wait_ms=0)
        start=time.monotonic()
        with pytest.raises(ProcessError,match='stdin timed out'):
            # One write may fit the OS pipe; the child never reads, so fill it.
            for _ in range(32):
                pm.send_stdin(h.process_id, 'x'*65536)
        assert time.monotonic()-start<5
        h.proc.wait(timeout=5)
    finally: pm.close()


def test_batch_explicit_legacy_encoding(runtime,tmp_path):
    for name, value in [('中文.txt','日本語'),('字幕.ass','台詞')]:
        (tmp_path/name).write_bytes(value.encode('cp932'))
    out=call(runtime,'read_files',paths=['中文.txt','字幕.ass'],encoding='cp932')
    assert '日本語' in out and '台詞' in out
    with pytest.raises(ToolValidationError,match='encoding'):
        runtime.validate('read_files',dict(paths=['中文.txt'],encoding='bad'))


def test_batch_mixed_office_and_legacy(runtime,tmp_path,crew):
    p=tmp_path/'模板.dotx'
    with zipfile.ZipFile(p,'w') as z: z.writestr('word/document.xml','<x/>')
    crew.doc_parser.extract_text=lambda path, **kw: '文档正文' if kw['filename']=='document.docx' else ''
    (tmp_path/'字幕.ass').write_bytes('台詞'.encode('cp932'))
    out=call(runtime,'read_files',paths=[p.name,'字幕.ass'],mode='auto',encoding='cp932')
    assert '文档正文' in out and '台詞' in out


@pytest.mark.parametrize('suffix', ['docm','dotx','dotm','pptm','ppsx','ppsm','potx','potm','xlsm','xltx','xltm'])
def test_modern_office_variant(runtime,tmp_path,crew,monkeypatch,suffix):
    path=tmp_path/f'资料.{suffix}'
    if suffix.startswith(('doc','dot')):
        part='word/document.xml'
        def parser(path,*,filename,max_chars,fileobj):
            assert filename=='document.docx' and str(path).endswith(suffix)
            assert fileobj.read(4)==b'PK\x03\x04'
            return '正文'
        crew.doc_parser.extract_text=parser
    elif suffix.startswith(('ppt','pps','pot')):
        part='ppt/presentation.xml'
        def parser(path,*,filename,max_chars,fileobj,strict):
            assert filename=='document.pptx' and strict
            return [(1,'正文')]
        crew.doc_parser.extract_slides=parser
    else:
        part='xl/workbook.xml'
        reader=ModuleType('kiro_crew.workbook_rows');monkeypatch.setitem(sys.modules,reader.__name__,reader)
        reader.read_workbook_rows=lambda *a,**kw: SimpleNamespace(rows=[('Sheet · row 1','正文')],sheets=1,cut=False,failure=None)
    with zipfile.ZipFile(path,'w') as z:
        z.writestr(part,'<x/>');z.writestr('vbaProject.bin',b'never executed')
    raw=path.read_bytes()
    out=call(runtime,'read',path=path.name,mode='auto')
    assert '正文' in out and 'not executed' in out and path.read_bytes()==raw


def test_office_variant_rejects_wrong_package(runtime,tmp_path,crew):
    p=tmp_path/'fake.docm'
    with zipfile.ZipFile(p,'w') as z: z.writestr('xl/workbook.xml','<x/>')
    crew.doc_parser.extract_text=lambda *a,**k: pytest.fail('wrong container must not be parsed')
    with pytest.raises(NativeToolError,match='format mismatch'):
        run(runtime,p.name)


def test_long_package_source_pagination(runtime,tmp_path,monkeypatch,crew):
    p=tmp_path/'报告.xlsx'
    src='<xml>'+('0123456789'*410)+'</xml>'
    with zipfile.ZipFile(p,'w') as z:z.writestr('xl/workbook.xml',src)
    rows=[]
    for i in range(1,(len(src)+511)//512+1):
        out=call(runtime,'read',path=p.name,mode='package',member='xl/workbook.xml',offset=i,limit=1,max_chars=1000)
        row=next(l for l in out.splitlines() if l.startswith(f'{i}: '))
        rows.append(row.split(': ',1)[1]); assert 'row truncated' not in out
    assert ''.join(rows)==src


def _locked():
    e=PermissionError('sharing violation');e.winerror=32;return e


def test_transient_lock_retries(runtime,tmp_path,monkeypatch):
    p=tmp_path/'报告.txt';p.write_bytes(b'old')
    replace_file=os.replace; attempts=[]
    def lock_once(src,dst):
        attempts.append(1)
        if len(attempts)==1: raise _locked()
        return replace_file(src,dst)
    monkeypatch.setattr(os,'replace',lock_once)
    call(runtime,'edit',path=p.name,old_text='old',new_text='new')
    assert len(attempts)==2 and p.read_bytes()==b'new'


def test_lock_retry_revalidates_version(runtime,tmp_path,monkeypatch):
    p=tmp_path/'报告.txt';p.write_bytes(b'old')
    def lock_then_change(src,dst):
        p.write_bytes(b'external');raise _locked()
    monkeypatch.setattr(os,'replace',lock_then_change)
    with pytest.raises(NativeToolError,match='changed'):
        call(runtime,'write',path=p.name,content='new',expected_sha256=hashlib.sha256(b'old').hexdigest())
    assert p.read_bytes()==b'external' and list(tmp_path.iterdir())==[p]


def test_permanent_lock_reports_error(runtime,tmp_path,monkeypatch):
    p=tmp_path/'报告.txt';p.write_bytes(b'old')
    def locked(src,dst): raise _locked()
    monkeypatch.setattr(os,'replace',locked)
    with pytest.raises(NativeToolError,match='in use or locked'):
        call(runtime,'edit',path=p.name,old_text='old',new_text='new')
    assert p.read_bytes()==b'old' and list(tmp_path.iterdir())==[p]
