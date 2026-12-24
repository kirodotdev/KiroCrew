"""Guard 3 (``main-tests``) is green only on a complete run (``rf_switch_guards_g3``).

Each test plants one run: a tiny repository whose main commit holds the test files, and
a fake pytest that writes a chosen junit report and exit code, as pytest does when a
main copy fails to import, every test of a file skips, or the run stops early. The real
guard then copies main's files, runs the fake and judges the report.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

REPO = Path(__file__).resolve().parents[1]


def _script(name: str) -> ModuleType:
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


g = _script("rf_switch_guards")
gr = _script("rf_switch_guards_repin")
DATA = g.load_data()
FILES = ("test/test_a.py", "test/test_b.py")
WHY = "the merge-base of HEAD and refs/remotes/origin/main (planted)"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    ).stdout.strip()


def _junit(*cases: tuple[str, str, str]) -> str:
    """A junit report (``xunit1``) of (classname, name, outcome) testcases."""
    child = {
        "pass": "",
        "fail": '<failure message="assert 0">E assert 0</failure>',
        "error": '<error message="collection failure">E ModuleNotFoundError</error>',
        "setup": '<error message="failed on setup with &quot;E boom&quot;">E boom</error>',
        "teardown": '<error message="failed on teardown with &quot;E boom&quot;">E boom</error>',
        "skip": '<skipped type="pytest.skip" message="planted">skip</skipped>',
    }
    body = "".join(
        f'<testcase classname="{cls}" name="{name}" time="0">{child[outcome]}</testcase>'
        for cls, name, outcome in cases
    )
    return f'<testsuites><testsuite name="pytest">{body}</testsuite></testsuites>'


def _all_pass() -> str:
    return _junit(
        ("test.test_a__on_main", "test_a", "pass"), ("test.test_b__on_main", "test_b", "pass")
    )


@pytest.fixture
def planted(tmp_path: Path, monkeypatch) -> SimpleNamespace:
    """``cli(junit, code, capsys)`` runs the real ``main-tests`` arm on a planted
    repository whose pytest writes *junit* (None: no report) and exits *code*; it
    returns the exit and the printed text. ``argv`` holds each pytest command the guard
    ran, and ``data(...)`` is the guard data with the Guard 3 rows given."""
    repo = tmp_path / "repo"
    (repo / "test").mkdir(parents=True)
    for rel in FILES:
        (repo / rel).write_text(f"def {Path(rel).stem}():\n    assert 1\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "test")
    _git(repo, "commit", "-q", "-m", "main")
    main = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(g, "REPO", repo)
    monkeypatch.setattr(g._g3, "REPO", repo)
    monkeypatch.setattr(g._gm, "main_in_tree", lambda root, base: (main, WHY))
    state = SimpleNamespace(argv=[], envs=[], junit=None, code=0, during=None, main=main, repo=repo)
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if list(cmd[1:3]) != ["-m", "pytest"]:
            return real_run(cmd, *args, **kwargs)
        state.argv.append(list(cmd))
        state.envs.append(dict(kwargs["env"]))
        tree = Path(kwargs["cwd"])  # the private checkout the copies run in
        assert tree != repo
        for name in (g.main_copy_name(rel) for rel in FILES):
            assert (tree / name).is_file(), f"main's copy {name} is not written"
            assert not (repo / name).exists(), f"main's copy {name} is in the checkout"
        if state.during is not None:
            state.during()
        if state.junit is not None:
            dest = next(a for a in cmd if a.startswith("--junitxml="))[len("--junitxml=") :]
            Path(dest).write_text(state.junit, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, state.code, "", "")

    monkeypatch.setattr(g.subprocess, "run", run)

    def data(known=(), all_skip=None) -> SimpleNamespace:
        return SimpleNamespace(
            **{**vars(DATA), "GUARD3_KNOWN": tuple(known), "GUARD3_ALL_SKIP": all_skip or {}}
        )

    def cli(
        junit: str | None, code: int, capsys, *more: str, paths: tuple[str, ...] = (), **rows
    ) -> tuple[int, str]:
        state.junit, state.code = junit, code
        monkeypatch.setattr(g, "load_data", lambda: data(**rows))
        exit_code = g.main(["main-tests", "--paths", *(paths or FILES), *more])
        return exit_code, capsys.readouterr().out

    state.cli, state.data = cli, data
    return state


def test_a_collection_error_with_no_classname_is_its_files_failing_id(tmp_path: Path) -> None:
    """pytest reports a module that fails to import as a testcase with no classname and
    the module's dotted path as its name; that id is a failure, keyed by the file."""
    (tmp_path / "test" / "sub").mkdir(parents=True)
    (tmp_path / "test" / "sub" / "test_x__on_main.py").write_text("", encoding="utf-8")
    junit = tmp_path / "junit.xml"
    junit.write_text(
        _junit(
            ("", "test.sub.test_x__on_main", "error"),
            ("test.gone__on_main", "test_y", "fail"),
        ),
        encoding="utf-8",
    )
    assert g.failed_ids(junit, root=tmp_path) == {
        "test/sub/test_x.py",
        "test.gone__on_main::test_y",
    }


