"""Kind detection and each view's output for the file diff normalizers."""

from __future__ import annotations

import base64
import io
import json
import math
import re
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from kiro_crew.dashboard.file_diff import fingerprint
from kiro_crew.dashboard.file_diff.formats import available_views, detect_kind, normalize_to_file
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _norm(kind, view, src: Path, tmp_path: Path):
    dst = tmp_path / "out.txt"
    deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
    result = normalize_to_file(  # flake-ok: child wait bounded below the per-test timeout
        kind, view, src, dst, deadline=deadline
    )
    # A byte the view kept that is not UTF-8 reads back as a lone surrogate.
    text = dst.read_text(encoding="utf-8", errors="surrogateescape") if dst.exists() else None
    return result, text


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
        ("s.xlsx", b"PK\x03\x04" + b"\0" * 40, "sheet"),
        # A legacy OLE file has no reader: its bytes are what is compared.
        ("s.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 8, "binary"),
        ("d.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 8, "binary"),
        # OpenDocument is a zip with no reader: its members are listed.
        ("d.odt", b"PK\x03\x04" + b"\0" * 26 + b"content.xml", "archive"),
        ("a.zip", b"PK\x03\x04" + b"\0" * 26 + b"src/main.py", "archive"),
        ("a.jar", b"PK\x03\x04" + b"\0" * 26 + b"META-INF/", "archive"),
        ("a.tar.gz", b"\x1f\x8b\x08\0", "archive"),
        ("a.tar", b"x" * 257 + b"ustar\x0000", "archive"),
        ("p.avif", b"\0\0\0\x20ftypavif\0\0\0\0", "image"),
        ("q.avif", b"\0\0\0\x18ftypmif1\0\0\0\0avifmiaf", "image"),
        ("w.mp4", b"\0\0\0\x18ftypmp42\0\0\0\0isomiso2", "video"),
        # Text that happens to spell ``ftyp`` at offset 4 is text, not a media box.
        ("n.md", b"The ftype command prints a file type.\n", "text"),
        # An XHTML page with an inline SVG is not an SVG document.
        (
            "p-noext",
            b'<?xml version="1.0"?>\n<html xmlns="http://www.w3.org/1999/xhtml"><body><svg/></body></html>',
            "text",
        ),
        (
            "c-noext",
            b'<?xml version="1.0"?>\n<!-- c -->\n<!DOCTYPE svg PUBLIC "x" "y">\n<svg/>',
            "svg",
        ),
        (
            "d-noext",
            b'<?xml version="1.0"?>\n<?xml-stylesheet href="a.css"?>\n'
            b'<!DOCTYPE svg [<!ENTITY a "b>">]>\n<svg>',
            "svg",
        ),
        (
            "f-noext",
            b'<!DOCTYPE svg [<!ENTITY label "[draft]"><!-- ] -->]>\n<svg>',
            "svg",
        ),
        (
            "g-noext",
            b"<!DOCTYPE svg [<?note bracket ]?>]>\n<svg>",
            "svg",
        ),
        # Many comments before a root that is not ``svg``: one linear pass, no backtracking.
        (
            "e-noext",
            b'<?xml version="1.0"?>\n' + b"<!-- licence line -->\n" * 40 + b"<html/>",
            "text",
        ),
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


@pytest.mark.parametrize(
    "members, kind",
    [
        ({"[Content_Types].xml": b"<Types/>", "ppt/slides/slide1.xml": b"<s/>"}, "office"),
        ({"word/numbering.xml": b"<n/>", "word/document.xml": b"<d/>"}, "office"),
        ({"xl/workbook.xml": b"<w/>"}, "sheet"),
        ({"docProps/app.xml": b"<a/>", "xl/theme/theme1.xml": b"<t/>"}, "sheet"),
    ],
    ids=["deck-parts", "document-main-part", "workbook-main-part", "workbook-parts"],
)
def test_a_package_under_no_telling_name_is_known_by_its_parts(members, kind):
    # Built here, not in the parameters: a zip carries the time it was written,
    # so two workers would collect two different ids.
    assert detect_kind("/repo/noext", _zip_bytes(members)[:8192]) == kind


def _stored_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _WriteOnly(io.RawIOBase):
    """A stream with no seek, so ``zipfile`` writes each member with a data descriptor."""

    def __init__(self) -> None:
        self.data = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, chunk) -> int:
        self.data += bytes(chunk)
        return len(chunk)


def _streamed_zip(members: dict[str, bytes]) -> bytes:
    out = _WriteOnly()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return bytes(out.data)


@pytest.mark.parametrize(
    "name, members",
    [
        # Text inside a member is not a part name.
        ("notes", {"README": b"See word/document.xml, xl/workbook.xml and ppt/ for the layout."}),
        # Nor is a folder whose name ends like one.
        ("backup", {"password/list.txt": b"x", "pixl/a.txt": b"y"}),
        # A folder named like a part folder, in a zip that is no OOXML package.
        ("drop", {"word/list.txt": b"x", "xl/a.txt": b"y", "ppt/b.txt": b"z"}),
        # An archive's own extension decides, whatever it holds.
        ("bundle.zip", {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<w/>"}),
    ],
)
def test_a_zip_that_is_no_ooxml_package_stays_an_archive(name, members):
    assert detect_kind(f"/repo/{name}", _stored_zip(members)[:8192]) == "archive"
    assert detect_kind(f"/repo/{name}", _zip_bytes(members)[:8192]) == "archive"


def test_a_document_nested_in_a_streamed_zip_does_not_make_the_zip_a_document():
    # Level 0 writes the nested document's bytes as they are, local headers
    # included, inside the outer member, whose own header carries no size.
    nested = _zip_bytes({"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<d/>"})
    out = _WriteOnly()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=0) as zf:
        zf.writestr("embedded.docx", nested)
    head = bytes(out.data)[:8192]
    assert head[6] & 0x08  # the member carries a data descriptor
    assert b"word/document.xml" in head
    assert detect_kind("/repo/archive.backup", head) == "archive"


def test_a_streamed_zip_is_read_up_to_its_first_member_without_a_size():
    # The walk cannot step over a member that has no size in its header, so a
    # package written as a stream under no telling name is listed as an archive.
    head = _streamed_zip({"[Content_Types].xml": b"<Types/>" * 40, "word/document.xml": b"<d/>"})
    assert head[6] & 0x08
    assert detect_kind("/repo/report", head[:8192]) == "archive"
    assert detect_kind("/repo/report.docx", head[:8192]) == "office"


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


def test_text_folds_newlines_and_keeps_a_byte_that_is_not_utf8(tmp_path):
    src = tmp_path / "a.txt"
    src.write_bytes(b"one\r\ntwo\rthree\n\xffend, caf\xe9")
    result, out = _norm("text", "text", src, tmp_path)
    assert result.ok
    # The byte is written back as itself: U+FFFD would make every such byte alike.
    assert out.encode("utf-8", "surrogateescape") == b"one\ntwo\nthree\n\xffend, caf\xe9"


def test_csv_cells_keep_a_byte_that_is_not_utf8(tmp_path):
    src = tmp_path / "a.csv"
    src.write_bytes(b'name,note\r\ncaf\xe9,"two\nlines \xe8"\r\n')
    result, out = _norm("csv", "cells", src, tmp_path)
    assert result.ok
    assert out.encode("utf-8", "surrogateescape") == b'name,note\ncaf\xe9,"two\\nlines \xe8"\n'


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
    png_crc = zipfile.crc32(base64.b64encode(b"\x89PNG" + b"\0" * 96))
    assert out == (
        "### [1] markdown\n# Title\ntext\n\n"
        "### [2] code\nprint(1)\n"
        "--- output: stream (stdout)\n1\n\n"
        f"--- output: display_data\n[image/png, 100 bytes, crc {png_crc:08x}]\n<Figure>\n"
        "--- output: error\nValueError: bad\n\n"
    )


def _one_output_notebook(tmp_path, name: str, output: dict, nbformat: int = 4) -> Path:
    cell = {"cell_type": "code", "outputs": [output]}
    cell["source" if nbformat == 4 else "input"] = "run()"
    nb = (
        {"nbformat": nbformat, "cells": [cell]}
        if nbformat == 4
        else {"nbformat": 3, "worksheets": [{"cells": [cell]}]}
    )
    src = tmp_path / f"{name}.ipynb"
    src.write_text(json.dumps(nb), encoding="utf-8")
    return src


def test_an_error_output_shows_its_traceback(tmp_path):
    def outputs(line: int) -> str:
        err = {
            "output_type": "error",
            "ename": "ValueError",
            "evalue": "bad",
            "traceback": ["Traceback", f"  line {line}"],
        }
        return _norm(
            "notebook",
            "cells_outputs",
            _one_output_notebook(tmp_path, str(line), err),
            tmp_path,
        )[1]

    assert "--- output: error\nValueError: bad\nTraceback\n  line 3\n" in outputs(3)
    assert outputs(3) != outputs(4)


def test_every_legacy_output_payload_is_listed(tmp_path):
    def outputs(name: str, html: str) -> str:
        out = {
            "output_type": "pyout",
            "prompt_number": 1,
            "text": ["x"],
            "html": html,
            "custom_key": "v",
        }
        return _norm(
            "notebook",
            "cells_outputs",
            _one_output_notebook(tmp_path, name, out, nbformat=3),
            tmp_path,
        )[1]

    shown = outputs("first", "<b>a</b>")
    assert "[text/html, " in shown and "[custom_key, " in shown and "prompt_number" not in shown
    assert shown != outputs("second", "<b>b</b>")


def test_a_redacted_audience_sees_keyed_checksums_not_the_plain_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(fingerprint, "_KEY", b"k" * 32)  # a fixed key: the checksums are known
    members = {"a.txt": b"password = hunter2\n"}
    zip_one, zip_two = tmp_path / "one.zip", tmp_path / "two.zip"
    zip_one.write_bytes(_zip_bytes(members))
    zip_two.write_bytes(_zip_bytes(members))
    plain_crc = f"{zipfile.crc32(members['a.txt']):08x}"

    def listing(path: Path) -> str:
        dst = tmp_path / f"{path.stem}.txt"
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        result = normalize_to_file(  # flake-ok: bounded below the per-test timeout
            "archive", "listing", path, dst, deadline=deadline, cell_redactor=lambda text: text
        )
        assert result.ok
        return dst.read_text(encoding="utf-8")

    first, second = listing(zip_one), listing(zip_two)
    assert plain_crc == "918d9a1e" and "3c518981" in first  # the keyed value, as with this key
    assert plain_crc not in first  # no plain checksum of text the pass may have masked
    assert first == second  # the same bytes still read the same inside the process
    assert plain_crc in _norm("archive", "listing", zip_one, tmp_path)[1]  # the owner's plain one


def test_a_same_size_edit_of_an_svg_output_is_a_change(tmp_path):
    def outputs(fill: str) -> str:
        svg = f'<svg><rect fill="{fill}"/></svg>'
        nb = {
            "nbformat": 4,
            "cells": [
                {
                    "cell_type": "code",
                    "source": "plot()",
                    "outputs": [{"output_type": "display_data", "data": {"image/svg+xml": svg}}],
                }
            ],
        }
        src = tmp_path / f"{fill}.ipynb"
        src.write_text(json.dumps(nb), encoding="utf-8")
        return _norm("notebook", "cells_outputs", src, tmp_path)[1]

    red, tan = outputs("red"), outputs("tan")
    assert red != tan
    assert red.count(" bytes, crc ") == tan.count(" bytes, crc ") == 1


def test_a_structured_output_is_hashed_as_data_not_as_joined_digits():
    from kiro_crew.dashboard.file_diff.formats_docs import _payload_summary

    # [1, 23] and [12, 3] join to the same "123" but are different data.
    assert _payload_summary("application/json", [1, 23]) != _payload_summary(
        "application/json", [12, 3]
    )
    assert _payload_summary("application/json", ["ab", "c"]) != _payload_summary(
        "application/json", ["a", "bc"]
    )
    # The kind of payload counts: the array and the string of its text are not one value.
    assert _payload_summary("application/x-custom", [1, 23]) != _payload_summary(
        "application/x-custom", "[1, 23]"
    )
    # Numbers under any MIME key are data too, not digits to join.
    assert _payload_summary("application/x-custom", [1, 23]) != _payload_summary(
        "application/x-custom", [12, 3]
    )
    # A text payload stored as a list of lines is still its joined text.
    assert _payload_summary("text/html", ["<p>", "x</p>"]) == _payload_summary(
        "text/html", "<p>x</p>"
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
    assert _cell_text("=not a formula", "=not a formula") == "'=not a formula"
    assert _cell_text(None, None) == ""


@pytest.mark.parametrize(
    "number, text",
    [(42, "42"), (4.2, "4.2"), (True, "True"), (0, "0"), (-1.5e3, "-1500.0")],
)
def test_a_number_becoming_the_same_text_is_a_changed_cell(number, text):
    """The two print as the same characters, but a formula such as ISNUMBER reads them apart."""
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    assert _cell_text(number, None) != _cell_text(text, None)
    assert _cell_text(text, None) == f"'{text}"


def test_a_date_becoming_the_same_text_is_a_changed_cell():
    import datetime

    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    stamp = datetime.datetime(2024, 1, 2, 3, 4, 5)
    assert _cell_text(stamp, None) != _cell_text("2024-01-02 03:04:05", None)
    assert _cell_text(datetime.date(2024, 1, 2), None) != _cell_text("2024-01-02", None)


def test_a_cell_never_cached_and_the_same_text_are_not_the_same_cell():
    """An uncached ``=1+1`` is a formula; the text ``=1+1`` is not."""
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    assert _cell_text(None, "=1+1") == "=1+1"
    assert _cell_text("=1+1", "=1+1") == "'=1+1"
    assert _cell_text(2, "=1+1") == "2 =1+1"


@pytest.mark.parametrize(
    "error", ["#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A"]
)
def test_an_error_value_and_the_same_text_are_not_the_same_cell(error):
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    # The reader gives both as one string; the cell's type says which it is.
    assert _cell_text(error, None, True) == error
    assert _cell_text(error, None, False) == f"'{error}"
    assert _cell_text(error, "=NA()", True) == f"{error} =NA()"  # a cached error beside its formula


def test_a_workbook_formula_cell_and_the_same_text_differ_in_the_diff(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    old, new = tmp_path / "old.xlsx", tmp_path / "new.xlsx"
    for path, as_text in ((old, False), (new, True)):
        book = openpyxl.Workbook()
        book.active.title = "Data"
        book.active.append(["x", "=1+1"])  # openpyxl types this string as a formula
        if as_text:
            book.active["B1"].data_type = "s"  # the same characters, as text
        book.save(path)
    _, old_out = _norm("sheet", "cells", old, tmp_path)
    _, new_out = _norm("sheet", "cells", new, tmp_path)
    assert "x,=1+1" in old_out and "x,'=1+1" in new_out


def test_an_explicit_empty_text_and_an_absent_cell_differ_in_the_diff(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    old, new = tmp_path / "old.xlsx", tmp_path / "new.xlsx"
    for path, middle in ((old, ""), (new, None)):
        book = openpyxl.Workbook()
        book.active.title = "Data"
        book.active.append(["left", middle, "right"])
        book.save(path)
    _, old_out = _norm("sheet", "cells", old, tmp_path)
    _, new_out = _norm("sheet", "cells", new, tmp_path)
    assert "left,',right" in old_out and "left,,right" in new_out


def test_a_workbook_error_cell_and_the_same_text_differ_in_the_diff(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    old, new = tmp_path / "old.xlsx", tmp_path / "new.xlsx"
    for path, as_text in ((old, False), (new, True)):
        book = openpyxl.Workbook()
        book.active.title = "Data"
        book.active.append(["x", "#N/A"])  # openpyxl types this string as an error value
        if as_text:
            book.active["B1"].data_type = "s"  # the same characters, as text
        book.save(path)
    _, old_out = _norm("sheet", "cells", old, tmp_path)
    _, new_out = _norm("sheet", "cells", new, tmp_path)
    assert "x,#N/A" in old_out and "x,'#N/A" in new_out


def test_a_duration_and_text_that_prints_like_it_are_not_the_same_cell():
    import datetime

    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    two_days = datetime.timedelta(days=2)
    assert _cell_text(two_days, None) == "[48:00:00]"
    assert _cell_text("[48:00:00]", None) == "'[48:00:00]"
    assert _cell_text("2 days, 0:00:00", None) == "2 days, 0:00:00"  # not the duration's spelling
    assert _cell_text(datetime.timedelta(hours=-1, minutes=-30), None) == "[-1:30:00]"
    assert _cell_text(datetime.timedelta(seconds=1, microseconds=5), None) == "[0:00:01.000005]"
    # Noon is a time of day, twelve hours a duration: two cells.
    assert _cell_text(datetime.time(12), None) == "12:00:00"
    assert _cell_text(datetime.timedelta(hours=12), None) == "[12:00:00]"


def test_a_formula_and_the_text_of_the_same_characters_are_not_the_same_cell():
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    # With the cell's own type: =SUM(A2) caching 42, against the text "42 =SUM(A2)".
    assert _cell_text(42, "=SUM(A2)", False, True) == "42 =SUM(A2)"
    assert _cell_text("42 =SUM(A2)", "42 =SUM(A2)", False, False) == "'42 =SUM(A2)"
    # A formula whose cached result is the string "=A2" keeps its formula.
    assert _cell_text("=A2", "=A2", False, True) == "'=A2 =A2"
    assert _cell_text("=A2", "=A2", False, False) == "'=A2"


def test_an_array_formula_keeps_its_range_and_a_data_table_its_attributes():
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    one = _cell_text(1, ArrayFormula("A1:A3", "=SUM(B1:B3)"), False, True)
    other = _cell_text(1, ArrayFormula("A1:A4", "=SUM(B1:B3)"), False, True)
    assert one != other and "=SUM(B1:B3)" in one
    assert _cell_text(None, DataTableFormula("B2:B4", r1="A1"), False, True).startswith("=TABLE(")


def test_the_typed_text_pattern_has_no_ambiguous_digit_runs():
    """A cell holds up to 32,767 characters, and a backtracking match holds the GIL.

    The first version read ``\\d+\\.?\\d*``: two open-ended digit runs with an optional
    dot between them, so a long digit string that then fails to match can be split
    between the runs in quadratically many ways (22 s for 32,767 digits). Every
    digit run must be followed by something a digit cannot be.
    """
    from kiro_crew.dashboard.file_diff.formats_docs import _TEXT_LOOKS_TYPED

    source = _TEXT_LOOKS_TYPED.pattern
    assert "\\d+\\.?\\d*" not in source
    # No two adjacent open-ended runs of the same class anywhere in the pattern.
    for run in ("\\d+", "\\d*"):
        for other in ("\\d+", "\\d*"):
            assert run + other not in source
            assert run + "\\.?" + other not in source
    # Behaviour is unchanged on long text, matching or not.
    assert _TEXT_LOOKS_TYPED.fullmatch("9" * 32767 + "x") is None
    assert _TEXT_LOOKS_TYPED.fullmatch("9" * 32767) is not None


def test_an_empty_text_and_an_absent_cell_are_not_the_same_cell():
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    assert _cell_text(None, None) == ""
    assert _cell_text("", "") == "'"
    assert _cell_text("'", None) == "''"


def test_ordinary_text_cells_and_apostrophes_stay_distinct_and_unmarked():
    from kiro_crew.dashboard.file_diff.formats_docs import _cell_text

    assert _cell_text("name", None) == "name"
    assert _cell_text("a, b", None) == "a, b"
    # A text that starts with an apostrophe cannot be mistaken for a marked 42.
    assert _cell_text("'42", None) == "''42"
    assert _cell_text("'42", None) != _cell_text("42", None)


def test_a_workbook_cell_changed_from_a_number_to_text_shows_in_the_diff(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    old, new = tmp_path / "old.xlsx", tmp_path / "new.xlsx"
    for path, cell in ((old, 42), (new, "42")):
        book = openpyxl.Workbook()
        book.active.title = "Data"
        book.active.append(["qty", cell])
        book.save(path)
    _, old_out = _norm("sheet", "cells", old, tmp_path)
    _, new_out = _norm("sheet", "cells", new, tmp_path)
    assert old_out != new_out
    assert "qty,42" in old_out and "qty,'42" in new_out


def test_excel_s_1900_leap_day_and_the_day_before_differ_in_the_diff(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    old, new = tmp_path / "old.xlsx", tmp_path / "new.xlsx"
    formats = ("yyyy-mm-dd", "yyyy-mm-dd", "[h]:mm:ss", "yyyy-mm-dd")
    for path, serial in ((old, 59), (new, 60)):
        book = openpyxl.Workbook()
        book.active.title = "Data"
        # Serial 60 is Excel's 1900-02-29; the cells beside it read as the reader dates them.
        book.active.append([serial, 61, 2, 10**10])
        for cell, number_format in zip(book.active[1], formats):
            cell.number_format = number_format
        book.save(path)
    _, old_out = _norm("sheet", "cells", old, tmp_path)
    _, new_out = _norm("sheet", "cells", new, tmp_path)
    assert "1900-02-28 00:00:00,1900-03-01 00:00:00,[48:00:00],#VALUE!" in old_out
    assert "1900-02-29 00:00:00,1900-03-01 00:00:00,[48:00:00],#VALUE!" in new_out


def test_a_wide_formula_row_is_written_in_bounded_segments_cell_by_cell():
    """One long shared string behind many formula cells is charged cell by cell."""
    from kiro_crew.dashboard.file_diff import formats_docs

    built = []
    shared = "x" * 1024
    width = 4096

    class _Cell:
        def __init__(self, value, data_type):
            self.value = value
            self.data_type = data_type

    def values_row():
        for i in range(width):
            built.append(i)
            yield _Cell(shared, "s")

    class _Sheet:
        def __init__(self, row):
            self._row = row

        def iter_rows(self, values_only=False):
            yield self._row()

    class _Book:
        sheetnames = ["S"]

        def __init__(self, row):
            self._sheet = _Sheet(row)

        def __getitem__(self, name):
            return self._sheet

    class _Sink:
        def __init__(self):
            self.written = []
            self.read_when_written = []

        def check(self):
            pass

        def write(self, text):
            self.written.append(text)
            self.read_when_written.append(len(built))

        def masked(self, value, escaped):
            return value

        def room(self):
            return 64 * 1024

    sink = _Sink()
    formulas = _Book(lambda: (_Cell("=A1", "f") for _ in range(width)))
    formats_docs._write_sheets(_Book(values_row), formulas, sink)
    records = [t for t in sink.written if not t.startswith("###")]
    marks = [t for t in sink.written if t.startswith("### Row ")]
    assert len(built) == width and records
    assert max(len(t) for t in records) <= 64 * 1024  # no record passes the budget
    # Each record was written before the next segment's cells were read.
    assert sink.read_when_written[1] < width // 2
    # The part that starts past the first names the column after the first record's cells.
    assert marks[0] == f"### Row 1 from column {records[0].count(',') + 2}\n"
    assert len(marks) == len(records) - 1


def test_trailing_empty_cells_cost_nothing_against_the_row_budget():
    from kiro_crew.dashboard.file_diff.formats_docs import _row_segments

    # A full cell costs its length, two for quoting and its separator: 5 for "ab".
    assert list(_row_segments(["ab", None, None], [None, None, None], lambda: 5)) == [
        ["ab", "", ""]
    ]
    assert list(_row_segments(["ab", None, "c"], [None] * 3, lambda: 10)) == [["ab", "", "c"]]


def test_a_row_past_the_budget_splits_where_the_next_cell_would_not_fit():
    from kiro_crew.dashboard.file_diff.formats_docs import _row_segments

    assert list(_row_segments(["aa", "bb", "cc"], [None] * 3, lambda: 10)) == [
        ["aa", "bb"],
        ["cc"],
    ]


def test_a_cell_is_charged_for_what_quoting_and_escaping_can_make_of_it():
    from kiro_crew.dashboard.file_diff.formats_docs import _record_cost, _row_segments

    assert _record_cost('a"b\\c\nd') == 7 + 2 + 3  # each quote, backslash and newline doubles
    # Two cells of four quotes cost 11 each, so a budget of 12 holds one.
    assert list(_row_segments(['""""', '""""'], [None] * 2, lambda: 12)) == [['""""'], ['""""']]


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
    src.write_bytes(
        _unix_zip(
            {
                "b.txt": (b"bb", 0o100644),
                "a\tb.txt": (b"a", 0o100600),
                "dir/": (b"", 0o40755),
            }
        )
    )
    result, out = _norm("archive", "listing", src, tmp_path)
    assert result.ok
    crc_a = f"{zipfile.crc32(b'a'):08x}"
    crc_b = f"{zipfile.crc32(b'bb'):08x}"
    assert out == (
        f"a\\tb.txt\t1\t{crc_a}\t- 0600\nb.txt\t2\t{crc_b}\t- 0644\ndir/\t0\t00000000\td 0755\n"
    )


def _unix_zip(members: dict[str, tuple[bytes, int]]) -> bytes:
    """A zip whose entries record a Unix mode, as one written on Linux or macOS does."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, (data, mode) in members.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = mode << 16
            zf.writestr(info, data)
    return buf.getvalue()


def test_a_zip_entry_whose_mode_or_type_alone_changed_lists_differently(tmp_path):
    old, new = tmp_path / "old.zip", tmp_path / "new.zip"
    old.write_bytes(_unix_zip({"run.sh": (b"echo", 0o100644), "cur": (b"v1", 0o100644)}))
    new.write_bytes(_unix_zip({"run.sh": (b"echo", 0o100755), "cur": (b"v1", 0o120777)}))
    _, before = _norm("archive", "listing", old, tmp_path)
    _, after = _norm("archive", "listing", new, tmp_path)
    assert before.splitlines() != after.splitlines()
    assert "cur\t2\t" in after and after.splitlines()[0].endswith("\tl 0777")
    assert after.splitlines()[1].endswith("\t- 0755")


def test_listing_tar_gz(tmp_path):
    src = tmp_path / "a.tar.gz"
    src.write_bytes(_tar_bytes({"z.txt": b"zzz", "a.txt": b""}))
    result, out = _norm("archive", "listing", src, tmp_path)
    assert result.ok
    assert out == f"a.txt\t0\t00000000\t- 0644\nz.txt\t3\t{zipfile.crc32(b'zzz'):08x}\t- 0644\n"


def test_a_tar_member_edited_to_the_same_size_lists_differently(tmp_path):
    old, new = tmp_path / "old.tar.gz", tmp_path / "new.tar.gz"
    old.write_bytes(_tar_bytes({"a.txt": b"abc", "b.txt": b"x" * 70_000}))
    new.write_bytes(_tar_bytes({"a.txt": b"abd", "b.txt": b"x" * 70_000}))
    _, before = _norm("archive", "listing", old, tmp_path)
    _, after = _norm("archive", "listing", new, tmp_path)
    assert before != after
    assert before.splitlines()[1] == after.splitlines()[1]  # the untouched member lists alike


def _old_gnu_sparse(extents: list[tuple[int, bytes]], size: int) -> bytes:
    """A tar of one old GNU sparse member, each extent's bytes stored for its offset."""
    info = tarfile.TarInfo("disk.img")
    info.type = tarfile.GNUTYPE_SPARSE
    data = b"".join(chunk for _offset, chunk in extents)
    info.size = len(data)
    header = bytearray(info.tobuf(tarfile.GNU_FORMAT))
    for index, (offset, chunk) in enumerate(extents):
        header[386 + 24 * index : 410 + 24 * index] = b"%011o\0%011o\0" % (offset, len(chunk))
    header[483:495] = b"%011o\0" % size  # the expanded size
    header[148:156] = b" " * 8
    header[148:156] = b"%06o\0 " % sum(header)
    return bytes(header) + data + bytes(-len(data) % 512) + bytes(1024)


def test_an_old_gnu_sparse_member_edited_in_place_lists_differently(tmp_path):
    def listing(name: str, extents: list[tuple[int, bytes]]) -> str:
        src = tmp_path / f"{name}.tar"
        src.write_bytes(_old_gnu_sparse(extents, 16384))
        result, out = _norm("archive", "listing", src, tmp_path)
        assert result.ok
        return out

    first = listing("first", [(0, b"head"), (8192, b"tail")])
    assert first.startswith("disk.img\t16384\t") and first.endswith("\tS 0644\n")
    assert first == listing("again", [(0, b"head"), (8192, b"tail")])
    assert first != listing("edited", [(0, b"head"), (8192, b"tall")])  # a stored byte
    assert first != listing("moved", [(0, b"head"), (4096, b"tail")])  # an extent's offset


def _tar_with(*members: tarfile.TarInfo) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for info in members:
            tf.addfile(info, io.BytesIO(b"\0" * info.size) if info.isfile() else None)
    return buf.getvalue()


def _tar_link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    return info


@pytest.mark.parametrize("kind, letter", [(tarfile.SYMTYPE, "l"), (tarfile.LNKTYPE, "h")])
def test_a_retargeted_tar_link_lists_its_new_target(tmp_path, kind, letter):
    old, new = tmp_path / "old.tar.gz", tmp_path / "new.tar.gz"
    old.write_bytes(_tar_with(_tar_link("current", "releases/1.0", kind)))
    new.write_bytes(_tar_with(_tar_link("current", "releases/1.1", kind)))
    _, before = _norm("archive", "listing", old, tmp_path)
    _, after = _norm("archive", "listing", new, tmp_path)
    assert before == f"current\t0\t-\t{letter} 0644\t-> releases/1.0\n"
    assert after == f"current\t0\t-\t{letter} 0644\t-> releases/1.1\n"


def test_a_tar_link_target_is_escaped_like_a_name(tmp_path):
    src = tmp_path / "a.tar.gz"
    src.write_bytes(_tar_with(_tar_link("x", "a\tb\nc")))
    _, out = _norm("archive", "listing", src, tmp_path)
    assert out == "x\t0\t-\tl 0644\t-> a\\tb\\nc\n"


def test_a_tar_member_whose_mode_or_type_alone_changed_lists_differently(tmp_path):
    plain, executable = tarfile.TarInfo("run.sh"), tarfile.TarInfo("run.sh")
    executable.mode = 0o755
    fifo = tarfile.TarInfo("run.sh")
    fifo.type = tarfile.FIFOTYPE
    rows = []
    for info in (plain, executable, fifo):
        src = tmp_path / f"{len(rows)}.tar.gz"
        src.write_bytes(_tar_with(info))
        rows.append(_norm("archive", "listing", src, tmp_path)[1])
    assert rows == [
        "run.sh\t0\t00000000\t- 0644\n",
        "run.sh\t0\t00000000\t- 0755\n",
        "run.sh\t0\t-\tp 0644\n",
    ]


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


def _cells_of(tmp_path: Path, name: str, cells: list, view: str = "cells") -> str:
    src = tmp_path / f"{name}.ipynb"
    src.write_text(json.dumps({"nbformat": 4, "cells": cells}), encoding="utf-8")
    result, out = _norm("notebook", view, src, tmp_path)
    assert result.ok
    return out


def test_a_row_value_json_would_escape_is_quoted_and_any_other_is_as_it_was(tmp_path):
    """A line break in a MIME key, a stream's name, an output's or a cell's type starts no row."""
    forged = 'text/plain\n[attachment "a.png": image/png]'
    outputs = [
        {"output_type": "stream", "name": "stdout)\n--- output: error", "text": "t"},
        {"output_type": "display_data", "data": {"image/png\n### [9] code": "AAAA"}},
        {"output_type": "display_data", "data": {'a"b\\c\td': "v", "a\u2028b (x); y=z": "v"}},
        {"output_type": "stream", "name": 3, "text": "t"},
        {"output_type": "display_data\n### [9] code", "data": {}},
    ]
    cells = [
        {"cell_type": "markdown\n### [2] code", "source": "x", "attachments": {"ev": {forged: 1}}},
        {"cell_type": "code", "source": "run()", "outputs": outputs},
        {"cell_type": None, "source": "y"},
    ]
    out = _cells_of(tmp_path, "forged", cells, view="cells_outputs")
    assert re.sub(r"crc [0-9a-f]{8}\]", "crc X]", out).split("\n") == [
        '### [1] "markdown\\n### [2] code"',
        "x",
        '[attachment "ev": "text/plain\\n[attachment \\"a.png\\": image/png]", crc X]',
        "",
        "### [2] code",
        "run()",
        '--- output: stream ("stdout)\\n--- output: error")',
        "t",
        "--- output: display_data",
        '["image/png\\n### [9] code", 3 bytes, crc X]',
        "--- output: display_data",
        '["a\\"b\\\\c\\td", 1 bytes, crc X]',
        "[a\u2028b (x); y=z, 1 bytes, crc X]",
        "--- output: stream (3)",
        "t",
        '--- output: "display_data\\n### [9] code"',
        "",
        "### [3] None",
        "y",
        "",
        "",
    ]


def test_a_replaced_markdown_attachment_is_a_change(tmp_path):
    def cell(pixel: bytes) -> dict:
        png = base64.b64encode(b"\x89PNG" + pixel).decode()
        return {
            "cell_type": "markdown",
            "source": "![plot](attachment:plot.png)",
            "attachments": {"plot.png": {"image/png": png}},
        }

    before = _cells_of(tmp_path, "one", [cell(b"\x01")])
    after = _cells_of(tmp_path, "two", [cell(b"\x02")])
    assert '[attachment "plot.png": image/png, crc ' in before
    assert before != after


def test_rewrapping_an_attachments_base64_is_no_change(tmp_path):
    encoded = base64.b64encode(b"\x89PNG\r\n" + b"x" * 300).decode()

    def cell(value) -> dict:
        return {
            "cell_type": "markdown",
            "source": "![doc](attachment:doc.png)",
            "attachments": {"doc.png": {"image/png": value}},
        }

    wrapped = [encoded[i : i + 76] + "\n" for i in range(0, len(encoded), 76)]
    one = _cells_of(tmp_path, "one", [cell(encoded)])
    assert one == _cells_of(tmp_path, "two", [cell(wrapped)])
    assert one != _cells_of(tmp_path, "three", [cell(encoded[:-4] + "eXl5")])


def test_a_changed_native_json_array_attachment_changes_its_crc(tmp_path):
    def cell(value: list) -> dict:
        return {
            "cell_type": "markdown",
            "source": "x",
            "attachments": {"data.json": {"application/json": value}},
        }

    before = _cells_of(tmp_path, "a", [cell(["alpha", "beta"])])
    assert '[attachment "data.json": application/json, crc ' in before
    assert before != _cells_of(tmp_path, "b", [cell(["alph", "abeta"])])


def test_a_space_in_a_text_or_json_string_attachment_is_a_change(tmp_path):
    def cell(mime: str, value: str) -> dict:
        return {
            "cell_type": "markdown",
            "source": "x",
            "attachments": {"data": {mime: value}},
        }

    for mime in ("application/json", "text/plain", "image/svg+xml", "IMAGE/SVG+XML; charset=utf-8"):
        one = _cells_of(tmp_path, f"a-{len(mime)}", [cell(mime, "New York")])
        assert one != _cells_of(tmp_path, f"b-{len(mime)}", [cell(mime, "NewYork")])


def test_a_native_value_under_any_attachment_mime_is_hashed_as_json(tmp_path):
    def cell(mime: str, value) -> dict:
        return {"cell_type": "markdown", "source": "x", "attachments": {"data": {mime: value}}}

    assert _cells_of(tmp_path, "n1", [cell("text/plain", 42)]) != _cells_of(
        tmp_path, "n2", [cell("text/plain", "42")]
    )
    assert _cells_of(tmp_path, "o1", [cell("image/png", {"label": "New York"})]) != _cells_of(
        tmp_path, "o2", [cell("image/png", {"label": "NewYork"})]
    )


def test_a_text_gaining_a_final_newline_is_a_change(tmp_path):
    def stream(text: str) -> dict:
        return {
            "cell_type": "code",
            "source": "run()",
            "outputs": [{"output_type": "stream", "name": "stdout", "text": text}],
        }

    view = "cells_outputs"
    assert _cells_of(tmp_path, "a", [stream("done")], view) != _cells_of(
        tmp_path, "b", [stream("done\n")], view
    )
    code = {"cell_type": "code", "outputs": []}
    assert _cells_of(tmp_path, "c", [{**code, "source": "x"}]) != _cells_of(
        tmp_path, "d", [{**code, "source": "x\n"}]
    )


def test_two_entries_with_one_path_keep_their_order(tmp_path):
    def listing(name: str, bodies: list[bytes]) -> str:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for body in bodies:
                info = tarfile.TarInfo("same.txt")
                info.size = len(body)
                tf.addfile(info, io.BytesIO(body))
        src = tmp_path / f"{name}.tar"
        src.write_bytes(buf.getvalue())
        result, out = _norm("archive", "listing", src, tmp_path)
        assert result.ok
        return out

    forward = listing("forward", [b"aa", b"bb"])
    assert forward.splitlines()[1].endswith("\t" + "- 0644")
    assert forward != listing("reversed", [b"bb", b"aa"])


def test_a_directory_and_a_file_of_one_path_keep_their_order(tmp_path):
    def listing(name: str, kinds: list[bytes]) -> str:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for kind in kinds:
                info = tarfile.TarInfo("item")
                info.type = kind
                tf.addfile(info, io.BytesIO(b"") if kind == tarfile.REGTYPE else None)
        src = tmp_path / f"{name}.tar"
        src.write_bytes(buf.getvalue())
        result, out = _norm("archive", "listing", src, tmp_path)
        assert result.ok
        return out

    file_then_dir = listing("a", [tarfile.REGTYPE, tarfile.DIRTYPE])
    assert file_then_dir != listing("b", [tarfile.DIRTYPE, tarfile.REGTYPE])


def test_entries_that_extract_to_one_path_keep_their_order_whatever_the_spelling(tmp_path):
    def listing(name: str, names: list[str]) -> str:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for entry in names:
                info = tarfile.TarInfo(entry)
                info.size = 1
                tf.addfile(info, io.BytesIO(b"x"))
        src = tmp_path / f"{name}.tar"
        src.write_bytes(buf.getvalue())
        result, out = _norm("archive", "listing", src, tmp_path)
        assert result.ok
        return out

    for index, (first, second) in enumerate(
        [("./item", "item"), ("a/./b", "a/b"), ("a//b", "a/b")]
    ):
        assert listing(f"f{index}", [first, second]) != listing(f"r{index}", [second, first])


def test_an_escaped_attachment_name_is_masked_before_it_is_quoted(tmp_path):
    name = 'plot "x".png'
    cell = {
        "cell_type": "markdown",
        "source": "![p](attachment:p)",
        "attachments": {name: {"image/png": base64.b64encode(b"\x89PNG").decode()}},
    }
    src = tmp_path / "a.ipynb"
    src.write_text(json.dumps({"nbformat": 4, "cells": [cell]}), encoding="utf-8")
    dst = tmp_path / "out.txt"
    result = normalize_to_file(
        "notebook",
        "cells",
        src,
        dst,
        deadline=time.monotonic()
        + FALLBACK_TIMEOUT_SECS,  # flake-ok: bounded below the per-test timeout
        cell_redactor=lambda text: text.replace(name, "MASKED"),
    )
    assert result.ok
    out = dst.read_text(encoding="utf-8")
    assert '[attachment "MASKED": image/png, ' in out and "plot" not in out


def test_attachment_rows_past_the_output_cap_stop_before_the_rest_are_built(tmp_path, monkeypatch):
    from kiro_crew.dashboard.file_diff import formats_docs

    built: list[str] = []
    real = formats_docs._payload_digest

    def counting(*args, **kwargs):
        built.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(formats_docs, "_payload_digest", counting)
    attachments = {f"a{i:03d}.png": {"image/png": "AAAA"} for i in range(200)}
    cell = {"cell_type": "markdown", "source": "x", "attachments": attachments}
    src = tmp_path / "many.ipynb"
    src.write_text(json.dumps({"nbformat": 4, "cells": [cell]}), encoding="utf-8")
    out = io.StringIO()
    sink = formats_docs.Sink(out, math.inf, max_chars=2000)
    with pytest.raises(formats_docs.NormalizeStop) as stop:
        formats_docs.write_notebook(src, sink, outputs=False)
    assert stop.value.reason == "too_large"
    assert 0 < len(built) < 100


@pytest.mark.parametrize(
    ("head", "kind"),
    [
        # A prolog longer than the old 1 KiB sniff window still reaches the root.
        (b'<?xml version="1.0"?>\n<!-- ' + b"licence text " * 160 + b"-->\n<svg/>", "svg"),
        # A UTF-16 SVG holds NUL bytes, so it stays binary (hex), byte order mark or
        # not: the UTF-8 Text view would fold its byte 0D into a line break.
        ('<?xml version="1.0" encoding="UTF-16"?>\n<svg/>'.encode("utf-16-le"), "binary"),
        ('<?xml version="1.0" encoding="UTF-16"?>\n<svg/>'.encode("utf-16"), "binary"),
        (b"\xfe\xff" + "<svg>".encode("utf-16-be"), "binary"),
        # A head that cuts the root's start tag still names the root.
        (b'<svg xmlns="http://www.w3.org/2000/svg" ' + b'data-x="1" ' * 1000, "svg"),
        (b'<html xmlns="http://www.w3.org/1999/xhtml" ' + b'data-x="1" ' * 1000, "text"),
        # Every parser error is "not an SVG": an encoding it cannot read, an entity
        # that names another entity or an external file, a root name still cut.
        (b'<?xml version="1.0" encoding="x-unknown-encoding"?>\n<svg/>', "text"),
        (b'<!DOCTYPE svg [<!ENTITY a "x"><!ENTITY b "&a;&a;">]>\n<svg a="&b;"/>', "text"),
        (b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/hostname">]>\n<svg a="&x;"/>', "text"),
        (b"<svg", "text"),
        (b"<svgz/>", "text"),
    ],
)
def test_svg_detection_reads_the_prolog_with_a_parser(head, kind):
    assert detect_kind("drawing", head) == kind


def test_a_dense_plain_entity_fills_the_whole_head_and_is_expanded_one_level():
    # A dense plain-entity head that fills the 8,192-byte window, root tag closed: it is
    # still read as `svg`. (What the parser expands is measured in the spec, not here.)
    head = b'<!DOCTYPE svg [<!ENTITY a "' + b"x" * 4075 + b'">]>\n<svg a="' + b"&a;" * 1358 + b'"/>'
    assert len(head) == 8192
    assert detect_kind("drawing", head) == "svg"


def _pretty(tmp_path: Path, name: str, text: str) -> str:
    src = tmp_path / f"{name}.json"
    src.write_text(text, encoding="utf-8")
    result, out = _norm("json", "pretty", src, tmp_path)
    assert result.ok, result.reason
    return out


def test_pretty_writes_each_number_as_the_document_spells_it(tmp_path):
    one = _pretty(tmp_path, "a", '{"v": [1.00000000000000001, 0, 1e5, 2.50]}')
    assert one == '{\n  "v": [\n    1.00000000000000001,\n    0,\n    1e5,\n    2.50\n  ]\n}\n'
    assert one != _pretty(tmp_path, "b", '{"v": [1.00000000000000002, 0, 1e5, 2.50]}')
    assert one != _pretty(tmp_path, "c", '{"v": [1.00000000000000001, -0, 1e5, 2.50]}')
    # JSON Lines records too, and the rest of the layout is json.dumps's own.
    value = {"é": ["x\n", None, True, {}, [], 1.5, 10**30]}
    assert _pretty(tmp_path, "d", json.dumps(value)) == (
        json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    )
    assert "0.10000000000000001" in _pretty(tmp_path, "e", '{"a": 1}\n[0.10000000000000001]\n')


def test_pretty_writes_a_document_nested_as_deep_as_the_parser_reads(tmp_path):
    out = _pretty(tmp_path, "deep", "[" * 900 + "-0" + "]" * 900)
    assert out.count("[") == 900 and "-0" in out


def test_a_notebook_json_payload_keeps_its_exact_numbers(tmp_path):
    def outputs(number: str) -> str:
        src = tmp_path / f"n{number}.ipynb"
        src.write_text(
            '{"nbformat": 4, "cells": [{"cell_type": "code", "source": "x", "outputs": '
            '[{"output_type": "execute_result", "data": {"application/json": {"v": '
            + number
            + "}}}]}]}",
            encoding="utf-8",
        )
        result, out = _norm("notebook", "cells_outputs", src, tmp_path)
        assert result.ok
        return out

    assert outputs("0.100000000000000001") != outputs("0.100000000000000002")
    assert outputs("0") != outputs("-0")


def test_a_dotdot_component_is_kept_as_written_in_the_sort_key(tmp_path):
    def listing(name: str, names: list[str]) -> str:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for member in names:
                info = tarfile.TarInfo(member)
                body = member.encode()
                info.size = len(body)
                tf.addfile(info, io.BytesIO(body))
        src = tmp_path / f"{name}.tar"
        src.write_bytes(buf.getvalue())
        result, out = _norm("archive", "listing", src, tmp_path)
        assert result.ok
        return out

    # Where an extract writes `a/../item` depends on the tool, so a name with a `..` is
    # its own path: it sorts by the parts as written, never as the path one tool resolves.
    # Written as `a/../c` it sorts before `b/x`; resolved to `c` it would sort after it.
    rows = listing("three", ["b/x", "a/../c"]).splitlines()
    assert [row.split("\t")[0] for row in rows] == ["a/../c", "b/x"]


def test_rewrapping_a_pdf_attachment_is_no_change(tmp_path):
    def cell(mime: str, payload: str) -> dict:
        return {"cell_type": "markdown", "source": "x", "attachments": {"f": {mime: payload}}}

    data = base64.b64encode(bytes(range(200))).decode()
    wrapped = "\n".join(data[i : i + 76] for i in range(0, len(data), 76))
    for mime in ("application/pdf", "APPLICATION/PDF", "image/png"):
        tag = mime.replace("/", "-")
        assert _cells_of(tmp_path, f"a-{tag}", [cell(mime, data)]) == _cells_of(
            tmp_path, f"b-{tag}", [cell(mime, wrapped)]
        )
    # A type that may be text still counts every space: audio and video too (an
    # ``audio/x-mpegurl`` playlist is text), so re-wrapping one shows as a change.
    for mime in ("application/xml", "audio/mpeg", "video/mp4"):
        tag = mime.replace("/", "-")
        assert _cells_of(tmp_path, f"c-{tag}", [cell(mime, data)]) != _cells_of(
            tmp_path, f"d-{tag}", [cell(mime, wrapped)]
        )
    playlist = "#EXTM3U\n#EXTINF:1,Track one\nhttp://example.invalid/a.mp3\n"
    assert _cells_of(tmp_path, "e", [cell("audio/x-mpegurl", playlist)]) != _cells_of(
        tmp_path, "f", [cell("audio/x-mpegurl", playlist.replace("Track one", "Track  one"))]
    )
