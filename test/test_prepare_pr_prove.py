"""Tests for the kirocrew-prepare-pr prove.py test-strength proof.

prove.py reverts a change's production hunks, keeps its test hunks, and re-runs
the changed test files.  These tests pin the four verdicts that matter and the
two ways the check could lie:

- A red mutated run caused only by collection errors is INCONCLUSIVE, not proof.
  A revert that removes a symbol a test imports makes every test fail and the
  exit code non-zero, which reads as proof while no assertion ran.
- An uncommitted edit to a file under proof is refused, because the verdict would
  describe committed code the caller is not looking at.

Also pins that per-hunk mode names the hunk no test catches, which whole-diff
mode cannot see.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from python_script_child import PythonScriptChild
from skill_script_helpers import no_bytecode

REPO_ROOT = Path(__file__).resolve().parent.parent
PROVE = str(
    REPO_ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "prove.py"
)

# A cold interpreter start per case, fanned out to several workers at once, stalls a
# whole shard (D8). So every prove.py run here goes through one child, and the group
# keeps the module, with the pytest runs prove.py starts, on one worker.
pytestmark = pytest.mark.xdist_group(name="prepare_pr_prove_child")

_PROVE_CHILD = PythonScriptChild(PROVE)


def _load_prove():
    """Import prove.py as a module for unit-level assertions on its helpers.

    Bytecode writing is disabled for the duration: prove.py lives inside the
    checked-out skill tree, so a plain import would leave a ``__pycache__``
    directory in the working copy -- a persistent side effect outside any tmp
    dir, which the blocking no-test-side-effects rule forbids.
    """
    sys.path.insert(0, str(Path(PROVE).parent))
    try:
        with no_bytecode():
            return importlib.import_module("prove")
    finally:
        sys.path.pop(0)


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


EXIT_PROVEN = 0
EXIT_NOTHING_TO_PROVE = 10
EXIT_NOT_PROVEN = 20
EXIT_INCONCLUSIVE = 21
EXIT_BASELINE_RED = 30
EXIT_ENV = 2


def _git_env() -> dict[str, str]:
    """The suite's env with no host git config and auto maintenance off.

    The module-scoped template below runs before the per-test git isolation does,
    so without this its commit would read the host's global and system config.
    """
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    env.update(git_maintenance_off_entries(env))
    return env


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_git_env(),
    )


_TEMPLATE: list[Path] = []


@pytest.fixture(scope="module", autouse=True)
def _repo_template(tmp_path_factory):
    """Build the base repo once per module; ``_repo`` copies it for each test.

    Safe to share because no test is handed the template, only a copy of it.
    """
    root = _build_repo(tmp_path_factory.mktemp("prove-seed"))
    _TEMPLATE.append(root)
    yield
    _TEMPLATE.remove(root)


def _repo(tmp_path: Path) -> Path:
    """A git repo on branch main with one production module and one test file."""
    repo = tmp_path / "repo"
    shutil.copytree(_TEMPLATE[-1], repo)
    return repo


def _build_repo(parent: Path) -> Path:
    repo = parent / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 2]\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    return repo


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


def test_per_hunk_names_the_hunk_no_test_catches(tmp_path: Path) -> None:
    """Whole-diff mode cannot see a partially-tested change; per-hunk can.

    Both buggy functions must exist on the BASE commit so the feature diff is two
    separate hunks in one file.  Introducing the second function on the branch
    would make the diff one large hunk and there would be nothing to attribute.
    """
    repo = tmp_path / "two"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    # Two independent off-by-ones, far enough apart to stay separate hunks.
    (repo / "mod.py").write_text(
        "def last_char(s):\n    return s[len(s) - 2]\n"
        + "\n" * 12
        + "def second_char(s):\n    return s[2]\n"
    )
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "two bugs")
    _git(repo, "checkout", "-q", "-b", "feature")

    (repo / "mod.py").write_text(
        "def last_char(s):\n    return s[len(s) - 1]\n"
        + "\n" * 12
        + "def second_char(s):\n    return s[1]\n"
    )
    # Only the first fix is covered.
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    )
    _git(repo, "commit", "-aqm", "fix both, test one")

    r = _run(repo, "--per-hunk")
    assert r.returncode == EXIT_NOT_PROVEN, r.stdout + r.stderr
    assert "uncaught: mod.py:" in r.stdout


def test_split_hunks_repeats_the_file_header_for_each_hunk() -> None:
    """Each emitted patch must carry its file header or git apply cannot place it."""
    prove = _load_prove()

    patch = (
        "diff --git a/mod.py b/mod.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/mod.py\n"
        "+++ b/mod.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-a\n"
        "+b\n"
        "@@ -20,2 +20,2 @@\n"
        "-c\n"
        "+d\n"
    )
    hunks = prove.split_hunks(patch)
    assert [label for label, _ in hunks] == ["mod.py:1", "mod.py:20"]
    for _, text in hunks:
        assert text.startswith("diff --git a/mod.py b/mod.py")
        assert text.count("@@ -") == 1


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

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return _Done()

    monkeypatch.setattr(prove.subprocess, "run", fake_run)
    prove.run_pytest(Path("/nonexistent"), ["test_mod.py"], tmp_path / "x.json")

    assert seen["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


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


def test_git_apply_feeds_the_patch_as_the_exact_bytes(monkeypatch, tmp_path: Path) -> None:
    """The revert and the restore must hand git apply the patch's own bytes.

    A text-mode pipe on Windows writes every ``\\n`` as ``\\r\\n``, so an LF patch
    reaches git as CRLF and no hunk applies to the LF files.  The fake below does
    what such a pipe does to a str input, so a text-mode caller fails here on any
    platform; a bytes caller passes through untouched.
    """
    prove = _load_prove()
    patch = "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-a\n+b\n"
    seen: list[bytes] = []

    def fake_run(cmd, **kwargs):
        data = kwargs.get("input")
        if isinstance(data, str) or kwargs.get("text") or kwargs.get("encoding"):
            data = str(data).replace("\n", "\r\n").encode("utf-8")
        seen.append(data)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(prove.subprocess, "run", fake_run)
    for args in (["-R"], []):
        r = prove._git_apply(args, patch, tmp_path)
        assert r.returncode == 0
    assert seen == [patch.encode("utf-8")] * 2
    assert all(b"\r" not in data for data in seen)


def test_a_crlf_production_file_round_trips_through_the_revert(tmp_path: Path) -> None:
    """A diff of a CRLF file must keep its CRs on the way to git apply.

    Capturing the diff in text mode reads it with universal newlines, which
    turns ``\\r\\n`` into ``\\n`` on every platform; the stripped patch does not
    match the file and the revert fails with "patch does not apply".
    """
    repo = tmp_path / "crlf"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / ".gitattributes").write_bytes(b"mod.py -text\n")
    (repo / "mod.py").write_bytes(b"def last_char(s):\r\n    return s[len(s) - 2]\r\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mod.py").write_bytes(b"def last_char(s):\r\n    return s[len(s) - 1]\r\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    )
    _git(repo, "commit", "-aqm", "fix off-by-one")

    r = _run(repo)
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr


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
# edits. Every kind but a file on a test path is reverted. A revert of prose or a frontend
# test that no test opens is unprovable, so a change whose other hunks are only those is a
# test-only change; an uncaught config or code revert still reads NOT_PROVEN. A test that
# opens the prose or the frontend test either catches its revert, which proves the change,
# or misses it, which reads NOT_PROVEN like any weak test.
_ADDED_TEST = (
    "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n\n\n"
    "def test_more():\n    assert last_char('xy') == 'x'\n"
)
_FIXED_TEST = (
    "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
)
_FIXED_MOD = "def last_char(s):\n    return s[len(s) - 1]\n"
_TEST_ONLY_LINE = "Proof: not provable -- test-only change"
_READER_PROVEN_LINE = "Proof: PROVEN test_mod.py::test_reads_the_file (head "
_FRONTEND_TEST = {"website/src/thing.test.ts": "export {};\n"}


def _a_test_that_reads(relative: str, word: str) -> str:
    """A test module whose one test passes only while *relative* holds *word*."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_reads_the_file():\n"
        f"    path = Path(__file__).parent / {relative!r}\n"
        f"    assert path.exists() and {word!r} in path.read_text(encoding='utf-8')\n"
    )


def _a_test_that_only_opens(relative: str) -> str:
    """A test module whose one test opens *relative* when it exists and checks nothing in it."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_opens_the_file():\n"
        f"    path = Path(__file__).parent / {relative!r}\n"
        "    text = path.read_text(encoding='utf-8') if path.exists() else ''\n"
        "    assert isinstance(text, str)\n"
    )


def _commit_files(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a test change and one other kind of hunk")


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
            "Proof: PROVEN test_mod.py::test_last (head ",
            id="code",
        ),
    ],
)
def test_each_kind_of_hunk_beside_a_test_change(
    tmp_path: Path, files: dict[str, str], expected_exit: int, expected_line, mode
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
