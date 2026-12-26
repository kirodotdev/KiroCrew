"""What a PDF page's text is: what that page shows, each glyph once.

A scanned spread split into two pages is ONE content stream shown through two CropBoxes, and
pdfplumber lays out every glyph the stream paints: file grep labels a right-hand phrase ``page 1``,
and knowledge ingest holds the spread twice. A glyph painted twice in place (fake bold, an OCR
layer written twice) reads twice. Checked here: which page each phrase reads on, how often, and
that every other page reads exactly what plain pdfplumber reads.
"""

from __future__ import annotations

import io
import json
import sys
import time
from types import SimpleNamespace

import pytest
from pdf_test_helpers import make_pdf

from kiro_crew import pdf_extract, pdf_extract_child
from kiro_crew.dashboard.handlers import files as f
from kiro_crew.knowledge import readers

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX rlimits, like test_pdf_extract"),
    pytest.mark.skipif(not pdf_extract.pdfplumber_available(), reason="pdfplumber not installed"),
]

_FAR = 30.0
_LEFT = "Left page chapter one"
_RIGHT = "Right page chapter two"
_SPREAD_STREAM = b"BT /F1 12 Tf 72 700 Td (%s) Tj ET BT /F1 12 Tf 700 700 Td (%s) Tj ET" % (
    _LEFT.encode(),
    _RIGHT.encode(),
)
_HALVES = (
    b"/MediaBox [0 0 1224 792] /CropBox [0 0 612 792]",
    b"/MediaBox [0 0 1224 792] /CropBox [612 0 1224 792]",
)
#: A 1224 x 792 spread shown as two pages, the left half and the right half.
_SPREAD = make_pdf(_SPREAD_STREAM, page_boxes=_HALVES)
_TWO_LINES = b"BT /F1 12 Tf 72 700 Td (Upper line) Tj ET BT /F1 12 Tf 72 100 Td (Lower line) Tj ET"


def _read(data: bytes, capsys) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Each page's ``(label, text)``: as the child reads it in process, and as pdfplumber does."""
    import pdfplumber

    pdf_extract_child.extract(data, max_chars=10_000, max_pages=10, pdfplumber_module=pdfplumber)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        texts = [page.extract_text() or "" for page in pdf.pages]
    plain = [(f"page {n}", text) for n, text in enumerate(texts, 1) if text]
    return [(r["label"], r["text"]) for r in records if "label" in r], plain


def test_each_half_of_a_split_spread_reads_only_its_own_text(capsys):
    assert _read(_SPREAD, capsys)[0] == [("page 1", _LEFT), ("page 2", _RIGHT)]


@pytest.mark.parametrize(
    ("boxes", "shown"),
    [
        (b"/MediaBox [0 0 612 792] /CropBox [0 0 612 400]", "Lower line"),
        (b"/MediaBox [0 0 612 792] /CropBox [0 400 612 792]", "Upper line"),
        (b"/MediaBox [0 0 612 400]", "Lower line"),
    ],
    ids=["crop-keeps-the-lower-band", "crop-keeps-the-upper-band", "mediabox-ends-below-a-line"],
)
def test_a_line_outside_the_shown_box_is_not_page_text(boxes, shown, capsys):
    assert _read(make_pdf(_TWO_LINES, page_boxes=(boxes,)), capsys)[0] == [("page 1", shown)]


def test_a_cropbox_inherited_from_the_page_tree_crops_the_page(capsys):
    tree = b"/MediaBox [0 0 612 792] /CropBox [0 0 612 400]"
    data = make_pdf(_TWO_LINES, page_boxes=(b"",), tree_boxes=tree)
    assert _read(data, capsys)[0] == [("page 1", "Lower line")]


def test_a_slanted_glyph_the_box_cuts_still_reads(capsys):
    """pdfminer 20221105 boxes this slanted glyph as a sliver past the CropBox edge it crosses."""
    stream = b"BT /F1 24 Tf 1 0 -0.667 1 72 700 Tm (A) Tj ET"
    data = make_pdf(stream, page_boxes=(b"/MediaBox [0 0 612 792] /CropBox [50 0 70 792]",))
    assert _read(data, capsys)[0] == [("page 1", "A")]