def test_a_main_copy_that_fails_to_import_is_red(planted, capsys) -> None:
    """Under xdist a collection error exits 1, the exit of an ordinary red, so only the
    report can say a file never ran."""
    junit = _junit(
        ("", "test.test_a__on_main", "error"), ("test.test_b__on_main", "test_b", "pass")
    )
    code, out = planted.cli(junit, 1, capsys)
    assert "new: test/test_a.py" in out
    assert "not_run: test/test_a.py [no test ran: collection error]" in out
    assert code == 1


def test_a_reviewed_id_of_a_file_that_ran_no_test_is_not_passing_now(planted, capsys) -> None:
    known = (("test/test_a.py::test_a", "MOVED-SEAM", "L1", "patch target moved"),)
    junit = _junit(
        ("", "test.test_a__on_main", "error"), ("test.test_b__on_main", "test_b", "pass")
    )
    code, out = planted.cli(junit, 1, capsys, known=known)
    assert "now_pass:" not in out
    assert "not_run: test/test_a.py" in out and code == 1


def test_a_file_that_ran_no_test_is_red_unless_its_row_says_why(planted, capsys) -> None:
    every_skip = _junit(
        ("test.test_a__on_main", "test_a", "skip"), ("test.test_b__on_main", "test_b", "pass")
    )
    code, out = planted.cli(every_skip, 0, capsys)
    assert "not_run: test/test_a.py [no test ran: 1 skipped]" in out and code == 1
    code, out = planted.cli(every_skip, 0, capsys, all_skip={"test/test_a.py": "Windows only"})
    assert "not_run:" not in out and code == 0
    absent = _junit(("test.test_b__on_main", "test_b", "pass"))
    code, out = planted.cli(absent, 0, capsys)
    assert "not_run: test/test_a.py [no test ran: 0 skipped]" in out and code == 1


def test_an_all_skip_row_whose_file_runs_a_test_is_red(planted, capsys) -> None:
    code, out = planted.cli(_all_pass(), 0, capsys, all_skip={"test/test_a.py": "Windows only"})
    assert "skip_runs: test/test_a.py [1 ran; row: Windows only]" in out and code == 1


@pytest.mark.parametrize(
    ("junit", "code", "line"),
    [
        (_all_pass(), 2, "incomplete: pytest exit 2: interrupted"),
        (None, 3, "incomplete: pytest wrote no junit report"),
        (_junit(), 5, "incomplete: pytest exit 5: no tests collected"),
        (_all_pass(), 1, "incomplete: pytest exit 1 but its junit report names no failing id"),
    ],
    ids=["interrupted", "internal-error-no-report", "nothing-collected", "exit-1-no-failure"],
)
def test_a_run_that_did_not_finish_is_red(planted, capsys, junit, code, line) -> None:
    exit_code, out = planted.cli(junit, code, capsys)
    assert line in out
    assert exit_code == 1


