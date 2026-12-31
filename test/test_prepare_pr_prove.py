"""Tests for the kirocrew-prepare-pr prove.py test-strength proof.

prove.py reverts a change's production hunks, keeps its test hunks, and re-runs
the changed test files.  These tests pin the four verdicts that matter and the
two ways the check could lie:

- A red mutated run caused only by collection errors is INCONCLUSIVE, not proof.
  A revert that removes a symbol a test imports makes every test fail and the
  exit code non-zero, which reads as proof while no assertion ran.
- An uncommitted edit to a file under proof is refused, because the verdict would
  describe committed code the caller is not looking at.

They also pin base resolution, bytecode and read-watch isolation, and how prose,
media, frontend files and other hunk kinds affect the verdict.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from prepare_pr_prove_helpers import _repo_template  # noqa: F401 - autouse fixture
from prepare_pr_prove_helpers import (
    _ADDED_TEST,
    _BLOB,
    _FIXED_LINE,
    _FIXED_MOD,
    _FIXED_TEST,
    _FRONTEND_TEST,
    _ICON,
    _ICON_PATH,
    _INSTALLER_BITMAP,
    _READER_PROVEN_LINE,
    _RECORDING,
    _SCREENSHOT,
    _TEST_ONLY_LINE,
    _WINDOWS_ICON,
    EXIT_BASELINE_RED,
    EXIT_ENV,
    EXIT_INCONCLUSIVE,
    EXIT_NOT_PROVEN,
    EXIT_NOTHING_TO_PROVE,
    EXIT_PROVEN,
    PROVE,
    _a_test_that_only_opens,
    _a_test_that_reads,
    _a_test_that_reads_bytes,
    _commit_files,
    _git,
    _load_prove,
    _repo,
)
from python_script_child import PythonScriptChild
from skill_script_helpers import no_bytecode

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# A cold interpreter start per case, fanned out to several workers at once, stalls a
# whole shard (D8). So every prove.py run here goes through one child, and the group
# keeps the module, with the pytest runs prove.py starts, on one worker.
pytestmark = pytest.mark.xdist_group(name="prepare_pr_prove_child")

_PROVE_CHILD = PythonScriptChild(PROVE)


def _load_reporter_plugin(tmp_path: Path):
    """Load the generated reporter plugin the way prove.py makes pytest load it.

    prove.py writes _REPORTER_PLUGIN to ``_prove_reporter.py`` and passes it to
    pytest with ``-p``, so importing it from a file here exercises the real load
    path rather than a synthetic namespace.
    """
    src = _load_prove()._REPORTER_PLUGIN
    path = tmp_path / "_prove_reporter.py"
    path.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("_prove_reporter_undertest", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Same posture as ``_load_prove``: a path-loaded module's bytecode goes to
    # ``sys.pycache_prefix``'s mirror of ``tmp_path`` -- a per-user cache entry
    # keyed on a directory pytest deletes minutes later. prove.py itself runs
    # pytest with bytecode off; loading its reporter the same way leaves nothing.
    with no_bytecode():
        spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module", autouse=True)
def _prove_child():
    """Stop the module's one prove.py child after its last case."""
    yield
    _PROVE_CHILD.close()


def _run(repo: Path, *extra: str) -> subprocess.CompletedProcess:
    return _PROVE_CHILD.run(["--base", "main", *extra], cwd=str(repo))


def test_a_test_that_catches_the_reintroduced_bug_is_proven(tmp_path: Path) -> None:
    """Also pins the stale-bytecode guard.

    The reverted line (``- 1`` to ``- 2``) is the SAME byte length as the
    original, which is half of CPython's (mtime, size) ``.pyc`` invalidation key.
    Without ``PYTHONDONTWRITEBYTECODE`` the baseline run's cached bytecode is
    reused when the revert lands in the same mtime tick, the mutation never
    reaches the interpreter, and this strong test reports NOT_PROVEN.  Keep the
    lengths equal.
    """
    repo = _repo(tmp_path)
    # Fix the off-by-one, and assert the boundary the fix changes.
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 1]\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    )
    _git(repo, "commit", "-aqm", "fix off-by-one")

    r = _run(repo)
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert "PROVEN" in r.stdout


def test_a_test_file_with_a_non_ascii_name_is_proven(tmp_path: Path) -> None:
    """Line output C-quotes ``test_modé.py``, and the quoted spelling is not a
    test path, so reading it that way reports NOTHING_TO_PROVE."""
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 1]\n")
    (repo / "test_modé.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fix off-by-one, test in a non-ASCII file")

    r = _run(repo)
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert "test_modé.py" in r.stdout


