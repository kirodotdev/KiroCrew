"""``pre_push_gate.py`` before the commit: what it runs, on which files, and what it keeps.

``test_prepare_pr_pre_push_gate.py`` holds the proof and the git reading. This file holds
the run a developer repeats while editing (``--working-tree``, ``--only``) and the parts
that keep it short: per-file runs, a seeded cache and the log of a failed gate.
"""

# flake8: noqa: F811  (a test argument named after an imported fixture)

from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from spawn_test_helpers import unblocked_signals
from test_prepare_pr_pre_push_gate import (  # noqa: F401  (fixtures)
    BAD_GATE,
    OK_GATE,
    ROOT,
    _git,
    _proof,
    _repo_template,
    gate,
    repo,
    use_gates,
)

from kiro_crew.platform_compat import pid_exists, pid_is_zombie
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

CI = OK_GATE["ci"]


def _py(code: str, **fields) -> dict:
    return {"id": "probe", "cmd": ["{py}", "-c", code], "ci": CI, **fields}


def _main(*args: str) -> int:
    return gate.main(["pre_push_gate.py", *args])


# ------------------------------------------------------------ uncommitted work


def test_the_working_tree_run_checks_edits_and_writes_no_proof(repo, use_gates, capsys) -> None:
    (repo / "mine.py").write_text("x = 2\n")
    use_gates(OK_GATE)
    assert _main("--working-tree") == 0
    assert "PASS  ok" in (out := capsys.readouterr().out) and "no proof written" in out
    assert not _proof(repo).exists()


def test_a_new_file_selects_its_gates_and_git_shows_it_to_them(repo, use_gates) -> None:
    """A check that lists files with git would pass a new file here and fail it in CI."""
    listing = (
        "import subprocess, sys; "
        "names = subprocess.run(['git', 'ls-files'], capture_output=True, text=True).stdout; "
        "added = subprocess.run(['git', 'diff', '--name-only', 'refs/remotes/origin/main'], "
        "capture_output=True, text=True).stdout; "
        "sys.exit(0 if 'new.js' in names and 'new.js' in added else 1)"
    )
    (repo / "new.js").write_text("let a\n")
    use_gates(_py(listing, paths=[r"\.js$"]))
    assert _main("--working-tree") == 0
    # The developer's own index is as it was, and the copy is gone.
    assert _git(repo, "status", "--porcelain") == "?? new.js"
    assert not list((repo / ".git").glob("prepare-pr-gate-index*"))


@pytest.mark.parametrize("fields", [{"module": "pytest"}, {"self_test": True}])
def test_tests_and_self_tests_do_not_get_the_copied_index(repo, use_gates, fields) -> None:
    """They make repositories of their own, where this checkout's index would be wrong."""
    (repo / "mine.py").write_text("x = 2\n")
    code = "import os, sys; sys.exit('GIT_INDEX_FILE' in os.environ and {})".format(
        "'--test' in sys.argv" if "self_test" in fields else "True"
    )
    use_gates(_py(code, **fields))
    assert _main("--working-tree") == 0


def test_a_gate_that_reads_commits_waits_for_the_commit(repo, use_gates, capsys) -> None:
    use_gates(_py("raise SystemExit(1)", committed=True))
    (repo / "mine.py").write_text("x = 2\n")
    assert _main("--working-tree") == 0
    assert "SKIP  probe (other: it reads commits" in capsys.readouterr().out
    _git(repo, "commit", "-q", "-am", "edit")
    assert _main("--working-tree") == 50


# ------------------------------------------------------------- choosing gates


def test_only_runs_the_named_gate_whatever_changed_and_the_one_it_needs(
    repo, use_gates, capsys
) -> None:
    named = {**OK_GATE, "id": "named", "paths": ["^never/"], "needs": "first"}
    use_gates({**OK_GATE, "id": "first", "paths": ["^never/"]}, named, BAD_GATE)
    assert _main("--only", "named") == 0
    out = capsys.readouterr().out
    assert "PASS  first" in out and "PASS  named" in out and "bad" not in out
    assert not _proof(repo).exists()


