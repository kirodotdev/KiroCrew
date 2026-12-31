"""The text checks on an authored script (``kiro_crew.workflows.authoring_text``)."""

from __future__ import annotations

from kiro_crew.workflows.authoring_text import _ends_mid_construct, _strip_fence


def test_a_fence_is_peeled_and_a_triple_backtick_in_the_body_is_kept() -> None:
    fenced = '```python\nasync def workflow(ctx):\n    return "```"\n```'
    assert _strip_fence(fenced) == 'async def workflow(ctx):\n    return "```"\n'


def test_a_script_that_stops_inside_a_bracket_reads_as_cut_off() -> None:
    cut = "async def workflow(ctx):\n    return f(1,"
    assert _ends_mid_construct(cut, ["syntax error: '(' was never closed"])
    assert not _ends_mid_construct("x = 1\n", ["size: too large"])


def test_an_unfenced_script_is_returned_with_one_trailing_newline() -> None:
    assert _strip_fence("  x = 1  \n\n") == "x = 1\n"


def test_a_single_line_fence_drops_only_the_fence_and_its_language() -> None:
    assert _strip_fence("```python x = 1```") == "x = 1\n"
    assert _strip_fence("```py x = 1```") == "x = 1\n"
    assert _strip_fence("``` x = 1```") == "x = 1\n"


def test_a_syntax_error_before_the_last_line_is_not_cut_off() -> None:
    source = "x = = 1\ny = 2\nz = 3\n"
    assert not _ends_mid_construct(source, ["syntax error: invalid syntax"])


def test_a_syntax_error_on_the_last_line_reads_as_cut_off() -> None:
    source = "x = 1\ny = = 2\n"
    assert _ends_mid_construct(source, ["syntax error: invalid syntax"])


def test_a_source_that_parses_is_not_cut_off() -> None:
    assert not _ends_mid_construct("x = 1\n", ["syntax error: stale"])


def test_a_source_the_parser_cannot_take_is_not_cut_off() -> None:
    assert not _ends_mid_construct("x = 1\x00\n", ["syntax error: null byte"])