def test_a_complete_run_is_green_and_leaves_its_main_and_junit(planted, capsys) -> None:
    code, out = planted.cli(_all_pass(), 0, capsys)
    assert f"Guard 3 main-tests: main {planted.main[:12]} ({WHY})" in out
    assert code == 0
    (evidence,) = (planted.repo / "build" / "rf-guard3").iterdir()
    assert evidence.name.endswith(f"-{planted.main[:12]}")
    assert f"evidence={evidence.relative_to(planted.repo).as_posix()}" in out
    record = json.loads((evidence / "run.json").read_text(encoding="utf-8"))
    head = _git(planted.repo, "rev-parse", "HEAD")
    assert {k: record[k] for k in ("main", "main_why", "head", "head_dirty", "pytest_exit")} == {
        "main": planted.main,
        "main_why": WHY,
        "head": head,
        "head_dirty": False,
        "pytest_exit": 0,
    }
    assert record["files"] == list(FILES) and record["red"] is False
    assert record["pytest_args"] == []
    assert (evidence / "junit.xml").read_text(encoding="utf-8") == _all_pass()
    assert not [p for p in planted.repo.rglob("*__on_main.py")]


@pytest.mark.parametrize("given", ["test", "test/", "./test", "."])
def test_a_directory_runs_the_modified_files_under_it(planted, capsys, given: str) -> None:
    for rel in FILES:
        (planted.repo / rel).write_text("def test_c():\n    assert 1\n", encoding="utf-8")
    _git(planted.repo, "commit", "-q", "-a", "-m", "branch")
    code, out = planted.cli(_all_pass(), 0, capsys, paths=(given,))
    assert code == 0, out
    assert [g.main_copy_name(rel) in planted.argv[0] for rel in FILES] == [True, True]


@pytest.mark.parametrize("given", ["test", "test/test_new.py", "test/helper.py"])
def test_paths_that_select_no_test_are_not_a_green_run(planted, capsys, given: str) -> None:
    code, out = planted.cli(_all_pass(), 0, capsys, paths=(given,))
    assert code == 2 and "no file to run" in out, out
    assert planted.argv == []


def test_the_private_tree_reads_a_split_index(planted) -> None:
    _git(planted.repo, "update-index", "--split-index")
    (planted.repo / "test" / "staged.py").write_text("", encoding="utf-8")
    _git(planted.repo, "add", "test/staged.py")
    with g._g3.private_tree(planted.repo) as tree:
        assert _git(tree, "ls-files").split() == ["test/staged.py", *FILES]


@pytest.mark.parametrize(
    "given", ["src/kiro_crew/acp", "src/kiro_crew/acp/", "./src/kiro_crew/acp"]
)
def test_off_projection_checks_the_seams_under_a_directory(monkeypatch, capsys, given: str) -> None:
    g4 = sys.modules[g._projection_cli.__module__]
    seen: list[set] = []
    monkeypatch.setattr(
        g4, "check_projection", lambda seams, rows, *_a, **_k: seen.append((seams, rows)) or []
    )
    monkeypatch.setattr(g._gm, "landed", lambda root, base: "planted")
    monkeypatch.setattr(g._gm, "main_in_tree", lambda root, base: (DATA.MAIN_BASE, WHY))
    monkeypatch.setattr(g._gm, "main_past_pin", lambda root, base: None)
    assert g.main(["off-projection", "--paths", given]) == 0, capsys.readouterr().out
    ((seams, rows),) = seen
    assert seams and rows
    assert all(f"{m}.".startswith("kiro_crew.acp.") for m, _name in {*seams, *rows})


@pytest.mark.parametrize("guard", ["switch-reads", "fabric-imports", "off-projection"])
def test_a_path_that_is_not_there_is_refused(monkeypatch, capsys, guard: str) -> None:
    monkeypatch.setattr(g._gm, "landed", lambda root, base: "planted")
    monkeypatch.setattr(g._gm, "main_in_tree", lambda root, base: (DATA.MAIN_BASE, WHY))
    assert g.main([guard, "--paths", "src/kiro_crew/no_such_folder"]) == 2
    assert "no_such_folder" in capsys.readouterr().out


