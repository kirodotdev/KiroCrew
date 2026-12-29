from typing import Any, cast

import pytest

from kiro_crew.apps.builtins.workflows import server


class _Runner:
    def __init__(self):
        self.budget = "unset"

    async def run(self, source, *, run_id, now, args, budget_total):
        self.budget = budget_total

        class _R:
            ok, result, error, events = True, None, None, []

        return _R()


@pytest.mark.parametrize("value", [True, False])
def test_bool_budget_total_is_not_a_token_budget(value):
    runner = _Runner()
    server.handle_run({"source": "x = 1", "budget_total": value}, runner=cast(Any, runner))
    assert runner.budget is None


def test_a_budget_past_float_range_is_not_a_token_budget():
    runner = _Runner()
    server.handle_run({"source": "x = 1", "budget_total": 10**400}, runner=cast(Any, runner))
    assert runner.budget is None


def test_a_plain_int_budget_is_kept():
    runner = _Runner()
    server.handle_run({"source": "x = 1", "budget_total": 5000}, runner=cast(Any, runner))
    assert runner.budget == 5000
