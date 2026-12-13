import codecs
import hashlib
import os
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError

@pytest.fixture
def rt(tmp_path):
    runtime = NativeToolRuntime(tmp_path)
    yield runtime
    runtime.close()

def call(rt, name, **args):
    return rt.execute(rt.validate(name, args))

@pytest.mark.parametrize('bom,encoding', [(codecs.BOM_UTF8,'utf-8'), (codecs.BOM_UTF16_LE,'utf-16-le'), (codecs.BOM_UTF16_BE,'utf-16-be'), (codecs.BOM_UTF32_LE,'utf-32-le')])
def test_preserve_windows_encoding_and_newlines(rt,bom,encoding):
    p=rt.workspace_root/'设置.ps1'
    p.write_bytes(bom+'旧\r\n第二\r\n'.encode(encoding))
    call(rt,'edit',path=p.name,old_text='旧\n第二',new_text='新\n第三')
    assert p.read_bytes()==bom+'新\r\n第三\r\n'.encode(encoding)

def test_read_version_and_conflict(rt):
    p=rt.workspace_root/'a.txt'; p.write_bytes(b'old\r\n')
    digest=hashlib.sha256(p.read_bytes()).hexdigest()
    assert digest in call(rt,'read',path=p.name,include_sha256=True).text
    p.write_bytes(b'external\r\n')
    for name,args in [('write',{'content':'new'}),('edit',{'old_text':'external','new_text':'new'}),('delete_file',{})]:
        with pytest.raises(NativeToolError,match='changed'):
            call(rt,name,path=p.name,expected_sha256=digest,**args)
        assert p.read_bytes()==b'external\r\n'

def test_version_success(rt):
    p=rt.workspace_root/'a.txt';p.write_bytes(b'old')
    call(rt,'write',path=p.name,content='new',expected_sha256=hashlib.sha256(b'old').hexdigest())
    call(rt,'delete_file',path=p.name,expected_sha256=hashlib.sha256(b'new').hexdigest())
    assert not p.exists()

def test_write_create_only(rt):
    p=rt.workspace_root/'a.txt'
    call(rt,'write',path=p.name,content='first',create_only=True)
    with pytest.raises(NativeToolError,match='exists'):
        call(rt,'write',path=p.name,content='second',create_only=True)
    assert p.read_bytes()==b'first'

def test_write_preserves_mode(rt):
    if os.name=='nt': pytest.skip('POSIX mode check')
    p=rt.workspace_root/'a.sh';p.write_bytes(b'old');p.chmod(0o751)
    call(rt,'write',path=p.name,content='new')
    assert p.stat().st_mode & 0o777==0o751

def test_invalid_digest(rt):
    for name,args in [('write',{'content':'new'}),('edit',{'old_text':'old','new_text':'new'}),('delete_file',{})]:
        with pytest.raises(ToolValidationError,match='expected_sha256'):
            rt.validate(name,{'path':'a.txt','expected_sha256':'bad',**args})

def test_batch_guard_before_any_mutation(rt):
    a=rt.workspace_root/'a';b=rt.workspace_root/'b';a.write_bytes(b'old');b.write_bytes(b'old')
    with pytest.raises(NativeToolError,match='changed'):
        call(rt,'edit',edits=[{'path':'a','old_text':'old','new_text':'new'},{'path':'b','old_text':'old','new_text':'new','expected_sha256':'0'*64}])
    assert a.read_bytes()==b.read_bytes()==b'old'

@pytest.mark.parametrize('name', ['write','edit'])
def test_external_change_before_commit(rt, monkeypatch, name):
    p=rt.workspace_root/'a.txt'; p.write_bytes(b'old')
    original=rt._atomic_write
    def race(path, content, **kwargs):
        p.write_bytes(b'external')
        return original(path, content, **kwargs)
    monkeypatch.setattr(rt,'_atomic_write',race)
    args={'content':'new','expected_sha256':hashlib.sha256(b'old').hexdigest()} if name=='write' else {'old_text':'old','new_text':'new'}
    with pytest.raises(NativeToolError,match='changed'):
        call(rt,name,path=p.name,**args)
    assert p.read_bytes()==b'external'
    assert list(rt.workspace_root.iterdir())==[p]

def test_utf16_patch_rollback(rt, monkeypatch):
    a=rt.workspace_root/'a.ps1';b=rt.workspace_root/'b.txt'
    original=codecs.BOM_UTF16_BE+'旧\r\n'.encode('utf-16-be')
    a.write_bytes(original);b.write_bytes(b'old')
    write=rt._atomic_write
    def fail(path,*args,**kwargs):
        if path==b: raise OSError('simulated lock')
        return write(path,*args,**kwargs)
    monkeypatch.setattr(rt,'_atomic_write',fail)
    with pytest.raises(NativeToolError,match='prior writes were restored'):
        call(rt,'edit',edits=[{'path':a.name,'patch':'@@ -1 +1 @@\n-旧\n+新\n'},{'path':b.name,'old_text':'old','new_text':'new'}])
    assert a.read_bytes()==original and b.read_bytes()==b'old'

def test_create_only_external_race(rt, monkeypatch):
    p=rt.workspace_root/'a.txt'; original=rt._atomic_write
    def race(path, content, **kwargs):
        p.write_bytes(b'external')
        return original(path, content, **kwargs)
    monkeypatch.setattr(rt,'_atomic_write',race)
    with pytest.raises(NativeToolError,match='exists'):
        call(rt,'write',path=p.name,content='new',create_only=True)
    assert p.read_bytes()==b'external'
