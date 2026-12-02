"""Contract tests for the runs a miss-ledger pass could not read.

`scripts/ci_test_selection_ledger_causes.py`, "Unread runs", and the pass that
calls it. Pinned:

* STATUS -- a pass prints what `gh` said of each run it left unread, and every
  place in the two modules that takes a failed `gh` call records what it said
  or is named here with its reason;
* BELOW -- a run that ended in success whose newest attempt answers a server
  error to its job listing is read from the attempts below it, its failed
  shards count as green on a rerun, and the summary says which attempt was
  read; a run that did not end in success, or whose listing failed any other
  way, is not read this way; the status a pass prints is the error that
  stopped the read, never one that was passed over;
* GIVEN UP -- a run that answered a server error on passes of two nights
  stops keeping a pass from being settled, is tried once a night, is listed in
  the summary by id and status, is fitted as usual the night it reads, and
  leaves the file when no pass lists it any more; any other error gives up on
  nothing;
* FILES -- the unread file passes over a line that is not one of its own, and
  the nightly script restores it with the ledger.
"""

from __future__ import annotations

import ast
import io
import json
import subprocess
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from ci_test_selection_ledger_fake import VERDICT, FakeGh, install, job, rows, summary

from scripts import ci_test_selection_ledger as ledger
from scripts import ci_test_selection_ledger_causes as causes
from scripts import ci_test_selection_ledger_night as night

# The script's own binding of the shadow module: the one its calls go through.
shadow = ledger.shadow

NOW = datetime(2026, 11, 19, 5, tzinfo=timezone.utc)
NIGHT = timedelta(days=1)
HOUR = timedelta(hours=1)
RUN_DAY = "2026-11-18T01:00:00Z"
SERVER_ERROR = "gh: Server Error (HTTP 502)"
RATE_LIMIT = "gh: API rate limit exceeded for installation (HTTP 403)"
FILE = "test/test_a.py"


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGh:
    return install(monkeypatch, tmp_path)


def _pass(tmp_path: Path, *extra: str, now: datetime = NOW) -> int:
    """One Linux pass that keeps its notes and its unread runs beside the ledger, at `now`."""
    argv = ["--ledger", str(tmp_path / "ledger.jsonl"), "--rates-out", str(tmp_path / "rates.json")]
    argv += [
        "--summary-out",
        str(tmp_path / "summary.md"),
        "--notes",
        str(tmp_path / "notes.jsonl"),
    ]
    argv += ["--verdict-dir", str(tmp_path / "verdicts"), "--no-windows"]
    return ledger.main([*argv, *extra], now=now)


def _settled(tmp_path: Path) -> list[bool]:
    notes = causes.read_notes(tmp_path / "notes.jsonl")
    return [note["settled"] for note in notes if note["kind"] == "pass"]


def _unread(tmp_path: Path) -> dict[int, dict[str, Any]]:
    return causes.read_unread(tmp_path / causes.UNREAD_NAME)


def _asked(gh: FakeGh, run_id: int, start: int = 0) -> list[str]:
    """The tries at `run_id`'s job listings a pass made, from call `start` on.

    A try starts with the first page at the full page size; the smaller-page
    re-read that follows a 502 (`ci_test_map_shadow.attempt_jobs`) is part of it.
    """
    first = f"/jobs?per_page={shadow.ATTEMPT_PAGE}&page=1"
    return [
        call for call in gh.calls[start:] if f"/runs/{run_id}/attempts/" in call and first in call
    ]


def _reread(gh: FakeGh, run_id: int) -> list[str]:
    """The smaller-page re-reads of `run_id`'s job listings."""
    again = f"/jobs?per_page={shadow.ATTEMPT_RETRY_PAGE}&page=1"
    return [call for call in gh.calls if f"/runs/{run_id}/attempts/" in call and again in call]


def _red_then_rerun(gh: FakeGh, run_id: int, conclusion: str) -> None:
    """Shard 2 fails `FILE` on attempt 1; attempt 2 ran it again and will not list."""
    base = run_id * 10
    first = [job(base + 1, 1), job(base + 2, 2, "failure")]
    run = gh.add(run_id, 7, [first, [job(base + 3, 2)]], date=RUN_DAY)
    run["conclusion"] = conclusion
    gh.logs[base + 2] = [FILE]
    gh.unlisted[(run_id, 2)] = SERVER_ERROR