def test_only_with_an_unknown_gate_is_refused(repo, use_gates, capsys) -> None:
    use_gates(OK_GATE)
    assert _main("--only", "nope") == 2
    assert "nope" in capsys.readouterr().err


def test_a_gate_whose_first_gate_failed_is_blocked_not_run(repo, use_gates, capsys) -> None:
    use_gates(BAD_GATE, {**OK_GATE, "needs": "bad"})
    assert _main() == 50
    assert "BLOCKED  ok" in capsys.readouterr().out


def test_list_prints_every_command(use_gates, capsys) -> None:
    use_gates(OK_GATE, {**OK_GATE, "id": "two", "cmd": [["a", "b"], ["c"]], "cwd": "web"})
    assert _main("--list") == 0
    out = capsys.readouterr().out
    assert "two [in web]" in out and "    a b\n    c\n" in out


# ------------------------------------------------------------- per-file gates

_PER_FILE = {
    "files": {
        "cmd": ["{py}", "-c", "import sys; print(sys.argv[1:]); raise SystemExit(7)", "{files}"],
        "match": [r"\.py$"],
        "whole": [r"^setup\.cfg$"],
    }
}


def test_a_per_file_gate_reads_the_changed_files_only(repo, use_gates, capsys) -> None:
    (repo / "other.txt").write_text("x\n")
    (repo / "README.md").unlink()
    use_gates(_py("raise SystemExit(0)", **_PER_FILE))
    assert _main("--working-tree") == 50
    assert "['mine.py']" in capsys.readouterr().out


def test_a_changed_rule_file_makes_it_read_the_whole_tree(repo, use_gates) -> None:
    (repo / "setup.cfg").write_text("[flake8]\n")
    use_gates(_py("raise SystemExit(0)", **_PER_FILE))
    assert _main("--working-tree") == 0


def test_a_per_file_gate_with_no_file_left_passes_without_starting(repo, use_gates) -> None:
    (repo / "mine.py").unlink()
    _git(repo, "commit", "-q", "-am", "gone")
    use_gates(_py("raise SystemExit(9)", **_PER_FILE))
    assert _main() == 0


def test_a_list_of_files_too_long_for_a_command_line_reads_the_whole_tree(
    repo, monkeypatch
) -> None:
    monkeypatch.setattr(gate, "_FILES_CHARS", 3)
    assert gate.changed_files(_py("", **_PER_FILE), ["mine.py"], str(repo)) is None


# ----------------------------------------------------------- tools and caches


def _pin(repo: Path, version: str) -> None:
    (repo / "pyproject.toml").write_text('dev = ["pytest=={}"]\n'.format(version))


def test_a_linter_at_another_version_than_ci_cannot_run(repo, use_gates, capsys) -> None:
    """A black that is not CI's version reports what CI does not and misses what CI does."""
    _pin(repo, "0.0.1")
    use_gates(_py("pass", module="pytest", pinned=True))
    assert _main("--working-tree") == 51
    out = capsys.readouterr().out
    assert "this repository pins 0.0.1" in out and "uv pip install --group dev" in out
    _pin(repo, pytest.__version__)
    assert _main("--working-tree") == 0


def test_a_python_without_the_tools_cannot_run_instead_of_skipping_them(
    repo, use_gates, capsys
) -> None:
    """The system Python has none of them; every linter skipped was still a green run."""
    use_gates(_py("pass", module="no_such_module_for_the_gate_test"))
    assert _main() == 51
    out = capsys.readouterr().out
    assert "CANNOT RUN  probe" in out and "development environment" in out
    assert not _proof(repo).exists()