def test_a_test_that_passes_with_the_bug_back_is_not_proven(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    # Same real fix, but the test asserts something the fix does not affect, so it
    # stays green once the bug is reintroduced.
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 1]\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_returns_a_str():\n"
        "    assert isinstance(last_char('abc'), str)\n"
    )
    _git(repo, "commit", "-aqm", "fix off-by-one with a weak test")

    r = _run(repo)
    assert r.returncode == EXIT_NOT_PROVEN, r.stdout + r.stderr
    assert "NOT_PROVEN" in r.stdout


def test_collection_errors_alone_are_inconclusive_not_proof(tmp_path: Path) -> None:
    """The guard against reading a broken revert as evidence.

    Here the change ADDS the symbol the test imports, so reverting it makes the
    test module fail to import.  Every test errors at collection and pytest exits
    non-zero -- the shape that looks like proof.  No assertion ever ran, so the
    verdict must not be PROVEN.
    """
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text(
        "def last_char(s):\n    return s[len(s) - 1]\n\n\ndef first_char(s):\n    return s[0]\n"
    )
    (repo / "test_mod.py").write_text(
        "from mod import first_char\n\n\ndef test_first():\n    assert first_char('abc') == 'a'\n"
    )
    _git(repo, "commit", "-aqm", "add first_char")

    r = _run(repo)
    assert r.returncode == EXIT_INCONCLUSIVE, r.stdout + r.stderr
    assert "INCONCLUSIVE" in r.stdout
    assert "PROVEN:" not in r.stdout
    assert "only errored (at collection)" in r.stdout
    assert "collect error in test_mod.py: ImportError" in r.stdout


def test_production_only_change_has_nothing_to_prove(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 1]\n")
    _git(repo, "commit", "-aqm", "fix with no test")

    r = _run(repo)
    assert r.returncode == EXIT_NOTHING_TO_PROVE, r.stdout + r.stderr


def test_test_only_change_has_nothing_to_prove(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n"
        "    assert last_char('abc') == 'b'\n\n\ndef test_more():\n"
        "    assert last_char('xy') == 'x'\n"
    )
    _git(repo, "commit", "-aqm", "more tests only")

    r = _run(repo)
    assert r.returncode == EXIT_NOTHING_TO_PROVE, r.stdout + r.stderr


def test_a_red_baseline_is_refused_before_mutating(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 1]\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_wrong():\n    assert last_char('abc') == 'z'\n"
    )
    _git(repo, "commit", "-aqm", "fix plus an already-failing test")

    r = _run(repo)
    assert r.returncode == EXIT_BASELINE_RED, r.stdout + r.stderr


def _an_interpreter_without_pytest(root: Path) -> Path:
    """A bare virtual environment's interpreter: the standard library and nothing else."""
    venv = root / "bare-venv"
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", "--without-pip", str(venv)],
        check=True,
        capture_output=True,
        cwd=str(root),
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def test_an_interpreter_without_pytest_is_an_environment_error(tmp_path: Path) -> None:
    """pytest that never starts says nothing about the tests, so it is no red baseline."""
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text(_FIXED_MOD)
    (repo / "test_mod.py").write_text(_FIXED_TEST)
    _git(repo, "commit", "-aqm", "fix off-by-one")
    python = _an_interpreter_without_pytest(tmp_path)

    r = subprocess.run(
        [str(python), PROVE, "--base", "main"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )

    assert r.returncode == EXIT_ENV, r.stdout + r.stderr
    assert "BASELINE_RED" not in r.stdout
    assert str(python) in r.stderr
    assert "No module named pytest" in r.stderr


def test_a_changed_test_file_that_holds_no_test_is_an_environment_error(
    tmp_path: Path,
) -> None:
    """pytest exits 5 when it collects nothing; no test failed, so the baseline is not red."""
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text(_FIXED_MOD)
    (repo / "test_helpers.py").write_text("EXPECTED = 'c'\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fix off-by-one with a helper and no test")

    r = _run(repo)

    assert r.returncode == EXIT_ENV, r.stdout + r.stderr
    assert "BASELINE_RED" not in r.stdout
    assert "no test" in r.stderr


def test_a_session_hook_that_fails_a_passing_run_is_a_red_baseline(tmp_path: Path) -> None:
    """pytest exits 1 with every test passed when a hook fails the session; that is red."""
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text(_FIXED_MOD)
    (repo / "test").mkdir()
    (repo / "test" / "conftest.py").write_text(
        "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 1\n"
    )
    (repo / "test" / "test_mod.py").write_text(_FIXED_TEST)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fix off-by-one under a hook that fails the session")

    r = _run(repo)

    assert r.returncode == EXIT_BASELINE_RED, r.stdout + r.stderr


def test_uncommitted_edits_in_files_under_proof_are_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 1]\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    )
    _git(repo, "commit", "-aqm", "fix off-by-one")
    # Working-tree edit the proof would silently ignore.
    (repo / "mod.py").write_text("def last_char(s):\n    return 'zzz'\n")

    r = _run(repo)
    assert r.returncode == EXIT_ENV, r.stdout + r.stderr
    assert "uncommitted" in r.stderr


