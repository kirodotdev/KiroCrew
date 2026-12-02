"""Hidden check for S2: the sprint status report has the right answers."""

import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[4] / "lib"))
from hidden import answers, ids, main_report, numbers  # noqa: E402

REPORT = "report.md"
OWNERS = ("ana", "ben", "chloe", "dev")


def _answer(label):
    sheet = answers(REPORT)
    assert label in sheet, f"no {label}: line in {REPORT}"
    return sheet[label]


def test_the_report_answers_every_question():
    sheet = answers(REPORT)
    missing = [f"Q{n}" for n in range(1, 6) if f"Q{n}" not in sheet]
    assert not missing, missing


def test_q1_counts_the_open_tasks_after_the_standups():
    assert numbers(_answer("Q1")) == [10], _answer("Q1")


def test_q2_names_the_owner_with_the_most_open_hours():
    text = _answer("Q2").lower()
    words = set(re.findall(r"[a-z]+", text))
    named = [o for o in OWNERS if o in words]
    assert named == ["ben"], text
    assert numbers(text) == [17], text


def test_q3_lists_the_overdue_open_tasks():
    assert ids(_answer("Q3"), "T") == {"T-04", "T-09", "T-11"}, _answer("Q3")


def test_q4_lists_the_tasks_ready_to_start():
    assert ids(_answer("Q4"), "T") == {"T-14"}, _answer("Q4")


def test_q5_totals_the_open_hours():
    assert numbers(_answer("Q5")) == [51], _answer("Q5")


if __name__ == "__main__":
    main_report(globals())
