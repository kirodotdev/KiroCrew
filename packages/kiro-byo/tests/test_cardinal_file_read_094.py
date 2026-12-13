from pathlib import Path
import threading
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError
from kiro_byo.sandbox import SandboxError

@pytest.fixture
def rt(tmp_path):
    runtime = NativeToolRuntime(tmp_path)
    yield runtime
    runtime.close()

def call(rt, name, **args):
    return rt.execute(rt.validate(name, args))

def test_read_encoding_and_exact_eof(rt):
    (rt.sandbox.root / '日本語.txt').write_bytes('一\r\n二\r\n'.encode('utf-16'))
    result = call(rt, 'read', path='日本語.txt', limit=2).text
    assert '1: 一\n2: 二' in result
    assert 'use offset=' not in result

def test_read_budget_and_continuation(rt):
    (rt.sandbox.root / 'long.txt').write_text(('あ'*100+'\n')*300, encoding='utf-8')
    result = call(rt, 'read', path='long.txt', max_chars=1000).text
    assert len(result) <= 1000
    assert 'use offset=' in result

def test_batch_budget_preserves_each_file(rt):
    for name in ('a.txt','b.txt'):
        (rt.sandbox.root / name).write_text(('x'*100+'\n')*100, encoding='utf-8')
    result = call(rt, 'read_files', paths=['a.txt','b.txt'], max_chars=2000).text
    assert len(result) <= 2000
    assert '===== a.txt =====' in result and '===== b.txt =====' in result
    assert result.count('use offset=') == 2

def test_directory_paging_and_symlink_consistency(rt):
    root = rt.sandbox.root
    for name in ('a.txt','b.txt','c.txt'):
        (root / name).touch()
    try:
        (root/'alias').symlink_to(root/'a.txt')
    except OSError:
        pytest.skip('symlinks unavailable')
    a = call(rt, 'list_directory', offset=2, limit=1).text
    b = call(rt, 'read', path='.', offset=2, limit=1).text
    assert a == b and 'b.txt' in a and 'use offset=3' in a and 'alias' not in a

def test_glob_segment_and_recursive(rt):
    root = rt.sandbox.root
    (root/'src/sub').mkdir(parents=True)
    (root/'src/a.py').touch(); (root/'src/sub/b.py').touch()
    result = call(rt,'glob',pattern='src/*.py').text
    assert 'src/a.py' in result and 'src/sub/b.py' not in result
    assert 'src/sub/b.py' in call(rt,'glob',pattern='src/**/*.py').text

def test_grep_literal_context_and_encoding(rt):
    (rt.sandbox.root/'a.txt').write_bytes('before\n値[a]\nafter\n'.encode('utf-16'))
    result = call(rt,'grep',pattern='値[a]',literal=True,context_lines=1).text
    assert 'a.txt:2: 値[a]' in result
    assert 'before' in result and 'after' in result

def test_cancelled_discovery(rt):
    cancel = threading.Event(); cancel.set()
    result = rt.execute(rt.validate('glob', {'pattern':'**/*'}),cancel_event=cancel)
    assert result.interruption == 'cancelled' and result.exit_code == 130

def test_ignore_refresh_and_secret(rt):
    root=rt.sandbox.root
    (root/'later.txt').touch(); (root/'.env').write_text('secret')
    (root/'.gitignore').write_text('later.txt\n')
    result=call(rt,'glob',pattern='**/*').text
    assert 'later.txt' not in result and '.env' not in result
    with pytest.raises(SandboxError): call(rt,'read',path='.env')

def test_grep_page_counts_hits_not_context(rt):
    (rt.sandbox.root/'a.txt').write_text('hit\nmid\nhit\nend\n')
    first=call(rt,'grep',pattern='hit',context_lines=1,max_results=1).text
    second=call(rt,'grep',pattern='hit',context_lines=1,max_results=1,offset=2).text
    assert 'a.txt:1: hit' in first and 'use offset=2' in first
    assert 'a.txt:3: hit' in second and 'use offset=' not in second

def test_grep_context_does_not_displace_match(rt):
    (rt.sandbox.root/'a.txt').write_text('x'*2000+'\nhit\n'+'y'*2000)
    result=call(rt,'grep',pattern='hit',context_lines=1,max_chars=1000).text
    assert 'a.txt:2: hit' in result and 'context omitted' in result and len(result)<=1000

def test_binary_and_invalid_text_not_silently_replaced(rt):
    (rt.sandbox.root/'a.bin').write_bytes(b'abc\x00def')
    (rt.sandbox.root/'b.txt').write_bytes(b'\x80abc')
    for p in ('a.bin','b.txt'):
        with pytest.raises(NativeToolError): call(rt,'read',path=p)
    result=call(rt,'grep',pattern='abc').text
    assert 'skipped 2' in result and '(no matches)' in result

def test_discovery_cooperative_steer(rt):
    for i in range(10): (rt.sandbox.root/f'{i}.txt').touch()
    calls=0
    def probe():
        nonlocal calls
        calls+=1
        return 'steered' if calls>4 else None
    result=rt.execute(rt.validate('glob',{'pattern':'**/*'}),interrupt_probe=probe)
    assert result.interruption=='steered' and result.exit_code==130

def test_batch_denied_target_not_read(rt):
    (rt.sandbox.root/'a.txt').write_text('ordinary')
    (rt.sandbox.root/'.env').write_text('secret')
    with pytest.raises(SandboxError): call(rt,'read_files',paths=['a.txt','.env'])

def test_authorized_dispatch_passes_control_plane(rt):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
    from kiro_byo.native_tools import NativeToolResult
    class Host(NativeToolDispatchMixin):
        _emit_tool_status=Mock()
        _runtime_event=Mock()
        _tool_interrupt_reason=Mock(return_value='steered')
    host=Host()
    session=SimpleNamespace(native=SimpleNamespace(execute=Mock(return_value=NativeToolResult('interrupted',exit_code=130,interruption='steered')),audit=SimpleNamespace(record=Mock())),session_id='s',cancel_event=threading.Event())
    for name,args in [('read',{'path':'.'}),('read_files',{'paths':['.']}),('list_directory',{}),('glob',{'pattern':'*'}),('grep',{'pattern':'x'})]:
        result=host._run_authorized_native_invocation(session,SimpleNamespace(call_id='test'),rt.validate(name,args),permission_choice='allow_once',added_scope_roots=())
        kwargs=session.native.execute.call_args.kwargs
        assert kwargs['cancel_event'] is session.cancel_event and kwargs['interrupt_probe']()=='steered'
        assert result[2]=='steered'
