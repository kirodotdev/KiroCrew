"""Contract tests for which failures of a partly run file the miss ledger calls a miss.

`scripts/ci_test_selection_ledger_verdict.py`, through `ci_test_selection_ledger.py` and
the in-memory GitHub of `ci_test_selection_ledger_fake.py`. Pinned:

* MISS -- a failing test of a file that runs in part is a miss when the parts leave it
  out, by its id or by its name without `[case]`, as `scripts/ci_file_shards.py` leaves
  it out of a run. One that runs is none, and one file can hold both.
* WINDOWS -- a Windows-only failure is judged by the `windows` block and Windows's parts.
* READS -- a run's parts are downloaded only when a file that runs in part failed, and
  once for both systems.
* UNREAD -- parts `gh` cannot read now leave the run for a later pass; parts that will
  never answer exclude it with the reason. Neither is recorded as a run without a miss.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ci_test_selection_ledger_fake import (
    PARTS,
    VERDICT,
    FakeGh,
    failed_run,
    install,
    rows,
    run_main,
    summary,
    win_run,
)

from scripts import ci_file_shards
from scripts import ci_test_selection_ledger as ledger

verdicts = ledger.verdicts

FILE = "test/test_b.py"  # of tier B: a selected run runs it
LEFT, RUNS = f"{FILE}::test_left", f"{FILE}::test_runs"
PARTLY = {**VERDICT, "partly": [FILE]}
WIN_FILE = "test/test_in.py"
WIN_PARTLY = {
    **PARTLY,
    "windows": {"verdict": "select", "run": [FILE, WIN_FILE], "partly": [FILE, WIN_FILE]},
}


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGh:
    return install(monkeypatch, tmp_path)


def _skip(**systems: list[str]) -> dict[str, Any]:
    """Parts that leave the same tests out of `FILE` and `WIN_FILE`, for each system."""
    return {
        system: {file: {"share": 0.5, "skip": tests} for file in (FILE, WIN_FILE)}
        for system, tests in systems.items()
    }


def _downloads(gh: FakeGh, start: int = 0) -> list[int]:
    """The artifacts downloaded from call `start` on."""
    return [int(call.split("/")[-2]) for call in gh.calls[start:] if call.endswith("/zip")]


# -- MISS ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "failing, miss, caught",
    [([LEFT], True, False), ([RUNS], False, True), ([LEFT, RUNS], True, True)],
    ids=["left out", "runs", "both"],
)
def test_a_failure_in_a_partly_run_file_is_a_miss_when_its_test_is_left_out(
    gh: FakeGh, tmp_path: Path, failing: list[str], miss: bool, caught: bool
) -> None:
    failed_run(gh, 1, 7, failing, verdict=PARTLY, parts=_skip(linux=["test_left"]))

    assert run_main(tmp_path) == 0

    assert [row["partly"] for row in rows(tmp_path, "run")] == [1]
    assert [(r["file"], r["tier"], r["miss"], r["caught"]) for r in rows(tmp_path, "failure")] == [
        (FILE, "B", miss, caught)
    ]
    text = summary(tmp_path)
    assert f"Misses caused by the diff: {int(miss)}." in text
    # The test that runs would have kept the run red, in the same file as in another.
    assert ("1 would have gone green (run 1)" in text) is (miss and not caught)
    assert ("1 stayed red (a selected test failed too)" in text) is (miss and caught)


LONG = "test_cases[" + "x" * 300 + "]"


@pytest.mark.parametrize(
    "skip, failing, miss",
    [
        # A case stands for itself alone, and so does the name without one.
        ("test_cases", "test_cases[a-1]", False),
        ("test_cases[a-1]", "test_cases[a-1]", True),
        ("test_cases[a-1]", "test_cases[b-2]", False),
        ("test_cases", "test_cases_too", False),
        ("TestOne::test_cases", "TestTwo::test_cases", False),
        # xdist ends the id of a test in a group with that group.
        ("test_cases", "test_cases[a-1]@group", False),
        ("test_cases[a-1]", "test_cases[a-1]@group", True),
        ("test_left", "test_left@group", True),
        ("test_left", "test_runs@group", False),
        ("test_cases[a@b]", "test_cases[a@b]@group", True),
        ("test_left", "test_left@pool[1]", True),
        ("test_cases[a@b]", "test_cases[a@c]", False),
        # A failing id is read back cut short, and in plain characters.
        (LONG, LONG, True),
        ("test_cases[\u00e9 `\\]", "test_cases[\u00e9 `\\]", True),
    ],
)
def test_a_failing_test_is_left_out_when_the_parts_name_its_id(
    gh: FakeGh, tmp_path: Path, skip: str, failing: str, miss: bool
) -> None:
    failed_run(gh, 1, 7, [], verdict=PARTLY, parts=_skip(linux=["test_x", skip]))
    gh.annotations[12] = [f"{FILE}::{failing}"]

    assert run_main(tmp_path) == 0

    assert [row["miss"] for row in rows(tmp_path, "failure")] == [miss]


def test_the_ledger_leaves_out_what_the_shard_runner_leaves_out() -> None:
    names = ["test_a", "test_a[1]", "test_a[2]", "test_a[1[x]]", "test_ab", "TestA::test_a[1]"]
    block = {"verdict": "select", "run": {FILE}, "partly": {FILE}}
    said = set()
    for skip in names:
        runner = ci_file_shards.Part(0.5, frozenset([skip]))
        for test in names:
            failed = {FILE: [(f"{FILE}::{test}", "")]}
            held = _skip(linux=[skip])
            found = verdicts.judged(block, {FILE: False}, failed, lambda: held, "linux")
            assert isinstance(found, dict)
            assert found[FILE]["miss"] is (test in runner.skip), (skip, test)
            said.add(found[FILE]["miss"])
    assert said == {True, False}


# -- WINDOWS ------------------------------------------------------------------


def test_a_windows_only_failure_in_a_partly_run_file_is_judged_by_the_parts_of_windows(
    gh: FakeGh, tmp_path: Path
) -> None:
    parts = _skip(linux=["test_linux"], windows=["test_win"])
    for run_id, test in ((1, "test_win"), (2, "test_linux")):
        failing = [f"{WIN_FILE}::{test}"]
        win_run(gh, run_id, 6 + run_id, failing, verdict=WIN_PARTLY, parts=parts)

    assert run_main(tmp_path) == 0

    assert [row["partly"] for row in rows(tmp_path, "windows_run")] == [2, 2]
    found = rows(tmp_path, "windows_failure")
    assert {row["run"]: (row["in_run"], row["miss"], row["caught"]) for row in found} == {
        1: (True, True, False),
        2: (True, False, True),
    }


def test_a_test_that_fails_on_windows_alone_counts_though_another_of_its_file_fails_on_both(
    gh: FakeGh, tmp_path: Path
) -> None:
    parts = _skip(linux=["test_x"], windows=["test_win"])
    both, alone = f"{FILE}::test_both", f"{FILE}::test_win"
    # xdist ends an id with the test's group where it runs, and the fork runner does not.
    win_run(gh, 1, 7, [f"{both}@group", alone], (both,), verdict=WIN_PARTLY, parts=parts)
    win_run(gh, 2, 8, [both], (f"{both}@group",), verdict=WIN_PARTLY, parts=parts)

    assert run_main(tmp_path) == 0

    found = rows(tmp_path, "windows_failure")
    assert [(r["run"], r["file"], r["miss"], r["caught"]) for r in found] == [
        (1, FILE, True, False)
    ]


# -- READS --------------------------------------------------------------------


def _uploaded(gh: FakeGh, run_id: int, parts: str, linux: str, windows: str) -> None:
    """A run with both its artifacts that fails `linux` on Linux and `windows` on Windows."""
    win_run(gh, run_id, run_id, [windows], (linux,), verdict=None)
    gh.artifacts[run_id], gh.parts[run_id] = [json.dumps(WIN_PARTLY)], parts


def test_parts_are_downloaded_only_when_a_partly_run_file_failed_and_once_a_run(
    gh: FakeGh, tmp_path: Path
) -> None:
    parts = json.dumps(_skip(linux=["test_left"], windows=["test_left"]))
    _uploaded(gh, 1, parts, LEFT, f"{WIN_FILE}::test_left")
    # One failing file runs whole, the other not at all: the verdict says all there is to know.
    _uploaded(gh, 2, parts, "test/test_gate.py", "test/test_win.py")

    assert run_main(tmp_path, offline=False) == 0

    assert sorted(_downloads(gh)) == [1, 2, PARTS + 1]
    misses = [(r["run"], r["kind"], r["file"]) for r in rows(tmp_path) if r.get("miss")]
    assert sorted(misses) == [
        (1, "failure", FILE),
        (1, "windows_failure", WIN_FILE),
        (2, "windows_failure", "test/test_win.py"),
    ]


# -- UNREAD -------------------------------------------------------------------


@pytest.mark.parametrize("lane", ["Linux", "Windows"])
@pytest.mark.parametrize("fails", ["the listing", "the download", "the archive"])
def test_parts_that_do_not_read_now_leave_what_they_judge_for_a_later_pass(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str], fails: str, lane: str
) -> None:
    parts = json.dumps(_skip(linux=["test_left"], windows=["test_left"]))
    linux = LEFT if lane == "Linux" else "test/test_gate.py"
    _uploaded(gh, 1, parts, linux, f"{WIN_FILE}::test_left")
    if fails == "the listing":
        gh.fail_once = {"/actions/artifacts?name=test-selection-parts"}
    elif fails == "the download":
        gh.undownloadable[PARTS + 1] = "gh: Service Unavailable (HTTP 503)"
    else:
        gh.torn.add(PARTS + 1)

    assert run_main(tmp_path, offline=False) == 0

    said = {"the listing": "HTTP 502", "the download": "HTTP 503", "the archive": "no status"}
    half = "it" if lane == "Linux" else "its Windows half"
    assert f"run 1: gh could not read {half} ({said[fails]})" in capsys.readouterr().err
    # Nothing is recorded of the half the parts judge, least of all a failure that is no miss.
    first = rows(tmp_path)
    assert [row["kind"] for row in first] == ([] if lane == "Linux" else ["run", "failure"])

    gh.undownloadable.clear()
    gh.torn.clear()
    assert run_main(tmp_path, offline=False) == 0

    assert rows(tmp_path)[: len(first)] == first
    found = {row["file"]: row["miss"] for row in rows(tmp_path) if "miss" in row}
    assert found == {linux.partition("::")[0]: lane == "Linux", WIN_FILE: True}


NO_ANSWER: dict[str, str | None] = {
    "none was uploaded": None,
    "not JSON": "not json",
    "nested too deep": "[" * 100_000,
    "not an object": "[1, 2]",
    "nothing for the system": "{}",
    "nothing for the file": json.dumps({"linux": {"test/test_a.py": {"skip": ["test_left"]}}}),
    "a file that is no object": json.dumps({"linux": {FILE: ["test_left"]}}),
    "no list of tests": json.dumps({"linux": {FILE: {"skip": {"test_left": 1}}}}),
    "a list of no test": json.dumps({"linux": {FILE: {"skip": []}}}),
    "a test that is no name": json.dumps({"linux": {FILE: {"skip": ["test_left", 7]}}}),
}


@pytest.mark.parametrize("name", sorted(NO_ANSWER))
def test_parts_that_never_answer_exclude_the_run_and_are_not_asked_for_again(
    gh: FakeGh, tmp_path: Path, name: str
) -> None:
    text = NO_ANSWER[name]
    _uploaded(gh, 1, text or "", LEFT, "test/test_win.py")
    if text is None:
        del gh.parts[1]

    assert run_main(tmp_path, offline=False) == 0

    assert [(r["kind"], r.get("reason")) for r in rows(tmp_path)] == [
        ("skip", verdicts.UNREAD_PARTS),
        # Windows is judged by its own block: here by a file that it does not run.
        ("windows_run", None),
        ("windows_failure", None),
    ]
    assert f"Runs excluded: 1; {verdicts.UNREAD_PARTS}: 1." in summary(tmp_path)
    before = len(gh.calls)
    assert run_main(tmp_path, offline=False) == 0
    assert _downloads(gh, before) == [] and len(rows(tmp_path)) == 3


def test_windows_parts_that_never_answer_exclude_the_windows_half_alone(
    gh: FakeGh, tmp_path: Path
) -> None:
    parts = _skip(linux=["test_left"])
    failing = [f"{WIN_FILE}::test_left"]
    win_run(gh, 1, 7, failing, (LEFT,), verdict=WIN_PARTLY, parts=parts)

    assert run_main(tmp_path) == 0

    assert [(row["kind"], row.get("reason"), row.get("miss")) for row in rows(tmp_path)] == [
        ("run", None, None),
        ("failure", None, True),
        ("windows_skip", verdicts.UNREAD_PARTS, None),
    ]


@pytest.mark.parametrize("over", ["the archive", "the parts"])
def test_parts_over_a_limit_exclude_the_run(
    gh: FakeGh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: str
) -> None:
    text = json.dumps(_skip(linux=["test_left"]))
    _uploaded(gh, 1, text, LEFT, "test/test_win.py")
    if over == "the archive":
        gh.listed_size[PARTS + 1] = ledger.MAX_ARCHIVE_BYTES + 1
    else:
        monkeypatch.setattr(ledger, "MAX_PARTS_BYTES", len(text) - 1)

    assert run_main(tmp_path, "--no-windows", offline=False) == 0

    assert [row["reason"] for row in rows(tmp_path)] == [verdicts.UNREAD_PARTS]
    # What GitHub lists as too large is not downloaded.
    assert _downloads(gh) == ([1] if over == "the archive" else [1, PARTS + 1])
