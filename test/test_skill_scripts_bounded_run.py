"""The standalone skill scripts' timed runs return at their timeout on Windows too.

The Windows arm (``_bounded_run.py``, ``check_fix_contract._run_captured``) is driven
on any host by setting the module's ``IS_WINDOWS`` and standing in for
``subprocess.Popen`` with a launcher whose first read times out; one test runs a
real launcher through ``pre_push_gate.run`` on Windows.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest
from skill_script_helpers import load_skill_script

from kiro_crew import platform_compat
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "src" / "kiro_crew" / "builtin_skills"
SCRIPTS = SKILLS / "kirocrew-dev" / "kirocrew-prepare-pr" / "scripts"
CHECK_FIX_CONTRACT = SKILLS / "security-conductor" / "scripts" / "check_fix_contract.py"


@pytest.fixture
def br():
    """``_bounded_run.py``, loaded per test: a tree without it still runs the Windows test."""
    return load_skill_script("prepare_pr_bounded_run_under_test", SCRIPTS / "_bounded_run.py")


class _Launcher:
    """A launcher whose child holds the pipes: the read times out, the drain answers."""

    def __init__(self, args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.pid = UNALLOCATABLE_PID
        self.reads: list = []
        self.killed = False

    def communicate(self, input=None, timeout=None):
        self.reads.append(timeout)
        if len(self.reads) == 1:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return "drained out", "drained err"

    def poll(self):
        return None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class _Finished(_Launcher):
    """A child that answers its first read and exits 3."""

    def communicate(self, input=None, timeout=None):
        self.reads.append(timeout)
        return "ok", ""

    def wait(self, timeout=None):
        return 3


class _ReadFails(_Launcher):
    """A child whose first read fails with something other than a timeout."""

    def communicate(self, input=None, timeout=None):
        self.reads.append(timeout)
        raise OSError("the read failed")


def _started(monkeypatch, kind):
    """Every process started under a stand-in ``Popen`` that builds ``kind``."""
    started: list = []

    def _popen(args, **kwargs):
        proc = kind(args, **kwargs)
        started.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", _popen)
    return started


@pytest.fixture
def launchers(monkeypatch):
    return _started(monkeypatch, _Launcher)


def _windows(monkeypatch, helper):
    """Put ``helper`` on its Windows arm; return the processes its tree kill ended."""
    ended: list = []
    monkeypatch.setattr(helper, "IS_WINDOWS", True)
    monkeypatch.setattr(helper, "kill_tree", ended.append)
    return ended


def test_the_windows_arm_ends_the_tree_drains_and_reraises(br, monkeypatch, launchers):
    ended = _windows(monkeypatch, br)

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        br.run(
            ["git", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    (proc,) = launchers
    assert ended == [proc]
    assert proc.reads == [FALLBACK_TIMEOUT_SECS, br.DRAIN_SECS]
    assert proc.kwargs["stdout"] == proc.kwargs["stderr"] == subprocess.PIPE
    assert (raised.value.cmd, raised.value.timeout) == (["git", "status"], FALLBACK_TIMEOUT_SECS)
    assert (raised.value.stdout, raised.value.stderr) == ("drained out", "drained err")


def test_the_windows_arm_returns_a_completed_run_and_honours_check(br, monkeypatch):
    monkeypatch.setattr(br, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", _Finished)

    done = br.run(
        ["git"], capture_output=True, text=True, encoding="utf-8", timeout=FALLBACK_TIMEOUT_SECS
    )
    assert (done.args, done.returncode, done.stdout) == (["git"], 3, "ok")
    with pytest.raises(subprocess.CalledProcessError):
        br.run(["git"], capture_output=True, timeout=FALLBACK_TIMEOUT_SECS, check=True)
    with pytest.raises(ValueError):
        br.run(["git"], capture_output=True, stdout=subprocess.PIPE, timeout=FALLBACK_TIMEOUT_SECS)


def test_an_interrupted_read_ends_the_tree_too(br, monkeypatch):
    ended = _windows(monkeypatch, br)
    started = _started(monkeypatch, _ReadFails)

    with pytest.raises(OSError, match="the read failed"):
        br.run(["git"], capture_output=True, timeout=FALLBACK_TIMEOUT_SECS)
    assert ended == started and len(started) == 1


def test_off_windows_or_under_a_stand_in_it_is_subprocess_run(br, monkeypatch, launchers):
    calls: list = []

    def _run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, "", "")

    stdlib_run = br._STDLIB_RUN
    monkeypatch.setattr(subprocess, "run", _run)
    # Also bound as the stdlib's run, so only the platform clause routes this call.
    monkeypatch.setattr(br, "_STDLIB_RUN", _run)
    monkeypatch.setattr(br, "IS_WINDOWS", False)
    br.run(["git"], capture_output=True, timeout=FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(br, "_STDLIB_RUN", stdlib_run)
    monkeypatch.setattr(br, "IS_WINDOWS", True)
    br.run(["git"], capture_output=True, timeout=FALLBACK_TIMEOUT_SECS)  # a stand-in keeps it
    assert calls == [(["git"], {"capture_output": True, "timeout": FALLBACK_TIMEOUT_SECS})] * 2
    assert launchers == []


@pytest.mark.parametrize(("status", "direct_kill"), [(0, False), (128, True)])
def test_the_tree_kill_runs_taskkill_by_absolute_path(br, monkeypatch, status, direct_kill):
    taskkill = "C:\\Windows\\System32\\taskkill.exe"
    calls: list = []
    monkeypatch.setattr(br, "IS_WINDOWS", True)
    monkeypatch.setattr(br, "taskkill", lambda: taskkill)
    monkeypatch.setattr(
        br,
        "_STDLIB_RUN",
        lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, status),
    )
    proc = _Launcher(["git"])

    br.kill_tree(proc)

    assert calls == [[taskkill, "/T", "/F", "/PID", str(UNALLOCATABLE_PID)]]
    assert proc.killed is direct_kill


def test_without_taskkill_the_direct_child_is_killed(br, monkeypatch):
    monkeypatch.setattr(br, "IS_WINDOWS", True)
    monkeypatch.setattr(br, "taskkill", lambda: None)
    proc = _Launcher(["git"])
    br.kill_tree(proc)
    assert proc.killed


def test_taskkill_is_found_in_the_system_directory_off_c(br, monkeypatch, tmp_path):
    (tmp_path / "taskkill.exe").write_text("", encoding="utf-8")
    monkeypatch.setattr(br, "system_dir", lambda: str(tmp_path))
    monkeypatch.setattr(br, "_TASKKILL_CANDIDATES", ("C:\\missing\\taskkill.exe",))
    assert br.taskkill() == str(tmp_path / "taskkill.exe")
    monkeypatch.setattr(br, "system_dir", lambda: None)
    assert br.taskkill() is None


@pytest.mark.skipif(sys.platform == "win32", reason="the API exists there")
def test_off_windows_there_is_no_system_directory(br):
    assert br.system_dir() is None


_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="taskkill /T is used there")
_PARENT_OF_A_SLEEPER = (
    "import subprocess, sys; c = subprocess.Popen([sys.executable, '-c', 'import time;"
    " time.sleep(600)']); print(c.pid, flush=True); c.wait()"
)


def _wait_until_gone(pid: int) -> None:
    # A container whose first process reaps nothing keeps the ended one as a zombie.
    wait_until(
        lambda: not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid) is True
    )


# Long enough for the parent to print its child's id; the wait then ends by timeout.
_TREE_TIMEOUT_SECS = 3


@_POSIX_ONLY
def test_a_timeout_with_tree_ends_the_grandchildren_too(br):
    """npm starts node, and node its workers: the direct kill left those running."""
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        br.run(
            [sys.executable, "-c", _PARENT_OF_A_SLEEPER],
            tree=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_TREE_TIMEOUT_SECS,  # flake-ok: the call is meant to time out
        )
    _wait_until_gone(int(raised.value.stdout))


@_POSIX_ONLY
def test_end_all_ends_a_run_of_another_thread_and_lets_none_start(br):
    done: list = []
    call = {"tree": True, "capture_output": True, "text": True, "encoding": "utf-8"}
    call["timeout"] = FALLBACK_TIMEOUT_SECS
    argv = [sys.executable, "-c", _PARENT_OF_A_SLEEPER]
    worker = threading.Thread(target=lambda: done.append(br.run(argv, **call)))
    worker.start()
    wait_until(lambda: any(br._descendants(p.pid) for p in list(br._live)))
    br.end_all()
    worker.join(FALLBACK_TIMEOUT_SECS)
    assert done and done[0].returncode != 0
    _wait_until_gone(int(done[0].stdout))
    with pytest.raises(OSError, match="stopped"):
        br.run(argv, **call)


def test_preflight_worktree_root_lookup(monkeypatch, tmp_path, launchers):
    # preflight.py imports its push_guard.py sibling by name, as it does when run.
    monkeypatch.setitem(
        sys.modules, "push_guard", load_skill_script("push_guard", SCRIPTS / "push_guard.py")
    )
    mod = load_skill_script("preflight_bounded_under_test", SCRIPTS / "preflight.py")
    ended = _windows(monkeypatch, mod._bounded_run)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mod.shutil, "which", lambda name: sys.executable)
    monkeypatch.setattr(mod, "_WORKTREE_ROOT", mod._WORKTREE_ROOT_UNRESOLVED)

    assert mod._resolve_worktree_root() == ""
    assert ended == launchers and len(launchers) == 1


def test_prove_pytest_run(monkeypatch, tmp_path, launchers):
    mod = load_skill_script("prove_bounded_under_test", SCRIPTS / "prove.py")
    ended = _windows(monkeypatch, mod._bounded_run)

    assert mod.run_pytest(tmp_path, ["test/test_x.py"], tmp_path / "report.json") is None
    assert ended == launchers and len(launchers) == 1


def test_regen_shared_generator(monkeypatch, tmp_path, launchers):
    mod = load_skill_script("regen_bounded_under_test", SCRIPTS / "regen_shared.py")
    ended = _windows(monkeypatch, mod._bounded_run)
    monkeypatch.setattr(mod, "untracked_or_modified", lambda root: set())
    monkeypatch.setattr(mod._tool_argv, "resolve", lambda args: ([sys.executable, *args[1:]], None))

    error, rewrote = mod.run_entry(str(tmp_path), {"name": "gen", "argv": ["python3", "gen.py"]})
    assert error.startswith("gen: ") and "timed out" in error
    assert rewrote == []
    assert ended == launchers and len(launchers) == 1


def test_local_review_model_listing(monkeypatch, launchers):
    mod = load_skill_script("local_review_bounded_under_test", SCRIPTS / "local_review.py")
    ended = _windows(monkeypatch, mod._bounded_run)
    monkeypatch.setattr(mod._tool_argv, "resolve", lambda args: ([sys.executable, *args[1:]], None))

    assert mod.list_served_models() is None
    assert ended == launchers and len(launchers) == 1


def test_pre_push_gate_gate_command_and_git_call(monkeypatch, launchers):
    mod = load_skill_script("pre_push_gate_bounded_under_test", SCRIPTS / "pre_push_gate.py")
    ended = _windows(monkeypatch, mod._bounded_run)
    monkeypatch.setattr(mod._tool_argv, "resolve", lambda args: ([sys.executable, *args[1:]], None))

    # Read at the call, not when run() was defined.
    monkeypatch.setattr(mod, "GATE_TIMEOUT_S", FALLBACK_TIMEOUT_SECS)
    # What the gate had written by then is kept: it says where it hung.
    timed_out = f"\ntimed out after {FALLBACK_TIMEOUT_SECS} s"
    ran = mod.run([sys.executable, "-c", "pass"])
    assert ran == (124, "drained outdrained err", timed_out)
    with pytest.raises(ValueError, match="could not run"):
        mod.toplevel()
    assert ended == launchers and len(launchers) == 2


def test_pr_status_gate_call(monkeypatch, launchers):
    mod = load_skill_script("pr_status_bounded_under_test", SCRIPTS / "pr_status.py")
    assert hasattr(mod, "_bounded_run"), "the gate calls do not go through _bounded_run.py"
    ended = _windows(monkeypatch, mod._bounded_run)
    monkeypatch.setattr(mod._tool_argv, "resolve", lambda args: ([sys.executable, *args[1:]], None))

    no_answer = f"gh: no answer within {FALLBACK_TIMEOUT_SECS}s"
    assert mod.bounded_run(["gh", "api"], timeout=FALLBACK_TIMEOUT_SECS) == (124, "", no_answer)
    assert ended == launchers and len(launchers) == 1


def test_review_pushes_gh_call(monkeypatch, launchers):
    mod = load_skill_script("review_pushes_bounded_under_test", SCRIPTS / "_review_pushes.py")
    assert hasattr(mod, "_bounded_run"), "the gh calls do not go through _bounded_run.py"
    ended = _windows(monkeypatch, mod._bounded_run)

    rc, out, err = mod._gh(["gh", "api"])
    assert (rc, out) == (1, "") and "timed out" in err
    (proc,) = launchers
    assert ended == [proc]
    assert proc.reads == [mod._GH_TIMEOUT_S, mod._bounded_run.DRAIN_SECS]


def test_check_fix_contract_git_call(monkeypatch, tmp_path, launchers):
    mod = load_skill_script("check_fix_contract_bounded_under_test", CHECK_FIX_CONTRACT)
    ended: list = []
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "_kill_tree", ended.append)

    ok, out, problem = mod.run_git(tmp_path, ["status"])
    assert (ok, out) == (False, "")
    assert problem == f"git did not answer within {mod.GIT_TIMEOUT}s: status"
    (proc,) = launchers
    assert ended == [proc]
    assert proc.reads == [mod.GIT_TIMEOUT, mod.DRAIN_TIMEOUT]


def test_check_fix_contract_interrupted_read_ends_the_tree_too(monkeypatch, tmp_path):
    mod = load_skill_script("check_fix_contract_read_fails_under_test", CHECK_FIX_CONTRACT)
    ended: list = []
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "_kill_tree", ended.append)
    started = _started(monkeypatch, _ReadFails)

    ok, _out, problem = mod.run_git(tmp_path, ["status"])
    assert not ok and problem == "git could not be run (the read failed)"
    assert ended == started and len(started) == 1


def test_check_fix_contract_tree_kill_runs_taskkill_by_absolute_path(monkeypatch, tmp_path):
    mod = load_skill_script("check_fix_contract_kill_under_test", CHECK_FIX_CONTRACT)
    taskkill = tmp_path / "taskkill.exe"
    taskkill.write_text("", encoding="utf-8")
    # Windows installed off C: -- the system directory the API names is searched first.
    monkeypatch.setattr(mod, "_system_dir", lambda: str(tmp_path))
    monkeypatch.setattr(mod, "_TASKKILL_CANDIDATES", ("C:\\missing\\taskkill.exe",))
    calls: list = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 1),
    )
    proc = _Launcher(["git"])

    mod._kill_tree(proc)

    assert calls == [[str(taskkill), "/T", "/F", "/PID", str(UNALLOCATABLE_PID)]]
    assert proc.killed, "a failed taskkill falls back to the direct kill"


def test_check_fix_contract_windows_arm_returns_a_completed_run(monkeypatch):
    mod = load_skill_script("check_fix_contract_done_under_test", CHECK_FIX_CONTRACT)
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", _Finished)

    done = mod._run_captured(["git", "status"], 60)
    assert (done.returncode, done.stdout) == (3, "ok")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: "stand-in")
    assert mod._run_captured(["git", "status"], 60) == "stand-in"


# A launcher that starts a child holding the inherited pipes, then waits on it.
# The sleeper keeps ``held`` open, which Windows refuses to delete while it lives,
# and writes ``finished`` only if it is still alive when its sleep ends.
_SLEEPER = (
    "import os, time; f = open('held', 'w'); f.write(str(os.getpid())); f.flush();"
    " time.sleep(%d); open('finished', 'w').close()" % (3 * FALLBACK_TIMEOUT_SECS)
)
_LAUNCHER = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', %r]).wait()" % _SLEEPER


@pytest.mark.skipif(sys.platform != "win32", reason="the arm under test is Windows-only")
@pytest.mark.timeout(5 * FALLBACK_TIMEOUT_SECS)
@pytest.mark.xdist_group("skill_scripts_bounded_run_real_child")
def test_a_launchers_child_does_not_hold_the_call_past_its_timeout(monkeypatch, tmp_path):
    """Without the tree kill the call waits out the sleeper, which then writes ``finished``."""
    gate = load_skill_script("pre_push_gate_real_child_under_test", SCRIPTS / "pre_push_gate.py")
    # A minute is the sleeper's whole start-up allowance, checked below.
    monkeypatch.setattr(gate, "GATE_TIMEOUT_S", FALLBACK_TIMEOUT_SECS)
    held = tmp_path / "held"
    survived = False
    try:
        rc, _out, err = gate.run([sys.executable, "-c", _LAUNCHER], cwd=str(tmp_path))
        assert (rc, err) == (124, f"\ntimed out after {FALLBACK_TIMEOUT_SECS} s")
        assert held.exists(), "the sleeper never started, so nothing held the pipes"
        assert not (tmp_path / "finished").exists(), "the call waited out the sleeper"
    finally:
        if held.exists():
            try:
                held.unlink()
            except PermissionError:
                # Still open, so the pid still names the sleeper: end it.
                survived = True
                argv = ["C:\\Windows\\System32\\taskkill.exe", "/T", "/F", "/PID"]
                argv.append(held.read_text(encoding="utf-8"))
                subprocess.run(argv, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS)
    assert not survived, "the sleeper outlived the tree kill"