def test_pytest_runs_with_bytecode_writing_disabled(monkeypatch, tmp_path: Path) -> None:
    """Pins the stale-bytecode guard by contract rather than by racing it.

    The bug it prevents only fires when a revert lands in the same filesystem
    mtime tick as the baseline run, so an end-to-end test cannot reliably observe
    it -- removing the guard leaves the suite green most of the time.  Asserting
    the interpreter is launched with bytecode writing off is deterministic and
    fails the moment the guard is dropped.
    """
    prove = _load_prove()
    seen: dict = {}

    class _Done:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return _Done()

    monkeypatch.setattr(prove.subprocess, "run", fake_run)
    prove.run_pytest(Path("/nonexistent"), ["test_mod.py"], tmp_path / "x.json")

    assert seen["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


def test_a_run_retains_only_the_last_stderr_line_within_the_cap(
    monkeypatch, tmp_path: Path
) -> None:
    """Every run's stderr stays on disk until the proof ends, so only the line read is kept."""
    prove = _load_prove()
    last_line = "E" * (prove._MAX_STDERR_TAIL_CHARS * 2)

    class _Done:
        returncode = 2
        stderr = "noise\n" * 1000 + last_line + "\n\n"

    monkeypatch.setattr(prove.subprocess, "run", lambda cmd, **kwargs: _Done())
    report = tmp_path / "x.json"
    prove.run_pytest(Path("/nonexistent"), ["test_mod.py"], report)

    kept = prove._stderr_file(report).read_text(encoding="utf-8")
    assert kept == last_line[: prove._MAX_STDERR_TAIL_CHARS]


def test_a_non_python_production_file_is_still_reverted(tmp_path: Path) -> None:
    """A mixed change must revert its config hunk, not just its Python.

    Restricting production to ``.py`` would leave the config standing during the
    mutation, so a change whose behaviour lives in JSON could report PROVEN on a
    mutation that never touched the thing under test.
    """
    repo = tmp_path / "mixed"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "limits.json").write_text('{"max": 1}\n')
    (repo / "mod.py").write_text(
        "import json\n\n\ndef limit():\n" "    return json.load(open('limits.json'))['max']\n"
    )
    (repo / "test_mod.py").write_text(
        "from mod import limit\n\n\ndef test_one():\n    assert limit() == 1\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    # The whole behaviour change lives in the JSON.
    (repo / "limits.json").write_text('{"max": 9}\n')
    (repo / "test_mod.py").write_text(
        "from mod import limit\n\n\ndef test_nine():\n    assert limit() == 9\n"
    )
    _git(repo, "commit", "-aqm", "raise the limit")

    r = _run(repo)
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr


def test_an_unexpectedly_passing_strict_xfail_is_not_proof(tmp_path: Path) -> None:
    """A strict xfail that flips to pass is reported failed at phase call.

    Nothing asserted the reverted bug in that case, so counting it would
    manufacture proof out of an xfail flip.
    """
    plugin = _load_reporter_plugin(tmp_path)

    class _Report:
        nodeid = "test_mod.py::test_flips"
        when = "call"
        outcome = "failed"
        wasxfail = "reason: strict xfail passed"
        failed = True

    plugin.pytest_runtest_logreport(_Report())
    assert plugin._counts["failures"] == 0
    assert plugin._counts["tests_run"] == 1


def test_an_option_like_base_cannot_suppress_the_diff(tmp_path: Path) -> None:
    """A ``--base`` that looks like a git option must not fake NOTHING_TO_PROVE.

    Without ``--`` in the merge-base arguments, git parses ``--octopus`` as an
    option, merge-base returns HEAD, and the resulting empty diff reports
    NOTHING_TO_PROVE for a change that has plenty to prove — a silent false
    negative in the one tool whose job is to catch silent false negatives.
    """
    repo = tmp_path / "inject"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("def bump(n):\n    return n - 1\n")
    (repo / "test_mod.py").write_text(
        "from mod import bump\n\n\ndef test_bump():\n    assert bump(3) == 2\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mod.py").write_text("def bump(n):\n    return n + 1\n")
    (repo / "test_mod.py").write_text(
        "from mod import bump\n\n\ndef test_bump():\n    assert bump(3) == 4\n"
    )
    _git(repo, "commit", "-aqm", "fix the sign")

    r = _run(repo, "--base=--octopus")
    # The verdict must not be NOTHING_TO_PROVE: either the ref is rejected
    # (EXIT_ENV) or it resolves normally, but the diff is never silently empty.
    assert r.returncode != EXIT_NOTHING_TO_PROVE, r.stdout + r.stderr


def test_a_branch_name_base_reads_its_origin_copy(tmp_path: Path) -> None:
    """``--base main`` diffs against ``origin/main``, as the other prepare-pr scripts read it.

    The clone's local ``main`` sits one commit behind its remote, and that commit
    adds a test file. The change under proof edits only a doc. Diffing against the
    local branch would count the remote's test file as part of the change; diffing
    against ``origin/main`` finds no test file at all. ``prove()`` runs in this
    process and returns before it would start a pytest child.
    """
    upstream = _repo(tmp_path)
    _git(upstream, "checkout", "-q", "main")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(upstream), str(clone))
    _git(clone, "config", "user.email", "prove@test")
    _git(clone, "config", "user.name", "prove")
    (upstream / "test_other.py").write_text("def test_other():\n    assert True\n")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-qm", "main moves on")
    _git(clone, "fetch", "-q", "origin")
    _git(clone, "checkout", "-q", "-b", "feature", "origin/main")
    (clone / "NOTES.md").write_text("notes\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "docs only")

    result = _load_prove().prove(clone, "main", per_hunk=False)

    assert result["reason"] == "the change adds or edits no test file", result


@pytest.mark.parametrize("spelling", ["HEAD", "HEAD~1", "main~1", "refs/heads/main", "commit-id"])
def test_only_an_exact_branch_name_is_read_from_origin(tmp_path: Path, spelling: str) -> None:
    """Every other ``--base`` spelling reaches ``merge-base`` as given.

    A clone has ``refs/remotes/origin/HEAD``, so a probe that evaluated ``~``
    under the remote prefix would read ``HEAD~1`` as ``origin/HEAD~1``: the
    parent of the remote's default branch, not of this branch's tip. The remote
    branch gets a second commit so that such a parent exists.
    """
    upstream = _repo(tmp_path)
    _git(upstream, "checkout", "-q", "main")
    _git(upstream, "commit", "-q", "--allow-empty", "-m", "main moves on")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(upstream), str(clone))
    _git(clone, "config", "user.email", "prove@test")
    _git(clone, "config", "user.name", "prove")
    _git(clone, "commit", "-q", "--allow-empty", "-m", "local work")
    prove = _load_prove()
    if spelling == "commit-id":
        spelling = prove._git_ok(["rev-parse", "HEAD~1"], clone).strip()

    assert prove.resolve_base(clone, "main") == "refs/remotes/origin/main"
    assert prove.resolve_base(clone, spelling) == spelling


