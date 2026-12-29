"""Extracted document sides are read whole or refused, never shown empty or partial.

The engine stages every side under the masked ``file-diff-cache`` data-home leaf,
which the public ``doc_parser`` path screen refuses by design. These tests pin that
a ``.docx`` / ``.pptx`` staged there is still parsed (through the admitted-handle
seam), that every parser refusal stops the normalize instead of yielding empty
text, and that a text a limit cut (the PDF page or character cap, the Office
character cap) is ``too_large`` instead of a prefix published as complete.
"""

from __future__ import annotations

import io
import math
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew import doc_parser, pdf_extract
from kiro_crew.dashboard.file_diff import cache, engine, formats_docs
from kiro_crew.dashboard.file_diff.formats import normalize_to_file
from kiro_crew.security import is_sensitive_path
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return _zip_bytes({"word/document.xml": xml.encode()})


def _pptx(text: str) -> bytes:
    slide = (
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
            "ppt/slides/slide1.xml": slide.encode(),
        }
    )


def _all_patch(diff_id: str) -> str:
    page = engine.hunks_page(diff_id, 0, 200)
    assert page is not None
    return "\n".join(h["patch"] for h in page["hunks"])


def _norm(kind: str, src: Path, tmp_path: Path):
    return normalize_to_file(
        kind,
        "extracted",
        src,
        tmp_path / "out.txt",
        deadline=math.inf,  # flake-ok: an infinite deadline, never a wait
    )


# ── Office sides staged under the masked cache leaf (GPT #1) ──


def test_the_staging_leaf_is_one_the_public_screen_refuses(repo: Path) -> None:
    """The premise: a staged side's path is sensitive, so the public parser refuses it."""
    root = cache.root()
    root.mkdir(parents=True, exist_ok=True)
    assert is_sensitive_path(str(root / "x" / "old.raw"))


def test_a_changed_docx_shows_its_edit(repo: Path) -> None:
    pytest.importorskip("defusedxml")
    f = _commit(repo, "d.docx", _docx(["Hello", "World"]))
    f.write_bytes(_docx(["Hello", "Changed"]))

    s = engine.compute(engine.DiffRequest(path=str(f)))

    assert s.get("reason") is None, s
    assert (s["status"], s["kind"], s["view"]) == ("modified", "office", "extracted")
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}
    patch = _all_patch(s["diff_id"])
    assert "-World" in patch and "+Changed" in patch


def test_a_changed_pptx_shows_its_edit(repo: Path) -> None:
    pytest.importorskip("defusedxml")
    f = _commit(repo, "p.pptx", _pptx("Old slide text"))
    f.write_bytes(_pptx("New slide text"))

    s = engine.compute(engine.DiffRequest(path=str(f)))

    assert s.get("reason") is None, s
    assert (s["status"], s["kind"], s["view"]) == ("modified", "office", "extracted")
    patch = _all_patch(s["diff_id"])
    assert "-Old slide text" in patch and "+New slide text" in patch