def test_a_tool_whose_probe_fails_cannot_run_although_its_own_exit_is_a_finding(
    repo, use_gates, capsys
) -> None:
    """`uv tool run` with no network exits 1, the same as Semgrep with a finding."""
    probe = [sys.executable, "-c", "print('no route to host'); raise SystemExit(1)"]
    use_gates(_py("raise SystemExit(1)", finding_rc=1, probe=probe))
    assert _main() == 51
    out = capsys.readouterr().out
    assert "no route to host" in out and "--skip probe=no-network" in out


def test_another_processor_is_an_unsupported_system(repo, use_gates, capsys, monkeypatch) -> None:
    use_gates(_py("raise SystemExit(1)", arch=["x86_64"]))
    monkeypatch.setattr(gate.platform, "machine", lambda: "arm64")
    assert _main() == 0
    assert "SKIP  probe (unsupported-os)" in capsys.readouterr().out
    monkeypatch.setattr(gate.platform, "machine", lambda: "x86_64")
    assert _main() == 50


def test_only_with_a_gate_that_cannot_run_here_is_not_a_pass(repo, use_gates, capsys) -> None:
    use_gates(_py("pass", tool="no_such_tool_for_the_gate_test"))
    assert _main("--only", "probe") == 51
    assert "not run, so not checked: probe" in capsys.readouterr().out


# ------------------------------------------------------ what a gate is told about git


_READS_DIFF = (
    "import subprocess, sys; "
    "out = subprocess.run(['git', 'diff', 'refs/remotes/origin/main'], capture_output=True, "
    "text=True).stdout; sys.exit(0 if '\\n+x = 1\\n' in out and '+++ b/mine.py' in out else 1)"
)


def test_a_check_that_reads_a_diff_is_not_blinded_by_the_developers_config(
    repo, use_gates, monkeypatch
) -> None:
    """With `color.ui always` a colour code stands before each `+`, and the greps of two
    checks match nothing: they passed a line that CI refuses."""
    for key, value in (("color.ui", "always"), ("diff.noprefix", "true")):
        _git(repo, "config", key, value)
    use_gates(_py(_READS_DIFF))
    assert _main() == 0
    # Keys the caller already hands to git stay, with ours behind them.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "kept")
    env = gate._with_git_config(dict(os.environ))
    assert env["GIT_CONFIG_VALUE_0"] == "kept"
    assert env["GIT_CONFIG_COUNT"] == str(1 + len(gate._GATE_GIT_CONFIG))


def test_tests_keep_the_git_config_they_were_given(repo, use_gates) -> None:
    given = os.environ.get("GIT_CONFIG_COUNT")
    code = "import os, sys; sys.exit(os.environ.get('GIT_CONFIG_COUNT') != {!r})".format(given)
    use_gates(_py(code, module="pytest"))
    assert _main() == 0


def test_a_gate_that_finds_its_own_base_is_given_the_branch(repo, use_gates, capsys) -> None:
    _git(repo, "update-ref", "refs/remotes/origin/release", "refs/remotes/origin/main")
    code = "import os, sys; sys.exit(os.environ['GITHUB_BASE_REF'] != 'release')"
    use_gates(_py(code, reads_base=True))
    assert _main("--base", "origin/release") == 0
    # It would compare with nothing, find nothing and pass.
    assert _main("--base", "gone") == 51
    assert "CANNOT RUN  probe (no merge base" in capsys.readouterr().out


# ------------------------------------------------------------ passes that are kept


@pytest.fixture
def counted(repo, use_gates, monkeypatch, tmp_path):
    """One gate that counts its runs, and a runner that keeps every pass."""
    monkeypatch.setattr(gate, "_REUSE_SECONDS", 0)
    log = tmp_path / "runs"
    log.touch()
    use_gates(_py("open(r'{}', 'a').write('x')".format(log)))
    return lambda: len(log.read_text(encoding="utf-8"))


def test_the_run_after_the_commit_does_not_repeat_a_pass(repo, counted, capsys) -> None:
    (repo / "new.js").write_text("let a\n")
    assert _main("--working-tree") == 0
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "same content")
    capsys.readouterr()
    assert _main() == 0
    assert "PASS  probe (it passed on this same content before)" in capsys.readouterr().out
    assert counted() == 1 and _proof(repo).exists()