def test_importing_prove_leaves_no_bytecode_in_the_checkout(monkeypatch, tmp_path: Path) -> None:
    """``_load_prove`` must not write ``__pycache__`` into the skill tree.

    prove.py sits in the checked-out source tree, so an ordinary import drops a
    .pyc beside it that outlives the run -- the same bytecode pollution the
    script itself guards against when it launches pytest.

    The two lines of setup are load-bearing, and both come from this test having
    failed the release gate. Asserting only that the file is ABSENT measures the
    ambient filesystem rather than this loader: the gate runs all 59k tests in
    one process tree, and anything else that imports from that directory leaves
    residue this would then blame on ``_load_prove``. And because ``sys.modules``
    caches ``prove``, a run where something imported it first makes
    ``_load_prove`` a no-op -- the assertion then passes while exercising
    nothing, which is the worse of the two failure directions. Evicting the
    module and pointing the cache at a fresh directory make the import real and
    the verdict this loader's own.

    The cache location is ``sys.pycache_prefix`` -- the same seam the rootdir
    conftest uses to send every import's bytecode to the per-user cache -- pinned
    for this test to a directory under ``tmp_path``. That is what keeps the test
    itself honest: without it the test would unlink and byte-for-byte restore
    whatever ``.pyc`` sits at the ambient cache path, which is a write to the
    operator's real cache tree on every run. With the prefix under ``tmp_path``
    there is nothing pre-existing to remove or restore, and a regression (a
    ``_load_prove`` that
    stops disabling bytecode) shows up as a file under ``tmp_path``, never as one
    on someone's disk.
    """
    prefix = tmp_path / "pycache"
    monkeypatch.setattr(sys, "pycache_prefix", str(prefix))
    cache = Path(importlib.util.cache_from_source(PROVE))
    assert cache.resolve().is_relative_to(
        prefix.resolve()
    ), f"the bytecode cache path {cache} is not under {prefix}"
    assert not cache.exists()
    sys.modules.pop("prove", None)

    module = _load_prove()

    cached = getattr(module, "__cached__", None)
    assert cached, "expected __cached__ to be set"
    assert Path(cached) == cache, f"cache path moved: {cached} is not {cache}"
    assert not cache.exists(), f"import wrote bytecode to {cached}"
    assert not prefix.exists(), f"import wrote bytecode under {prefix}"


