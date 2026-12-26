"""An unclosed ``[STEERING`` in prose must not swallow the lines after it."""

from __future__ import annotations

from kiro_crew.telegram.renderer_display import _strip_steering


def test_unclosed_marker_word_keeps_later_lines() -> None:
    text = "I saw a [STEERING marker in the log.\nSecond paragraph.\n\nThird."
    assert _strip_steering(text) == text


def test_streaming_partial_marker_on_the_last_line_is_still_hidden() -> None:
    assert _strip_steering("Done so far.\n[STEERING steer-1: shorten the") == "Done so far."


def test_streaming_frame_with_a_multi_line_summary_is_still_hidden() -> None:
    text = "Done.\n[STEERING steer-ab12: switching to the job id\nand re-running"
    assert _strip_steering(text) == "Done."


def test_a_partial_id_without_a_colon_keeps_later_paragraphs() -> None:
    text = "I quoted [STEERING steer-disabled in the log.\n\nSecond paragraph."
    assert _strip_steering(text) == text


def test_many_openers_on_one_long_line_are_stripped_in_linear_time() -> None:
    import time

    text = "intro\n" + "[STEERING x " * 20000 + "\nlater line"
    start = time.perf_counter()
    assert _strip_steering(text) == text
    elapsed = time.perf_counter() - start
    assert elapsed < 5.0  # flake-ok: a quadratic scan takes ~30 s here, the linear one milliseconds


def test_a_bare_word_on_the_last_line_is_cut_and_earlier_lines_stay() -> None:
    assert _strip_steering("Kept line.\nSaw [STEERING x") == "Kept line.\nSaw"