def test_a_pass_does_not_outlive_its_content_its_base_or_its_gates(
    repo, counted, use_gates, tmp_path
) -> None:
    assert (_main(), _main(), counted()) == (0, 0, 1)
    (repo / "mine.py").write_text("x = 3\n")
    assert _main("--working-tree") == 0 and counted() == 2
    _git(repo, "checkout", "-q", "mine.py")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert _main() == 0 and counted() == 3
    use_gates(_py("open(r'{}', 'a').write('xx')".format(tmp_path / "runs")))
    assert _main() == 0 and counted() == 5


def test_a_pass_can_be_run_again_and_one_gate_keeps_its_own(
    repo, counted, use_gates, tmp_path
) -> None:
    assert (_main(), _main("--no-reuse"), counted()) == (0, 0, 2)
    use_gates(_py("open(r'{}', 'a').write('x')".format(tmp_path / "runs"), own_reuse=True))
    assert (_main(), _main(), counted()) == (0, 0, 4)
    use_gates(_py("open(r'{}', 'a').write('x')".format(tmp_path / "runs"), online=True))
    assert (_main(), _main(), counted()) == (0, 0, 6)


def test_the_gate_that_keeps_its_own_passes_is_told_to_run_again(repo, use_gates) -> None:
    code = "import sys; sys.exit(sys.argv[1:] != {})"
    use_gates(_py(code.format("['--no-reuse']"), own_reuse=True))
    assert _main("--no-reuse") == 0
    use_gates(_py(code.format("[]"), own_reuse=True))
    assert _main() == 0


@pytest.mark.parametrize(
    ("jobs", "told"),
    [((), [None, None]), (("--jobs", "1"), ["1", "1"]), (("--jobs", "5"), ["5", "3"])],
)
def test_jobs_caps_the_workers_of_the_gate_that_runs_alone(
    repo, use_gates, monkeypatch, jobs, told
) -> None:
    names = ("PYTEST_XDIST_AUTO_NUM_WORKERS", "VITEST_MAX_WORKERS")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    code = "import os, sys; sys.exit([os.environ.get(n) for n in {}] != {})"
    use_gates(_py(code.format(names, told), alone=True))
    assert _main(*jobs) == 0


def test_the_vitest_ceiling_is_the_one_of_its_config() -> None:
    config = (ROOT / "website" / "vite.config.ts").read_text(encoding="utf-8")
    ceiling = gate._WORKER_CAPS["VITEST_MAX_WORKERS"]
    assert re.findall(r"^ +maxWorkers: (\d+),$", config, re.M) == [str(ceiling)]


def test_a_gate_can_have_a_limit_of_its_own(repo, use_gates, monkeypatch) -> None:
    limits = []

    def recorded(argv, **rest):
        limits.append(rest.get("timeout", 0))
        return real(argv, **rest)

    real = gate.run
    monkeypatch.setattr(gate, "run", recorded)
    longer = 2 * gate.GATE_TIMEOUT_S
    use_gates({**OK_GATE, "id": "long", "timeout_s": longer}, OK_GATE)
    assert _main() == 0
    assert sorted(filter(None, limits)) == [gate.GATE_TIMEOUT_S, longer]


def test_a_pass_says_what_it_left_to_ci(repo, use_gates, capsys) -> None:
    code = "import sys; print('noise'); print('  9 left to CI', file=sys.stderr)"
    use_gates(_py(code, shows="left to CI"))
    assert _main() == 0
    first, second = capsys.readouterr().out.splitlines()[:2]
    assert first.startswith("PASS  probe (") and second == "    9 left to CI"


def test_a_pass_on_content_that_changed_during_the_run_is_not_kept(
    repo, counted, use_gates
) -> None:
    use_gates(_py("open('mine.py', 'a').write('y = 1\\n')"))
    assert _main("--working-tree") == 0
    assert not (repo / ".git" / gate.PASSED_FILENAME).exists()