def test_a_call_phase_exception_is_not_proof(tmp_path: Path) -> None:
    """Reverting production can break the call itself; that is not an assertion.

    Removing a method makes the test raise AttributeError mid-call. The run is
    red and no assertion ever ran, so counting it would be the same false-proof
    the collection-error case already guards against.
    """
    repo = tmp_path / "raises"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("class Thing:\n    pass\n")
    (repo / "test_mod.py").write_text(
        "from mod import Thing\n\n\ndef test_exists():\n    assert Thing() is not None\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mod.py").write_text("class Thing:\n    def bump(self):\n        return 1\n")
    (repo / "test_mod.py").write_text(
        "from mod import Thing\n\n\ndef test_bump():\n    assert Thing().bump() == 1\n"
    )
    _git(repo, "commit", "-aqm", "add bump")

    r = _run(repo)
    assert r.returncode == EXIT_INCONCLUSIVE, r.stdout + r.stderr
    # The report names the phase and the exception, so the author knows to assert on
    # the value instead; a call-phase error is not a collection error.
    assert "at call with an exception that is not an assertion" in r.stdout
    assert "at collection" not in r.stdout
    assert "call error in test_mod.py::test_bump: AttributeError" in r.stdout


def test_a_phase_past_the_detail_cap_is_still_named(tmp_path: Path) -> None:
    """The reporter keeps only the first 20 error details, but every error's phase.

    Twenty-one setup errors fill the cap before the one call error, so a reason built
    from the kept details alone would say setup only and drop the advice to assert on
    the value. The cut details are counted under the revert.
    """
    repo = tmp_path / "capped"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("class Thing:\n    pass\n")
    (repo / "test_mod.py").write_text(
        "from mod import Thing\n\n\ndef test_exists():\n    assert Thing() is not None\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mod.py").write_text("class Thing:\n    def bump(self):\n        return 1\n")
    (repo / "test_mod.py").write_text(
        "import pytest\n"
        "from mod import Thing\n\n\n"
        "@pytest.fixture\n"
        "def bumped():\n    return Thing().bump()\n\n\n"
        '@pytest.mark.parametrize("n", range(21))\n'
        "def test_setup(bumped, n):\n    assert bumped == 1\n\n\n"
        "def test_call():\n    assert Thing().bump() == 1\n"
    )
    _git(repo, "commit", "-aqm", "add bump")

    r = _run(repo)
    assert r.returncode == EXIT_INCONCLUSIVE, r.stdout + r.stderr
    assert "in setup, at call with an exception that is not an assertion" in r.stdout
    assert "assert on the value the bug changes" in r.stdout
    assert r.stdout.count("setup error in test_mod.py::test_setup[") == 20
    assert "2 more errors not shown" in r.stdout


def test_an_error_detail_names_the_exception_type_line(tmp_path: Path) -> None:
    """A multi-line exception message continues on more "E" lines after the type line.

    The detail is the first line of the last such run: the final exception of a chain,
    by its type. A report whose text cannot be rendered gives an empty detail rather
    than failing the pytest hook it runs in.
    """
    plugin = _load_reporter_plugin(tmp_path)

    class _Report:
        longreprtext = (
            "    def test_x():\n"
            '>       raise KeyError("a")\n'
            "E       KeyError: 'a'\n"
            "\n"
            "During handling of the above exception, another exception occurred:\n"
            '>       raise ValueError("first line\\nsecond line")\n'
            "E       ValueError: first line\n"
            "E       second line\n"
            "\n"
            "test_x.py:3: ValueError\n"
        )

    class _Unrenderable:
        @property
        def longreprtext(self):
            raise RuntimeError("cannot render")

    assert plugin._error_text(_Report()) == "ValueError: first line"
    assert plugin._error_text(_Unrenderable()) == ""


