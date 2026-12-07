"""A document another program holds open is still read for the Knowledge Library on Windows.

Word and Excel hold every open document with delete access, and the CRT open (the builtin
``open``, and ``io.open`` that ``zipfile`` calls for python-docx) grants no delete
sharing, so a CRT open of such a document is a sharing violation. The readers and the
watcher's change hash open through ``platform_compat.open_file_for_shared_read``, which
grants read, write and delete sharing. The file viewer test's ``_WindowsOpens`` runs that
helper's real ``CreateFileW`` branch against a fake ``kernel32`` on any host, and refuses a
CRT open of a held file as CPython on Windows does.
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from typing import Callable

import pytest
from pdf_test_helpers import text_pdf
from test_file_viewer_windows_shared_read import (
    _DELETE,
    _EXCEL,
    _READ,
    _WORD,
    _WRITE,
    _HandlersPlatformCompat,
    _Holder,
    _WindowsOpens,
)
from test_knowledge_office_readers import _deck
from test_knowledge_readers_msg import _msg, _unicode

from kiro_crew.knowledge import folder_watcher, readers, watcher
from kiro_crew.knowledge.readers import FileReader

_PHRASE = "quarterly plan"


def _document(path: Path) -> None:
    import docx

    doc = docx.Document()
    doc.add_paragraph(_PHRASE)
    doc.save(str(path))


def _workbook(path: Path) -> None:
    import openpyxl

    book = openpyxl.Workbook()
    book.active.append([_PHRASE])
    book.save(str(path))


def _text(path: Path) -> None:
    path.write_text(_PHRASE)


def _page(path: Path) -> None:
    path.write_text(f"<p>{_PHRASE}</p>")


#: A document per reader method. The cases come from ``_DISPATCH``, plus ``.txt``
#: for the ``_read_text`` fallthrough.
_WRITERS: dict[str, Callable[[Path], None]] = {
    "_read_text": _text,
    "_read_asciidoc": _text,
    "_read_html": _page,
    "_read_pdf": lambda p: p.write_bytes(text_pdf(_PHRASE)),
    "_read_docx": _document,
    "_read_xlsx": _workbook,
    "_read_pptx": lambda p: _deck(p, [(_PHRASE,)]),
    "_read_msg": lambda p: p.write_bytes(_msg({"__substg1.0_0037001F": _unicode(_PHRASE)})),
}
_READER_METHODS = {".txt": "_read_text", **FileReader._DISPATCH}
_HOLDERS = {".xlsx": _EXCEL}


def test_held_document_cases_are_not_empty():
    assert FileReader._DISPATCH


class _Opened:
    """Each descriptor the shared read handed out, with the file it named."""

    def __init__(self) -> None:
        self.fds: list[tuple[int, tuple[int, int]]] = []

    def record(self, fd: int) -> int:
        st = os.fstat(fd)
        self.fds.append((fd, (st.st_dev, st.st_ino)))
        return fd

    def still_open(self) -> list[int]:
        left = []
        for fd, ident in self.fds:
            try:
                st = os.fstat(fd)
            except OSError:
                continue
            if (st.st_dev, st.st_ino) == ident:
                left.append(fd)
        return left


@pytest.fixture
def held_on_windows(monkeypatch) -> Callable[[dict[str, _Holder]], tuple[_WindowsOpens, _Opened]]:
    """Run the readers' and the watcher's opens as on Windows, with *held* files held."""

    def install(held: dict[str, _Holder]) -> tuple[_WindowsOpens, _Opened]:
        opens = _WindowsOpens(held)
        opened = _Opened()

        class _Recorded(_HandlersPlatformCompat):
            def open_file_for_shared_read(self, path: str) -> int:
                return opened.record(super().open_file_for_shared_read(path))

        monkeypatch.setattr(readers, "platform_compat", _Recorded(opens.windows), raising=False)
        monkeypatch.setattr(readers, "open", opens.crt_builtin_open, raising=False)
        monkeypatch.setattr(watcher, "open", opens.crt_builtin_open, raising=False)
        monkeypatch.setattr(folder_watcher, "open", opens.crt_builtin_open, raising=False)
        # python-docx opens a path through zipfile, which calls ``io.open``; the stand-in
        # refuses only a held path and passes every other open through.
        monkeypatch.setattr(io, "open", opens.crt_builtin_open)
        return opens, opened

    return install


@pytest.mark.parametrize(("ext", "reader_method"), sorted(_READER_METHODS.items()))
def test_a_document_held_open_by_its_application_still_reads(
    tmp_path, held_on_windows, ext, reader_method
):
    path = tmp_path / f"held{ext}"
    _WRITERS[reader_method](path)
    opens, opened = held_on_windows({str(path): _HOLDERS.get(ext, _WORD)})

    text, meta = FileReader().read(str(path))

    assert meta["format"] != "error", meta.get("error")
    assert _PHRASE in text
    assert opens.refused == []
    assert opens.share_modes == [_READ | _WRITE | _DELETE]
    assert opened.still_open() == []


def test_a_document_nobody_holds_reads_through_the_same_open(tmp_path, held_on_windows):
    path = tmp_path / "notes.txt"
    path.write_text(_PHRASE)
    opens, opened = held_on_windows({})

    text, meta = FileReader().read(str(path))

    assert (text, meta["format"]) == (_PHRASE, "txt")
    assert opens.share_modes == [_READ | _WRITE | _DELETE]
    assert opened.still_open() == []


@pytest.mark.parametrize("ext", [".docx", ".xlsx", ".pptx", ".pdf"])
def test_a_held_document_that_fails_to_parse_closes_its_handle(tmp_path, held_on_windows, ext):
    path = tmp_path / f"broken{ext}"
    path.write_bytes(b"PK\x03\x04 not a real document")
    opens, opened = held_on_windows({str(path): _HOLDERS.get(ext, _WORD)})

    _text, meta = FileReader().read(str(path))

    assert meta["format"] == "error"
    assert opens.refused == []
    assert len(opened.fds) == 1
    assert opened.still_open() == []


def test_a_missing_file_is_a_read_error_not_a_crash(tmp_path, held_on_windows):
    held_on_windows({})

    _text, meta = FileReader()._read_text(str(tmp_path / "gone.txt"), "txt")

    assert meta["format"] == "error"


def test_a_held_single_file_source_still_hashes(tmp_path, held_on_windows):
    path = tmp_path / "plan.docx"
    _document(path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    opens, opened = held_on_windows({str(path): _WORD})

    digest = watcher.KnowledgeWatcher._hash_file(path)

    assert digest == expected
    assert opens.share_modes == [_READ | _WRITE | _DELETE]
    assert opened.still_open() == []


def test_a_held_document_in_a_watched_folder_still_hashes(tmp_path, held_on_windows):
    path = (tmp_path / "plan.docx").resolve()
    _document(path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    opens, opened = held_on_windows({str(path): _WORD})

    digest = folder_watcher.FolderWatcher._hash_file(str(path))

    assert digest == expected
    assert opens.share_modes == [_READ | _WRITE | _DELETE]
    assert opened.still_open() == []


def test_a_missing_single_file_source_raises_file_not_found(tmp_path, held_on_windows):
    held_on_windows({})

    with pytest.raises(FileNotFoundError):
        watcher.KnowledgeWatcher._hash_file(tmp_path / "gone.docx")
