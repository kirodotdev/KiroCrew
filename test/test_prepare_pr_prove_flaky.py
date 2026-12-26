"""prove.py names a test only when it fails twice with the bug back.

A test that passes the baseline and fails once on the reverted tree may only be flaky
on the host. Each case here counts its own runs in a file outside the repository, so a
test can fail in exactly the run it chooses: run 1 is the baseline, run 2 the reverted
tree, run 3 the confirming re-run of the reverted tree.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from prepare_pr_prove_helpers import _repo_template  # noqa: F401 - autouse fixture
from prepare_pr_prove_helpers import (
    _FIXED_MOD,
    EXIT_BASELINE_RED,
    EXIT_INCONCLUSIVE,
    EXIT_NOT_PROVEN,
    EXIT_PROVEN,
    PROVE,
    _commit_files,
    _load_prove,
    _repo,
)
from python_script_child import PythonScriptChild

pytestmark = pytest.mark.xdist_group(name="prepare_pr_prove_child")

_PROVE_CHILD = PythonScriptChild(PROVE)


@pytest.fixture(scope="module", autouse=True)
def _prove_child():
    yield
    _PROVE_CHILD.close()


def _run(repo: Path) -> subprocess.CompletedProcess:
    return _PROVE_CHILD.run(["--base", "main"], cwd=str(repo))


def _tests(counter: Path, fail_in_run: int, consistent: int) -> str:
    """A test module: ``test_flaky`` fails only in run *fail_in_run*, then *consistent*
    tests that fail whenever the fix is reverted."""
    body = (
        "from pathlib import Path\n\n"
        "from mod import last_char\n\n"
        f"COUNTER = Path({str(counter)!r})\n\n\n"
        "def test_flaky():\n"
        "    run = int(COUNTER.read_text()) + 1 if COUNTER.exists() else 1\n"
        "    COUNTER.write_text(str(run))\n"
        f"    assert run != {fail_in_run}\n"
    )
    for n in range(consistent):
        body += f"\n\ndef test_last_{n}():\n    assert last_char('abc') == 'c'\n"
    return body


def _proof_line(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("Proof: ")]
    assert len(lines) == 1, stdout
    return lines[0]


def test_a_test_that_fails_reverted_only_once_is_not_named(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit_files(
        repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(tmp_path / "runs", 2, consistent=1)}
    )

    r = _run(repo)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert _proof_line(r.stdout).startswith("Proof: PROVEN test_mod.py::test_last_0 (head ")
    assert "two runs with the bug back: test_mod.py::test_flaky" in r.stdout
    assert (tmp_path / "runs").read_text() == "3", "the reverted tree ran a second time"


def test_a_change_whose_only_failing_test_is_flaky_is_not_proven(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit_files(
        repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(tmp_path / "runs", 2, consistent=0)}
    )

    r = _run(repo)

    assert r.returncode == EXIT_NOT_PROVEN, r.stdout + r.stderr
    assert "Proof: " not in r.stdout
    assert "two runs with the bug back: test_mod.py::test_flaky" in r.stdout


def test_the_five_names_go_to_tests_that_fail_every_time(tmp_path: Path) -> None:
    """The flaky test fails first, so a cap taken in failure order would name it."""
    repo = _repo(tmp_path)
    _commit_files(
        repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(tmp_path / "runs", 2, consistent=6)}
    )

    r = _run(repo)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    names = ", ".join(f"test_mod.py::test_last_{n}" for n in range(5))
    assert _proof_line(r.stdout).startswith(f"Proof: PROVEN {names} (head ")


def test_a_confirming_run_that_writes_no_report_is_an_environment_error(
    tmp_path: Path, monkeypatch
) -> None:
    """A killed confirming run must not turn the proving test into a flaky one."""
    prove = _load_prove()
    repo = _repo(tmp_path)
    _commit_files(
        repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(tmp_path / "runs", 0, consistent=1)}
    )
    real_run_pytest = prove.run_pytest

    def lose_the_confirming_report(worktree, test_files, report, *watched, **options):
        code = real_run_pytest(worktree, test_files, report, *watched, **options)
        if report.name.endswith("-again.json"):
            report.unlink()
        return code

    monkeypatch.setattr(prove, "run_pytest", lose_the_confirming_report)

    with pytest.raises(EnvironmentError, match="no usable report"):
        prove.prove(repo, "main", False)


def test_a_test_that_errors_in_the_confirming_run_is_inconclusive(tmp_path: Path) -> None:
    """Failing the first reverted run and erroring the second is not evidence either way."""
    repo = _repo(tmp_path)
    counter = tmp_path / "runs"
    _commit_files(
        repo,
        {
            "mod.py": _FIXED_MOD,
            "test_mod.py": (
                "from pathlib import Path\n\n"
                "from mod import last_char\n\n"
                f"COUNTER = Path({str(counter)!r})\n\n\n"
                "def test_last():\n"
                "    run = int(COUNTER.read_text()) + 1 if COUNTER.exists() else 1\n"
                "    COUNTER.write_text(str(run))\n"
                "    if run == 3:\n"
                "        raise RuntimeError('the run never reached its assertion')\n"
                "    assert last_char('abc') == 'c'\n"
            ),
        },
    )

    r = _run(repo)

    assert r.returncode == EXIT_INCONCLUSIVE, r.stdout + r.stderr
    assert "Proof: " not in r.stdout


def test_the_confirming_run_does_not_count_the_same_cut_details_twice(tmp_path: Path) -> None:
    """Both reverted runs raise the same 22 call errors; the cap keeps 20 of them.

    The flaky failure in the first reverted run makes prove.py run the tree again, and
    the confirming run cuts the same two details, so two are hidden, not four.
    """
    repo = _repo(tmp_path)
    body = _tests(tmp_path / "runs", 2, consistent=0) + (
        "\n\nimport pytest\n\n\n"
        '@pytest.mark.parametrize("n", range(22))\n'
        "def test_raises(n):\n"
        "    if last_char('abc') != 'c':\n"
        "        raise RuntimeError('the reverted helper')\n"
    )
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": body})

    r = _run(repo)

    assert r.returncode == EXIT_INCONCLUSIVE, r.stdout + r.stderr
    assert (tmp_path / "runs").read_text() == "3", "the reverted tree ran a second time"
    assert r.stdout.count("call error in test_mod.py::test_raises[") == 20
    assert "    2 more errors not shown" in r.stdout


def test_a_test_that_fails_the_baseline_once_is_still_baseline_red(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit_files(
        repo, {"mod.py": _FIXED_MOD, "test_mod.py": _tests(tmp_path / "runs", 1, consistent=1)}
    )

    r = _run(repo)

    assert r.returncode == EXIT_BASELINE_RED, r.stdout + r.stderr
    assert "Proof: " not in r.stdout