# -- STATUS -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "status"),
    [
        (SERVER_ERROR, "HTTP 502"),
        ("gh: Not Found (HTTP 404)", "HTTP 404"),
        (RATE_LIMIT, "rate limit"),
        ("", "no status"),
        ("gh: connection reset", "no status"),
    ],
)
def test_the_status_of_a_failed_read_is_what_gh_said(said: str, status: str) -> None:
    error = subprocess.CalledProcessError(1, ["gh"], stderr=said)
    assert causes.status_of(error) == status
    # Refused or gone will not change; a spent limit and a server error are read again.
    assert causes.refused(error) is (status in ("HTTP 403", "HTTP 404", "HTTP 410"))


def test_a_pass_prints_what_gh_said_of_each_run_it_could_not_read(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gh.add(301, 7, [[job(3011, 1)]], date=RUN_DAY)
    gh.unlisted[(301, 1)] = SERVER_ERROR
    gh.add(302, 8, [[job(3021, 1, "failure")]], date=RUN_DAY)
    gh.unreadable.add(3021)
    gh.add(303, 9, [[job(3031, 1)]], date=RUN_DAY)
    gh.unlisted[(303, 1)] = RATE_LIMIT
    # An annotation list that fails with a status, and a log that does.
    gh.add(304, 10, [[job(3041, 1, "failure")]], date=RUN_DAY)
    gh.fail_once.add("/check-runs/3041/annotations")
    gh.add(305, 11, [[job(3051, 1, "failure")]], date=RUN_DAY)
    gh.log_error = "gh: Service Unavailable (HTTP 503)"

    assert _pass(tmp_path) == 0

    err = capsys.readouterr().err
    assert "run 301: gh could not read it (HTTP 502); a later pass will" in err
    assert "run 302: gh could not read it (no status); a later pass will" in err
    assert "run 303: gh could not read it (rate limit); a later pass will" in err
    assert "run 304: gh could not read it (HTTP 502); a later pass will" in err
    assert "run 305: gh could not read it (HTTP 503); a later pass will" in err
    assert {run: row["status"] for run, row in _unread(tmp_path).items()} == {
        301: "HTTP 502",
        302: "no status",
        303: "rate limit",
        304: "HTTP 502",
        305: "HTTP 503",
    }
    assert rows(tmp_path) == [] and _settled(tmp_path) == [False]


def test_a_verdict_download_that_fails_is_the_status_of_its_run(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fourth place a read stops: the verdict, downloaded, not read from a directory."""
    gh.add(306, 12, [[job(3061, 1)]], verdict=None, date=RUN_DAY)
    gh.artifacts[306] = [json.dumps(VERDICT)]
    gh.undownloadable[306] = "gh: Service Unavailable (HTTP 503)"
    argv = ["--ledger", str(tmp_path / "ledger.jsonl"), "--rates-out", str(tmp_path / "rates.json")]
    argv += ["--notes", str(tmp_path / "notes.jsonl"), "--no-windows"]

    assert ledger.main(argv, now=NOW) == 0

    assert "run 306: gh could not read it (HTTP 503); a later pass will" in capsys.readouterr().err
    kept = _unread(tmp_path)[306]
    assert (kept["status"], kept["nights"]) == ("HTTP 503", ["2026-11-19"])
    assert rows(tmp_path) == [] and _settled(tmp_path) == [False]
    # The download answers: the run is read and leaves the file.
    del gh.undownloadable[306]
    assert ledger.main(argv, now=NOW + HOUR) == 0
    assert [row["run"] for row in rows(tmp_path, "run")] == [306] and _unread(tmp_path) == {}


#: The handlers of a failed `gh` call that are not where the read of one run stops, and why.
NOT_A_STOP = {
    ("ci_test_selection_ledger", "main"): (
        "a read that fails outside any run ends the pass with `EXIT_NOT_RECORDED`; "
        "no run is left unread by it"
    ),
    ("ci_test_selection_ledger_causes", "__call__"): (
        "`Attempts` keeps what `gh` said of each attempt, and `attempts_read` puts it on the "
        "list when that listing is the one handed to the reader"
    ),
}


def _gh_failure_handlers(module: Any) -> list[tuple[str, str, bool]]:
    """`(module, function, whether it records the status)` for each handler of a failed `gh` call."""
    path = Path(module.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []

    def visit(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            inside = function
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inside = child.name
            caught = isinstance(child, ast.ExceptHandler) and child.type is not None
            if caught and "CalledProcessError" in ast.unparse(child.type):
                records = any(
                    isinstance(call, ast.Call)
                    and ast.unparse(call.func) in ("causes.unread", "unread")
                    for statement in child.body
                    for call in ast.walk(statement)
                )
                found.append((path.stem, function, records))
            visit(child, inside)

    visit(tree, "<module>")
    return found


def test_every_handler_of_a_failed_gh_call_records_what_gh_said_or_is_named_with_its_reason() -> (
    None
):
    """A place the read of a run stops, added without the status, fails here.

    The tests above pin the places there are. This one reads the source of the
    pass and of the causes module, so one that is added is held to the same.
    """
    handlers = _gh_failure_handlers(ledger) + _gh_failure_handlers(causes)
    recording = {(module, function) for module, function, records in handlers if records}
    silent = {(module, function) for module, function, records in handlers if not records}
    # The annotation list and the job log, and the verdict.
    assert recording == {
        ("ci_test_selection_ledger", "job_failing"),
        ("ci_test_selection_ledger", "examine"),
    }
    assert sum(records for _module, _function, records in handlers) == 3
    assert silent == set(NOT_A_STOP), "a failed gh call is handled without keeping what gh said"
    assert all(reason for reason in NOT_A_STOP.values())


# -- BELOW --------------------------------------------------------------------


def test_a_green_run_whose_newest_attempt_will_not_list_is_read_from_the_one_below(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _red_then_rerun(gh, 401, "success")

    assert _pass(tmp_path) == 0

    assert "run 401: attempt 2 would not list (HTTP 502); read through attempt 1" in (
        capsys.readouterr().err
    )
    # The run is recorded under its newest attempt, and its failed shard as green on a rerun.
    assert [(row["run"], row["attempt"]) for row in rows(tmp_path, "run")] == [(401, 2)]
    assert [(row["file"], row["rerun_green"]) for row in rows(tmp_path, "failure")] == [
        (FILE, True)
    ]
    assert _settled(tmp_path) == [True]
    kept = _unread(tmp_path)[401]
    assert (kept["attempt"], kept["through"], kept["status"]) == (2, 1, "HTTP 502")
    assert "run 401 (attempt 1 of 2, HTTP 502)" in summary(tmp_path)
    # The ledger holds the run: a later pass asks for none of its attempts again.
    start = len(gh.calls)
    assert _pass(tmp_path, now=NOW + HOUR) == 0
    assert _asked(gh, 401, start) == []
    assert "run 401 (attempt 1 of 2, HTTP 502)" in summary(tmp_path)


def test_a_run_that_did_not_end_green_is_not_read_from_the_attempt_below(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the unlisted attempt failed is unknown, so nothing is taken from the one below."""
    _red_then_rerun(gh, 402, "failure")

    assert _pass(tmp_path) == 0

    assert "run 402: gh could not read it (HTTP 502); a later pass will" in capsys.readouterr().err
    assert rows(tmp_path) == [] and _settled(tmp_path) == [False]
    assert _unread(tmp_path)[402]["through"] == 0


@pytest.mark.parametrize("said", [RATE_LIMIT, "", "gh: Not Found (HTTP 404)"])
def test_a_listing_that_failed_some_other_way_is_not_read_from_the_attempt_below(
    gh: FakeGh, tmp_path: Path, said: str
) -> None:
    """A spent limit or a one-off failure may pass; a run read from below is not read again."""
    _red_then_rerun(gh, 404, "success")
    gh.unlisted[(404, 2)] = said

    assert _pass(tmp_path) == 0

    assert rows(tmp_path) == [] and _settled(tmp_path) == [False]
    kept = _unread(tmp_path)[404]
    assert (kept["through"], kept["status"], kept["nights"]) == (0, causes.status_of_text(said), [])
    # The next pass, the attempt lists: the run is read whole.
    del gh.unlisted[(404, 2)]
    assert _pass(tmp_path, now=NOW + HOUR) == 0
    assert [(row["file"], row["rerun_green"]) for row in rows(tmp_path, "failure")] == [
        (FILE, True)
    ]
    assert _unread(tmp_path) == {}


def test_the_status_of_an_unread_run_is_the_error_that_stopped_the_read(
    gh: FakeGh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A 502 that was passed over is not why the run is unread: the spent limit below it is."""
    _red_then_rerun(gh, 405, "success")
    answer = shadow._gh_json

    def annotations_hit_the_limit(args: list[str], root: Path) -> Any:
        if "/check-runs/4052/annotations" in args[1]:
            raise subprocess.CalledProcessError(1, args, stderr=RATE_LIMIT)
        return answer(args, root)

    monkeypatch.setattr(shadow, "_gh_json", annotations_hit_the_limit)

    for night_number in range(2):
        assert _pass(tmp_path, now=NOW + night_number * NIGHT) == 0

    assert (
        "run 405: gh could not read it (rate limit); a later pass will" in capsys.readouterr().err
    )
    kept = _unread(tmp_path)[405]
    assert (kept["status"], kept["nights"], kept["through"]) == ("rate limit", [], 0)
    # Two nights of it give up on nothing: no server error stopped a read.
    assert _settled(tmp_path) == [False, False] and "run 405" not in summary(tmp_path)


def test_a_listing_below_the_passed_over_attempt_that_fails_is_the_error_that_counts(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Attempt 3 answers 502 and is passed over; attempt 1 hits the limit, and that stops the read."""
    run = gh.add(406, 7, [[job(4061, 1)], [job(4062, 1)], [job(4063, 1)]], date=RUN_DAY)
    run["conclusion"] = "success"
    gh.unlisted[(406, 3)] = SERVER_ERROR
    gh.unlisted[(406, 1)] = RATE_LIMIT

    assert _pass(tmp_path) == 0

    assert (
        "run 406: gh could not read it (rate limit); a later pass will" in capsys.readouterr().err
    )
    kept = _unread(tmp_path)[406]
    assert (kept["status"], kept["nights"], kept["through"]) == ("rate limit", [], 0)


def test_the_listing_that_stops_the_read_is_the_status_whichever_attempt_failed_last(
    gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Attempt 2 answers 404, so nothing is passed over; attempt 1 answers 502 and stops the read."""
    run = gh.add(407, 7, [[job(4071, 1)], [job(4072, 1)]], date=RUN_DAY)
    run["conclusion"] = "success"
    gh.unlisted[(407, 2)] = "gh: Not Found (HTTP 404)"
    gh.unlisted[(407, 1)] = SERVER_ERROR

    assert _pass(tmp_path) == 0
    assert "run 407: gh could not read it (HTTP 502); a later pass will" in capsys.readouterr().err
    kept = _unread(tmp_path)[407]
    assert (kept["status"], kept["nights"]) == ("HTTP 502", ["2026-11-19"])
    # The server error on a second night gives the run up, as for any run it stops.
    assert _pass(tmp_path, now=NOW + NIGHT) == 0
    assert _settled(tmp_path) == [False, True]
    assert "run 407 (attempt 2, HTTP 502, 2 nights)" in summary(tmp_path)


def test_every_attempt_is_read_when_the_newest_lists(gh: FakeGh, tmp_path: Path) -> None:
    base = 4030
    run = gh.add(
        403, 7, [[job(base + 1, 1), job(base + 2, 2, "failure")], [job(base + 3, 2)]], date=RUN_DAY
    )
    run["conclusion"] = "success"
    gh.logs[base + 2] = [FILE]

    assert _pass(tmp_path) == 0

    assert sorted(_asked(gh, 403)) == sorted(
        call for call in gh.calls if "/runs/403/attempts/1/" in call or "/attempts/2/" in call
    )
    assert len(_asked(gh, 403)) == 2
    assert [(row["file"], row["rerun_green"]) for row in rows(tmp_path, "failure")] == [
        (FILE, True)
    ]
    assert _unread(tmp_path) == {} and "would not list" not in summary(tmp_path)


def test_a_listing_that_is_no_attempts_reader_reads_every_attempt() -> None:
    """A plain callable, as the tests of `read_run` pass: nothing is passed over."""
    asked: list[int] = []

    def listing(attempt: int) -> list[dict[str, Any]] | None:
        asked.append(attempt)
        return None if attempt == 3 else [{"id": attempt}]

    run = {"run_attempt": 3, "conclusion": "failure"}
    assert list(causes.attempts_read(listing, run)) == [[{"id": 1}], [{"id": 2}], None]
    assert asked == [1, 2, 3] and not causes.passed_over(listing)


# -- GIVEN UP -----------------------------------------------------------------


def test_a_server_error_on_two_nights_gives_a_run_up_and_it_is_fitted_when_it_reads(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.add(501, 7, [[job(5011, 1), job(5012, 2, "failure")]], date=RUN_DAY)
    gh.logs[5012] = [FILE]
    gh.unlisted[(501, 1)] = SERVER_ERROR

    # The first night, on both of its passes: one night of errors holds the pass open.
    assert _pass(tmp_path) == 0
    assert _pass(tmp_path, now=NOW + HOUR) == 0
    assert _settled(tmp_path) == [False, False]
    assert _unread(tmp_path)[501]["nights"] == ["2026-11-19"]
    assert "run 501" not in summary(tmp_path)

    # The second night's first pass meets the error again: the run is given up on.
    assert _pass(tmp_path, now=NOW + NIGHT) == 0
    assert _settled(tmp_path)[-1] is True
    assert _unread(tmp_path)[501]["nights"] == ["2026-11-19", "2026-11-20"]
    listed = "run 501 (attempt 1, HTTP 502, 2 nights)"
    assert listed in summary(tmp_path)

    # Later that night it costs no call, and the pass still settles and still lists it.
    start = len(gh.calls)
    assert _pass(tmp_path, now=NOW + NIGHT + HOUR) == 0
    assert _asked(gh, 501, start) == []
    assert _settled(tmp_path)[-1] is True and listed in summary(tmp_path)

    # The third night it is tried once, however many passes run.
    start = len(gh.calls)
    assert _pass(tmp_path, now=NOW + 2 * NIGHT) == 0
    assert _pass(tmp_path, now=NOW + 2 * NIGHT + HOUR) == 0
    assert len(_asked(gh, 501, start)) == 1
    assert "run 501 (attempt 1, HTTP 502, 3 nights)" in summary(tmp_path)
    assert rows(tmp_path) == []

    # The night it lists, it is fitted as any run and leaves the file.
    del gh.unlisted[(501, 1)]
    assert _pass(tmp_path, now=NOW + 3 * NIGHT) == 0
    assert [row["run"] for row in rows(tmp_path, "run")] == [501]
    assert [row["file"] for row in rows(tmp_path, "failure")] == [FILE]
    # It leaves the given-up list; the misses line names it as a run that would have gone green.
    text = summary(tmp_path)
    assert _unread(tmp_path) == {} and "run 501 (attempt" not in text
    assert "run 501 could not be read" not in text
    assert "1 would have gone green (run 501)." in text
    assert _settled(tmp_path)[-1] is True


@pytest.mark.parametrize("said", [RATE_LIMIT, "", "gh: Not Found (HTTP 404)"])
def test_an_error_that_is_no_server_error_gives_up_on_nothing(
    gh: FakeGh, tmp_path: Path, said: str
) -> None:
    gh.add(502, 7, [[job(5021, 1)]], date=RUN_DAY)
    gh.unlisted[(502, 1)] = said

    for night_number in range(3):
        assert _pass(tmp_path, now=NOW + night_number * NIGHT) == 0

    assert _settled(tmp_path) == [False, False, False]
    assert _unread(tmp_path)[502]["nights"] == []
    assert len(_asked(gh, 502)) == 3 and "run 502" not in summary(tmp_path)


def test_a_rerun_of_a_run_given_up_on_starts_again(gh: FakeGh, tmp_path: Path) -> None:
    """The count is of one attempt: a newer attempt is a run nobody has tried."""
    gh.add(503, 7, [[job(5031, 1)]], date=RUN_DAY)
    gh.unlisted[(503, 1)] = SERVER_ERROR
    assert _pass(tmp_path) == 0
    assert _pass(tmp_path, now=NOW + NIGHT) == 0
    assert _settled(tmp_path)[-1] is True

    gh.set_attempts(503, [[job(5031, 1)], [job(5032, 1)]])
    gh.unlisted[(503, 2)] = SERVER_ERROR
    assert _pass(tmp_path, now=NOW + NIGHT + HOUR) == 0

    assert _settled(tmp_path)[-1] is False
    kept = _unread(tmp_path)[503]
    assert (kept["attempt"], kept["nights"]) == (2, ["2026-11-20"])


def _held(run: int, created: str) -> dict[str, Any]:
    return {
        "run": run,
        "attempt": 1,
        "created": created,
        "status": "HTTP 502",
        "nights": ["2026-11-10", "2026-11-11"],
        "tried": causes.stamp(NOW - NIGHT),
        "through": 0,
    }


def test_a_run_leaves_the_file_when_the_pass_no_longer_lists_its_day(
    gh: FakeGh, tmp_path: Path
) -> None:
    listed = _held(601, "2026-11-17T00:00:00Z")
    before = _held(602, "2026-11-16T23:59:59Z")
    causes.write_notes(tmp_path / causes.UNREAD_NAME, [listed, before])

    assert _pass(tmp_path, "--since", "2026-11-17") == 0

    assert list(_unread(tmp_path)) == [601]
    assert "run 601 (attempt 1, HTTP 502, 2 nights)" in summary(tmp_path)
    assert "while a pass still lists them" in summary(tmp_path)
    assert "run 602" not in summary(tmp_path)


def test_a_pass_given_no_first_day_keeps_an_unread_run_14_days(gh: FakeGh, tmp_path: Path) -> None:
    edge = _held(603, causes.stamp(NOW - timedelta(days=causes.UNREAD_DAYS)))
    past = _held(604, causes.stamp(NOW - timedelta(days=causes.UNREAD_DAYS + 1)))
    causes.write_notes(tmp_path / causes.UNREAD_NAME, [edge, past])

    assert _pass(tmp_path) == 0

    assert list(_unread(tmp_path)) == [603]


def test_a_pass_that_keeps_no_notes_keeps_no_unread_runs_and_gives_up_on_none(
    gh: FakeGh, tmp_path: Path
) -> None:
    gh.add(504, 7, [[job(5041, 1)]], date=RUN_DAY)
    gh.unlisted[(504, 1)] = SERVER_ERROR
    argv = ["--ledger", str(tmp_path / "ledger.jsonl"), "--rates-out", str(tmp_path / "rates.json")]
    argv += ["--verdict-dir", str(tmp_path / "verdicts"), "--no-windows"]

    for night_number in range(3):
        assert ledger.main(argv, now=NOW + night_number * NIGHT) == 0

    assert not (tmp_path / causes.UNREAD_NAME).exists()
    assert len(_asked(gh, 504)) == 3
    # Each 502 was read once more in smaller pages before the run counted as unread.
    assert len(_reread(gh, 504)) == 3


# -- FILES --------------------------------------------------------------------


def test_the_unread_file_passes_over_a_line_that_is_not_one_of_its_own(tmp_path: Path) -> None:
    good = {
        "run": 7,
        "attempt": 2,
        "created": "2026-11-18T01:00:00Z",
        "status": "HTTP 502",
        "nights": ["2026-11-19"],
        "tried": "2026-11-19T05:00:00Z",
        "through": 0,
    }
    bad: list[object] = [
        {**good, "run": 8, "status": "<script>"},
        {**good, "run": 9, "through": 2},
        {**good, "run": 10, "nights": ["today"]},
        {**good, "run": 11, "created": "yesterday"},
        {**good, "run": True},
        {"kind": "pass", "date": "2026-11-19T05:00:00Z", "settled": True, "ok": True},
        ["not", "a", "row"],
    ]
    lines = [json.dumps(row) for row in [bad[0], good, *bad[1:]]]
    path = tmp_path / causes.UNREAD_NAME
    path.write_text("\n".join([*lines, "<<<<<<< not json", ""]), encoding="utf-8")

    assert causes.read_unread(path) == {7: good}
    assert causes.read_unread(tmp_path / "absent.jsonl") == {} == causes.read_unread(None)


def test_the_nightly_script_restores_the_unread_runs_with_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = {
        "run": 7,
        "attempt": 1,
        "created": "2026-11-18T01:00:00Z",
        "status": "HTTP 502",
        "nights": ["2026-11-18", "2026-11-19"],
        "tried": "2026-11-19T05:00:00Z",
        "through": 0,
    }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        zipped.writestr(night.LEDGER_NAME, "")
        zipped.writestr(causes.UNREAD_NAME, json.dumps(kept) + "\n")
    archive = data.getvalue()
    run = {"id": 70, "created_at": "2026-11-19T05:11:00Z"}
    monkeypatch.setattr(night, "last_kept", lambda get, repo, token, branch: (run, {"id": 1}))
    monkeypatch.setattr(night.step, "download", lambda get, repo, artifact, token, most: archive)
    env = {"GITHUB_REPOSITORY": "kirodotdev/KiroCrew", "DEFAULT_BRANCH": "main", "GH_TOKEN": "t"}
    path = tmp_path / night.LEDGER_NAME

    line = night.restore(lambda *args: None, env, path, NOW)

    assert "continues from run 70" in line
    assert causes.read_unread(path.with_name(causes.UNREAD_NAME)) == {7: kept}
    assert not path.with_name(night.NOTES_NAME).exists()