def test_an_unmet_pytest_raises_still_counts_as_proof(tmp_path: Path) -> None:
    """pytest.fail / an unmet pytest.raises is a deliberate test judgement.

    Both surface as Failed rather than AssertionError, so the assertion filter
    must admit them or the common raises-based bug test would read INCONCLUSIVE.
    """
    repo = tmp_path / "guard"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("def check(n):\n    return n\n")
    (repo / "test_mod.py").write_text(
        "from mod import check\n\n\ndef test_ok():\n    assert check(1) == 1\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    # The fix adds validation; the test proves it with pytest.raises.
    (repo / "mod.py").write_text(
        "def check(n):\n    if n < 0:\n        raise ValueError('negative')\n    return n\n"
    )
    (repo / "test_mod.py").write_text(
        "import pytest\n\nfrom mod import check\n\n\n"
        "def test_rejects_negative():\n"
        "    with pytest.raises(ValueError):\n        check(-1)\n"
    )
    _git(repo, "commit", "-aqm", "reject negatives")

    r = _run(repo)
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr


@pytest.mark.parametrize("doc", ["README.md", "café.md"])
def test_a_doc_hunk_does_not_drive_not_proven(tmp_path: Path, doc: str) -> None:
    """A doc hunk no test reads is no gap in the tests, so --per-hunk must not call it uncaught.

    This repo mandates same-commit spec updates, so treating a doc hunk as an
    uncaught production hunk would make attribution mode red on every compliant
    change and bury the real uncaught code hunks. ``café.md`` pins the hunk
    header: git C-quotes a non-ASCII name there unless quoting is off, and the
    quoted header names no doc file.
    """
    repo = tmp_path / "docs"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("def bump(n):\n    return n - 1\n")
    (repo / doc).write_text("bump decrements\n", encoding="utf-8")
    (repo / "test_mod.py").write_text(
        "from mod import bump\n\n\ndef test_bump():\n    assert bump(3) == 2\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mod.py").write_text("def bump(n):\n    return n + 1\n")
    (repo / doc).write_text("bump increments\n", encoding="utf-8")
    (repo / "test_mod.py").write_text(
        "from mod import bump\n\n\ndef test_bump():\n    assert bump(3) == 4\n"
    )
    _git(repo, "commit", "-aqm", "fix sign and doc")

    r = _run(repo, "--per-hunk")
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    # Reported, but as its own bucket -- never as an uncaught production hunk.
    assert f"unprovable: {doc}" in r.stdout, r.stdout
    assert "uncaught" not in r.stdout, r.stdout


def test_the_default_base_is_the_remote_branch_even_beside_a_local_namesake(
    tmp_path: Path,
) -> None:
    """A local branch named ``origin/main`` does not stand in for the remote base.

    git resolves a short ``origin/main`` to ``refs/heads/origin/main`` before
    ``refs/remotes/origin/main``. Here that local branch sits one commit behind the
    remote, whose newer commit adds a test file, and the change under proof edits
    only a doc. Diffing against the local namesake would count the remote's test
    file as part of the change. ``prove()`` runs in this process and returns
    before it would start a pytest child.
    """
    upstream = _repo(tmp_path)
    _git(upstream, "checkout", "-q", "main")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(upstream), str(clone))
    _git(clone, "config", "user.email", "prove@test")
    _git(clone, "config", "user.name", "prove")
    (upstream / "test_other.py").write_text("def test_other():\n    assert True\n")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-qm", "main moves on")
    _git(clone, "fetch", "-q", "origin")
    _git(clone, "branch", "origin/main", "main")
    _git(clone, "checkout", "-q", "-b", "feature", "refs/remotes/origin/main")
    (clone / "NOTES.md").write_text("notes\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "docs only")
    prove = _load_prove()

    result = prove.prove(clone, prove.DEFAULT_BASE, per_hunk=False)

    assert result["reason"] == "the change adds or edits no test file", result


# Each kind of changed path prove() classifies, beside a Python test the change adds or
# edits. Every kind but a file on a test path is reverted, a file with no text hunk (binary
# or empty) as a whole in both modes. A revert of prose, a frontend test or a media file
# that no test opens is unprovable, so a change whose other hunks are only those is a
# test-only change; an uncaught config or code revert still reads NOT_PROVEN. A test that
# opens the prose, the frontend test or the media file either catches its revert, which
# proves the change, or misses it, which reads NOT_PROVEN like any weak test.
@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
@pytest.mark.parametrize(
    ("files", "expected_exit", "expected_line"),
    [
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "README.md": "notes\n"},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="prose",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "docs/guide.rst": "guide\n"},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="prose-under-docs",
        ),
        pytest.param(
            {
                "test_mod.py": _a_test_that_reads("NOTES.md", "increments"),
                "NOTES.md": "bump increments\n",
            },
            EXIT_PROVEN,
            _READER_PROVEN_LINE,
            id="prose-a-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _a_test_that_only_opens("NOTES.md"), "NOTES.md": "bump increments\n"},
            EXIT_NOT_PROVEN,
            None,
            id="prose-a-weak-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, **_FRONTEND_TEST},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="frontend-test",
        ),
        pytest.param(
            {
                "test_mod.py": _a_test_that_reads("website/src/thing.test.ts", "export"),
                **_FRONTEND_TEST,
            },
            EXIT_PROVEN,
            _READER_PROVEN_LINE,
            id="frontend-test-a-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _a_test_that_only_opens("website/src/thing.test.ts"), **_FRONTEND_TEST},
            EXIT_NOT_PROVEN,
            None,
            id="frontend-test-a-weak-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "README.md": "notes\n", **_FRONTEND_TEST},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="prose-and-frontend-test",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "test/fixtures/data.json": "{}\n"},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="file-on-a-test-path",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "limits.json": '{"max": 9}\n'},
            EXIT_NOT_PROVEN,
            None,
            id="config-no-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _FIXED_TEST, "mod.py": _FIXED_MOD},
            EXIT_PROVEN,
            _FIXED_LINE,
            id="code",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, **_SCREENSHOT},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="screenshot",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "README.md": "notes\n", **_SCREENSHOT},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="screenshot-and-prose",
        ),
        pytest.param(
            {"test_mod.py": _FIXED_TEST, "mod.py": _FIXED_MOD, **_SCREENSHOT},
            EXIT_PROVEN,
            _FIXED_LINE,
            id="screenshot-beside-code",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, **_RECORDING},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="recording",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, **_WINDOWS_ICON},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="windows-icon",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, **_INSTALLER_BITMAP},
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="bitmap",
        ),
        pytest.param(
            {"test_mod.py": _a_test_that_reads(_ICON_PATH, "<svg"), _ICON_PATH: _ICON},
            EXIT_PROVEN,
            _READER_PROVEN_LINE,
            id="shipped-svg-a-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _a_test_that_reads_bytes("blob.bin", _BLOB), "blob.bin": _BLOB},
            EXIT_PROVEN,
            _READER_PROVEN_LINE,
            id="binary-a-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _ADDED_TEST, "blob.bin": _BLOB},
            EXIT_NOT_PROVEN,
            None,
            id="binary-no-test-reads",
        ),
        pytest.param(
            {"test_mod.py": _a_test_that_reads("pkg/__init__.py", ""), "pkg/__init__.py": ""},
            EXIT_PROVEN,
            _READER_PROVEN_LINE,
            id="empty-file-a-test-needs",
        ),
    ],
)
def test_each_kind_of_hunk_beside_a_test_change(
    tmp_path: Path, files: dict[str, str | bytes], expected_exit: int, expected_line, mode
) -> None:
    repo = _repo(tmp_path)
    _commit_files(repo, files)

    r = _run(repo, *mode)

    assert r.returncode == expected_exit, r.stdout + r.stderr
    lines = r.stdout.rstrip().splitlines()
    if expected_line is None:
        assert not any(line.startswith("Proof:") for line in lines), r.stdout
    else:
        assert lines[-1].startswith(expected_line), r.stdout


