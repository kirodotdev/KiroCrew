import sys
from types import ModuleType, SimpleNamespace
import zipfile
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from test_095_crew_document_mode import crew, runtime, run

@pytest.fixture
def workbook(tmp_path, crew, monkeypatch):
    p = tmp_path / '実験.xlsx'
    with zipfile.ZipFile(p, 'w') as z:
        z.writestr('xl/workbook.xml', '<workbook/>')
    reader = ModuleType('kiro_crew.workbook_rows')
    monkeypatch.setitem(sys.modules, reader.__name__, reader)
    return p, reader


def test_workbook_reuses_crew_open_handle(runtime, workbook):
    p, reader = workbook
    def read(handle, **kwargs):
        assert handle.read(4) == b'PK\x03\x04'
        assert kwargs['max_chars'] <= 256000
        assert kwargs['keep_blanks'] and kwargs['labels_count']
        assert kwargs['collapse_whitespace']
        return SimpleNamespace(rows=[('実験 · row 2','電圧\t\t1.5'),('結果 · row 3','中文')], sheets=2, cut=False, failure=None)
    reader.read_workbook_rows = read
    result = run(runtime, p.name)
    assert '実験 · row 2: 電圧\t\t1.5' in result.text
    assert '結果 · row 3: 中文' in result.text
    assert 'cached' in result.text and 'formula' in result.text
    assert result.touched_paths == (p.name,)


def test_workbook_cut_and_line_continuation(runtime, workbook):
    p, reader = workbook
    reader.read_workbook_rows = lambda *a, **k: SimpleNamespace(rows=[('S · row 1','one'),('S · row 4','four'),('S · row 9','nine')], sheets=1, cut=True, failure=None)
    text = run(runtime,p.name,offset=2,limit=1).text
    assert 'row 4: four' in text and 'offset=3' in text and 'truncated' in text
    assert 'row 1: one' not in text


def test_workbook_partial_failure_is_not_success(runtime, workbook):
    p, reader = workbook
    reader.read_workbook_rows = lambda *a, **k: SimpleNamespace(rows=[('S · row 1','partial')], sheets=1, cut=False, failure=ValueError('bad xml'))
    with pytest.raises(NativeToolError,match='workbook extraction failed'):
        run(runtime,p.name)


def test_workbook_missing_library(runtime, workbook, monkeypatch):
    p, _ = workbook
    monkeypatch.setitem(sys.modules,'kiro_crew.workbook_rows',None)
    with pytest.raises(NativeToolError,match='dependency unavailable'):
        run(runtime,p.name)


def test_workbook_empty(runtime, workbook):
    p, reader = workbook
    reader.read_workbook_rows = lambda *a, **k: SimpleNamespace(rows=[], sheets=1, cut=False, failure=None)
    with pytest.raises(NativeToolError,match='no extractable text'):
        run(runtime,p.name)


def test_workbook_archive_guard(runtime, workbook):
    p, reader = workbook
    with zipfile.ZipFile(p, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('xl/sharedStrings.xml', b'x'*(8*1024*1024+1))
    reader.read_workbook_rows = lambda *a, **k: pytest.fail('must reject before parser')
    with pytest.raises(NativeToolError,match='expansion budget'):
        run(runtime,p.name)