def test_a_docx_whose_body_is_over_the_entry_cap_is_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("defusedxml")
    monkeypatch.setattr(doc_parser, "_MAX_ZIP_ENTRY", 16)
    src = tmp_path / "d.docx"
    src.write_bytes(_docx(["Hello"]))
    result = _norm("office", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_a_docx_with_a_malformed_body_is_unreadable(tmp_path: Path) -> None:
    pytest.importorskip("defusedxml")
    src = tmp_path / "d.docx"
    src.write_bytes(_zip_bytes({"word/document.xml": b"<w:document"}))
    result = _norm("office", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unreadable")


def test_a_pptx_slide_over_the_entry_cap_is_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("defusedxml")
    src = tmp_path / "p.pptx"
    src.write_bytes(_pptx("x" * 4096))
    monkeypatch.setattr(doc_parser, "_MAX_ZIP_ENTRY", 1024)
    result = _norm("office", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_office_text_the_cap_would_cut_is_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("defusedxml")
    monkeypatch.setattr(formats_docs, "EXTRACT_MAX_CHARS", 10)
    src = tmp_path / "d.docx"
    src.write_bytes(_docx(["0123456789", "tail past the cap"]))
    result = _norm("office", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")
    fits = tmp_path / "f.docx"
    fits.write_bytes(_docx(["0123456789"]))
    assert _norm("office", fits, tmp_path).ok


def test_a_docx_read_stops_at_the_engine_deadline_inside_its_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("defusedxml")
    # The parser's clock is injected: it reads "before the deadline" for the three
    # checks around admission, then "past it", so the stop comes from the body walk.
    readings = iter([0.0, 0.0, 0.0])
    calls: list[int] = []

    def clock() -> float:
        calls.append(1)
        return next(readings, 2.0e17)

    monkeypatch.setattr(doc_parser, "time", SimpleNamespace(monotonic=clock))
    src = tmp_path / "d.docx"
    src.write_bytes(_docx([f"paragraph {n}" for n in range(10)]))
    result = normalize_to_file(
        "office", "extracted", src, tmp_path / "out.txt", deadline=1.0e17
    )  # flake-ok: a fixed deadline the injected clock passes, never a wait
    assert (result.ok, result.reason) == (False, "timeout")
    assert len(calls) > 3


@pytest.mark.parametrize("cap", [None, 10], ids=["text-fits", "text-over-the-cap"])
def test_a_pptx_read_whose_last_slide_crosses_the_deadline_is_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: int | None
) -> None:
    """The deadline passes while the last slide is parsed: no text and no ``too_large`` come back."""
    pytest.importorskip("defusedxml")
    parsed: list[int] = []
    real_lines = doc_parser._slide_lines

    def lines(root):
        parsed.append(1)
        return real_lines(root)

    # The parser's clock is injected: it reads "before the deadline" until the slide is parsed.
    monkeypatch.setattr(doc_parser, "_slide_lines", lines)
    monkeypatch.setattr(
        doc_parser, "time", SimpleNamespace(monotonic=lambda: 2.0e17 if parsed else 0.0)
    )
    if cap is not None:
        monkeypatch.setattr(formats_docs, "EXTRACT_MAX_CHARS", cap)
    src = tmp_path / "p.pptx"
    src.write_bytes(_pptx("slide text"))
    result = normalize_to_file(
        "office", "extracted", src, tmp_path / "out.txt", deadline=1.0e17
    )  # flake-ok: a fixed deadline the injected clock passes, never a wait
    assert parsed
    assert (result.ok, result.reason) == (False, "timeout")


def test_the_public_parser_still_refuses_a_sensitive_path(repo: Path) -> None:
    """The seam skips the screen only for its own caller; the public entry keeps it."""
    pytest.importorskip("defusedxml")
    root = cache.root()
    root.mkdir(parents=True, exist_ok=True)
    staged = root / "probe.docx"
    staged.write_bytes(_docx(["secret"]))
    with open(staged, "rb") as fh:
        assert doc_parser.extract_text(str(staged), filename="probe.docx", fileobj=fh) == ""
    with open(staged, "rb") as fh:
        assert doc_parser.extract_slides(str(staged), filename="probe.pptx", fileobj=fh) == []


# ── a PDF the extractor cut (GPT #2) ──


def test_a_truncated_pdf_extraction_is_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut(_fh, **_kw):
        return pdf_extract.PdfExtraction((("Page 1", "kept prefix"),), True, None, 2000)

    monkeypatch.setattr(pdf_extract, "extract_pdf_segments", cut)
    src = tmp_path / "d.pdf"
    src.write_bytes(b"%PDF-1.4\n")
    result = _norm("pdf", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_a_whole_pdf_extraction_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def whole(_fh, **_kw):
        return pdf_extract.PdfExtraction((("Page 1", "all of it"),), False, None, 1)

    monkeypatch.setattr(pdf_extract, "extract_pdf_segments", whole)
    src = tmp_path / "d.pdf"
    src.write_bytes(b"%PDF-1.4\n")
    result = _norm("pdf", src, tmp_path)
    assert result.ok
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "--- Page 1 ---\nall of it\n"
