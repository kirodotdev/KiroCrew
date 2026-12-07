"""Kind detection and each view's output for the file diff normalizers."""

from __future__ import annotations

import base64
import io
import json
import math
import tarfile
import zipfile
from pathlib import Path

import pytest

from kiro_crew.dashboard.file_diff.formats import available_views, detect_kind, normalize_to_file


def _norm(kind, view, src: Path, tmp_path: Path):
    dst = tmp_path / "out.txt"
    result = normalize_to_file(
        kind, view, src, dst, deadline=math.inf  # flake-ok: an infinite deadline, never a wait
    )
    return result, (dst.read_text(encoding="utf-8") if dst.exists() else None)


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _docx_bytes(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return _zip_bytes({"word/document.xml": xml.encode()})


def _pptx_bytes(text: str) -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        ' xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r>"
        f"<a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    )
    presentation = (
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="slides/slide1.xml" Type="http://schemas.openxmlformats'
        '.org/officeDocument/2006/relationships/slide"/></Relationships>'
    )
    return _zip_bytes(
        {
            "ppt/presentation.xml": presentation.encode(),
            "ppt/_rels/presentation.xml.rels": rels.encode(),
            "ppt/slides/slide1.xml": xml.encode(),
        }
    )


def _xlsx_bytes() -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    first = book.active
    first.title = "Data"
    first.append(["name", "count"])
    first.append(["a, b", 3])
    first.append([])
    first.append(["total", "=SUM(B2:B2)"])
    second = book.create_sheet("Empty")
    del second
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def _tar_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24


@pytest.mark.parametrize(
    "name, head, kind",
    [
        ("a.txt", b"hello\n", "text"),
        ("noext", b"plain words", "text"),
        ("a.json", b'{"a": 1}', "json"),
        ("a.jsonl", b'{"a": 1}\n{"a": 2}\n', "json"),
        ("n.ipynb", b'{"cells": []}', "notebook"),
        ("t.csv", b"a,b\n1,2\n", "csv"),
        ("t.tsv", b"a\tb\n", "csv"),
        ("x.png", _PNG, "image"),
        ("x", _PNG, "image"),
        ("x.jpg", b"\xff\xd8\xff\xe0\0\x10JFIF", "image"),
        ("x.gif", b"GIF89a\x01\0\x01\0", "image"),
        ("x.webp", b"RIFF\x10\0\0\0WEBPVP8 ", "image"),
        ("x.bmp", b"BM\x36\0\0\0\0\0\0\0\x36\0\0\0", "image"),
        ("x.ico", b"\0\0\x01\0\x01\0\x10\x10", "image"),
        ("BMW.txt", b"BMW makes cars and this line has no zero bytes", "text"),
        ("x.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>', "svg"),
        ("noext", b'<?xml version="1.0"?>\n<svg width="1"/>', "svg"),
        ("d.pdf", b"%PDF-1.7\n", "pdf"),
        ("d.docx", b"PK\x03\x04" + b"\0" * 26 + b"word/document.xml", "office"),
        ("d", b"PK\x03\x04" + b"\0" * 26 + b"ppt/slides/slide1.xml", "office"),
        ("s.xlsx", b"PK\x03\x04" + b"\0" * 40, "sheet"),
        ("s", b"PK\x03\x04" + b"\0" * 26 + b"xl/workbook.xml", "sheet"),
        ("s.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 8, "sheet"),
        ("a.zip", b"PK\x03\x04" + b"\0" * 26 + b"src/main.py", "archive"),
        ("a.jar", b"PK\x03\x04" + b"\0" * 26 + b"META-INF/", "archive"),
        ("a.tar.gz", b"\x1f\x8b\x08\0", "archive"),
        ("a.tar", b"x" * 257 + b"ustar\x0000", "archive"),
        ("v.mp4", b"\0\0\0\x20ftypisom\0\0", "video"),
        ("v.mov", b"\0\0\0\x14ftypqt  ", "video"),
        ("v.webm", b"\x1a\x45\xdf\xa3\x9f", "video"),
        ("a.m4a", b"\0\0\0\x20ftypM4A \0", "audio"),
        ("a.mp3", b"ID3\x04\0\0\0\0", "audio"),
        ("a.wav", b"RIFF\x24\0\0\0WAVEfmt ", "audio"),
        ("a.ogg", b"OggS\0\x02", "audio"),
        ("a.flac", b"fLaC\0\0\0\x22", "audio"),
        ("blob.bin", b"\x01\x02\0\x03", "binary"),
    ],
)
def test_detect_kind(name, head, kind):
    assert detect_kind(f"/repo/{name}", head) == kind


def test_detect_kind_reads_a_real_tar_header():
    assert detect_kind("/r/a.tgz", _tar_bytes({"x": b"1"})[:512]) == "archive"
    assert detect_kind("/r/a.gz", _tar_bytes({"x": b"1"})[:512]) == "binary"
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w") as tf:
        info = tarfile.TarInfo("f")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"1"))
    assert detect_kind("/r/noext", plain.getvalue()[:512]) == "archive"


def test_available_views_default_first():
    assert available_views("text") == ["text"]
    assert available_views("json") == ["text", "pretty"]
    assert available_views("notebook") == ["cells", "cells_outputs", "text"]
    assert available_views("csv") == ["cells", "text"]
    assert available_views("sheet") == ["cells"]
    assert available_views("office") == ["extracted"]
    assert available_views("pdf") == ["extracted", "media"]
    assert available_views("svg") == ["media", "text"]
    assert available_views("image") == ["media"]
    assert available_views("video") == ["media"]
    assert available_views("audio") == ["media"]
    assert available_views("archive") == ["listing"]
    assert available_views("binary") == ["hex"]


def test_text_folds_newlines_and_replaces_bad_utf8(tmp_path):
    src = tmp_path / "a.txt"
    src.write_bytes(b"one\r\ntwo\rthree\n\xffend")
    result, out = _norm("text", "text", src, tmp_path)
    assert result.ok
    assert out == "one\ntwo\nthree\n\ufffdend"


def test_csv_cells_is_the_text(tmp_path):
    src = tmp_path / "t.csv"
    src.write_bytes(b"a,b\r\n1,2\r\n")
    result, out = _norm("csv", "cells", src, tmp_path)
    assert result.ok and out == "a,b\n1,2\n"


def test_pretty_reindents_a_minified_document(tmp_path):
    src = tmp_path / "a.json"
    src.write_text('{"b":[1,2],"a":"é"}', encoding="utf-8")
    result, out = _norm("json", "pretty", src, tmp_path)
    assert result.ok
    assert out == '{\n  "b": [\n    1,\n    2\n  ],\n  "a": "é"\n}\n'


def test_pretty_reindents_json_lines_and_keeps_a_broken_line(tmp_path):
    src = tmp_path / "a.jsonl"
    src.write_text('{"a":1}\nnot json\n\n[2]\n', encoding="utf-8")
    result, out = _norm("json", "pretty", src, tmp_path)
    assert result.ok
    assert out == '{\n  "a": 1\n}\nnot json\n\n[\n  2\n]\n'


def _notebook(tmp_path) -> Path:
    png = base64.b64encode(b"\x89PNG" + b"\0" * 96).decode()
    nb = {
        "nbformat": 4,
        "cells": [
            {"cell_type": "markdown", "source": ["# Title\n", "text"]},
            {
                "cell_type": "code",
                "execution_count": 7,
                "source": "print(1)",
                "outputs": [
                    {"output_type": "stream", "name": "stdout", "text": ["1\n"]},
                    {
                        "output_type": "display_data",
                        "data": {"image/png": png, "text/plain": ["<Figure>"]},
                    },
                    {"output_type": "error", "ename": "ValueError", "evalue": "bad"},
                ],
            },
        ],
    }
    src = tmp_path / "n.ipynb"
    src.write_text(json.dumps(nb), encoding="utf-8")
    return src


def test_notebook_cells(tmp_path):
    result, out = _norm("notebook", "cells", _notebook(tmp_path), tmp_path)
    assert result.ok
    assert out == "### [1] markdown\n# Title\ntext\n\n### [2] code\nprint(1)\n\n"


def test_notebook_cells_outputs(tmp_path):
    result, out = _norm("notebook", "cells_outputs", _notebook(tmp_path), tmp_path)
    assert result.ok
    assert out == (
        "### [1] markdown\n# Title\ntext\n\n"
        "### [2] code\nprint(1)\n"
        "--- output: stream (stdout)\n1\n"
        "--- output: display_data\n[image/png, 100 bytes]\n<Figure>\n"
        "--- output: error\nValueError: bad\n\n"
    )


def test_notebook_that_is_not_json_is_unreadable(tmp_path):
    src = tmp_path / "n.ipynb"
    src.write_text("{not json", encoding="utf-8")
    result, _out = _norm("notebook", "cells", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unreadable")


def test_sheet_cells_writes_csv_per_worksheet(tmp_path):
    src = tmp_path / "s.xlsx"
    src.write_bytes(_xlsx_bytes())
    result, out = _norm("sheet", "cells", src, tmp_path)
    assert result.ok
    assert out == (
        '### Sheet: Data\nname,count\n"a, b",3\n\ntotal,=SUM(B2:B2)\n' "\n### Sheet: Empty\n"
    )


def test_a_formula_with_an_unchanged_cached_value_still_differs():
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    assert _cell_text(0, "=A1") == "0 =A1"
    assert _cell_text(0, "=A1") != _cell_text(0, "=A1*2")
    assert _cell_text(None, "=SUM(B2:B2)") == "=SUM(B2:B2)"
    assert _cell_text(3, 3) == "3"
    assert _cell_text("=not a formula", "=not a formula") == "=not a formula"
    assert _cell_text(None, None) == ""


def test_a_wide_formula_row_is_refused_before_every_cell_is_built():
    """One long shared string behind many formula cells is charged cell by cell."""
    from kiro_crew.dashboard.file_diff import formats_docs
    from kiro_crew.dashboard.file_diff.formats_stream import NormalizeStop

    built = []
    shared = "x" * 1024
    width = 4096

    def values_row():
        for i in range(width):
            built.append(i)
            yield shared

    class _Sheet:
        def __init__(self, row):
            self._row = row

        def iter_rows(self, values_only):
            yield self._row()

    class _Book:
        sheetnames = ["S"]

        def __init__(self, row):
            self._sheet = _Sheet(row)

        def __getitem__(self, name):
            return self._sheet

    class _Sink:
        def check(self):
            pass

        def write(self, text):
            pass

        def room(self):
            return 64 * 1024

    formulas = _Book(lambda: iter(["=A1"] * width))
    with pytest.raises(NormalizeStop) as stop:
        formats_docs._write_sheets(_Book(values_row), formulas, _Sink())
    assert stop.value.reason == "too_large"
    assert len(built) < 100  # stopped at the budget, not after all 4,096 cells


def test_trailing_empty_cells_cost_nothing_against_the_row_budget():
    from kiro_crew.dashboard.file_diff.formats_docs import _row_cells

    assert _row_cells(["ab", None, None], [None, None, None], 3) == ["ab", "", ""]
    assert _row_cells(["ab", None, "c"], [None] * 3, 6) == ["ab", "", "c"]


def test_legacy_xls_is_unsupported(tmp_path):
    src = tmp_path / "s.xls"
    src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 504)
    result, _out = _norm("sheet", "cells", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unsupported")


def test_extracted_docx_and_pptx(tmp_path):
    pytest.importorskip("defusedxml")
    docx = tmp_path / "d.docx"
    docx.write_bytes(_docx_bytes(["Hello", "World"]))
    result, out = _norm("office", "extracted", docx, tmp_path)
    assert result.ok and out == "Hello\nWorld\n"
    pptx = tmp_path / "p.pptx"
    pptx.write_bytes(_pptx_bytes("Slide text"))
    result, out = _norm("office", "extracted", pptx, tmp_path)
    assert result.ok and "Slide text" in out


def test_extracted_pdf(tmp_path):
    from pdf_test_helpers import text_pdf

    from kiro_crew.pdf_extract import pdfplumber_available

    if not pdfplumber_available():
        pytest.skip("pdfplumber is not installed")
    src = tmp_path / "d.pdf"
    src.write_bytes(text_pdf("Hello PDF"))
    result, out = _norm("pdf", "extracted", src, tmp_path)
    assert result.ok and "Hello PDF" in out


def test_extracted_legacy_office_is_unsupported(tmp_path):
    src = tmp_path / "d.doc"
    src.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 504)
    result, _out = _norm("office", "extracted", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unsupported")


def test_listing_zip_sorted_with_crc(tmp_path):
    src = tmp_path / "a.zip"
    src.write_bytes(_zip_bytes({"b.txt": b"bb", "a\tb.txt": b"a", "dir/": b""}))
    result, out = _norm("archive", "listing", src, tmp_path)
    assert result.ok
    crc_a = f"{zipfile.crc32(b'a'):08x}"
    crc_b = f"{zipfile.crc32(b'bb'):08x}"
    assert out == f"a\\tb.txt\t1\t{crc_a}\nb.txt\t2\t{crc_b}\ndir/\t0\t00000000\n"


def test_listing_tar_gz(tmp_path):
    src = tmp_path / "a.tar.gz"
    src.write_bytes(_tar_bytes({"z.txt": b"zzz", "a.txt": b""}))
    result, out = _norm("archive", "listing", src, tmp_path)
    assert result.ok and out == "a.txt\t0\t-\nz.txt\t3\t-\n"


def test_listing_of_garbage_is_unreadable(tmp_path):
    src = tmp_path / "a.tar"
    src.write_bytes(b"not an archive at all" * 10)
    result, _out = _norm("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unreadable")


def test_hex_rows(tmp_path):
    src = tmp_path / "b.bin"
    src.write_bytes(bytes(range(20)) + b"AB")
    result, out = _norm("binary", "hex", src, tmp_path)
    assert result.ok
    assert out.splitlines() == [
        "00000000  00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f  |................|",
        "00000010  10 11 12 13 41 42" + " " * 30 + "  |....AB|",
    ]


def test_media_writes_nothing(tmp_path):
    src = tmp_path / "x.png"
    src.write_bytes(_PNG)
    result, out = _norm("image", "media", src, tmp_path)
    assert result.ok and out is None


def test_a_view_the_kind_has_not_is_unsupported(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x", encoding="utf-8")
    result, _out = _norm("text", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unsupported")
