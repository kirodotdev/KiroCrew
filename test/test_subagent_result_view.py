"""Tests for the subagent completion-event summary and spawn_status paged reads.

Covers:
- context_management.summarize_result — the summary + result_path body injected
  into the parent when the completion copy dropped content.
- dashboard.handlers.messaging._spawn_result_view — line-oriented offset/limit/
  grep slicing used by the spawn_status offset/grep params.
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import pytest

import kiro_crew.dashboard.handlers.messaging as messaging
from kiro_crew.context_management import summarize_result
from kiro_crew.dashboard import grep_lines
from kiro_crew.dashboard.handlers.messaging import _apply_result_view, _spawn_result_view


@pytest.fixture
def in_process_grep(monkeypatch):
    """Run the grep filter in-process, so a filtering test starts no child interpreter.

    The real child is exercised once, by the grouped bound test in ``TestGrepBound``.
    """
    monkeypatch.setattr(
        messaging,
        "grep_line_indexes",
        lambda pattern, lines: (
            [i for i, s in enumerate(lines) if re.search(pattern, s, re.IGNORECASE)],
            "",
        ),
    )


class TestSummarizeResult:
    def test_small_result_inlined_whole(self):
        out = summarize_result("short answer", "/tmp/does-not-exist.txt", words=200)
        assert "short answer" in out
        assert "Full transcript:" in out
        assert "/tmp/does-not-exist.txt" in out

    def test_large_result_previews_head_and_tail(self):
        body = " ".join(f"w{i}" for i in range(1000))
        out = summarize_result(body, "/tmp/x.txt", words=20)
        assert "w0" in out  # head preserved
        assert "w999" in out  # tail preserved
        assert "middle truncated" in out
        assert "spawn_status" in out  # steers to on-demand read, not re-run

    def test_size_annotation_when_file_exists(self, tmp_path):
        p = tmp_path / "result.txt"
        p.write_text("x" * 1234, encoding="utf-8")
        out = summarize_result("preview", str(p), words=200)
        assert "1,234 bytes" in out


class TestSpawnResultView:
    @staticmethod
    def _text(n: int) -> str:
        return "\n".join(f"line{i}" for i in range(n))

    def test_offset_limit_slices_lines(self):
        view, meta = _spawn_result_view(self._text(100), offset=10, limit=5, grep="")
        assert view.splitlines() == [f"line{i}" for i in range(10, 15)]
        assert meta["offset"] == 10
        assert meta["returned_lines"] == 5
        assert meta["total_lines"] == 100
        assert meta["has_more"] is True

    def test_limit_zero_returns_to_end(self):
        view, meta = _spawn_result_view(self._text(50), offset=0, limit=0, grep="")
        assert meta["returned_lines"] == 50
        assert meta["has_more"] is False

    def test_grep_filters_matching_lines_case_insensitive(self, in_process_grep):
        text = "alpha\nBETA\ngamma\nbeta again\n"
        view, meta = _spawn_result_view(text, offset=0, limit=0, grep="beta")
        assert view.splitlines() == ["BETA", "beta again"]
        assert meta["matched_lines"] == 2
        assert meta["total_lines"] == 4

    def test_grep_then_offset_limit(self, in_process_grep):
        text = "\n".join("hit" if i % 2 == 0 else "miss" for i in range(10))
        view, meta = _spawn_result_view(text, offset=2, limit=2, grep="hit")
        assert view.splitlines() == ["hit", "hit"]  # 5 hits, skip 2, take 2
        assert meta["matched_lines"] == 5
        assert meta["offset"] == 2
        assert meta["returned_lines"] == 2
        assert meta["has_more"] is True

    def test_bad_grep_regex_returns_error(self):
        view, meta = _spawn_result_view("a\nb", offset=0, limit=0, grep="(")
        assert view == ""
        assert "grep_error" in meta

    def test_offset_past_end_returns_empty(self):
        view, meta = _spawn_result_view(self._text(5), offset=100, limit=10, grep="")
        assert view == ""
        assert meta["returned_lines"] == 0
        assert meta["has_more"] is False


class TestGrepBound:
    """A backtracking grep must not hold the loop."""

    @staticmethod
    async def _read_while_ticking(text: str, grep: str) -> tuple[str, dict, int]:
        request = SimpleNamespace(query={"grep": grep})
        ticks = 0
        reading = True

        async def ticker() -> None:
            nonlocal ticks
            while reading:
                await asyncio.sleep(0.01)  # flake-ok: counts loop turns, not a barrier
                ticks += 1

        task = asyncio.create_task(ticker())
        try:
            # In-test bound: a read the grep child does not end fails here, not at the
            # suite timeout. It only fires while the loop runs, which the fix keeps true.
            view, meta = await asyncio.wait_for(_apply_result_view(request, text), 30)
        finally:
            reading = False
            await asyncio.wait_for(task, 30)
        return view, meta, ticks

    @pytest.mark.xdist_group("spawn_grep_real_child")
    def test_nested_repetition_times_out_and_the_loop_keeps_running(self, monkeypatch):
        monkeypatch.setattr(grep_lines, "GREP_TIMEOUT_SECS", 0.5)  # flake-ok: the bound under test
        # 40 near-miss characters: about 2**40 steps, far past any test timeout in-process.
        text = "ok line\n" + "a" * 40 + "!\nanother"
        view, meta, ticks = asyncio.run(self._read_while_ticking(text, "(a+)+$"))
        assert view == ""
        assert meta["grep_error"] == grep_lines.GREP_TIMEOUT_ERROR
        # About 50 ticks fit in the 0.5 s bound; a GIL-held match allows two or three.
        assert ticks >= 10

    @pytest.mark.parametrize(
        ("outcome", "expected"),
        [
            (SimpleNamespace(returncode=0, stdout=b"[0, 2, 9, -1]"), ([0, 2], "")),
            (SimpleNamespace(returncode=1, stdout=b""), ([], "grep could not run: exit 1")),
            (
                SimpleNamespace(returncode=0, stdout=b"not json"),
                ([], "grep could not run: unreadable result"),
            ),
            (OSError("no interpreter"), ([], "grep could not run: no interpreter")),
        ],
        ids=["indexes-kept-in-range", "child-failed", "unreadable", "no-start"],
    )
    def test_the_child_outcome_maps_to_indexes_or_an_error(self, monkeypatch, outcome, expected):
        def fake_run(*_args, **_kwargs):
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        monkeypatch.setattr(grep_lines.subprocess, "run", fake_run)
        assert grep_lines.grep_line_indexes("x", ["a", "b", "c"]) == expected

    def test_no_lines_starts_no_child(self, monkeypatch):
        monkeypatch.setattr(grep_lines.subprocess, "run", None)
        assert grep_lines.grep_line_indexes("x", []) == ([], "")

    def test_ordinary_grep_through_the_route_view(self, in_process_grep):
        view, meta, _ = asyncio.run(self._read_while_ticking("alpha\nBETA\ngamma", "beta|gam"))
        assert view.splitlines() == ["BETA", "gamma"]
        assert meta["matched_lines"] == 2
        assert "grep_error" not in meta