@pytest.mark.parametrize("outcome", ["fail", "setup", "teardown"])
def test_a_reviewed_row_allows_a_failed_assertion_not_a_fixture_error(
    planted, capsys, outcome: str
) -> None:
    """A fixture that raised gave the reviewed assertion no answer."""
    tid = "test/test_a.py::test_a"
    junit = _junit(
        ("test.test_a__on_main", "test_a", outcome), ("test.test_b__on_main", "test_b", "pass")
    )
    code, out = planted.cli(junit, 1, capsys, known=[(tid, "RULED", "L1", "ruled")])
    if outcome == "fail":
        assert code == 0 and f"allowed: {tid} [L1 RULED: ruled]" in out
    else:
        assert code == 1 and f'new: {tid} [failed on {outcome} with "E boom"]' in out
        assert "now_pass: " not in out and "<class>" not in out


def test_the_evidence_names_the_head_that_ran_not_one_committed_meanwhile(planted, capsys) -> None:
    def commit() -> None:
        (planted.repo / "later.py").write_text("", encoding="utf-8")
        _git(planted.repo, "add", "later.py")
        _git(planted.repo, "commit", "-q", "-m", "made while pytest runs")
        (planted.repo / FILES[0]).write_text("", encoding="utf-8")

    ran = _git(planted.repo, "rev-parse", "HEAD")
    planted.during = commit
    code, _out = planted.cli(_all_pass(), 0, capsys)
    assert code == 0 and _git(planted.repo, "rev-parse", "HEAD") != ran
    (evidence,) = (planted.repo / "build" / "rf-guard3").iterdir()
    record = json.loads((evidence / "run.json").read_text(encoding="utf-8"))
    assert (record["head"], record["head_dirty"], record["red"]) == (ran, False, False)


def test_a_run_given_pytest_arguments_is_never_green(planted, capsys) -> None:
    """An argument after ``--`` can narrow the run (``-k``, ``-m``, ``-x``, a node id) and
    junit holds no trace of what it left out, so the run proves nothing."""
    code, out = planted.cli(_all_pass(), 0, capsys, "--", "-k", "not test_b and not x")
    assert "incomplete: pytest arguments after --: -k 'not test_b and not x'" in out
    assert code == 1
    (argv,) = planted.argv
    assert argv[-2:] == ["-k", "not test_b and not x"]
    (evidence,) = (planted.repo / "build" / "rf-guard3").iterdir()
    record = json.loads((evidence / "run.json").read_text(encoding="utf-8"))
    assert record["pytest_args"] == ["-k", "not test_b and not x"] and record["red"] is True


def test_an_inherited_pytest_selection_does_not_narrow_the_run(
    planted, capsys, monkeypatch
) -> None:
    """``PYTEST_ADDOPTS`` can deselect tests and junit holds no trace of it."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_a")
    code, _out = planted.cli(_all_pass(), 0, capsys)
    (env,) = planted.envs
    assert "PYTEST_ADDOPTS" not in env and code == 0


def test_two_runs_in_one_second_keep_their_own_evidence(tmp_path: Path) -> None:
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    outs = [g._g3.artifact_dir(tmp_path, "a" * 40, at) for _ in range(3)]
    base = "20260102T030405Z-" + "a" * 12
    assert [o.name for o in outs] == [base, f"{base}-2", f"{base}-3"]
    assert all(o.is_dir() for o in outs)


def test_every_argument_after_the_first_double_dash_reaches_pytest(planted, capsys) -> None:
    """argparse on Python 3.12.3 (Ubuntu 24.04's, the boxes' Python) and 3.10 refuses a
    ``--`` after an option and drops a second one; the guard splits the tail off itself."""
    code, out = planted.cli(_all_pass(), 0, capsys, "-n", "0", "--", "-x", "--", "test/a")
    (argv,) = planted.argv
    assert argv[argv.index("-n") + 1] == "0"
    assert argv[-3:] == ["-x", "--", "test/a"]
    assert "incomplete: pytest arguments after --: -x -- test/a" in out and code == 1


def test_zero_workers_runs_pytest_without_xdist(planted, capsys) -> None:
    """setup.cfg's addopts carry ``-n auto``: "0 for none" must be passed as ``-n 0``."""
    planted.cli(_all_pass(), 0, capsys, "-n", "0")
    (argv,) = planted.argv
    assert argv[argv.index("-n") + 1] == "0"