def test_the_view_a_page_is_read_through_is_released_with_it(monkeypatch, capsys):
    """The view lays the page out again, so it is released as the page is."""
    released = []
    release = pdf_extract_child._release_page

    def spy(page):
        released.append(type(page).__name__)
        release(page)

    monkeypatch.setattr(pdf_extract_child, "_release_page", spy)
    _read(_SPREAD, capsys)
    assert released == ["FilteredPage", "Page"] * 2


_READ_WHOLE = {
    "no-cropbox": b"/MediaBox [0 0 612 792]",
    "cropbox-equals-mediabox": b"/MediaBox [0 0 612 792] /CropBox [0 0 612 792]",
    "cropbox-past-the-mediabox": b"/MediaBox [0 0 612 792] /CropBox [-100 -100 900 900]",
    "cropbox-off-the-mediabox": b"/MediaBox [0 0 612 792] /CropBox [1000 1000 1200 1200]",
    "mediabox-away-from-the-origin": b"/MediaBox [-50 -50 612 792] /CropBox [-50 -50 612 400]",
    "rotate-90": b"/MediaBox [0 0 612 792] /CropBox [0 0 612 400] /Rotate 90",
    "rotate-180": b"/MediaBox [0 0 612 792] /CropBox [0 0 612 400] /Rotate 180",
    "rotate-270": b"/MediaBox [0 0 612 792] /CropBox [0 0 612 400] /Rotate 270",
}


@pytest.mark.parametrize("boxes", list(_READ_WHOLE.values()), ids=list(_READ_WHOLE))
def test_every_other_page_reads_as_plain_pdfplumber_does(boxes, capsys):
    shown, plain = _read(make_pdf(_TWO_LINES, page_boxes=(boxes,)), capsys)
    assert plain
    assert shown == plain


def test_a_raw_box_number_too_large_for_a_float_reads_the_whole_page():
    box = SimpleNamespace(mediabox=[0, 0, 612, 792], cropbox=[0, 0, 10**400, 792])  # as 0.10
    assert pdf_extract_child._shown_box(SimpleNamespace(rotation=0, page_obj=box)) is None


_HEADING = "Quarterly revenue"


def _twice(second: str, first: str = "72 700") -> bytes:
    """A stream that paints *_HEADING* twice: at *first*, then at *second* (``"x y"``)."""
    once = "BT /F1 24 Tf %s Td (" + _HEADING + ") Tj ET"
    return (once % first + " " + once % second).encode()


@pytest.mark.parametrize(
    "first, second",
    [("72 700", "72 700"), ("72 700", "72.2 700"), ("72 109.25", "72.2 109.45")],
    # The last copy is 0.2 pt up and across, over search-cell edges, at a size 1e-14 off.
    ids=["same-spot", "fake-bold", "fake-bold-up-and-across"],
)
def test_a_glyph_painted_twice_in_place_reads_once(first, second, capsys):
    assert _read(make_pdf(_twice(second, first)), capsys)[0] == [("page 1", _HEADING)]


def test_a_slanted_glyph_painted_twice_in_place_reads_once(capsys):
    """Slanted fake bold, boxed as slivers by pdfminer 20221105, reads as the word painted once."""
    once = b"BT /F1 24 Tf 1 0 -0.667 1 %s 700 Tm (SAVE) Tj ET"
    shown = _read(make_pdf(once % b"72" + b" " + once % b"72.2"), capsys)[0]
    assert shown == _read(make_pdf(once % b"72"), capsys)[1]


def test_a_split_spread_painted_twice_reads_each_half_once(capsys):
    """The crop picks the page's half; a repeat is looked for among what it shows."""
    stream = _SPREAD_STREAM + b" BT /F1 12 Tf 700.2 700 Td (%s) Tj ET" % _RIGHT.encode()
    data = make_pdf(stream, page_boxes=_HALVES)
    assert _read(data, capsys)[0] == [("page 1", _LEFT), ("page 2", _RIGHT)]


