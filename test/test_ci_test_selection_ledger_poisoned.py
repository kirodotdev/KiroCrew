"""Contract tests for the miss ledger's `poisoned_shard`: one setup error flooding one shard.

`scripts/ci_test_selection_ledger_causes.py` decides it from the messages
`scripts/ci_test_selection_ledger.py` reads, through the in-memory GitHub of
`ci_test_selection_ledger_fake.py`. Pinned:

* ONE EVENT -- a shard job whose 50 or more failing files are one setup error,
  numbers and addresses aside, beside a shard of its OS that passed, labels
  every row it holds: the rows stay, none is caused by the diff, and the
  summary counts the job once, on either OS.
* THE DIFF'S -- the same error in every shard, or in fewer than 50 files, stays
  caused by the diff, and so does a flooded file another branch or a rerun fails
  on its own.
* NOTHING READ -- messages `gh` did not give whole, or that hold no text, label nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ci_test_selection_ledger_fake import (
    LATER,
    REFUSED,
    VERDICT,
    WIN_SELECT,
    FakeGh,
    install,
    job,
    rows,
    run_main,
    summary,
    win_job,
    win_run,
)

from scripts import ci_test_selection_ledger as ledger

FLOOD = [f"test/test_flood_{n:03d}.py" for n in range(300)]
# The floor error of a worker whose `kiro_crew` package lost a submodule: one
# text, but for the object's address and the worker's number.
SETUP_ERROR = "AttributeError: object at 0x{:x} has no attribute 'lts_sign_in' on gw{}"


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGh:
    return install(monkeypatch, tmp_path)


def _flood(gh: FakeGh, lane: str, files: list[str], every_shard: bool = False) -> None:
    """A run whose shard job 12 of `lane` fails `files`, 95% of them with `SETUP_ERROR`.

    Its other shard of that OS (job 11) passes, or fails the same files when `every_shard`.
    """
    for n, name in enumerate(files):
        gh.messages[name] = SETUP_ERROR.format(n * 4099, n % 8) if n % 20 else "assert 1 == 2"
    other = "failure" if every_shard else "success"
    if lane == "Linux":
        jobs = [job(11, 1, other), job(12, 2, "failure")]
        verdict: dict[str, Any] = {**VERDICT, "tiers": {"G": files}, "would_skip": files}
    else:
        jobs = [job(10, 1), win_job(11, 1, other), win_job(12, 2, "failure")]
        verdict = WIN_SELECT
    gh.logs.update({11: files if every_shard else [], 12: files})
    gh.add(1, 7, [jobs], verdict=verdict)


@pytest.mark.parametrize("lane", ["Linux", "Windows"])
def test_a_shard_one_setup_error_flooded_counts_as_one_event_and_keeps_its_rows(
    gh: FakeGh, tmp_path: Path, lane: str
) -> None:
    _flood(gh, lane, FLOOD)

    assert run_main(tmp_path) == 0

    text = summary(tmp_path)
    if lane == "Linux":
        assert "Misses caused by the diff: 0." in text and "Misses not caused by it: 1." in text
        assert "| #7 | aaaaaaaaaaaa | 1 | 300 files of job 12 |  | poisoned_shard |" in text
        assert "Failing files of the counted runs: 0 caused by the diff, 1 not." in text
    else:
        assert "Windows misses caused by the diff: 0; on fork runs, not counted: 0." in text
        assert '"diff_caused_windows_misses": 0' in text
        assert "Windows misses not caused by it: 1;" in text
        assert "| #7 | aaaaaaaaaaaa | 1 | 300 files of job 12 |" in text
        assert "Windows-only failures: 1; os: 0; timing: 0; unclear: 0; poisoned_shard: 1." in text
    # Nothing is hidden: every file keeps its row, labelled with the job.
    held = rows(tmp_path, "failure" if lane == "Linux" else "windows_failure")
    assert sorted(row["file"] for row in held) == FLOOD
    assert {row["poisoned_shard"] for row in held} == {12}
    assert all(ledger.valid_row(row) for row in rows(tmp_path))


@pytest.mark.parametrize("files, every_shard", [(FLOOD, True), (FLOOD[:49], False)])
def test_one_error_in_every_shard_or_in_too_few_files_stays_caused_by_the_diff(
    gh: FakeGh, tmp_path: Path, files: list[str], every_shard: bool
) -> None:
    _flood(gh, "Windows", files, every_shard)

    assert run_main(tmp_path) == 0

    held = rows(tmp_path, "windows_failure")
    assert len(held) == len(files)
    assert not any(row.get("poisoned_shard") for row in held)
    assert f"Windows misses caused by the diff: {len(files)};" in summary(tmp_path)


def test_a_poisoned_shard_is_no_evidence_that_its_files_fail_on_another_branch(
    gh: FakeGh, tmp_path: Path
) -> None:
    _flood(gh, "Windows", FLOOD)
    # An hour later another branch's run fails one of the flooded files on its own.
    win_run(gh, 2, 8, FLOOD[:1], date=LATER)

    assert run_main(tmp_path) == 0

    marked = ledger.classify_windows(ledger.current(rows(tmp_path), None), 3.0)
    other = [row for row in marked if row["run"] == 2]
    assert [(row["file"], row["shared"], row["diff_caused"]) for row in other] == [
        (FLOOD[0], False, True)
    ]
    assert "Windows misses caused by the diff: 1; on fork runs, not counted: 0." in summary(
        tmp_path
    )


def test_a_file_an_ordinary_rerun_failed_again_is_not_labelled(gh: FakeGh, tmp_path: Path) -> None:
    _flood(gh, "Windows", FLOOD)
    # Attempt 2 reruns the flooded shard, which now fails one of its files alone.
    first = gh.jobs[(1, 1)]
    gh.set_attempts(1, [first, [*first[:2], win_job(13, 2, "failure")]])
    gh.logs[13] = FLOOD[:1]

    assert run_main(tmp_path) == 0

    labelled = {row["file"]: row["poisoned_shard"] for row in rows(tmp_path, "windows_failure")}
    assert labelled == {name: None if name == FLOOD[0] else 12 for name in FLOOD}
    assert "Windows misses caused by the diff: 1;" in summary(tmp_path)


@pytest.mark.parametrize("read", ["unreadable", "cut short", "no text"])
def test_messages_not_read_whole_or_holding_no_text_label_nothing(
    gh: FakeGh, tmp_path: Path, read: str
) -> None:
    _flood(gh, "Windows", FLOOD)
    if read == "unreadable":
        gh.unreadable.add(12)
    elif read == "cut short":
        # The suite's whole quota of annotations, and a log the token may not read.
        gh.annotations[12] = FLOOD[: ledger.ANNOTATED_FAILURES_MAX]
        gh.log_error = REFUSED
    else:
        gh.messages.update({name: "" for name in FLOOD})

    assert run_main(tmp_path) == 0

    assert not any(row.get("poisoned_shard") for row in rows(tmp_path))
    held = rows(tmp_path, "windows_failure")
    assert len(held) == (len(FLOOD) if read == "no text" else 0)
    if read == "cut short":
        assert [row["reason"] for row in rows(tmp_path, "windows_skip")] == [ledger.UNREAD_FAILURES]
