"""The red line of the tool concurrency bench (test/perf/tool_concurrency/summary.py)."""

from __future__ import annotations

import importlib.util
from types import ModuleType

import pytest
from source_corpus import repo_root


@pytest.fixture(scope="module")
def summary() -> ModuleType:
    path = repo_root() / "test" / "perf" / "tool_concurrency" / "summary.py"
    spec = importlib.util.spec_from_file_location("tool_concurrency_summary", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rows(tool: str, x1: int, x20: int, *, failures: int = 0, reasons=()) -> list[dict]:
    rows = [
        {"tool": tool, "shape": "per-session", "level": level, "p50_ms": p95, "p95_ms": p95}
        for level, p95 in ((1, x1), (20, x20))
    ]
    rows[-1].update(failures=failures, reasons=list(reasons))
    return rows


def _result(*tools: list[dict]) -> dict:
    # nothing_to_do at 300 ms sets the floor at 900 ms.
    return {"cpus": 4, "rows": _rows("nothing_to_do", 30, 300) + [r for t in tools for r in t]}


def test_a_tool_over_the_line_and_unlisted_turns_the_check_red(summary):
    _, red, take_off = summary.table([_result(_rows("slow_tool", 100, 1000))], set())
    assert red == ["slow_tool"] and take_off == []


def test_a_listed_tool_over_the_line_stays_green(summary):
    _, red, _ = summary.table([_result(_rows("slow_tool", 100, 1000))], {"slow_tool"})
    assert red == []


@pytest.mark.parametrize(
    "x1, x20",
    [(100, 800), (400, 850)],  # under 3x the baseline; then also under 3x its own x1
)
def test_a_listed_tool_under_the_line_is_printed_as_take_it_off(summary, x1, x20):
    text, red, take_off = summary.table([_result(_rows("fixed", x1, x20))], {"fixed"})
    assert red == [] and take_off == ["fixed"]
    assert "Take it off `known_slow.txt`: fixed." in text


def test_a_slow_single_call_does_not_make_a_listed_tool_look_fixed(summary):
    # 2,800 ms is under 3x its own 1,300 ms, but over 3x the baseline's 300 ms.
    text, red, take_off = summary.table([_result(_rows("slow_alone", 1300, 2800))], {"slow_alone"})
    assert red == [] and take_off == []
    assert "Take it off" not in text


def test_take_it_off_needs_every_run_under_the_baseline_line(summary):
    runs = [_result(_rows("fixed", 400, x20)) for x20 in (500, 600, 1000)]
    _, _, take_off = summary.table(runs, {"fixed"})
    assert take_off == []


def test_a_timeout_is_red_even_for_a_listed_tool(summary):
    rows = _rows("slow_tool", 100, 200, failures=1, reasons=["timed out after 60 s"])
    _, red, take_off = summary.table([_result(rows)], {"slow_tool"})
    assert red == ["slow_tool"] and take_off == []


def test_a_recall_that_answered_on_its_second_ask_still_turns_the_check_red(summary):
    # memory_recall asks a timed-out recall once more; every call answered, but three
    # first asks ran out of time, and that is what the line reads.
    recall = _rows("memory_recall", 100, 200)
    recall[-1]["first_try_timeouts"] = 3
    text, red, _ = summary.table([_result(recall)], {"memory_recall"})
    assert red == ["memory_recall"]
    assert "| timeouts | first-try timeouts | refused |" in text
    line = next(line for line in text.splitlines() if line.startswith("| memory_recall |"))
    assert "| 2.0x | 0 | 3 | 0 |" in line


def test_the_line_takes_the_median_of_the_runs(summary):
    runs = [_result(_rows("tool", 100, x20)) for x20 in (950, 400, 500)]
    _, red, _ = summary.table(runs, set())
    assert red == []


def test_no_baseline_is_a_harness_error_and_the_verdict_is_unknown(summary):
    text, red, _ = summary.table([{"rows": _rows("tool", 100, 1000)}], set())
    assert red == ["harness"]
    assert "| unknown |" in text


def test_the_table_counts_keyword_only_searches_and_saves_without_a_vector(summary):
    search, save = _rows("local_knowledge_search", 100, 200), _rows("learn_add", 100, 200)
    search[-1]["keyword_only"] = 7
    save[-1]["no_vector"] = 3
    text, red, _ = summary.table([_result(search, save)], set())
    assert red == []
    assert (
        "| no-vector notices x20 | no-vector estimate (from rows) x20 "
        "| saves without vector x20 |" in text
    )
    assert "| 0 | 0 | 0 | 7 | - | - |" in text
    assert "| 0 | 0 | 0 | - | - | 3 |" in text


def test_the_table_prints_words_only_recalls_and_stays_green(summary):
    recall = _rows("memory_recall", 100, 200)
    # Notices and the estimate each get a cell; the empty recalls get none.
    recall[-1].update(words_only=40, words_only_est=55, recall_empty=9)
    text, red, _ = summary.table([_result(recall)], set())
    assert red == []
    assert "| 0 | 0 | 0 | 40 | 55 | - |" in text


def test_a_target_that_sends_no_notice_shows_its_estimate(summary):
    # An older target: recalls fell back to words, but none said so.
    recall = _rows("memory_recall", 100, 200)
    recall[-1].update(words_only=0, words_only_est=35, recall_empty=2)
    text, red, _ = summary.table([_result(recall)], set())
    assert red == []
    line = next(line for line in text.splitlines() if line.startswith("| memory_recall |"))
    assert line.endswith("| 0 | 0 | 0 | 0 | 35 | - | 0 | no |  |")
    assert "an older target's recalls send no notice" in text
    assert "for recalls there only the estimate counts" in text


def test_a_recall_row_from_an_old_bench_prints_dashes(summary):
    # Bench JSON from before the recall counts: none of the three keys.
    text, _, _ = summary.table([_result(_rows("memory_recall", 100, 200))], set())
    line = next(line for line in text.splitlines() if line.startswith("| memory_recall |"))
    assert line.endswith("| 0 | 0 | 0 | - | - | - | 0 | no |  |")


def test_the_table_prints_the_slowest_first_call_and_never_judges_it(summary):
    # A first call 30 s long, far past the line, in the median of three runs.
    runs = [_result(_rows("search_chat_history", 100, 200)) for _ in range(3)]
    for run, slowest in zip(runs, (30000, 900, 1200), strict=True):
        calls = {"calls": 20, "p50_ms": 800, "max_ms": slowest}
        run["first_calls"] = {"search_chat_history": calls}
    text, red, _ = summary.table(runs, set())
    assert red == []
    assert "| x20 spread | first call | ratio |" in text
    line = next(line for line in text.splitlines() if line.startswith("| search_chat_history |"))
    assert "| 200-200 | 1200 | 2.0x |" in line
    # An older result with no first calls prints a dash.
    text, _, _ = summary.table([_result(_rows("search_chat_history", 100, 200))], set())
    assert "| 200-200 | - | 2.0x |" in text


def test_a_first_call_that_failed_is_marked_and_never_judged(summary):
    # A warm-round call with no answer in 120 s: max_ms is the wait, and it failed.
    runs = [_result(_rows("search_chat_history", 100, 200)) for _ in range(2)]
    for run, failed in zip(runs, (1, 2), strict=True):
        calls = {"calls": 20, "p50_ms": 800, "max_ms": 120000, "failures": failed}
        run["first_calls"] = {"search_chat_history": calls}
    text, red, _ = summary.table(runs, set())
    assert red == []
    assert "| 200-200 | 120000 (3 failed) | 2.0x |" in text


def test_the_repo_list_names_real_bench_tools(summary):
    listed = summary.known_slow()
    assert listed and all(name.isidentifier() for name in listed)
