"""prove.py bounds a mutated run, so a revert that makes tests hang or crawl gets a verdict.

A reverted fix can leave a test waiting forever, or make every test wait out a bounded
deadline. With no per-test bound and no run budget the run sat until the whole run's
ceiling and proved nothing. Each case here misbehaves on the reverted tree only:
``last_char('abc')`` is ``'b'`` there and ``'c'`` with the fix.
"""

from __future__ import annotations

import signal
from pathlib import Path

import pytest
from prepare_pr_prove_helpers import _repo_template  # noqa: F401 - autouse fixture
from prepare_pr_prove_helpers import _FIXED_MOD, _commit_files, _load_prove, _repo

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group(name="prepare_pr_prove_child")

# Without SIGALRM pytest-timeout ends the whole child process, which leaves no report.
needs_sigalrm = pytest.mark.skipif(
    not hasattr(signal, "SIGALRM"), reason="pytest-timeout's thread method ends the process"
)

_HANGS = "    while last_char('abc') != 'c':\n        time.sleep(0.01)\n"
_CRAWLS = "    if last_char('abc') != 'c':\n        time.sleep(1)\n"


def _tests(count: int, body: str, marker: str = "") -> str:
    module = "import time\n\nimport pytest\n\nfrom mod import last_char\n"
    for n in range(count):
        module += f"\n\n{marker}def test_{n}():\n" + body
    return module


@pytest.fixture()
def prove(monkeypatch):
    module = _load_prove()
    # The baseline's tests take milliseconds, so each scaled bound is its floor.
    # raising=False lets these tests run, and fail on their assertions, against a
    # prove.py without the bounds.
    monkeypatch.setattr(
        module,
        "MUTATED_TEST_TIMEOUT_FLOOR_SECS",
        1,  # flake-ok: the bound under test; only a hanging test reaches it
        raising=False,
    )
    monkeypatch.setattr(
        module,
        "MUTATED_RUN_BUDGET_FLOOR_SECS",
        3,  # flake-ok: the budget under test; only a stop that runs fewer tests is asserted
        raising=False,
    )
    # A lost child fails this test by name, well inside the suite's own timeout.
    monkeypatch.setattr(module, "PYTEST_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    return module


def _only_row(result: dict) -> dict:
    (row,) = result["results"]
    return row


@needs_sigalrm
def test_a_revert_that_hangs_a_test_is_inconclusive(tmp_path: Path, prove) -> None:
    repo = _repo(tmp_path)
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(1, _HANGS)})

    result = prove.prove(repo, "main", False)

    assert result["verdict"] == "INCONCLUSIVE", result
    assert "outlived its timeout" in result["reason"]
    assert _only_row(result)["error_phases"] == ["timeout"]


@needs_sigalrm
def test_a_longer_timeout_marker_does_not_outlast_the_bound(tmp_path: Path, prove) -> None:
    repo = _repo(tmp_path)
    tests = _tests(1, _HANGS, marker="@pytest.mark.timeout(600, func_only=True)\n")
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": tests})

    result = prove.prove(repo, "main", False)

    assert result["verdict"] == "INCONCLUSIVE", result
    assert _only_row(result)["error_phases"] == ["timeout"]


def test_a_revert_that_slows_every_test_stops_at_the_run_budget(
    tmp_path: Path, prove, monkeypatch
) -> None:
    # Each test stays inside its own bound, so only the run budget can stop the run.
    monkeypatch.setattr(
        prove,
        "MUTATED_TEST_TIMEOUT_FLOOR_SECS",
        10,  # flake-ok: ten times a crawling test's 1 s sleep, so the budget stops the run first
        raising=False,
    )
    # The budget is then its floor plus that bound, however long the baseline took.
    monkeypatch.setattr(prove, "MUTATED_RUN_BUDGET_FACTOR", 0, raising=False)
    repo = _repo(tmp_path)
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(30, _CRAWLS)})

    result = prove.prove(repo, "main", False)

    assert result["verdict"] == "INCONCLUSIVE", result
    assert "time budget" in result["reason"]
    assert _only_row(result)["error_phases"] == ["budget"], "a stop with tests left to run"


def test_a_deliberate_fail_worded_like_a_timeout_still_proves(tmp_path: Path, prove) -> None:
    repo = _repo(tmp_path)
    body = "    if last_char('abc') != 'c':\n        pytest.fail('Timeout >5s')\n"
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(1, body)})

    result = prove.prove(repo, "main", False)

    assert result["verdict"] == "PROVEN", result
    assert result["named"] == ["test_mod.py::test_0"]


@needs_sigalrm
def test_a_hang_beside_an_assertion_that_catches_the_revert_still_proves(
    tmp_path: Path, prove, monkeypatch
) -> None:
    # Only the per-test bound is under test: a budget stop before test_last would
    # read INCONCLUSIVE on a loaded worker.
    monkeypatch.setattr(prove, "MUTATED_RUN_BUDGET_FLOOR_SECS", FALLBACK_TIMEOUT_SECS)
    repo = _repo(tmp_path)
    tests = _tests(1, _HANGS) + "\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": tests})

    result = prove.prove(repo, "main", False)

    assert result["verdict"] == "PROVEN", result
    assert result["named"] == ["test_mod.py::test_last"], "a timeout is not an assertion"


@pytest.mark.parametrize(("slowest", "bound"), [(0.0, 120), (3.7, 120), (30.0, 150)])
def test_the_mutated_test_bound_scales_the_slowest_baseline_test(
    slowest: float, bound: int
) -> None:
    assert _load_prove().mutated_test_timeout(slowest) == bound


@pytest.mark.parametrize(("wall", "budget"), [(0.0, 180), (17.0, 180), (45.0, 255)])
def test_the_mutated_run_budget_scales_the_baseline_run(wall: float, budget: int) -> None:
    assert _load_prove().mutated_run_budget(wall, 120) == budget


def test_a_hung_test_leaves_budget_for_the_tests_after_it() -> None:
    prove = _load_prove()
    test_timeout = prove.mutated_test_timeout(0.0)

    assert prove.mutated_run_budget(0.0, test_timeout) > test_timeout