def test_per_hunk_calls_prose_and_a_frontend_test_no_test_reads_unprovable(
    tmp_path: Path,
) -> None:
    """Beside a caught code hunk, neither is called uncaught; each is reported on its own."""
    repo = _repo(tmp_path)
    _commit_files(
        repo,
        {
            "test_mod.py": _FIXED_TEST,
            "mod.py": _FIXED_MOD,
            "README.md": "last_char returns the last character\n",
            **_FRONTEND_TEST,
        },
    )

    r = _run(repo, "--per-hunk")

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert "unprovable: README.md:1" in r.stdout, r.stdout
    assert "unprovable: website/src/thing.test.ts:1" in r.stdout, r.stdout
    assert "uncaught" not in r.stdout, r.stdout


def test_the_read_watch_never_raises_and_names_only_a_watched_path(
    tmp_path: Path, monkeypatch
) -> None:
    """The reporter's audit hook sees every open in the test run, and one that raised would
    fail that open, so whatever it is handed it returns quietly. Loaded with nothing to
    watch, the plugin installs no hook here; the function is called directly."""
    monkeypatch.delenv("PROVE_WATCHED", raising=False)
    reporter = _load_reporter_plugin(tmp_path)
    notes = tmp_path / "NOTES.md"
    notes.write_text("notes\n", encoding="utf-8")
    key = os.path.normcase(os.path.realpath(notes))
    monkeypatch.setattr(reporter, "_WATCHED", {key: "NOTES.md"})
    monkeypatch.setattr(reporter, "_WATCHED_NAMES", frozenset({os.path.basename(key)}))
    note = reporter._note_an_open_of_a_watched_file

    for args in ((), (7, "r", 0), (None,), (b"\xff/NOTES.md", "rb", 0)):
        note("open", args)
    note("open", (str(tmp_path / "OTHER.md"), "r", 0))
    note("os.listdir", (str(notes),))
    assert reporter._counts["opened"] == []

    note("open", (os.fsencode(notes), "rb", 0))
    note("open", (str(notes), "r", 0))
    assert reporter._counts["opened"] == ["NOTES.md"]


