"""The cron board describes each job's schedule without reloading the locale file per job."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import pytest

cron_descriptor = pytest.importorskip("cron_descriptor")
from cron_descriptor.GetText import GetText  # noqa: E402

from kiro_crew.cron import CronSchedule, format_schedule  # noqa: E402
from kiro_crew.cron_service import schedule  # noqa: E402

_BOARD_EXPRESSIONS = ["0 9 * * 1", "*/5 * * * *", "30 14 * * 1-5", "0 0 1 * *", "15 */2 * * *"]


@pytest.fixture(autouse=True)
def _fresh_memo() -> Iterator[None]:
    memo = getattr(schedule, "_memoized_cron_description", None)
    if memo is not None:
        memo.cache_clear()
    yield
    if memo is not None:
        memo.cache_clear()


def _render_board(expressions: list[str]) -> list[str]:
    return [
        format_schedule(CronSchedule(kind="cron", cron_expr=expr), tz_name="UTC")
        for expr in expressions
    ]


def _uncached_description(expr: str) -> str:
    opts = cron_descriptor.Options()
    opts.use_24hour_time_format = False
    return str(cron_descriptor.get_description(expr, opts))


def test_board_polls_load_the_locale_once_per_distinct_expression() -> None:
    board = _BOARD_EXPRESSIONS * 8
    real_load = GetText.load_locale
    with patch.object(GetText, "load_locale", autospec=True, side_effect=real_load) as load:
        # A host with no system locale tries it and then falls back to en_US.
        _uncached_description(board[0])
        loads_per_description = load.call_count
        load.reset_mock()
        _render_board(board)
        _render_board(board)
    assert loads_per_description >= 1
    assert load.call_count == len(set(board)) * loads_per_description


def test_memoized_text_matches_cron_descriptor_output() -> None:
    first = _render_board(_BOARD_EXPRESSIONS)
    second = _render_board(_BOARD_EXPRESSIONS)
    assert first == second
    for expr in _BOARD_EXPRESSIONS:
        assert schedule._humanize_cron(expr) == _uncached_description(expr)


def test_unparsable_expression_still_renders_as_itself() -> None:
    assert schedule._humanize_cron("not a cron") == "not a cron"
    assert schedule._humanize_cron("not a cron") == "not a cron"


def test_oversized_expressions_render_without_entering_the_memo() -> None:
    parsable = f"{','.join(['0'] * 130)} 9 * * *"
    unparsable = "x" * (schedule._MAX_MEMOIZED_CRON_EXPRESSION_LENGTH + 1)
    expected = [_uncached_description(parsable), unparsable]
    assert expected[0] != parsable

    memo = schedule._memoized_cron_description
    before = memo.cache_info().currsize
    for _ in range(2):
        assert [schedule._humanize_cron(parsable), schedule._humanize_cron(unparsable)] == expected
        assert memo.cache_info().currsize == before
