"""The main-red watcher files a lint or bundle-size job that is red twice in a row.

A job of ``main_red_previous.RED_JOBS`` names no test, so a break of it on main
gave the watcher nothing to file. With the harness of ``test_main_red_watch.py``
(the step run for real, ``gh`` stubbed, behind the job's own rate-limit
wrapper), these pin:

* OPEN -- with no issue open, a run red on such a job opens one titled by the
  job when the previous verdict run was red on the same job, its record seeded
  from that run; anything else opens nothing and reads no more than it needs.
* UPDATE -- a run that names no test updates a job issue whose record holds no
  test id, and no other issue.
* CLOSE -- a job issue closes on a green run that passed its jobs, reduced or
  not, and needs the full-backend proof only when its record holds a test id.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from test_main_red_watch import (  # noqa: F401 - jq_instrument is the fixture _needs_posix uses
    ROOT,
    SHA,
    _calls,
    _jobs,
    _needs_posix,
    _notes,
    _open_issue,
    _run_row,
    _run_step,
    _wrote,
    jq_instrument,
    mod,
    prev_mod,
)

BOT = {"login": "app/github-actions", "is_bot": True}
PREV_URL = "https://github.com/example/repo/actions/runs/900"
PREV_SHA = "a" * 40
BUNDLE = "Bundle Size Gate"
LINT = "Backend Lint & Type Check"
FRONTEND = "Frontend Lint & Type Check"
PREV_JOBS_READ = "api repos/example/repo/actions/runs/900/jobs"
GREEN_READ = 'select(.conclusion == "success") | .name'


def _runs(previous: str = "failure") -> list[dict]:
    return [
        _run_row(50, "failure", 1000, head_sha=SHA),
        _run_row(49, "cancelled"),
        _run_row(48, previous, 900, head_sha=PREV_SHA),
    ]


def _job_issue(title_job: str, failures: dict[str, str] | None = None) -> dict:
    state = mod.next_state(None, failures or {title_job: "x"}, PREV_SHA, 900, PREV_URL)
    return {
        "number": 5,
        "title": f"ci: Main is red: {title_job}",
        "body": mod.render_body(state, [], 5),
        "author": BOT,
    }


def _no_notes(*job_ids: int) -> dict[int, str]:
    return {job_id: "[]" for job_id in job_ids}


def _created(stub: Path) -> tuple[str, dict]:
    title = (stub / "created-title.txt").read_text(encoding="utf-8")
    return title, mod.parse_state((stub / "edit-77.md").read_text(encoding="utf-8"))


@_needs_posix
def test_a_bundle_gate_red_on_two_verdict_runs_in_a_row_opens_one_issue_seeded_by_the_first(
    tmp_path: Path,
) -> None:
    out, stub = _run_step(
        tmp_path,
        jobs=_jobs((1, BUNDLE, "failure"), (2, f"{LINT} (3.12)", "success")),
        logs={},
        annotations=_no_notes(1),
        runs=_runs(),
        prev_jobs=_jobs((91, BUNDLE, "failure")),
    )
    assert out.returncode == 0, out.stderr
    assert f"({PREV_URL}) was red on the same job ({BUNDLE}), so an issue is opened." in out.stdout
    assert len(_wrote(stub, "create")) == 1
    title, state = _created(stub)
    assert title == f"ci: Main is red: {BUNDLE}"
    assert (state["first_run_id"], state["first_sha"], state["first_url"]) == (
        900,
        PREV_SHA[:12],
        PREV_URL,
    )
    assert (state["last_run_id"], state["streak"], list(state["failures"])) == (1000, 2, [BUNDLE])
    body = (stub / "edit-77.md").read_text(encoding="utf-8")
    assert "### Runner OS\n\nLinux\n" in body
    # The previous run's job list, once, and none of its annotations.
    assert len([c for c in _calls(stub) if c.startswith(PREV_JOBS_READ)]) == 1
    assert not any("/check-runs/91/" in c for c in _calls(stub))


@pytest.mark.parametrize(
    ("prev_jobs", "title"),
    [
        (
            _jobs(
                (91, "Backend Tests (3.12, 5)", "failure"),
                (92, "Backend Tests (Windows) (5)", "failure"),
                (93, "Coverage Gate", "failure"),
            ),
            None,
        ),
        (_jobs((91, f"{LINT} (3.12)", "failure"), (93, "Coverage Gate", "failure")), LINT),
    ],
    ids=["after-a-test-break", "after-a-lint-red"],
)
@_needs_posix
def test_a_backend_lint_leg_red_opens_by_its_job_only_after_a_lint_red(
    tmp_path: Path, prev_jobs: str, title: str | None
) -> None:
    out, stub = _run_step(
        tmp_path,
        jobs=_jobs((1, f"{LINT} (3.12)", "failure"), (2, "Coverage Gate", "failure")),
        logs={},
        annotations=_no_notes(1, 2),
        runs=_runs(),
        prev_jobs=prev_jobs,
    )
    assert out.returncode == 0, out.stderr
    if title is None:
        assert "0 node ids" in out.stdout and "writing nothing" in out.stdout
        assert f"({PREV_URL}) was not red on the same job" in out.stdout
        assert _wrote(stub, "create", "edit", "comment", "close") == []
        return
    assert len(_wrote(stub, "create")) == 1
    created, state = _created(stub)
    assert created == f"ci: Main is red: {title}"
    assert list(state["failures"]) == [title] and state["streak"] == 2


@_needs_posix
def test_a_job_red_after_a_green_verdict_opens_nothing_and_reads_no_job_list(
    tmp_path: Path,
) -> None:
    out, stub = _run_step(
        tmp_path,
        jobs=_jobs((1, BUNDLE, "failure")),
        logs={},
        annotations=_no_notes(1),
        runs=_runs("success"),
        prev_jobs=_jobs((91, BUNDLE, "failure")),
    )
    assert out.returncode == 0, out.stderr
    assert f"({PREV_URL}) was green; writing nothing." in out.stdout
    assert not any("/actions/runs/900/" in c for c in _calls(stub))
    assert _wrote(stub, "create", "edit", "comment", "close") == []


@_needs_posix
def test_a_coverage_gate_red_twice_reads_nothing_more_than_before(tmp_path: Path) -> None:
    gate = _jobs((2, "Coverage Gate", "failure"))
    out, stub = _run_step(
        tmp_path, jobs=gate, logs={}, annotations=_no_notes(2), runs=_runs(), prev_jobs=gate
    )
    assert out.returncode == 0, out.stderr
    assert "0 node ids" in out.stdout and "writing nothing" in out.stdout
    assert [c.split(" ", 2)[:2] for c in _calls(stub)] == [
        ["label", "create"],
        ["api", "repos/example/repo/actions/runs/1000/jobs?per_page=100"],
        ["api", "repos/example/repo/check-runs/2/annotations?per_page=100"],
    ]


@_needs_posix
def test_a_test_in_one_job_beside_jobs_red_in_both_runs_opens_by_the_jobs_alone(
    tmp_path: Path,
) -> None:
    jobs = _jobs(
        (11, "Backend Tests (3.12, 7)", "failure"),
        (1, f"{FRONTEND}", "failure"),
        (2, f"{LINT} (3.12)", "failure"),
        (3, BUNDLE, "failure"),
    )
    prev_jobs = _jobs(
        (91, "Backend Tests (3.12, 7)", "failure"),
        (93, BUNDLE, "failure"),
        (94, FRONTEND, "failure"),
    )
    notes = {
        11: _notes("test/test_one_leg.py::test_a"),
        91: _notes("test/test_elsewhere.py::test_b"),
        **_no_notes(1, 2, 3),
    }
    out, stub = _run_step(
        tmp_path, jobs=jobs, logs={}, annotations=notes, runs=_runs(), prev_jobs=prev_jobs
    )
    assert out.returncode == 0, out.stderr
    assert "1 test(s) red in one job only" in out.stdout
    assert f"was red on the same job ({FRONTEND}, {BUNDLE}), so an issue is opened." in out.stdout
    title, state = _created(stub)
    assert title == f"ci: Main is red: {FRONTEND}"
    assert list(state["failures"]) == [FRONTEND, BUNDLE]
    assert (state["first_run_id"], state["streak"]) == (900, 2)
    assert "counted now" not in out.stdout
    # The look back's full read of the previous run is reused.
    assert len([c for c in _calls(stub) if c.startswith(PREV_JOBS_READ)]) == 1


@_needs_posix
def test_a_run_that_names_no_test_updates_a_job_issue_that_holds_no_test(tmp_path: Path) -> None:
    out, stub = _run_step(
        tmp_path,
        jobs=_jobs((1, BUNDLE, "failure"), (2, "Coverage Gate", "failure")),
        logs={},
        annotations=_no_notes(1, 2),
        issues=[_job_issue(BUNDLE)],
    )
    assert out.returncode == 0, out.stderr
    assert _wrote(stub, "create") == []
    state = mod.parse_state((stub / "edit-5.md").read_text(encoding="utf-8"))
    assert (state["streak"], state["first_run_id"], list(state["failures"])) == (2, 900, [BUNDLE])
    assert not any("/actions/workflows/" in c for c in _calls(stub))


@pytest.mark.parametrize(
    "issue",
    [_open_issue(), _job_issue(BUNDLE, {"test/old.py::t": "x"})],
    ids=["test-issue", "job-issue-holding-a-test"],
)
@_needs_posix
def test_a_run_that_names_no_test_leaves_an_issue_tracking_a_test_alone(
    tmp_path: Path, issue: dict
) -> None:
    out, stub = _run_step(
        tmp_path,
        jobs=_jobs((1, BUNDLE, "failure")),
        logs={},
        annotations=_no_notes(1),
        issues=[issue],
    )
    assert out.returncode == 0, out.stderr
    assert "the open issue #5 tracks a test; writing nothing." in out.stdout
    assert _wrote(stub, "create", "edit", "comment", "close") == []


@pytest.mark.parametrize(
    ("title_job", "leg"), [(BUNDLE, BUNDLE), (LINT, f"{LINT} (3.12)")], ids=["bundle", "lint-leg"]
)
@_needs_posix
def test_a_job_issue_closes_on_a_reduced_green_run_that_passed_its_job(
    tmp_path: Path, title_job: str, leg: str
) -> None:
    jobs = _jobs(
        (51, "Backend Tests (3.12, 1)", "success"), (61, leg, "success"), coverage="skipped"
    )
    out, stub = _run_step(tmp_path, jobs=jobs, conclusion="success", issues=[_job_issue(title_job)])
    assert out.returncode == 0, out.stderr
    comment = (stub / "comment-5.txt").read_text(encoding="utf-8")
    assert f"passed `{title_job}` (" in comment
    assert any(c.startswith("issue close 5") for c in _calls(stub))
    assert len([c for c in _calls(stub) if GREEN_READ in c]) == 1
    assert not any("Upload shard coverage" in c for c in _calls(stub))


@pytest.mark.parametrize(
    "failures", [None, {BUNDLE: "x", FRONTEND: "x"}], ids=["its-job", "a-job-its-record-holds"]
)
@_needs_posix
def test_a_job_issue_stays_open_on_a_green_run_that_skipped_a_job_it_tracks(
    tmp_path: Path, failures: dict[str, str] | None
) -> None:
    """A backend-only push skips the bundle and frontend jobs."""
    jobs = _jobs(
        (31, "Backend Tests (3.12, 1)", "success"),
        (61, BUNDLE, "success" if failures else "skipped"),
        (62, FRONTEND, "skipped"),
        coverage="success",
    )
    out, stub = _run_step(
        tmp_path, jobs=jobs, conclusion="success", issues=[_job_issue(BUNDLE, failures)]
    )
    assert out.returncode == 0, out.stderr
    assert "leaving it open" in out.stdout
    assert _wrote(stub, "comment", "close") == []


@pytest.mark.parametrize("coverage", ["skipped", "success"])
@_needs_posix
def test_a_job_issue_holding_a_test_also_needs_the_full_backend_proof(
    tmp_path: Path, coverage: str
) -> None:
    jobs = _jobs(
        (31, "Backend Tests (3.12, 1)", "success"), (61, BUNDLE, "success"), coverage=coverage
    )
    issue = _job_issue(BUNDLE, {"test/old.py::t": "x"})
    out, stub = _run_step(tmp_path, jobs=jobs, conclusion="success", issues=[issue])
    assert out.returncode == 0, out.stderr
    closed = any(c.startswith("issue close 5") for c in _calls(stub))
    assert closed is (coverage == "success")
    assert len([c for c in _calls(stub) if GREEN_READ in c]) == 1
    if closed:
        assert f"passed `{BUNDLE}` (" in (stub / "comment-5.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("coverage", ["skipped", "success"])
@_needs_posix
def test_a_test_issue_closes_on_the_full_backend_proof_alone(tmp_path: Path, coverage: str) -> None:
    jobs = _jobs(
        (31, "Backend Tests (3.12, 1)", "success"), (61, BUNDLE, "success"), coverage=coverage
    )
    out, stub = _run_step(tmp_path, jobs=jobs, conclusion="success", issues=[_open_issue()])
    assert out.returncode == 0, out.stderr
    closed = any(c.startswith("issue close 5") for c in _calls(stub))
    assert closed is (coverage == "success")
    assert not any(GREEN_READ in c for c in _calls(stub))
    if closed:
        assert "passed its tests (" in (stub / "comment-5.txt").read_text(encoding="utf-8")


def test_every_job_the_watcher_files_by_name_is_a_job_of_ci_yml() -> None:
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    names = {str(job.get("name", "")) for job in ci["jobs"].values()}
    assert set(prev_mod.RED_JOBS) <= names
    assert prev_mod.red_job(f"{LINT} (3.12)") == LINT
    assert prev_mod.red_job("Coverage Gate") is None
    assert prev_mod.red_job(f"{LINT}x") is None
