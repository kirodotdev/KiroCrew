"""``artifact show --xlsx``: a cell typed like the format's ``_xHHHH_`` escape reads back as typed.

Cell text in the spreadsheet format is an escaped string (ECMA-376 Part 1, ST_Xstring): a
spreadsheet app reads ``_x0020_`` in a cell as a space and ``_x000D_`` as a carriage return, and
a literal underscore that opens such a run is written ``_x005F_``. ``load_workbook`` does not
decode cell text, so each test applies openpyxl's own ``unescape`` for that rule to what the
file holds, as the app does, and also reads the raw sheet XML.
"""

from __future__ import annotations

import io
import re
import zipfile

import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]
from openpyxl.utils.escape import unescape  # type: ignore[import-untyped]

from kiro_crew import artifact_xlsx

TYPED = [
    "Due_x0020_Date",  # a SharePoint internal column name
    "Created_x0020_By",
    "_x0020_",  # a cell that is only the escape
    "_x000D_",  # upper and lower hex digits both read as escapes
    "_x000d_",
    "_x0041__x0042_",  # two runs side by side
    "_x0041_x0042_",  # two runs sharing an underscore
    "_x005F_",  # an escaped underscore typed as such
    "=_x0041_",  # a formula-looking cell holding a run
]
LEFT_ALONE = [
    "plain",
    "my_x",
    "_x12_",
    "_xZZZZ_",
    "_X0041_",
    "x0041_",
    "_x00410",
    "a_b_c",
    "007",
    "=1+1",
    "+1",
    "-2",
    "@x",
]


def _written(cells: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Each body cell as (value read back, data type), and each body cell's raw ``<t>`` text."""
    src = "## Fields\n\n| field |\n|---|\n" + "".join(f"| {c} |\n" for c in cells)
    data = artifact_xlsx.build(src)
    sheet = load_workbook(io.BytesIO(data)).worksheets[0]
    read = [(str(c.value), c.data_type) for (c,) in sheet.iter_rows(min_row=2)]
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        xml = book.read("xl/worksheets/sheet1.xml").decode()
    raw = re.findall(r'<c r="A(?!1")\d+" t="inlineStr"><is><t[^>]*>(.*?)</t>', xml)
    return read, raw


def test_a_cell_typed_like_an_escape_reads_back_as_typed() -> None:
    read, raw = _written(TYPED)
    assert [unescape(value) for value, _ in read] == TYPED
    assert raw[0] == "Due_x005F_x0020_Date"
    assert {kind for _, kind in read} == {"s"}


@pytest.mark.parametrize("cell", LEFT_ALONE)
def test_other_text_is_written_byte_for_byte_and_stays_text(cell: str) -> None:
    read, raw = _written([cell])
    assert read == [(cell, "s")]
    assert raw == [cell]


def test_a_cell_its_escape_takes_past_the_cell_limit_is_refused_not_cut_short() -> None:
    longest = artifact_xlsx.MAX_CELL_CHARS
    cell = "_x0041_" + "z" * (longest - len("_x0041_"))  # typed at the limit, escaped over it
    with pytest.raises(artifact_xlsx.XlsxTooLarge):
        artifact_xlsx.build(f"| h |\n|---|\n| {cell} |\n")


def test_a_cell_whose_escaped_text_is_exactly_at_the_cell_limit_is_written_whole() -> None:
    longest = artifact_xlsx.MAX_CELL_CHARS
    cell = "_x0041_" + "z" * (longest - len("_x005F_x0041_"))  # stored as that prefix + the z run
    read, raw = _written([cell])
    assert len(raw[0]) == longest
    assert unescape(read[0][0]) == cell
