"""A config file's syntax error is reported at the line the loader reads, whatever its line ends.

The loader and the live watcher parse ``config.json`` as ``read_config_text`` returns
it: text with universal newlines, where a lone CR ends a line as it does in an
editor. The start report names the same line and column as the watcher's note, and
places its fix on that line. LF and CRLF files keep the answers they had. The
files around them are covered too: a BOM, tab indents, non-ASCII text before the
error, a line that goes on past it, and a file of line ends alone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.config import loosening_provenance
from kiro_crew.config.loader_locations import read_config_text
from kiro_crew.config.syntax_report import syntax_error_in

# Three-key files written with LF line ends: a missing comma at the end of line 2,
# and a trailing comma at the end of line 3.
MISSING_COMMA = '{\n  "agent": {"model": "m"}\n  "dashboard": {}\n}\n'
TRAILING_COMMA = '{\n  "agent": {"model": "m"},\n  "dashboard": {},\n}\n'
# The same mistakes where line 2 goes on past them, with non-ASCII text before one.
MISSING_COMMA_MID_LINE = '{\n  "\u00e9\u2603\U0001f600": 1 "dashboard": {}\n}\n'
TRAILING_COMMA_MID_LINE = '{\n  "agent": {"model": "m"}, "dashboard": {},}\n'


@pytest.mark.parametrize(
    "line_end",
    [
        pytest.param("\n", id="lf"),
        pytest.param("\r\n", id="crlf"),
        pytest.param("\r", id="cr-only"),
    ],
)
@pytest.mark.parametrize(
    ("content", "fix"),
    [
        pytest.param(MISSING_COMMA, "add a comma at the end of line 2", id="missing-comma"),
        pytest.param(TRAILING_COMMA, "remove the comma at the end of line 3", id="trailing-comma"),
        pytest.param("\ufeff" + MISSING_COMMA, "add a comma at the end of line 2", id="bom"),
        pytest.param(
            MISSING_COMMA.replace("  ", "\t"), "add a comma at the end of line 2", id="tab-indent"
        ),
        pytest.param(
            MISSING_COMMA_MID_LINE,
            "add a comma on line 2 just before column 12",
            id="non-ascii-on-a-line-that-goes-on",
        ),
        pytest.param(
            TRAILING_COMMA_MID_LINE,
            "remove the comma on line 2 at column 43",
            id="trailing-comma-on-a-line-that-goes-on",
        ),
        pytest.param("\n\n\n", "correct the JSON on line 4 at column 1", id="line-ends-only"),
    ],
)
def test_the_report_names_the_line_and_column_the_loader_stops_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line_end: str, content: str, fix: str
) -> None:
    # The host's sandbox verdict decides whether an endorsed copy is served; pin it off.
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    path = tmp_path / "config.json"
    path.write_bytes(content.replace("\n", line_end).encode("utf-8"))
    with pytest.raises(json.JSONDecodeError) as loader:
        json.loads(read_config_text(path))

    err = syntax_error_in(path)

    assert err is not None
    assert (err.line, err.column) == (loader.value.lineno, loader.value.colno), err.summary()
    assert err.fix == fix


@pytest.mark.parametrize(
    ("bom", "line_end"),
    [("", "\r\n"), ("", "\r"), ("\ufeff", "\r")],
    ids=["crlf", "cr-only", "bom-cr-only"],
)
def test_the_endorsed_copy_check_is_still_given_the_bytes_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bom: str, line_end: str
) -> None:
    # The endorsed-copy check keeps the input it had, the bytes on disk; only the
    # report's text reads line ends the loader's way. For a file that does not
    # parse, the check gives the same verdict for either input.
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    asked: list[tuple[str, bytes]] = []
    reconcile = loosening_provenance.reconcile

    def _reconcile(leaf: str, disk: bytes) -> bytes:
        asked.append((leaf, disk))
        return reconcile(leaf, disk)

    monkeypatch.setattr(loosening_provenance, "reconcile", _reconcile)
    raw = (bom + MISSING_COMMA.replace("\n", line_end)).encode("utf-8")
    path = tmp_path / "config.json"
    path.write_bytes(raw)

    err = syntax_error_in(path)

    assert err is not None and err.endorsed is False
    assert asked == [(loosening_provenance.LEAF_CONFIG, raw)]