def test_repin_counts_a_main_copy_that_fails_to_import(planted) -> None:
    planted.junit = _junit(("", "test.test_a__on_main", "error"))
    planted.code = 1
    lines, needs = gr._guard3(g, planted.data(), list(FILES), planted.main, "4")
    assert "guard3 new: test/test_a.py" in lines
    assert {
        "guard3 not_run: test/test_a.py [no test ran: collection error]",
        "guard3 not_run: test/test_b.py [no test ran: 0 skipped]",
    } <= set(lines)
    assert needs == 3


#: Runs the real ``main-tests`` arm on the planted repository named by argv, stdout to a
#: file as on a box. The planted main copy writes a file when it starts, then blocks.
_DRIVER = """
import importlib.util
import sys
from pathlib import Path

scripts, repo, main = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
spec = importlib.util.spec_from_file_location("rf_switch_guards", scripts / "rf_switch_guards.py")
g = importlib.util.module_from_spec(spec)
sys.modules["rf_switch_guards"] = g
spec.loader.exec_module(g)
g.REPO = g._g3.REPO = repo
g._gm.main_in_tree = lambda root, base: (main, "planted")
sys.exit(g.main(["main-tests", "--paths", "test/test_a.py", "-n", "0"]))
"""

_BLOCKING_TEST = """
import os
import threading


def test_a():
    with open(os.environ["RF_G3_STARTED"], "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))
    threading.Event().wait(float(os.environ["RF_G3_HOLD_SECS"]))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows SIGTERM runs no handler")
@pytest.mark.timeout(240)
def test_a_guard_stopped_by_sigterm_mid_run_keeps_its_main_line_and_no_copy(tmp_path) -> None:
    """``timeout`` or a cancelled job stops the guard with SIGTERM while pytest runs. The
    main it compared with is already on stdout then, and the private checkout holding
    main's copy is removed with its git worktree entry."""
    repo = tmp_path / "repo"
    (repo / "test").mkdir(parents=True)
    (repo / "test" / "test_a.py").write_text(_BLOCKING_TEST, encoding="utf-8")
    (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "test")
    _git(repo, "commit", "-q", "-m", "main")
    main = _git(repo, "rev-parse", "HEAD")
    (tmp_path / "driver.py").write_text(_DRIVER, encoding="utf-8")
    started, out = tmp_path / "started", tmp_path / "out.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_CORE_"))}
    temp = tmp_path / "temp"
    temp.mkdir()
    env.update(
        RF_G3_STARTED=str(started),
        RF_G3_HOLD_SECS=str(FALLBACK_TIMEOUT_SECS * 3),
        TMPDIR=str(temp),  # where the guard's private checkout is made
    )
    argv = [sys.executable, str(tmp_path / "driver.py"), str(REPO / "scripts"), str(repo), main]
    with out.open("w", encoding="utf-8") as sink, unblocked_signals():
        # Its own group: the reap below also ends a pytest child the guard left running.
        proc = subprocess.Popen(
            argv, cwd=repo, env=env, stdout=sink, stderr=subprocess.STDOUT, start_new_session=True
        )
    try:
        wait_until(started.is_file, timeout=FALLBACK_TIMEOUT_SECS, describe=out.read_text)
        (copy,) = temp.glob("rf-guard3-tree-*/tree/test/test_a__on_main.py")
        assert not (repo / "test" / "test_a__on_main.py").exists()
        assert f"Guard 3 main-tests: main {main[:12]} (planted)" in out.read_text("utf-8")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == 128 + signal.SIGTERM
        assert not copy.exists(), out.read_text(encoding="utf-8")
        assert not list(temp.glob("rf-guard3-tree-*"))
        assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # macOS: only a zombie is left
            pass
        proc.wait(timeout=FALLBACK_TIMEOUT_SECS)


def test_an_untracked_module_of_the_run_makes_the_head_dirty(tmp_path: Path) -> None:
    """The commit alone does not hold it, so a fresh checkout would not pass."""
    repo = tmp_path / "tree"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "r0")
    (repo / "helper.py").write_text("", encoding="utf-8")
    g._g3.note_head(tmp_path / "out", repo)
    assert json.loads((tmp_path / "out/run.json").read_text("utf-8"))["head_dirty"] is True
