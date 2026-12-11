"""``owner_of`` names the run of a row whose run id holds ``:`` or ``~``.

A run id is the spec's file stem plus a suffix, so ``notes~1.md`` and ``a:b.md`` give ids
that held the first ``~`` or ``:`` of the row id; cancelling such a row then named another
run (or none) and left the step executing.
"""

from __future__ import annotations

import pytest

from kiro_crew.taskq.adapters.runner_vocab import OWNER_TASKRUNNER, owner_of


@pytest.mark.parametrize(
    ("row_id", "run_id"),
    [
        ("taskrunner:spec_12", "spec_12"),
        ("taskrunner:spec_12~2", "spec_12"),
        ("taskrunner:spec_12:task3", "spec_12"),
        ("taskrunner:spec_12:task3~2", "spec_12"),
        ("taskrunner:notes~1_12", "notes~1_12"),
        ("taskrunner:notes~1_12:task2~1", "notes~1_12"),
        ("taskrunner:a:b_12", "a:b_12"),
        ("taskrunner:a:b_12:task1", "a:b_12"),
    ],
)
def test_owner_of_keeps_a_run_id_that_holds_a_separator(row_id: str, run_id: str) -> None:
    assert owner_of(row_id) == (OWNER_TASKRUNNER, run_id)


@pytest.mark.parametrize("row_id", ["taskrunner:", "taskrunner:~1", "other:x"])
def test_owner_of_names_no_run_for_an_empty_id(row_id: str) -> None:
    assert owner_of(row_id) is None
