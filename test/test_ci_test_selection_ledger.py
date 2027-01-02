"""Contract tests for scripts/ci_test_selection_ledger.py, the test-selection miss ledger.

Every test reads GitHub through one in-memory fake of the two `gh` entry points
the script uses, so nothing here starts a process or touches the network.

Pinned:

* JOIN -- a failing file the verdict would skip is a miss; a failure that went
  green on a rerun, that the watcher's main-red issue names, or that another PR
  shares is kept and reported apart.
* OBSERVE -- only a full-suite run whose every Linux backend shard ended in a pass
  or a fail counts; any other run is recorded as excluded.
* LEDGER -- a second pass adds no row, a rerun supersedes, an unreadable run is
  tried again, a listing longer than one page is read to its end, and a row of
  before tests were selected one by one is read and not counted.
* DATA -- a verdict or ledger line of the wrong shape is refused, every row the
  script writes reads back, and no cell of the summary can carry markup.
* TRUST -- no row of a fork run changes a number of the same-repository runs or
  how one of their failures is classified.
* WINDOWS -- a file failing on Windows and not on Linux in one run is a
  Windows-only failure, a miss outside `windows.run` under `select`; Windows
  trials, labels and the auto-off line are reported apart from Linux.

What makes a failure a miss in a file that runs in part is in
`test_ci_test_selection_ledger_verdict.py`.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from ci_test_selection_ledger_fake import (
    FULL,
    LATER,
    OLD_RUN,
    ROOT,
    SKIP,
    VERDICT,
    WIN_FULL,
    WIN_SELECT,
    FakeGh,
    failed_run,
    install,
    job,
    rows,
    run_main,
    summary,
    win_job,
    win_run,
)

from scripts import ci_test_selection_ledger as ledger

# The script's own binding of the module: the one its calls go through.
gh_runs = ledger.gh_runs


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGh:
    return install(monkeypatch, tmp_path)


# -- JOIN ---------------------------------------------------------------------


def test_a_failing_file_the_verdict_would_skip_is_a_diff_caused_miss(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py", "test/test_gate.py"])
    gh.add(2, 8, [[job(21, 1), job(22, 2)]])

    assert run_main(tmp_path) == 0

    failures = {row["file"]: row for row in rows(tmp_path, "failure")}
    assert failures["test/test_a.py"]["tier"] == "G" and failures["test/test_a.py"]["miss"]
    assert (
        failures["test/test_gate.py"]["tier"] == "A" and not failures["test/test_gate.py"]["miss"]
    )
    assert [row["tiers"] for row in rows(tmp_path, "run")] == [{"A": 1, "B": 1, "G": 2}] * 2
    text = summary(tmp_path)
    assert "Misses caused by the diff: 1." in text and "Misses not caused by it: 0." in text
    # The selected test_gate.py failed in the same run: selection would have left it red.
    assert "In 1 run: 1 stayed red (a selected test failed too), 0 would have gone green." in text
    # Only the line of misses caused by the diff counts runs.
    assert text.count("stayed red") == 1
    assert "| #7 | aaaaaaaaaaaa | 1 | test/test_a.py | G |" in text
    assert "Runs counted: 2 with a `select` verdict; 0 more had a `full` verdict." in text
    assert "Failing files of the counted runs: 2 caused by the diff, 0 not." in text
    assert "Days of data: 0.0." in text


def test_a_failing_file_the_verdict_does_not_name_is_a_miss(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, 7, ["test/test_new.py"])

    assert run_main(tmp_path) == 0

    # A selected run leaves out what its verdict does not name.
    assert [(r["tier"], r["miss"], r["caught"]) for r in rows(tmp_path, "failure")] == [
        (None, True, False)
    ]
    assert "Misses caused by the diff: 1." in summary(tmp_path)


def test_a_rerun_held_red_only_by_a_selected_failure_is_left_to_read_by_hand(
    gh: FakeGh, tmp_path: Path
) -> None:
    # Attempt 1: the selected test_gate.py and the skipped test_a.py fail in shard 2.
    # Attempt 2: only test_a.py fails, so under selection the last attempt goes green.
    gh.add(1, 7, [[job(11, 1), job(12, 2, "failure")], [job(13, 1), job(14, 2, "failure")]])
    gh.logs[12] = ["test/test_gate.py", "test/test_a.py"]
    gh.logs[14] = ["test/test_a.py"]

    assert run_main(tmp_path) == 0

    # A run's rows hold every attempt's failures under its newest attempt, so they
    # cannot say which attempt test_gate.py failed in.
    failures = {row["file"]: row for row in rows(tmp_path, "failure")}
    assert {row["attempt"] for row in failures.values()} == {2}
    assert failures["test/test_a.py"]["miss"] and not failures["test/test_gate.py"]["miss"]
    assert (
        "In 1 run: 0 stayed red (a selected test failed too), 0 would have gone green,"
        " 1 rerun to read by hand (run 1)." in summary(tmp_path)
    )


def test_a_run_and_its_misses_carry_what_the_verdict_says_the_diff_adds(
    gh: FakeGh, tmp_path: Path
) -> None:
    covered = {"added_test": 3, "added_source": 0}
    failed_run(gh, 1, 7, ["test/test_a.py"], verdict={**VERDICT, "covered": covered})
    # A verdict of a diff that was not scored has no such field: it reads as none.
    assert "covered" not in VERDICT
    failed_run(gh, 2, 8, ["test/test_c.py"])
    none = {"added_test": 0, "added_source": 0}
    gh.add(3, 9, [[job(31, 1), job(32, 2)]], verdict={**VERDICT, "covered": none})

    assert run_main(tmp_path) == 0

    by_run = {row["run"]: row["covered"] for row in rows(tmp_path, "run")}
    assert by_run == {1: covered, 2: {}, 3: none}
    assert all(ledger.valid_row(row) for row in rows(tmp_path))
    text = summary(tmp_path)
    assert "(a run counts under each it has): none 2; added_test: 1." in text
    assert "| #7 | aaaaaaaaaaaa | 1 | test/test_a.py | G |  | added_test:3 |" in text
    assert "| #8 | aaaaaaaaaaaa | 2 | test/test_c.py | G |  |  |" in text


@pytest.mark.parametrize(
    "bad", [[], "M", {"": 1}, {"M-1": 1}, {"M" * 21: 1}, {"M": -1}, {"M": True}, {"M": "1"}]
)
def test_a_covered_table_of_another_shape_is_no_verdict_and_no_row(bad: object) -> None:
    parse = ledger.verdicts.parse_verdict
    assert parse(json.dumps({**VERDICT, "covered": bad})) is None
    good = parse(json.dumps({**VERDICT, "covered": {"R": 1, "A": 3}}))
    assert good is not None and good["covered"] == {"A": 3, "R": 1}
    absent = parse(json.dumps(VERDICT))
    assert absent is not None and absent["covered"] == {}
    row = {**SKIP, "kind": "run", "verdict": "select", "tiers": {"A": 1}, "partly": 0}
    del row["reason"]
    assert ledger.valid_row(row) and ledger.valid_row({**row, "covered": {"D": 1}})
    assert not ledger.valid_row({**row, "covered": bad})


def test_a_run_carries_the_verdicts_unknown_files_and_timings_and_the_summary_totals_them(
    gh: FakeGh, tmp_path: Path
) -> None:
    def scored(new: int, held: int, score: float) -> dict[str, Any]:
        unknown = {"new": new, "never_runs": 0, "held": held}
        timings = {"fetch": 0.5, "score": score}
        windows = {**WIN_FULL, "would_run_share": 1.0}
        return {**VERDICT, "unknown": unknown, "timings": timings, "windows": windows}

    failed_run(gh, 1, 7, ["test/test_a.py"], verdict=scored(2, 1, 1.25))
    gh.add(2, 8, [[job(21, 1), job(22, 2)]], verdict=scored(0, 0, 3.0))
    gh.add(3, 9, [[job(31, 1), job(32, 2)]], verdict=scored(5, 4, 0.75))
    # A verdict without either field still makes a row.
    assert "unknown" not in VERDICT and "timings" not in VERDICT
    gh.add(4, 10, [[job(41, 1), job(42, 2)]])
    gh.add(5, 11, [[job(51, 1), job(52, 2)]], verdict=scored(9, 9, 99.0), fork=True)
    failed_run(gh, 6, 12, ["test/test_c.py"], verdict={**scored(9, 0, 99.0), **FULL})

    assert run_main(tmp_path) == 0

    by_run = {row["run"]: (row["unknown"], row["timings"]) for row in rows(tmp_path, "run")}
    assert by_run[1] == ({"held": 1, "never_runs": 0, "new": 2}, {"fetch": 0.5, "score": 1.25})
    assert by_run[6][1] == {"fetch": 0.5, "score": 99.0}
    assert by_run[4] == ({}, {}) and all(ledger.valid_row(row) for row in rows(tmp_path))
    shares = {row["run"]: row["share"] for row in rows(tmp_path, "run")}
    assert shares[1] == {"linux": 0.5, "windows": 1.0} and shares[4] == {"linux": 0.5}
    text = summary(tmp_path)
    # Over the counted runs (same-repository `select` ones): no fork's, no `full` one's.
    assert "| unknown.held | 3 | 5 | 1 | 4 | 4 |" in text
    assert "| timings.fetch | 3 | 1.5 | 0.5 | 0.5 | 0.5 |" in text
    assert "| share.linux | 4 | 2.0 | 0.5 | 0.5 | 0.5 |" in text
    assert "| share.windows | 3 | 3.0 | 1.0 | 1.0 | 1.0 |" in text
    assert "| timings.score | 3 | 5.0 | 1.25 | 3.0 | 3.0 |" in text
    ten = [{"timings": {"score": n}} for n in range(10, 0, -1)]
    assert ledger.measures.rows(ten) == [["timings.score", 10, 55, 5, 9, 10]]


@pytest.mark.parametrize(
    "bad",
    [[], {"": 1}, {"new": -1}, {"new": True}, {"new": "1"}, {"new": float("nan")}, {"new": 10**7}],
)
def test_a_measure_of_another_shape_reads_as_none(bad: object) -> None:
    for field in ledger.measures.FIELDS:
        wrong = {"would_run_share" if field == "share" else field: bad}
        verdict = ledger.verdicts.parse_verdict(json.dumps({**VERDICT, **wrong}))
        assert verdict is not None and verdict[field] == {}
        key = {name: value for name, value in SKIP.items() if name not in ("kind", "reason")}
        row = ledger.run_rows(key, verdict, {}, set())[0]
        assert ledger.valid_row(row) and row[field] == {}
        assert not ledger.valid_row({**row, field: bad})


def test_a_file_failing_on_another_pr_in_the_window_is_shared_and_reported_apart(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    failed_run(gh, 2, 8, ["test/test_a.py"], date="2026-11-19T00:00:00Z")
    # The same PR again, and another PR outside the three-day window: neither shares.
    failed_run(gh, 3, 9, ["test/test_c.py"])
    failed_run(gh, 4, 9, ["test/test_c.py"], date="2026-11-18T06:00:00Z")
    failed_run(gh, 5, 10, ["test/test_c.py"], date="2026-11-25T00:00:00Z")

    assert run_main(tmp_path) == 0

    marked = ledger.classify(ledger.current(rows(tmp_path), None), 3.0)
    assert {(r["run"], r["shared"], r["diff_caused"]) for r in marked} == {
        (1, True, False),
        (2, True, False),
        (3, False, True),
        (4, False, True),
        (5, False, True),
    }
    text = summary(tmp_path)
    assert "Failing files of the counted runs: 3 caused by the diff, 2 not." in text
    assert "Misses caused by the diff: 3." in text and "Misses not caused by it: 2." in text
    assert "| #8 | aaaaaaaaaaaa | 2 | test/test_a.py | G | shared |" in text
    assert "Days of data: 7.0." in text


def test_a_failure_under_a_full_verdict_is_not_counted_but_still_marks_a_file_shared(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    failed_run(gh, 2, 8, ["test/test_a.py"], verdict=FULL)

    assert run_main(tmp_path) == 0

    text = summary(tmp_path)
    assert "Runs counted: 1 with a `select` verdict; 1 more had a `full` verdict." in text
    assert "Failing files of the counted runs: 0 caused by the diff, 1 not." in text


def test_a_shard_that_went_green_on_a_rerun_clears_its_failure_and_a_red_one_does_not(
    gh: FakeGh, tmp_path: Path
) -> None:
    first = [job(11, 1, "failure"), job(12, 2, "failure")]
    second = [job(13, 1, "success"), job(14, 2, "failure")]
    gh.add(1, 7, [first, second])
    gh.logs.update({11: ["test/test_a.py"], 12: ["test/test_c.py"], 14: ["test/test_b.py"]})

    assert run_main(tmp_path) == 0

    green = {row["file"]: row["rerun_green"] for row in rows(tmp_path, "failure")}
    # Shard 2 is still red, on another file: that clears neither of its files.
    assert green == {"test/test_a.py": True, "test/test_b.py": False, "test/test_c.py": False}
    text = summary(tmp_path)
    assert "| #7 | aaaaaaaaaaaa | 1 | test/test_a.py | G | rerun_green |" in text
    assert "Misses caused by the diff: 1." in text
    assert "Failing files of the counted runs: 2 caused by the diff, 1 not." in text


def test_a_rerun_that_lists_only_the_rerun_shard_keeps_the_other_shards_first_result(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.add(1, 7, [[job(11, 1), job(12, 2, "failure")], [job(13, 2)]])
    gh.logs[12] = ["test/test_a.py"]

    assert run_main(tmp_path) == 0

    assert [row["rerun_green"] for row in rows(tmp_path, "failure")] == [True]
    assert rows(tmp_path, "skip") == []


def _watcher_issue(
    number: int, nodeid: str, login: str = "github-actions[bot]", first_run: int = 1
) -> dict[str, Any]:
    watch = gh_runs.watch_module()
    url = "https://github.com/kirodotdev/KiroCrew/actions/runs/5"
    state = {"first_sha": "abc123", "first_run_id": first_run, "first_url": url, "streak": 1}
    state.update({"last_sha": "abc123", "last_run_id": 5, "last_url": url})
    state["failures"] = {nodeid: "assert 1 == 2"}
    return {
        "number": number,
        "state": "open",
        "title": watch.TITLE_PREFIX + "1 test",
        "body": f"text\n{watch.STATE_OPEN}{watch.dump_state(state)}{watch.STATE_CLOSE}\n",
        "user": {"login": login},
        "labels": [{"name": "main-red"}],
    }


def test_main_red_is_what_the_watchers_own_issue_names_and_nothing_a_person_wrote(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py", "test/test_c.py"])
    gh.issues = [
        _watcher_issue(40, "test/test_a.py::test_one"),
        # A person's issue with the label, a well-formed record and the other file's name.
        _watcher_issue(41, "test/test_c.py::test_one", login="someone"),
    ]

    assert run_main(tmp_path) == 0

    red = {row["file"]: row["main_red"] for row in rows(tmp_path, "failure")}
    assert red == {"test/test_a.py": True, "test/test_c.py": False}
    assert "| #7 | aaaaaaaaaaaa | 1 | test/test_a.py | G | main_red |" in summary(tmp_path)
    # Recorded with the row: a pass after the issue closes reports the same thing.
    gh.issues = []
    assert run_main(tmp_path) == 0
    assert "test/test_a.py | G | main_red |" in summary(tmp_path)


def test_main_red_does_not_reach_back_before_main_went_red(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 4, 7, ["test/test_a.py"])
    failed_run(gh, 6, 7, ["test/test_a.py"], date=LATER)
    gh.issues = [_watcher_issue(40, "test/test_a.py::test_one", first_run=5)]

    assert run_main(tmp_path) == 0

    assert {row["run"]: row["main_red"] for row in rows(tmp_path, "failure")} == {4: False, 6: True}


def test_a_pr_that_merged_between_two_passes_is_still_one_pr(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    assert run_main(tmp_path) == 0
    # A merged PR: GitHub lists none on the run of its later push.
    failed_run(gh, 2, None, ["test/test_a.py"], branch="pr-7", date=LATER)

    assert run_main(tmp_path) == 0

    assert [(row["pr"], row["source"]) for row in rows(tmp_path, "failure")] == [
        (7, "1:pr-7"),
        (None, "1:pr-7"),
    ]
    marked = ledger.classify(ledger.current(rows(tmp_path), None), 3.0)
    assert [(row["shared"], row["diff_caused"]) for row in marked] == [(False, True)] * 2
    text = summary(tmp_path)
    assert "Misses caused by the diff: 2." in text and "Misses not caused by it: 0." in text
    assert "| #7 | aaaaaaaaaaaa | 1 |" in text and "| 1:pr-7 | aaaaaaaaaaaa | 2 |" in text


def test_a_run_whose_head_repository_is_gone_is_excluded(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, None, ["test/test_a.py"], branch="topic", fork=True)
    gh.runs[0]["head_repository"] = None

    assert run_main(tmp_path) == 0

    assert [(row["kind"], row["reason"]) for row in rows(tmp_path)] == [("skip", ledger.NO_SOURCE)]
    assert [call for call in gh.calls if "/jobs" in call] == []


def test_the_report_starts_at_the_day_since_names(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    assert run_main(tmp_path) == 0
    assert "Misses caused by the diff: 1." in summary(tmp_path)

    assert run_main(tmp_path, "--limit", "0", "--since", "2026-11-19") == 0

    text = summary(tmp_path)
    assert "Runs counted: 0 with a `select` verdict; 0 more" in text
    assert "Misses caused by the diff: 0." in text


# -- TRUST --------------------------------------------------------------------


def _same_repo_view(tmp_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """The same-repository failures as classified, and the summary less what it says of forks."""
    marked = ledger.classify(ledger.current(rows(tmp_path), None), 3.0)
    own = [row for row in marked if not row["fork"]]
    linux = summary(tmp_path).split("\nMisses on fork runs")[0]
    return own, [line.split("Fork runs")[0] for line in linux.splitlines()]


def test_no_fork_row_changes_a_number_or_a_classification_of_the_same_repository(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    gh.add(2, 8, [[job(21, 1), job(22, 2)]], date=LATER)
    assert run_main(tmp_path) == 0
    before = _same_repo_view(tmp_path)
    assert [row["diff_caused"] for row in before[0]] == [True]
    assert "Misses caused by the diff: 1." in "\n".join(before[1])

    # A fork fails the same file inside the window: it would make PR 7's miss "shared".
    failed_run(gh, 3, None, ["test/test_a.py"], branch="topic", fork=True, date=LATER)
    # A fork's verdict says what its diff adds and how long it took: both are summed up.
    told = {**VERDICT, "covered": {"added_test": 9}, "timings": {"score": 99.0}}
    gh.add(4, None, [[job(41, 1)]], verdict=told, branch="told", fork=True)
    # A fork's verdict does not name its failing file: a miss of its own.
    bare = {**VERDICT, "tiers": {"A": []}, "would_skip": []}
    failed_run(gh, 5, None, ["test/test_c.py"], verdict=bare, branch="bare", fork=True)
    # A fork run a week on: it would stretch the days of data.
    gh.add(6, None, [[job(61, 1)]], branch="late", fork=True, date="2026-11-25T00:00:00Z")

    assert run_main(tmp_path) == 0

    assert _same_repo_view(tmp_path) == before
    assert len(rows(tmp_path, "run")) == 6
    text = summary(tmp_path)
    assert "Fork runs, reported but not counted: 4." in text
    assert "Misses on fork runs, reported and not counted: 2." in text
    assert "| 2:topic | aaaaaaaaaaaa | 3 | test/test_a.py | G | shared |" in text


def test_a_same_repository_failure_is_evidence_against_a_fork_row_only_one_way(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    failed_run(gh, 2, None, ["test/test_a.py"], branch="topic", fork=True, date=LATER)

    assert run_main(tmp_path) == 0

    marked = ledger.classify(ledger.current(rows(tmp_path), None), 3.0)
    assert {row["run"]: row["shared"] for row in marked} == {1: False, 2: True}


# -- OBSERVE ------------------------------------------------------------------


NOT_FULL = "its backend shards do not show a full-suite run"


@pytest.mark.parametrize(
    ("jobs", "logs", "reason"),
    [
        ([job(11, 1, full=False), job(12, 2, full=False)], {}, NOT_FULL),
        ([job(11, 1), job(12, 2, full=False)], {}, NOT_FULL),
        ([job(11, 1, "failure", full=False)], {11: ["test/test_a.py"]}, NOT_FULL),
        (
            [job(11, 1, "failure"), job(12, 2, "failure", full=False)],
            {11: ["test/test_a.py"], 12: ["test/test_b.py"]},
            NOT_FULL,
        ),
        ([job(11, 1), job(12, 2, "cancelled")], {}, "neither passed nor failed"),
        ([job(11, 1), job(12, 2, "skipped", full=False)], {}, "neither passed nor failed"),
        ([job(11, 1), job(12, 2, "failure")], {12: []}, "names no failing test"),
        ([], {}, "no Linux backend shard ran"),
    ],
)
def test_a_run_that_does_not_prove_what_it_ran_is_excluded_and_not_counted(
    gh: FakeGh,
    tmp_path: Path,
    jobs: list[dict[str, Any]],
    logs: dict[int, list[str]],
    reason: str,
) -> None:
    gh.add(1, 7, [jobs])
    gh.logs.update(logs)

    assert run_main(tmp_path) == 0

    assert [reason in row["reason"] for row in rows(tmp_path, "skip")] == [True]
    assert rows(tmp_path, "run") == rows(tmp_path, "windows_run") == []
    assert "Runs counted: 0 with a `select` verdict; 0 more" in summary(tmp_path)
    assert "Runs excluded: 1; " in summary(tmp_path) and reason in summary(tmp_path)


def test_a_run_without_a_green_shard_shows_its_scope_too(gh: FakeGh, tmp_path: Path) -> None:
    gh.add(1, 7, [[job(11, 1, "failure"), job(12, 2, "failure")]])
    gh.logs.update({11: ["test/test_a.py"], 12: ["test/test_b.py"]})

    assert run_main(tmp_path) == 0

    failed = {row["file"] for row in rows(tmp_path, "failure")}
    assert failed == {"test/test_a.py", "test/test_b.py"}


def test_a_rerun_of_fewer_tests_clears_no_failure_of_the_full_suite(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.add(1, 7, [[job(11, 1, "failure"), job(12, 2)], [job(21, 1, full=False)]])
    gh.logs[11] = ["test/test_a.py"]

    assert run_main(tmp_path) == 0

    # Shard 1 is green in the rerun, which may have left the failing test out.
    assert [(row["kind"], row["reason"]) for row in rows(tmp_path)] == [
        ("skip", NOT_FULL),
        ("windows_skip", ledger.verdicts.NO_WINDOWS_BLOCK),
    ]


@pytest.mark.parametrize(
    "lane, name", [("Linux", "Backend Tests"), ("Windows", "Backend Tests (Windows)")]
)
def test_ci_runs_the_full_suite_step_in_the_full_scope_and_before_the_tests(
    lane: str, name: str
) -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    (shards,) = [one for one in yaml.safe_load(ci)["jobs"].values() if one.get("name") == name]
    named = ledger.FULL_SUITE_STEP[lane]
    (shown,) = [one for one in shards["steps"] if str(one.get("name")).startswith(named)]
    (tests,) = [one for one in shards["steps"] if str(one.get("name")).startswith("Run tests (")]
    assert shards["steps"].index(shown) < shards["steps"].index(tests)
    assert shown["if"].strip("${ }") in (
        "steps.scope.outputs.reduced == 'false'",
        "steps.scope.outputs.reduced != 'true'",
    )


# -- LEDGER -------------------------------------------------------------------


def test_a_second_pass_adds_no_row_and_a_later_rerun_supersedes(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    gh.add(2, 8, [[job(21, 1), job(22, 2)]])
    assert run_main(tmp_path) == 0
    first = rows(tmp_path)
    before = len(gh.calls)

    assert run_main(tmp_path) == 0

    assert rows(tmp_path) == first
    # The second pass lists the runs and the issue, and reads no job or log again.
    assert not [call for call in gh.calls[before:] if "/jobs" in call or "logs" in call]

    gh.set_attempts(1, [[job(11, 1), job(12, 2, "failure")], [job(11, 1), job(13, 2)]])
    assert run_main(tmp_path) == 0

    assert rows(tmp_path)[: len(first)] == first
    assert [(r["run"], r["attempt"]) for r in rows(tmp_path, "run")] == [(2, 1), (1, 1), (1, 2)]
    # Run 1 counts once, as its second attempt, which clears the failure of the first.
    text = summary(tmp_path)
    assert "Runs counted: 2 with a `select` verdict; 0 more" in text
    assert "Failing files of the counted runs: 0 caused by the diff, 1 not." in text


def test_an_unreadable_run_records_nothing_and_a_later_pass_reads_it(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.add(1, 7, [[job(11, 1), job(12, 2, "failure")]])
    gh.logs[12] = ["test/test_a.py"]
    gh.unreadable.add(12)
    gh.add(2, 8, [[job(21, 1)]])
    del gh.jobs[(2, 1)]

    assert run_main(tmp_path) == 0
    assert rows(tmp_path) == []

    gh.unreadable.clear()
    gh.jobs[(2, 1)] = [job(21, 1)]
    assert run_main(tmp_path) == 0
    assert sorted(row["run"] for row in rows(tmp_path, "run")) == [1, 2]


def test_passes_read_past_the_first_page_until_every_run_is_recorded(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.page_size = 2
    for run_id in range(1, 6):
        gh.add(run_id, run_id, [[job(run_id * 10, 1)]])

    assert run_main(tmp_path, "--limit", "2") == 0
    assert [row["run"] for row in rows(tmp_path, "run")] == [5, 4]
    assert run_main(tmp_path, "--limit", "2") == 0
    assert run_main(tmp_path, "--limit", "2") == 0

    assert [row["run"] for row in rows(tmp_path, "run")] == [5, 4, 3, 2, 1]


def test_a_run_listed_on_two_pages_is_recorded_once(gh: FakeGh, tmp_path: Path) -> None:
    gh.page_size, gh.overlap = 2, 1
    for run_id in range(1, 5):
        gh.add(run_id, run_id, [[job(run_id * 10, 1)]])

    assert run_main(tmp_path) == 0

    assert [row["run"] for row in rows(tmp_path, "run")] == [4, 3, 2, 1]
    assert len([call for call in gh.calls if "/attempts/1/jobs?per_page=100&page=1" in call]) == 4


def test_since_narrows_the_listing(gh: FakeGh, tmp_path: Path) -> None:
    assert run_main(tmp_path, "--since", "2026-11-18") == 0
    listing = [c for c in gh.calls if "/runs?" in c][0]
    assert "&page=1&created=2026-11-18T00:00:00Z.." in listing and listing.endswith("Z")
    with pytest.raises(SystemExit):
        run_main(tmp_path, "--since", "2026-11-18&per_page=1")


def test_a_fork_run_is_keyed_on_its_head_repository_and_branch(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, None, ["test/test_a.py"], branch="topic", fork=True)
    failed_run(gh, 2, None, ["test/test_a.py"], branch="topic", fork=True, date=LATER)

    assert run_main(tmp_path) == 0

    # Two pushes of one fork PR are one PR: its failure is not shared with itself.
    assert {row["source"] for row in rows(tmp_path, "failure")} == {"2:topic"}
    marked = ledger.classify(ledger.current(rows(tmp_path), None), 3.0)
    assert [(row["shared"], row["diff_caused"]) for row in marked] == [(False, True)] * 2
    text = summary(tmp_path)
    assert "Fork runs, reported but not counted: 2." in text
    assert "Misses on fork runs, reported and not counted: 2." in text
    assert "Misses caused by the diff: 0." in text
    assert "Failing files of the counted runs: 0 caused by the diff, 0 not." in text


# -- verdict artifacts ----------------------------------------------------------


def test_the_verdict_is_read_from_the_runs_artifact(gh: FakeGh, tmp_path: Path) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"], verdict=None)
    gh.artifacts[1] = [json.dumps(VERDICT)]
    gh.add(2, 8, [[job(21, 1)]], verdict=None)
    gh.add(3, 9, [[job(31, 1)]], verdict=None)
    gh.artifacts[3] = [json.dumps(VERDICT), json.dumps(VERDICT)]

    assert run_main(tmp_path, offline=False) == 0

    assert [(r["run"], r["miss"]) for r in rows(tmp_path, "failure")] == [(1, True)]
    reasons = {row["run"]: row["reason"] for row in rows(tmp_path, "skip")}
    # Run 2 uploaded none; run 3's artifact holds two JSON files, so neither is the verdict.
    assert reasons == {2: ledger.NO_VERDICT, 3: ledger.BAD_VERDICT}
    assert not [call for call in gh.calls if "/runs/2/attempts" in call or "/runs/3/att" in call]


def test_a_run_not_scored_offline_costs_no_call_and_leaves_no_row(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.add(1, 7, [[job(11, 1)]], verdict=None)

    assert run_main(tmp_path) == 0

    assert rows(tmp_path) == []
    assert [call for call in gh.calls if "/runs/1/" in call] == []


# -- DATA ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"schema": 2},
        {"verdict": "skip"},
        {"tiers": ["test/test_a.py"]},
        {"tiers": {"G": "test/test_a.py"}},
        {"tiers": {"G | [x](http://example.invalid)": []}},
        {"tiers": {"G": ["test/test_a.py | <img src=x>"]}},
        {"would_skip": None},
        {"would_skip": [7]},
        # As a verdict of before tests were selected one by one is, which has no `partly`.
        {"partly": None},
        {"partly": ["../x"]},
    ],
)
def test_a_verdict_of_the_wrong_shape_is_refused(change: dict[str, Any]) -> None:
    assert ledger.verdicts.parse_verdict(json.dumps(VERDICT)) is not None
    assert ledger.verdicts.parse_verdict(json.dumps({**VERDICT, **change})) is None


@pytest.mark.parametrize(
    "text",
    ["", "not json", "[1, 2]", "[" * 100_000],
    ids=["empty", "not-json", "a-list", "deeply-nested"],
)
def test_text_that_is_not_a_verdict_object_is_refused(text: str) -> None:
    assert ledger.verdicts.parse_verdict(text) is None


def test_an_oversized_or_invalid_verdict_excludes_the_run_before_any_job_is_read(
    gh: FakeGh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gh.add(1, 7, [[job(11, 1)]])
    gh.add(2, 8, [[job(21, 1)]], verdict={**VERDICT, "schema": 2})
    monkeypatch.setattr(ledger, "MAX_VERDICT_BYTES", len(json.dumps(VERDICT)) - 1)

    assert run_main(tmp_path) == 0

    assert [row["reason"] for row in rows(tmp_path)] == [ledger.BAD_VERDICT] * 2
    assert [call for call in gh.calls if "/jobs" in call] == []


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[]",
        '{"kind": "run"}',
        json.dumps({**SKIP, "head": "x"}),
        json.dumps({**SKIP, "date": "soon"}),
        json.dumps({**SKIP, "fork": "no"}),
        # A row keyed on `pr` alone, with no `source`: nothing it could be joined on.
        json.dumps({**OLD_RUN, "verdict": "select", "tiers": {}}),
    ],
)
def test_a_ledger_line_of_the_wrong_shape_stops_the_pass_before_it_appends(
    gh: FakeGh, tmp_path: Path, line: str
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])
    (tmp_path / "ledger.jsonl").write_text(line + "\n", encoding="utf-8")

    assert run_main(tmp_path) == ledger.EXIT_NOT_RECORDED == 2

    assert (tmp_path / "ledger.jsonl").read_text(encoding="utf-8") == line + "\n"
    assert not (tmp_path / "summary.md").exists()


def test_a_count_or_a_mark_of_another_shape_is_no_row(gh: FakeGh, tmp_path: Path) -> None:
    win_run(gh, 1, 7, ["test/test_win.py"], ("test/test_a.py",))
    assert run_main(tmp_path) == 0
    written = rows(tmp_path)
    assert [r["kind"] for r in written] == ["run", "failure", "windows_run", "windows_failure"]
    bad: dict[str, tuple[object, ...]] = {
        "partly": (-1, 1.5, True, "1", None),
        "caught": (0, "no", None),
    }
    for row in written:
        (field,) = bad.keys() & row.keys()
        for value in bad[field]:
            assert not ledger.valid_row({**row, field: value}), (row["kind"], field, value)


OLD_ROWS: list[dict[str, Any]] = [
    {"kind": "run", "verdict": "select", "tiers": {"A": 9, "C": 1, "G": 90}, "covered": {"M": 1}},
    {"kind": "failure", "file": "test/test_a.py", "tier": "G"},
    # A verdict could name its trial then. No row says so now.
    {"kind": "windows_run", "os": "windows", "verdict": "select", "trial": "label", "files": 9},
    {
        "kind": "windows_failure",
        "os": "windows",
        "file": "test/test_win.py",
        "in_run": False,
        "label": "unclear",
    },
]


def test_rows_of_before_tests_were_selected_one_by_one_are_evidence_and_not_counted(
    gh: FakeGh, tmp_path: Path
) -> None:
    key = {name: value for name, value in SKIP.items() if name not in ("kind", "reason")}
    said = {"miss": True, "rerun_green": False, "main_red": False}
    old = [{**key, **row, **(said if "file" in row else {})} for row in OLD_ROWS]
    assert all(ledger.valid_row(row) for row in old)
    text = "".join(json.dumps(row) + "\n" for row in old)
    (tmp_path / "ledger.jsonl").write_text(text, encoding="utf-8")
    # An hour later another branch fails the same two files.
    win_run(gh, 2, 8, ["test/test_win.py"], ("test/test_a.py",), date=LATER)

    assert run_main(tmp_path) == 0

    assert rows(tmp_path)[: len(old)] == old
    held = ledger.current(rows(tmp_path), None)
    marked = [*ledger.classify(held, 3.0), *ledger.classify_windows(held, 3.0)]
    assert [(row["run"], row["file"], row["shared"]) for row in marked] == [
        (2, "test/test_a.py", True),
        (2, "test/test_win.py", True),
    ]
    text = summary(tmp_path)
    assert "Runs counted: 1 with a `select` verdict; 0 more had a `full` verdict." in text
    assert "Runs from before tests were selected one by one, not counted: 1." in text
    assert "Windows trials: 1; shadow: 1; push: 0." in text


LONG = "test/" + "a" * 250 + ".py"
HOSTILE_RUNS: dict[str, dict[str, Any]] = {
    "a-plain-run": {},
    "branch-with-slashes": {"head_branch": "feature/a/b"},
    "branch-not-ascii": {"head_branch": "ветка-枝-\U0001f33f"},
    "branch-255-characters": {"head_branch": "b" * 255},
    "branch-with-a-lone-surrogate": {"head_branch": "x\ud800y"},
    "branch-with-markup-and-newlines": {"head_branch": '"|`\n\r\t\x00 --> </td>'},
    "no-branch": {"head_branch": None},
    "no-head-repository": {"head_repository": None},
    "head-repository-id-is-text": {"head_repository": {"id": "1"}},
    "head-repository-id-is-a-float": {"head_repository": {"id": float("nan")}},
    "no-base-repository": {"repository": None},
    "pull-request-number-is-text": {"pull_requests": [{"number": "7"}]},
    "pull-requests-is-not-a-list": {"pull_requests": {"number": 7}},
    "attempt-is-text": {"run_attempt": "1"},
    "attempt-is-zero": {"run_attempt": 0},
    "attempt-is-missing": {"run_attempt": None},
    "run-id-is-text": {"id": "1"},
    "run-id-is-a-float": {"id": 1.5},
    "head-sha-is-short": {"head_sha": "abc"},
    "head-sha-is-missing": {"head_sha": None},
    "date-has-fractions": {"created_at": "2026-11-18T00:00:00.123Z"},
    "date-has-an-offset": {"created_at": "2026-11-18T00:00:00+00:00"},
    "date-is-not-a-day": {"created_at": "2026-13-41T00:00:00Z"},
    "date-is-missing": {"created_at": None},
}
HOSTILE_LOGS = {
    "a-plain-failure": ["test/test_a.py"],
    "a-path-the-parser-cuts-short": [LONG],
    "a-cut-path-beside-a-real-one": ["test/test_a.py", LONG],
    "a-path-that-climbs": ["../../etc/x.py"],
}


@pytest.mark.parametrize("change", list(HOSTILE_RUNS.values()), ids=list(HOSTILE_RUNS))
@pytest.mark.parametrize("failing", list(HOSTILE_LOGS.values()), ids=list(HOSTILE_LOGS))
def test_every_row_the_writer_emits_reads_back(
    gh: FakeGh, tmp_path: Path, change: dict[str, Any], failing: list[str]
) -> None:
    failed_run(gh, 1, 7, failing)
    gh.runs[0].update(change)
    gh.add(2, 8, [[job(21, 1)]])

    assert run_main(tmp_path) == 0

    # Whatever GitHub or a log said, the ledger written is one the next pass accepts.
    written = ledger.read_ledger(tmp_path / "ledger.jsonl")
    assert all(ledger.valid_row(row) for row in written)
    assert written == rows(tmp_path) and 2 in {row["run"] for row in written}
    assert run_main(tmp_path) == 0
    assert ledger.read_ledger(tmp_path / "ledger.jsonl") == written


def test_a_failing_path_the_log_parser_cut_short_excludes_the_run(
    gh: FakeGh, tmp_path: Path
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py", LONG])

    assert run_main(tmp_path) == 0

    assert [(row["kind"], row["reason"]) for row in rows(tmp_path)] == [("skip", ledger.BAD_ROW)]
    assert "Runs excluded: 1; its rows would not read back from the ledger: 1." in summary(tmp_path)
    assert run_main(tmp_path) == 0


def test_the_ledger_is_replaced_whole_and_an_unfinished_last_line_is_closed(
    gh: FakeGh, tmp_path: Path
) -> None:
    path = tmp_path / "ledger.jsonl"
    path.write_text(json.dumps(SKIP), encoding="utf-8")
    gh.add(2, 8, [[job(21, 1)]])

    assert run_main(tmp_path, "--no-windows") == 0

    assert [row["run"] for row in ledger.read_ledger(path)] == [1, 2]
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("ledger")) == [
        "ledger.jsonl"
    ]
    ledger.append_rows(path, [])
    assert [row["run"] for row in ledger.read_ledger(path)] == [1, 2]
    with pytest.raises(ValueError):
        ledger.append_rows(path, [{**SKIP, "run": float("inf")}])
    assert [row["run"] for row in ledger.read_ledger(path)] == [1, 2]


def test_an_unreadable_main_red_issue_records_nothing(
    gh: FakeGh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed_run(gh, 1, 7, ["test/test_a.py"])

    def no_issues(args: list[str], root: Path) -> Any:
        if "/issues?" in args[1]:
            raise subprocess.CalledProcessError(1, args)
        return gh.gh_json(args, root)

    monkeypatch.setattr(gh_runs, "_gh_json", no_issues)
    assert run_main(tmp_path) == ledger.EXIT_NOT_RECORDED == 2
    assert rows(tmp_path) == []


def test_no_summary_cell_can_carry_markup(gh: FakeGh, tmp_path: Path) -> None:
    assert ledger.cell("a|b`c<d>\n[e](f)@g") == "a?b?c?d???e??f??g"
    failed_run(gh, 1, None, ["test/test_a.py"], branch="x|`<b>@team\n| y")

    assert run_main(tmp_path) == 0

    line = next(text for text in summary(tmp_path).splitlines() if "test/test_a.py" in text)
    assert line == "| 1:x???b??team?? y | aaaaaaaaaaaa | 1 | test/test_a.py | G |  |  |"


# -- WINDOWS ------------------------------------------------------------------


def test_a_windows_only_failure_outside_windows_run_is_a_windows_miss_and_inside_it_is_not(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.messages.update({"test/test_win.py": "OSError: [WinError 32] in use"})
    gh.messages["test/test_in.py"] = "Failed: Timeout >120.0s"
    failing = ["test/test_win.py", "test/test_in.py", "test/test_gate.py"]
    win_run(gh, 1, 7, failing, ("test/test_gate.py",))

    assert run_main(tmp_path) == 0

    found = {row["file"]: row for row in rows(tmp_path, "windows_failure")}
    # test_gate.py failed on Linux in the same run: it is not Windows-only.
    assert sorted(found) == ["test/test_in.py", "test/test_win.py"]
    assert found["test/test_win.py"]["miss"] and not found["test/test_win.py"]["in_run"]
    assert found["test/test_in.py"]["in_run"] and not found["test/test_in.py"]["miss"]
    assert [found[f]["label"] for f in sorted(found)] == ["timing", "os"]
    assert [r["trial"] for r in rows(tmp_path, "windows_run")] == ["shadow"]
    assert all(r["os"] == "windows" for r in rows(tmp_path) if r["kind"].startswith("windows_"))
    text = summary(tmp_path)
    assert "Windows misses caused by the diff: 1; on fork runs, not counted: 0." in text
    assert "| #7 | aaaaaaaaaaaa | 1 | test/test_win.py | os |  |  |" in text
    assert "Windows-only failures: 2; os: 1; timing: 1; unclear: 0; poisoned_shard: 0." in text
    # The Linux numbers hold the Linux failure alone.
    assert "Failing files of the counted runs: 1 caused by the diff, 0 not." in text
    assert "Misses caused by the diff: 0." in text


def test_a_windows_failure_on_another_branch_or_on_linux_elsewhere_is_not_diff_caused(
    gh: FakeGh, tmp_path: Path
) -> None:
    win_run(gh, 1, 7, ["test/test_win.py", "test/test_b.py"])
    win_run(gh, 2, 8, ["test/test_win.py"], date=LATER)
    failed_run(gh, 3, 9, ["test/test_b.py"], date=LATER)

    assert run_main(tmp_path) == 0

    marked = ledger.classify_windows(ledger.current(rows(tmp_path), None), 3.0)
    assert {(r["run"], r["file"], r["shared"], r["diff_caused"]) for r in marked} == {
        (1, "test/test_win.py", True, False),
        (1, "test/test_b.py", True, False),
        (2, "test/test_win.py", True, False),
    }
    assert "Windows misses not caused by it: 3;" in summary(tmp_path)


def test_a_run_with_a_windows_shard_short_of_the_full_suite_is_excluded(
    gh: FakeGh, tmp_path: Path
) -> None:
    win_run(gh, 1, 7, ["test/test_win.py"], full=False)
    gh.add(2, 8, [[job(21, 1)]], verdict=VERDICT)

    assert run_main(tmp_path) == 0

    assert rows(tmp_path, "windows_run") == rows(tmp_path, "windows_failure") == []
    assert sorted(r["reason"] for r in rows(tmp_path, "windows_skip")) == [
        NOT_FULL,
        ledger.verdicts.NO_WINDOWS_BLOCK,
    ]
    # The Linux trial of run 1 stands: only its Windows half is excluded.
    assert len(rows(tmp_path, "run")) == 2


def test_a_full_windows_run_beside_selected_linux_shards_is_still_a_windows_trial(
    gh: FakeGh, tmp_path: Path
) -> None:
    jobs = [job(11, 1, "failure", full=False), job(12, 2, full=False)]
    jobs += [win_job(13, 1), win_job(14, 2, "failure")]
    gh.logs.update({11: ["test/test_gate.py"], 14: ["test/test_win.py", "test/test_gate.py"]})
    gh.add(1, 7, [jobs], verdict=WIN_SELECT)

    assert run_main(tmp_path) == 0

    # The Linux half is excluded; the Windows half is a trial, net of what Linux failed.
    assert [r["reason"] for r in rows(tmp_path, "skip")] == [NOT_FULL]
    assert [r["trial"] for r in rows(tmp_path, "windows_run")] == ["shadow"]
    assert [(r["file"], r["miss"]) for r in rows(tmp_path, "windows_failure")] == [
        ("test/test_win.py", True)
    ]
    assert "Windows misses caused by the diff: 1;" in summary(tmp_path)


@pytest.mark.parametrize(
    "message, label",
    [
        ("OSError: [WinError 5] Access is denied", "os"),
        ("PermissionError: [Errno 13] denied", "os"),
        ("assert 'C:\\\\Users\\\\x' == '/tmp/x'", "os"),
        ("assert 'a\\\\b\\\\c.py' == 'a/b/c.py'", "os"),
        ("assert 'x\\r\\n' == 'x\\n'", "os"),
        ("AttributeError: module 'os' has no attribute 'getuid'", "os"),
        ("FileNotFoundError: npm.CMD", "os"),
        ("Failed: Timeout >120.0s", "timing"),
        ("AssertionError: async_wait_until(done) still false after 5.00s", "timing"),
        ("[gw3] node down: Not properly terminated", "timing"),
        ("assert 1 == 2", "unclear"),
    ],
)
def test_each_windows_label_is_read_from_the_failure_message(message: str, label: str) -> None:
    assert ledger.windows_label([message]) == label


def test_a_failed_push_to_main_is_a_trial_without_a_verdict_and_can_show_no_miss(
    gh: FakeGh, tmp_path: Path
) -> None:
    win_run(gh, 1, 7, [], verdict={**VERDICT, "windows": WIN_FULL})
    pushes = ((3, "main", "failure"), (4, "release/1.2", "failure"), (5, "main", "success"))
    for run_id, branch, conclusion in pushes:
        push = win_run(gh, run_id, None, ["test/test_win.py"], verdict=None, branch=branch)
        push.update(event="push", conclusion=conclusion)

    assert run_main(tmp_path) == 0

    # Of the pushes only the failed one on `main` is read: a push can never show a
    # miss, and a failed one says which files failed elsewhere than on a pull request.
    trials = {r["run"]: r["trial"] for r in rows(tmp_path, "windows_run")}
    assert trials == {1: "shadow", 3: "push"}
    assert not [call for call in gh.calls if "/runs/4/" in call or "/runs/5/" in call]
    # A push writes Windows rows only, and selects nothing it could miss.
    assert [r["run"] for r in rows(tmp_path, "run")] == [1]
    assert [r["miss"] for r in rows(tmp_path, "windows_failure")] == [False]
    text = summary(tmp_path)
    assert "Windows trials: 2; shadow: 1; push: 1." in text
    # Neither ran under a `select` Windows verdict.
    assert "Windows trials that can show a miss (a `select` Windows verdict): 0." in text


@pytest.mark.parametrize("conclusion", ledger._NOT_RUN)
def test_a_run_that_never_ran_its_jobs_is_excluded_from_the_listing_alone(
    gh: FakeGh, tmp_path: Path, conclusion: str
) -> None:
    gh.add(1, 7, [[job(11, 1)]])["conclusion"] = conclusion

    assert run_main(tmp_path) == 0
    first = rows(tmp_path)

    reason = ledger.RUN_CANCELLED if conclusion == "cancelled" else ledger.NEVER_RAN
    assert [(r["kind"], r["reason"]) for r in first] == [("skip", reason)]
    # Not one job, log, annotation or artifact of it is read, and no later pass asks again.
    assert not [call for call in gh.calls if "/runs/1/" in call or "check-runs" in call]
    assert run_main(tmp_path) == 0
    assert rows(tmp_path) == first
    assert not [call for call in gh.calls if "/runs/1/" in call or "check-runs" in call]


def test_without_windows_no_windows_job_or_push_run_is_read(gh: FakeGh, tmp_path: Path) -> None:
    win_run(gh, 1, 7, ["test/test_win.py"])
    win_run(gh, 2, None, [], verdict=None, branch="main")["event"] = "push"

    assert run_main(tmp_path, "--no-windows") == 0

    assert [r["kind"] for r in rows(tmp_path)] == ["run"]
    assert "## Windows" not in summary(tmp_path)
    assert not [call for call in gh.calls if "/runs/2/" in call or "event=push" in call]


def test_a_linux_only_ledger_gains_its_windows_half_once_and_keeps_its_linux_rows(
    gh: FakeGh, tmp_path: Path
) -> None:
    win_run(gh, 1, 7, ["test/test_win.py"])
    gh.add(2, 8, [[job(21, 1)]], verdict={"schema": 2})
    assert run_main(tmp_path, "--no-windows") == 0
    linux = rows(tmp_path)
    assert [(r["run"], r["kind"]) for r in linux] == [(2, "skip"), (1, "run")]

    assert run_main(tmp_path) == 0

    # Run 1 gains its Windows rows; run 2's verdict was refused, so it has no Windows half.
    assert rows(tmp_path)[: len(linux)] == linux
    added = rows(tmp_path)[len(linux) :]
    assert [(r["run"], r["kind"]) for r in added] == [(1, "windows_run"), (1, "windows_failure")]
    before = len(gh.calls)
    assert run_main(tmp_path) == 0
    assert len(rows(tmp_path)) == len(linux) + 2
    assert not [call for call in gh.calls[before:] if "/jobs" in call or "logs" in call]


def test_unreadable_windows_annotations_keep_the_linux_rows_and_leave_windows_for_later(
    gh: FakeGh, tmp_path: Path
) -> None:
    win_run(gh, 1, 7, ["test/test_win.py"], ("test/test_a.py",))
    gh.unreadable.add(13)

    assert run_main(tmp_path) == 0
    linux = rows(tmp_path)
    assert [r["kind"] for r in linux] == ["run", "failure"]

    gh.unreadable.clear()
    assert run_main(tmp_path) == 0

    assert rows(tmp_path)[: len(linux)] == linux
    added = rows(tmp_path)[len(linux) :]
    assert [r["kind"] for r in added] == ["windows_run", "windows_failure"]


def test_a_linux_rerun_keeps_the_windows_rows_its_unread_windows_half_left() -> None:
    def row(kind: str, attempt: int) -> dict[str, object]:
        return {"kind": kind, "run": 1, "attempt": attempt, "date": "2026-11-20T00:00:00Z"}

    held = [row("run", 1), row("windows_run", 1), row("windows_failure", 1), row("run", 2)]

    assert ledger.current(held, None) == held[1:]
    assert ledger.current([*held, row("windows_run", 2)], None) == [held[3], row("windows_run", 2)]


def test_a_pr_backlog_past_the_limit_still_reads_the_newer_push_runs(
    gh: FakeGh, tmp_path: Path
) -> None:
    for run_id in range(1, 5):
        gh.add(run_id, run_id, [[job(run_id * 10, 1)]], date=f"2026-11-1{run_id}T00:00:00Z")
    push = win_run(gh, 9, None, [], verdict=None, branch="main", date="2026-11-13T12:00:00Z")
    push.update(event="push", conclusion="failure")

    assert run_main(tmp_path, "--limit", "2") == 0

    # Newest first across both events: PR run 4, then the push, which is newer than PR run 3.
    assert [r["run"] for r in rows(tmp_path) if r["kind"] in ("run", "windows_run")] == [4, 9]


@pytest.mark.parametrize(
    "block",
    [
        "select",
        {"verdict": "skip", "run": [], "partly": []},
        {"verdict": "select", "run": []},
        {"verdict": "select", "run": ["../x"], "partly": []},
        {"verdict": "select", "run": [], "partly": ["../x"]},
        {"verdict": "full"},
    ],
)
def test_a_windows_block_of_the_wrong_shape_excludes_the_windows_half_alone(
    block: object, gh: FakeGh, tmp_path: Path
) -> None:
    win_run(
        gh, 1, 7, ["test/test_win.py"], ("test/test_a.py",), verdict={**VERDICT, "windows": block}
    )

    assert run_main(tmp_path) == 0

    # The Linux observation stands, with its miss; no Windows trial or failure is recorded.
    assert [r["kind"] for r in rows(tmp_path)] == ["run", "failure", "windows_skip"]
    assert [r["miss"] for r in rows(tmp_path, "failure")] == [True]
    assert [r["reason"] for r in rows(tmp_path, "windows_skip")] == [
        ledger.verdicts.BAD_WINDOWS_BLOCK
    ]


NOW = datetime(2026, 11, 20, tzinfo=timezone.utc)


def _at(days_ago: float, **row: Any) -> dict[str, Any]:
    stamp = (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"fork": False, "date": stamp, **row}


@pytest.mark.parametrize(
    "trials, full, ago, ok",
    [
        (20, 0, [], True),
        (20, 0, [1, 2], False),
        (20, 0, [15, 0], True),
        (19, 0, [], False),
        # Trials under a `full` verdict cannot show a miss: they do not make up the minimum.
        (19, 30, [], False),
        (20, 30, [], True),
    ],
)
def test_windows_selection_turns_off_on_the_bar_or_too_few_trials(
    trials: int, full: int, ago: list[float], ok: bool
) -> None:
    held = [_at(1, kind="windows_run", verdict="select", partly=0) for _ in range(trials)]
    held += [_at(1, kind="windows_run", verdict="full", partly=0) for _ in range(full)]
    held += [_at(15, kind="windows_run", verdict="select", partly=0)]
    # A trial of before tests were selected one by one says nothing of the selection now.
    held += [_at(1, kind="windows_run", verdict="select")]
    misses = [_at(days, miss=True, diff_caused=True) for days in ago]
    misses += [_at(0, miss=True, diff_caused=False), _at(0, miss=True, diff_caused=True, fork=True)]

    status = ledger.windows_status(held, misses, NOW)

    assert status == {
        "windows_selection_ok": ok,
        "window_days": 14,
        "diff_caused_windows_misses": len([d for d in ago if d <= 14]),
        "trials": trials + full,
        "trials_that_can_miss": trials,
        "bar": 2,
    }


def test_the_status_line_is_in_the_summary_and_its_own_file(gh: FakeGh, tmp_path: Path) -> None:
    win_run(gh, 1, 7, [])

    assert run_main(tmp_path, "--windows-status-out", str(tmp_path / "status.json")) == 0

    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["windows_selection_ok"] is False and status["bar"] == 2
    assert summary(tmp_path).rstrip().splitlines()[-1] == json.dumps(status, sort_keys=True)