def test_a_report_that_cannot_name_what_was_opened_is_an_environment_error(
    tmp_path: Path,
) -> None:
    """Read as "nothing opened", it would call a weak reader's missed revert unprovable."""
    prove = _load_prove()
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{", encoding="utf-8")
    no_list = tmp_path / "no-list.json"
    no_list.write_text('{"failures": 0, "errors": 0, "tests_run": 1}', encoding="utf-8")
    readable = tmp_path / "readable.json"
    readable.write_text('{"opened": ["NOTES.md", 3]}', encoding="utf-8")

    for report in (tmp_path / "missing.json", corrupt, no_list):
        with pytest.raises(EnvironmentError):
            prove.read_opened(report)
    assert prove.read_opened(readable) == ["NOTES.md"]


def test_media_is_production_that_needs_no_python_test() -> None:
    prove = _load_prove()
    media = [
        "temp-screenshots/after.PNG",
        "website/public/icon.svg",
        "a.jpg",
        "b.jpeg",
        "c.gif",
        "d.webp",
        "e.webm",
        "f.mp4",
        "g.MOV",
        "website/electron/icon.ico",
        "installer-header.BMP",
    ]

    prod, tests = prove.classify([*media, "blob.bin", "mod.py", "test_mod.py"])

    assert prod == [*media, "blob.bin", "mod.py"]
    assert tests == ["test_mod.py"]
    assert all(prove.needs_no_python_test(p) and prove.is_docs_or_config(p) for p in media)
    assert not prove.needs_no_python_test("blob.bin")
    assert not prove.is_docs_or_config("blob.bin")


def test_docs_with_a_screenshot_and_no_test_print_the_docs_reason(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit_files(repo, {"README.md": "the new flow\n", **_SCREENSHOT})

    r = _run(repo)

    assert r.returncode == EXIT_NOTHING_TO_PROVE, r.stdout + r.stderr
    assert r.stdout.rstrip().splitlines()[-1] == "Proof: not provable -- docs or config only"


def _a_glob_named_module_and_its_test(repo: Path, also: dict[str, str]) -> None:
    """``te[s]t_mod.py`` is added and a new test reads it, with the files in *also*.
    Read as a glob, that name also matches ``test_mod.py``."""
    _commit_files(
        repo,
        {
            "te[s]t_mod.py": "fixed\n",
            "test_reader.py": _a_test_that_reads("te[s]t_mod.py", "fixed"),
            **also,
        },
    )


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
def test_a_production_path_holding_glob_characters_reverts_that_file_alone(
    tmp_path: Path, mode
) -> None:
    """The change edits the test ``test_mod.py`` too; its hunk is no production revert."""
    repo = _repo(tmp_path)
    touched = (repo / "test_mod.py").read_text(encoding="utf-8") + "\n# touched\n"
    _a_glob_named_module_and_its_test(repo, {"test_mod.py": touched})

    r = _run(repo, *mode)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert "test_mod.py:" not in r.stdout


@pytest.mark.parametrize("mode", ["GIT_GLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"])
def test_a_callers_pathspec_mode_does_not_break_the_literal_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """git refuses `--literal-pathspecs` beside another global mode; the proof drops it."""
    repo = _repo(tmp_path)
    _a_glob_named_module_and_its_test(repo, {})
    monkeypatch.setenv(mode, "1")

    r = _run(repo, "--per-hunk")

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr


def test_an_edit_a_glob_would_match_does_not_block_the_proof(tmp_path: Path) -> None:
    """An uncommitted edit to ``test_mod.py``, which this change leaves alone, is not an
    edit to a file under proof."""
    repo = _repo(tmp_path)
    _a_glob_named_module_and_its_test(repo, {})
    (repo / "test_mod.py").write_text("# an edit not under proof\n", encoding="utf-8")

    r = _run(repo)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
