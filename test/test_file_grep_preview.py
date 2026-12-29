"""Tests for the preview of a /api/file-grep row: where the cut falls on a long line."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from file_grep_helpers import _rg_spawn
from test_file_grep import _grep, _write_docx

from kiro_crew.dashboard.handlers import files as f
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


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


class TestLongLinesComeLast:
    """A long line's row is slow to redact, so the route reads it after every other row."""

    LONG = "x" * 100_000 + " needleword " + "y" * 100_000

    @staticmethod
    def _spawn(monkeypatch, root: Path, names: list[str], **more) -> None:
        """ripgrep's records in this order: a ``.js`` file holds the long line."""
        monkeypatch.setattr(f, "_GREP_TIME_BUDGET_SECS", FALLBACK_TIMEOUT_SECS)  # a busy host
        lines = []
        for name in names:
            line = TestLongLinesComeLast.LONG if name.endswith(".js") else "needleword"
            data = {"path": {"text": str(root / name)}, "lines": {"text": line}, "line_number": 1}
            lines.append(json.dumps({"type": "match", "data": data}) + "\n")
        _rg_spawn(monkeypatch, lines=lines, **more)

    @staticmethod
    def _names(payload: dict) -> list[str]:
        return [Path(row["file"]).name for row in payload["results"]]

    @pytest.mark.asyncio
    async def test_a_line_of_200_kb_is_listed_after_the_documents(self, tmp_path, monkeypatch):
        _write_docx(tmp_path / "spec.docx", ["the needleword decision"])
        self._spawn(monkeypatch, tmp_path, ["long.js", "a.py"])
        payload = await _grep(tmp_path, "needleword")
        assert self._names(payload) == ["a.py", "spec.docx", "long.js"]
        assert payload["results"][-1]["preview"] == "…" + self.LONG[99_921 : 99_921 + 399]
        assert payload["truncated"] is False

    @pytest.mark.asyncio
    async def test_long_lines_that_use_up_the_time_cost_no_other_row(self, tmp_path, monkeypatch):
        """Each long row that is read moves the search's own clock to the deadline."""
        _write_docx(tmp_path / "spec.docx", ["the needleword decision"])
        self._spawn(monkeypatch, tmp_path, ["0.js", "1.js", "a.py"])
        clock, read = ManualClock(), f._grep_rg_hit_of

        def _read(record_line, query=""):
            if len(record_line) > 100_000:
                clock.advance(f._GREP_TIME_BUDGET_SECS)
            return read(record_line, query)

        clock.install(monkeypatch, f)
        monkeypatch.setattr(f, "_grep_rg_hit_of", _read)
        payload = await _grep(tmp_path, "needleword")
        assert self._names(payload) == ["a.py", "spec.docx", "0.js"]
        assert payload["truncated"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", [2, -9])
    async def test_an_error_exit_keeps_the_long_row_and_says_short(
        self, tmp_path, monkeypatch, code
    ):
        self._spawn(monkeypatch, tmp_path, ["long.js", "a.py"], returncode=code)
        payload = await _grep(tmp_path, "needleword")
        assert self._names(payload) == ["a.py", "long.js"]
        assert payload["truncated"] is True