def test_a_quick_pass_and_a_failure_are_run_again(repo, use_gates) -> None:
    use_gates(OK_GATE, BAD_GATE)
    assert _main() == 50
    kept = json.loads((repo / ".git" / gate.PASSED_FILENAME).read_text(encoding="utf-8"))
    assert kept["gates"] == []


def test_every_linter_the_map_runs_is_held_to_its_pin() -> None:
    root = Path(__file__).resolve().parent.parent
    pins = (root / "pyproject.toml").read_text(encoding="utf-8")
    pinned = {g["module"] for g in gate.load_map()["gates"] if g.get("pinned")}
    assert pinned == {"black", "isort", "flake8", "mypy"}
    for module in pinned:
        assert '"{}=='.format(module) in pins, module


def test_a_gate_with_threads_caps_the_workers_and_keeps_a_tighter_cap(monkeypatch) -> None:
    wide = {**OK_GATE, "threads": 4}
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "difft")
    assert "GIT_EXTERNAL_DIFF" not in gate._gate_env(OK_GATE, "", 1)
    for name, most in gate._WORKER_CAPS.items():
        given = str(min(4, most))
        monkeypatch.delenv(name, raising=False)
        assert gate._gate_env(wide, "", 4)[name] == given
        assert name not in gate._gate_env(OK_GATE, "", 1)
        monkeypatch.setenv(name, "2")
        assert gate._gate_env(wide, "", 4)[name] == "2"
        monkeypatch.setenv(name, "32")
        assert gate._gate_env(wide, "", 4)[name] == given


def test_a_new_work_tree_starts_from_the_newest_sibling_cache(repo, tmp_path) -> None:
    """mypy compares file times, so the copy has to keep them."""
    trees = [repo, tmp_path / "older", tmp_path / "fresh"]
    for tree in trees[1:]:
        _git(repo, "worktree", "add", "-q", "--detach", str(tree))
    for tree, age in ((trees[0], 100), (trees[1], 9000)):
        cache = tree / ".tool_cache"
        cache.mkdir()
        (cache / "entry").write_text(tree.name)
        then = time.time() - age
        os.utime(cache / "entry", (then, then))
    seeded = {**OK_GATE, "seed": ".tool_cache"}
    gate.seed_cache(seeded, str(trees[2]))
    copy = trees[2] / ".tool_cache" / "entry"
    assert copy.read_text() == "repo"
    assert int(copy.stat().st_mtime) == int((repo / ".tool_cache" / "entry").stat().st_mtime)
    assert not list(trees[2].glob(".tool_cache-seed-*"))
    # A work tree with a cache keeps its own.
    gate.seed_cache(seeded, str(trees[1]))
    assert (trees[1] / ".tool_cache" / "entry").read_text() == "older"


def test_a_fork_with_an_old_main_is_compared_with_upstream(repo, tmp_path) -> None:
    """Otherwise every commit merged since counts as this branch's own."""
    old = _git(repo, "rev-parse", "refs/remotes/origin/main")
    here = _git(repo, "rev-parse", "HEAD")
    assert old != here and gate._base_sha("main", str(repo)) == old
    _git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    assert gate._base_sha("main", str(repo)) == here
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "update-ref", "refs/remotes/upstream/main", old)
    assert gate._base_sha("main", str(repo)) == here
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert gate._base_sha("main", str(repo)) == old


def test_a_gate_that_takes_the_base_as_an_argument_needs_a_merge_base(
    repo, use_gates, capsys
) -> None:
    probe = _py("import sys; sys.exit(0 if len(sys.argv[1]) == 40 else 1)")
    probe["cmd"].append("{base}")
    use_gates(probe)
    assert _main() == 0
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert _main() == 51
    assert "CANNOT RUN  probe (no merge base" in capsys.readouterr().out