@pytest.mark.parametrize(
    "stream",
    [
        b"BT /F1 12 Tf 72 700 Td (Report) Tj ET BT /F1 12 Tf 72 400 Td (Report) Tj ET",
        b"BT /F1 24 Tf 72 700 Td (Total) Tj ET BT /F1 24 Tf 72.3 700 Td (Total) Tj ET",
        b"BT /F1 2 Tf 72 700 Td (Allll illicit bookkeeper 1111) Tj ET",
        b"BT /F1 4 Tf 72 700 Td (Allll illicit bookkeeper 1111) Tj ET",
        b"BT /F1 8 Tf 72 700 Td (Allll illicit bookkeeper 1111) Tj ET",
        b"BT /F1 24 Tf 100 100 Td (A) Tj ET BT /F1 24 Tf -1 0 0 -1 116.008 114.064 Tm (A) Tj ET",
    ],
    ids=["same-word-twice", "copy-0.3pt-off", "2pt", "4pt", "8pt", "upside-down-in-its-box"],
)
def test_repeated_letters_that_are_not_overprinted_all_read(stream, capsys):
    """A word painted again elsewhere, 0.3 pt off or upside down in its box, and small type's
    narrow letters (``dedupe_chars`` reads 4 pt ``Allll`` as ``Al``) read as in plain pdfplumber."""
    shown, plain = _read(make_pdf(stream), capsys)
    assert plain
    assert shown == plain


_NO_WIDTHS = b"<< /Type /Font /Subtype /Type1 /BaseFont /NoSuchFont >>"
_TURNED = b"0.7071 0.7071 -0.7071 0.7071 200 400 Tm"


@pytest.mark.parametrize(
    ("stream", "font"),
    [
        (b"BT /F1 24 Tf 72 700 Td (book 1000 Allll) Tj ET", _NO_WIDTHS),
        (b"BT /F1 24 Tf 3 Tz 72 700 Td (book 1000 Allll) Tj ET", None),
        (b"BT /F1 24 Tf %s (book 1000 Allll) Tj ET" % _TURNED, _NO_WIDTHS),
        (b"BT /F1 24 Tf 3 Tz %s (book 1000 Allll) Tj ET" % _TURNED, None),
    ],
    ids=["no-widths", "squeezed", "no-widths-turned-45", "squeezed-turned-45"],
)
def test_letters_set_on_top_of_each_other_all_read(stream, font, capsys):
    """No widths, or 3 percent scaling, sets each letter on or just past the last:
    every letter reads, as plain pdfplumber reads it."""
    shown, plain = _read(make_pdf(stream, font_objs=font and [font]), capsys)
    assert plain
    assert shown == plain


#: File grep and the knowledge reader start no child of their own: they share ONE real read (D8).
@pytest.mark.xdist_group(name="pdf_page_text_child")
class TestTheCallersShareOneChildRead:
    pdf = make_pdf(_SPREAD_STREAM + b" " + _twice("72.2 600", "72 600"), page_boxes=_HALVES)

    @pytest.fixture(scope="class")
    def child_read(self) -> pdf_extract.PdfExtraction:
        return pdf_extract.extract_pdf_segments(  # flake-ok: an absolute instant, not a duration
            self.pdf, max_chars=10_000, deadline=time.monotonic() + _FAR
        )

    @pytest.fixture
    def doc(self, tmp_path, monkeypatch, child_read):
        monkeypatch.setattr(f, "extract_pdf_segments", lambda source, **_: child_read)
        monkeypatch.setattr(readers, "extract_pdf_segments", lambda source, **_: child_read)
        (tmp_path / "scan.pdf").write_bytes(self.pdf)
        return tmp_path / "scan.pdf"

    def _grep(self, doc, query: str) -> list[tuple[str, str]]:
        hits, skipped, truncated = f._grep_docs(str(doc.parent), query, time.monotonic() + _FAR, 0)
        assert (skipped, truncated) == (0, False)
        return [(h.get("label"), h["preview"]) for h in hits]

    def test_file_grep_labels_a_phrase_with_the_page_that_shows_it(self, doc):
        assert self._grep(doc, "chapter two") == [("page 2", _RIGHT)]

    def test_knowledge_reader_holds_each_half_of_a_split_spread_once(self, doc):
        text, meta = readers.FileReader().read(str(doc))
        assert meta["format"] == "pdf"
        assert (text.count("chapter one"), text.count("chapter two")) == (1, 1)

    def test_file_grep_finds_a_word_of_an_overprinted_heading(self, doc):
        assert self._grep(doc, "revenue") == [("page 1", _HEADING)]

    def test_knowledge_reader_holds_an_overprinted_word_once(self, doc):
        text, meta = readers.FileReader().read(str(doc))
        assert meta["format"] == "pdf"
        assert text.split().count("revenue") == 1
