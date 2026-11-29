"""Tests for the preview of a /api/file-grep row: where the cut falls on a long line."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from file_grep_helpers import _rg_spawn

from kiro_crew.dashboard.handlers import files as f
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN


class TestPreviewShowsTheMatch:
    """The preview of a long line is cut at ``_GREP_PREVIEW_CHARS``. A match past
    that cut has to stay in the preview, or the rail shows unrelated text and
    cannot mark the match. Every engine reaches the cut through ``_grep_hit``."""

    LONG = "x" * 600 + " needleword " + "y" * 600
    #: The match starts at 601; the window starts a fifth of the cap (80) earlier,
    #: behind a `…`, and is one character short of the cap to make room for it.
    WINDOW = "…" + LONG[521 : 521 + 399]

    @staticmethod
    def _python_preview(tmp_path: Path, line: str, query: str = "needleword") -> str:
        (tmp_path / "min.js").write_text("var a=1;\n" + line + "\n", encoding="utf-8")
        hits, _ = f._grep_python(str(tmp_path), query, f.time.monotonic() + 30)
        assert [h["line"] for h in hits] == [2]
        return hits[0]["preview"]

    @staticmethod
    def _rg_record(line: str) -> str:
        data = {"path": {"text": "/r/min.js"}, "lines": {"text": line + "\n"}, "line_number": 2}
        return json.dumps({"type": "match", "data": data})

    def test_the_python_engine_keeps_a_match_past_the_cut(self, tmp_path):
        assert self._python_preview(tmp_path, self.LONG) == self.WINDOW
        assert len(self.WINDOW) == f._GREP_PREVIEW_CHARS

    def test_the_ripgrep_engine_keeps_a_match_past_the_cut(self, monkeypatch):
        """One ``rg --json`` record, its child stubbed: no process is spawned."""
        _rg_spawn(monkeypatch, lines=(self._rg_record(self.LONG) + "\n",))
        hits, truncated = f._grep_rg("/r", "needleword", f.time.monotonic() + 30)
        assert truncated is False
        assert [h["preview"] for h in hits] == [self.WINDOW]

    @pytest.mark.parametrize(
        ("line", "query"),
        [
            pytest.param(LONG, "NEEDLEWORD", id="upper-case-query"),
            pytest.param(
                LONG.replace("needleword", "NeedleWord"), "needleword", id="mixed-case-line"
            ),
        ],
    )
    def test_the_match_is_found_without_regard_to_case(self, tmp_path, line, query):
        preview = self._python_preview(tmp_path, line, query)
        assert preview == "…" + line[521 : 521 + 399]
        assert query.lower() in preview.lower()

    def test_a_match_that_straddles_the_cut_moves_the_window(self, tmp_path):
        line = "x" * 395 + " needleword " + "y" * 100
        preview = self._python_preview(tmp_path, line)
        assert preview == "…" + line[316 : 316 + 399]
        assert "needleword" in preview

    def test_a_credential_after_the_match_is_redacted_inside_the_window(self, tmp_path):
        line = "x" * 600 + " needleword " + SAMPLE_SLACK_BOT_TOKEN + " tail"
        preview = self._python_preview(tmp_path, line)
        assert "needleword" in preview
        assert SAMPLE_SLACK_BOT_TOKEN not in preview
        assert len(preview) <= f._GREP_PREVIEW_CHARS

    @pytest.mark.parametrize("lead", [100, 390])
    def test_a_match_that_fits_the_cut_keeps_the_head_of_the_line(self, tmp_path, lead):
        """390 is the edge: the match ends on the cap's last character, so it is shown."""
        line = "x" * lead + "needleword" + "y" * 600
        assert self._python_preview(tmp_path, line) == line[: f._GREP_PREVIEW_CHARS]

    def test_a_match_the_redactor_removed_keeps_the_head_of_the_line(self, tmp_path):
        """The window is placed in the REDACTED text. The search matched the token in
        the file, but the preview holds a tag instead, so the head of the line is shown."""
        line = "x" * 600 + " " + SAMPLE_SLACK_BOT_TOKEN + " tail"
        preview = self._python_preview(tmp_path, line, SAMPLE_SLACK_BOT_TOKEN)
        assert preview == f._grep_hit("/r/min.js", 2, line)["preview"]
        assert SAMPLE_SLACK_BOT_TOKEN not in preview
        assert not preview.startswith("…")

    def test_a_fold_that_changes_the_length_keeps_the_head_of_the_line(self, tmp_path):
        """``"\u0130".lower()`` is two characters, so an offset in the folded line is
        not an offset in the line itself."""
        line = "\u0130" + "x" * 600 + " needleword"
        assert self._python_preview(tmp_path, line) == line[: f._GREP_PREVIEW_CHARS]

    def test_a_row_built_without_a_query_keeps_the_head_of_the_line(self):
        assert f._grep_hit("/r/min.js", 2, self.LONG)["preview"] == self.LONG[:400]
        assert f._grep_rg_hit_of(self._rg_record(self.LONG))["preview"] == self.LONG[:400]