def test_a_check_can_print_any_symbol_whatever_the_code_page(
    repo, use_gates, monkeypatch, capsys
) -> None:
    """On Windows a check that found an anchor sign ended with a UnicodeEncodeError."""
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    use_gates(_py("print('found \\u2693'); raise SystemExit(1)"))
    assert _main() == 50
    assert "found \u2693" in capsys.readouterr().out


def test_the_whole_output_of_a_failed_gate_is_kept_until_it_runs_again(
    repo, use_gates, capsys
) -> None:
    use_gates(_py("[print('line', n) for n in range(200)]; raise SystemExit(3)"))
    assert _main() == 50
    out = capsys.readouterr().out
    log = repo / ".git" / gate.LOG_DIRNAME / "probe.log"
    assert "line 199" in out and "line 0\n" not in out and str(log) in out
    assert "line 0\n" in log.read_text(encoding="utf-8")
    use_gates(OK_GATE)
    assert _main() == 0 and log.exists()
    use_gates(_py("pass"))
    assert _main() == 0 and not log.exists()


@pytest.mark.parametrize(
    ("gates", "why"),
    [
        ([{**OK_GATE, "needs": "later"}, {**OK_GATE, "id": "later"}], "later"),
        ([{**OK_GATE, "alone": True}, {**OK_GATE, "id": "b", "needs": "ok"}], "runs alone"),
    ],
)
def test_a_map_whose_gates_would_wait_for_ever_is_refused(tmp_path, gates, why) -> None:
    path = tmp_path / "map.json"
    path.write_text(json.dumps({"gates": gates, "ci_only": []}), encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        gate.load_map(str(path))


# ------------------------------------------------------------ the printed tail


def test_the_tail_keeps_the_reason_and_drops_what_pytest_prints_after_it() -> None:
    """pytest prints warnings and durations last; 25 lines of those hid why a run failed."""
    noise = "".join(f"../../venv/plugin.py:{n}: DeprecationWarning\n" for n in range(40))
    out = (
        "\x1b[1m\x1b[31mE   assert 1 == 2\x1b[0m\n\n"
        "\x1b[33m====== warnings summary ======\x1b[0m\n" + noise + "\n-- Docs: https://x\n"
        "====== slowest 5 durations ======\n"
        + "1.00s call  test_a.py::test_x\n" * 5
        + "====== 1 failed in 2.00s ======\n"
    )
    assert gate._tail(out).splitlines() == [
        "E   assert 1 == 2",
        "",
        "====== 1 failed in 2.00s ======",
    ]


def test_every_failed_test_is_named_although_a_later_runner_ends_the_output() -> None:
    """One gate runs pytest twice and then vitest; its last lines are vitest's alone."""
    out = (
        "E       AssertionError: a flaky shape:\n"
        "FAILED test/test_a.py::test_one - AssertionError: x\n"
        "ERROR test/test_b.py - ImportError\n"
        " FAIL  src/a.test.ts > one\n" + "vitest line\n" * 40
    )
    assert gate._tail(out).splitlines()[:4] == [
        "E       AssertionError: a flaky shape:",
        "FAILED test/test_a.py::test_one - AssertionError: x",
        "ERROR test/test_b.py - ImportError",
        " FAIL  src/a.test.ts > one",
    ]
    many = "".join(f"FAILED test/test_a.py::test_{n}\n" for n in range(90)) + "x\n" * 40
    assert "... and 65 more" in gate._tail(many).splitlines()


def test_a_tail_without_pytest_output_is_its_last_lines() -> None:
    out = "".join(f"line {n}\n" for n in range(60))
    assert gate._tail(out).splitlines() == [f"line {n}" for n in range(35, 60)]


# ------------------------------------------------------------ gates that write the index


def test_a_gate_that_writes_its_index_leaves_the_shared_copy_alone(
    repo, use_gates, monkeypatch
) -> None:
    """Semgrep checks its baseline out into the index it is given, while others read theirs."""
    seen = []

    def recorded(argv, *, env, **rest):
        if "-C" in argv:  # the runner's own git
            return real(argv, env=env, **rest)
        seen.append(env["GIT_INDEX_FILE"])
        if argv[-1] == "empty":
            os.truncate(env["GIT_INDEX_FILE"], 0)
        return 0, "", ""

    real = gate.run
    (repo / "new.js").write_text("let a\n")
    writer = {"id": "writer", "cmd": ["{py}", "empty"], "ci": CI, "own_index": True}
    use_gates(writer, _py("reader", needs="writer"))
    monkeypatch.setattr(gate, "run", recorded)
    monkeypatch.setattr(gate, "_free_mb", lambda top: None)  # a child where there is no /proc
    assert _main("--working-tree") == 0
    mine, shared = seen
    assert mine != shared and not os.path.exists(mine)
    assert not list((repo / ".git").glob("prepare-pr-gate-index*"))


def test_a_gate_that_ends_early_leaves_no_git_worktree_behind(repo, use_gates) -> None:
    """A stopped Semgrep never takes its baseline worktree off the developer's list."""
    adds = (
        "import subprocess, sys, tempfile; "
        "folder = tempfile.mkdtemp() + '/base'; "
        "subprocess.run(['git', 'worktree', 'add', '-q', '--lock', folder, 'HEAD'], check=True); "
        "sys.exit(1)"
    )
    _git(repo, "worktree", "add", "-q", str(repo.parent / "mine"), "-b", "mine")
    before = _git(repo, "worktree", "list", "--porcelain")
    use_gates(_py(adds, own_index=True))
    assert _main() == 50
    assert _git(repo, "worktree", "list", "--porcelain") == before


@pytest.mark.parametrize(("rc", "end"), [(1, "FAIL"), (2, "CANNOT")])
def test_an_exit_that_is_not_a_finding_says_the_tool_failed(
    repo, use_gates, capsys, rc, end
) -> None:
    use_gates(_py(f"raise SystemExit({rc})", finding_rc=1))
    assert _main() == (50 if rc == 1 else 51)
    out = capsys.readouterr().out
    assert f"{end}  probe" in out
    assert ("--skip probe=no-network" in out) is (rc == 2)


def test_an_index_copy_a_killed_run_left_is_removed_after_a_day(repo, use_gates) -> None:
    old, new = (repo / ".git" / (gate._INDEX_PREFIX + name) for name in ("old", "new"))
    for path in (old, new):
        path.touch()
    then = time.time() - gate._OLD_INDEX_SECONDS - 60
    os.utime(old, (then, then))
    use_gates(OK_GATE)
    assert _main() == 0
    assert new.exists() and not old.exists()


def test_a_run_whose_new_files_git_cannot_add_is_no_pass(repo, use_gates, capsys) -> None:
    (repo / "scratch").mkdir()
    _git(repo / "scratch", "init", "-q")  # no commit in it, so `git add -A` refuses it
    use_gates(OK_GATE)
    assert _main("--working-tree") == 2
    out, err = capsys.readouterr()
    assert "PASS" not in out and "would not see it" in err and "scratch" in err
    assert not list((repo / ".git").glob(gate._INDEX_PREFIX + "*"))


# ------------------------------------------------------------ the map's own patterns


def _matches(gate_id: str, path: str) -> bool:
    (entry,) = [g for g in gate.load_map()["gates"] if g["id"] == gate_id]
    return any(re.search(pattern, path) for pattern in entry["files"]["match"])


def test_flake8_is_not_given_a_file_its_own_config_excludes() -> None:
    """flake8 applies `exclude` to a folder it walks, not to a file it is handed."""
    config = configparser.ConfigParser()
    config.read(Path(__file__).resolve().parent.parent / "setup.cfg", encoding="utf-8")
    section = config["flake8"]
    excluded = [*section["exclude"].split(), *section["extend-exclude"].split()]
    assert excluded
    for folder in excluded:
        assert not _matches("flake8", folder + "/a.py"), folder
    assert _matches("flake8", "src/kiro_crew/agent.py") and _matches("flake8", "test/test_a.py")


def test_a_changed_stylesheet_makes_eslint_read_every_file(tmp_path) -> None:
    """A class that leaves a stylesheet is an error in the files that still use it."""
    (entry,) = [g for g in gate.load_map()["gates"] if g["id"] == "eslint"]
    assert gate.changed_files(entry, ["website/src/a/b.css"], str(tmp_path)) is None
    assert gate.changed_files(entry, ["website/src/a/b.md"], str(tmp_path)) == []


# ------------------------------------------------------------ as its own process


def _start(tmp_path: Path, repo: Path, *gates: dict, **env: str) -> subprocess.Popen[bytes]:
    """The runner in a process of its own, from a copy of its folder with these gates."""
    scripts = tmp_path / "scripts"
    shutil.copytree(Path(gate.__file__).parent, scripts)
    found = {"gates": gates, "ci_only": []}
    (scripts / "gate_map.json").write_text(json.dumps(found), encoding="utf-8")
    with unblocked_signals():
        return subprocess.Popen(
            [sys.executable, str(scripts / "pre_push_gate.py")],
            cwd=repo,
            stdout=subprocess.PIPE,
            env={**os.environ, **env},
        )


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX signal")
def test_a_terminated_run_ends_its_gates_and_keeps_nothing(repo, tmp_path) -> None:
    """A harness that gives up sends SIGTERM; the gates went on for half an hour."""
    pid_file = tmp_path / "pid"
    code = "import os, time; open(r'{}', 'w').write(str(os.getpid())); time.sleep(600)"
    proc = _start(tmp_path, repo, _py(code.format(pid_file)))
    try:
        wait_until(lambda: pid_file.exists() and pid_file.read_text(encoding="utf-8"))
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        proc.kill()
        proc.wait(FALLBACK_TIMEOUT_SECS)
    assert proc.returncode == 130 and b"STOPPED" in out
    child = int(pid_file.read_text(encoding="utf-8"))
    wait_until(lambda: not pid_exists(child) or pid_is_zombie(child) is True)
    assert not (repo / ".git" / gate.PASSED_FILENAME).exists()


def test_a_character_the_console_lacks_does_not_end_the_report(repo, tmp_path) -> None:
    """A Windows pipe is cp1252; one arrow in a tool's output ended the whole report."""
    prints = "import sys; sys.stdout.buffer.write(b'\\xe2\\x86\\x92 found'); sys.exit(1)"
    proc = _start(tmp_path, repo, _py(prints), PYTHONIOENCODING="cp1252")
    out, _ = proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    assert proc.returncode == 50 and b"? found" in out and b"failed: probe" in out


def test_an_older_python_is_refused_with_one_line(tmp_path, monkeypatch, capsys) -> None:
    """Python 3.9 cannot parse this code: without the refusal, clean files read as findings."""
    needs = gate.load_map()["python"]
    assert needs == "3.12"
    assert gate._old_python(needs, str(tmp_path)) == ""
    assert gate._old_python("", str(tmp_path)) == ""
    old = SimpleNamespace(version_info=(3, 9, 25), executable="python3")
    monkeypatch.setattr(gate, "sys", old)
    refusal = gate._old_python(needs, str(tmp_path))
    assert refusal.startswith("REFUSED: this is Python ") and "3.12 or newer" in refusal
    assert "the Python of your development environment" in refusal
    folder = ("Scripts", "python.exe") if gate.os.name == "nt" else ("bin", "python")
    own = tmp_path.joinpath(".venv", *folder)
    own.parent.mkdir(parents=True)
    own.touch()
    assert str(own) in gate._old_python(needs, str(tmp_path))
    assert gate._gate_run(SimpleNamespace(), "", str(tmp_path)) == gate.EXIT_UNRUNNABLE
    assert len(capsys.readouterr().out.splitlines()) == 1
