"""``process_ancestry``: the whole chain of parents, or an error instead of a short one.

The app lookup built on it (``spawned_child_app``) is covered here too, over real
processes, because only a real tree shows that no depth or session hides a worker.
"""

from __future__ import annotations

import ctypes
import errno
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.apps import backend
from kiro_crew.apps.backend_runtime import ports
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="the POSIX walk")

#: The module's one tree of real processes, so its tests run on one worker.
pytestmark = pytest.mark.xdist_group(name="process_ancestry")

_DEPTH = 30

#: Every process reports ``<name> <pid>`` and ends when stdin does, so closing the root's
#: ends them all, also when a test fails. The root starts a chain ``_DEPTH`` deep, whose
#: 2nd, 9th and last process each lead an OS session of their own. On POSIX it forks (one
#: interpreter in all), and first starts three backends that lose a process:
#:
#: - ``root-exited``: the backend's root, above an orphan that is still in its session.
#: - ``between-exited``: one between the root and such an orphan. In both, the orphan then
#:   starts the worker, in a session of its own.
#: - ``detached``: one between the root and the worker itself, in a session of its own.
_TREE = """
import os, subprocess, sys, time
report, last, level = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])

def say(name):
    fd = os.open(report, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.write(fd, f"{name} {os.getpid()}\\n".encode())
    os.close(fd)

def end():
    sys.stdin.read()
    try:
        while True: os.wait()
    except ChildProcessError:
        os._exit(0)

def start_backend(name):
    pid = os.fork()
    if pid:
        if name == "root-exited": os.waitpid(pid, 0)
        return
    os.setsid()
    say(name + "-root")
    above = os.getpid()
    if os.fork():
        if name == "root-exited": os._exit(0)
        end()
    if name != "root-exited":
        above = os.getpid()
        if os.fork(): os._exit(0)
    while os.getppid() == above: time.sleep(0.01)
    if name != "detached" and os.fork(): end()
    os.setsid()
    say(name + "-worker")
    end()

if not hasattr(os, "fork"):
    say("chain")
    if level < last:
        subprocess.Popen([sys.executable, *sys.orig_argv[1:-1], str(level + 1)]).wait()
    sys.stdin.read()
    sys.exit()
for name in ("root-exited", "between-exited", "detached"): start_backend(name)
say("chain")
while level < last:
    if os.fork(): end()
    level += 1
    if level in (2, 9, last): os.setsid()
    say("chain")
end()
"""


@pytest.fixture
def ancestry() -> Any:
    """The module under test. Not imported at the top, so the app lookup's tests below
    still run, and fail on their own assertion, on a tree without it."""
    from kiro_crew import platform_compat_ancestry

    return platform_compat_ancestry


class _Tree:
    """The started tree: its root's ``Popen`` and the pids each name reported, in order."""

    def __init__(self, root: subprocess.Popen[bytes], report: Path) -> None:
        self.root, self._report = root, report

    def pids(self) -> dict[str, list[int]]:
        named: dict[str, list[int]] = {}
        text = self._report.read_text(encoding="utf-8") if self._report.exists() else ""
        for name, pid in (line.split() for line in text.splitlines()):
            named.setdefault(name, []).append(int(pid))
        return named

    def level(self, depth: int) -> int:
        return self.pids()["chain"][depth - 1]


def _is_running(pid: int) -> bool:
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is not True


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Tree]:
    home = tmp_path_factory.mktemp("tree")
    script, report = home / "tree.py", home / "pids"
    script.write_text(_TREE, encoding="utf-8")
    root = subprocess.Popen(
        [sys.executable, "-I", "-S", str(script), str(report), str(_DEPTH), "1"],
        stdin=subprocess.PIPE,
        start_new_session=True,
    )
    started = _Tree(root, report)
    expected = _DEPTH + (0 if sys.platform == "win32" else 6)
    try:
        wait_until(lambda: sum(map(len, started.pids().values())) == expected)
        yield started
    finally:
        try:
            root.communicate(timeout=FALLBACK_TIMEOUT_SECS)
        finally:
            if root.poll() is None:
                root.kill()
                root.wait(timeout=FALLBACK_TIMEOUT_SECS)
        wait_until(lambda: not any(map(_is_running, sum(started.pids().values(), []))))


@pytest.mark.parametrize("depth", [2, 9, _DEPTH])
def test_a_worker_at_any_depth_in_its_own_session_is_its_apps(tree: _Tree, depth: int) -> None:
    ports._attributed_spawn("deep", lambda: tree.root)
    worker = tree.level(depth)
    if sys.platform != "win32":
        assert os.getsid(worker) == worker
    assert backend.spawned_child_app(worker) == "deep"
    assert backend.spawned_child_app(os.getpid()) is None


def test_a_real_chain_is_read_level_by_level(tree: _Tree, ancestry: Any) -> None:
    levels = tree.pids()["chain"]
    chain = ancestry.process_ancestry(levels[-1])
    # A Windows venv puts a launcher process between two levels.
    assert [pid for pid in chain if pid in levels] == levels[::-1]
    assert chain[chain.index(tree.root.pid) :] == ancestry.process_ancestry(tree.root.pid)


@pytest.mark.parametrize("depth", [1, 2, 12])
def test_a_deep_host_command_is_no_apps(tree: _Tree, depth: int) -> None:
    """A terminal far below its login, while an app backend runs."""
    running = _Backend(tree.level(_DEPTH))
    ports._attributed_spawn("other", lambda: running)
    assert backend.spawned_child_app(running.pid) == "other"
    assert backend.spawned_child_app(tree.level(depth)) is None


def test_this_process_reads_its_real_chain_to_the_top(ancestry: Any) -> None:
    """Through whatever runs the suite: other users' and system processes included."""
    chain = ancestry.process_ancestry(os.getpid())
    assert chain[:2] == [os.getpid(), os.getppid()]
    assert len(set(chain)) == len(chain)


@_POSIX_ONLY
def test_pid_1_is_the_top_and_a_dead_process_has_no_chain(ancestry: Any) -> None:
    assert ancestry.process_ancestry(1) == [1]
    child = subprocess.Popen(["/bin/sh", "-c", ":"])
    child.wait(timeout=FALLBACK_TIMEOUT_SECS)
    with pytest.raises(OSError, match="could not be read"):
        ancestry.process_ancestry(child.pid)


# --- The POSIX walk over a scripted table --------------------------------------------


@pytest.fixture
def parents(monkeypatch: pytest.MonkeyPatch, ancestry: Any) -> dict[int, int]:
    table: dict[int, int] = {}
    monkeypatch.setattr(ancestry.sys, "platform", "linux")
    monkeypatch.setattr(ancestry, "_posix_parent", table.get)
    return table


@pytest.mark.parametrize(
    "table",
    [{70: 60}, {70: 60, 60: 50, 50: 60}, {70: 70}],
    ids=["gap", "loop", "own-parent"],
)
def test_a_gap_or_a_loop_is_an_error(
    parents: dict[int, int], table: dict[int, int], ancestry: Any
) -> None:
    parents.update(table)
    with pytest.raises(OSError, match="could not be read"):
        ancestry.process_ancestry(70)


@pytest.mark.parametrize("settles", [True, False])
def test_a_chain_that_changes_is_read_again_and_then_refused(
    parents: dict[int, int], monkeypatch: pytest.MonkeyPatch, settles: bool, ancestry: Any
) -> None:
    """One process may end during the lookup; a chain that never repeats is no answer."""
    walks: list[int] = []

    def parent(pid: int) -> int | None:
        if pid == 70:
            walks.append(pid)
            return 60 if len(walks) == 1 else 50 if settles else 50 + len(walks)
        return None if pid == 60 else 1

    monkeypatch.setattr(ancestry, "_posix_parent", parent)
    if settles:
        assert ancestry.process_ancestry(70) == [70, 50, 1]
    else:
        with pytest.raises(OSError, match="could not be read"):
            ancestry.process_ancestry(70)
    assert len(walks) == 3


# --- Linux: hidepid ------------------------------------------------------------------


@_POSIX_ONLY
@pytest.mark.parametrize(
    "hidden,leader,leader_answer,top",
    [
        (errno.EPERM, None, None, True),
        (errno.ESRCH, 50, errno.EPERM, False),
        (errno.EACCES, 50, errno.EPERM, False),
        (None, 50, errno.EPERM, True),
        (None, 50, None, False),
        (None, 60, None, False),
        (None, 50, errno.ESRCH, False),
        (None, None, None, False),
        (None, 0, errno.EPERM, False),
    ],
    ids=[
        "another-users",
        "gone",
        "refused-for-another-reason",
        "own-in-another-users-session",
        "own-in-the-backends-session",
        "own-in-its-own-session",
        "own-with-the-leader-gone",
        "own-with-no-session-read",
        "own-with-the-leader-outside-the-namespace",
    ],
)
def test_only_a_hidden_process_beyond_this_user_ends_the_chain(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    hidden: int | None,
    leader: int | None,
    leader_answer: int | None,
    top: bool,
    ancestry: Any,
) -> None:
    """70 is readable and below 60, which ``/proc`` does not show."""

    def kill(pid: int, sig: int) -> None:
        assert sig == 0
        answer = hidden if pid == 60 else leader_answer
        if answer is not None:
            raise OSError(answer, os.strerror(answer))

    def getsid(pid: int) -> int:
        assert pid == 60
        if leader is None:
            raise ProcessLookupError
        return leader

    (tmp_path / "70").mkdir()
    (tmp_path / "70" / "status").write_bytes(b"Name:\t\xff\nPPid:\t60\n")
    monkeypatch.setattr(ancestry.sys, "platform", "linux")
    monkeypatch.setattr(ancestry, "_PROC", str(tmp_path))
    monkeypatch.setattr(ancestry.os, "kill", kill)
    monkeypatch.setattr(ancestry.os, "getsid", getsid)
    if top:
        assert ancestry.process_ancestry(70) == [70, 60]
    else:
        with pytest.raises(OSError, match="could not be read"):
            ancestry.process_ancestry(70)


@_POSIX_ONLY
def test_another_read_failure_is_not_taken_for_a_hidden_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ancestry: Any
) -> None:
    """``ENOTDIR`` here, as ``EMFILE`` or ``EIO`` would be: nothing says who owns it."""
    (tmp_path / "70").write_bytes(b"")
    monkeypatch.setattr(ancestry, "_PROC", str(tmp_path))
    monkeypatch.setattr(ancestry, "_is_beyond_this_user", lambda _pid: True)
    assert ancestry._linux_parent(70) is None


# --- macOS ---------------------------------------------------------------------------


@pytest.mark.parametrize("filled,named,parent", [(64, 70, 60), (0, 70, None), (64, 71, None)])
def test_macos_reads_the_flavor_that_answers_for_any_user(
    monkeypatch: pytest.MonkeyPatch, filled: int, named: int, parent: int | None, ancestry: Any
) -> None:
    def proc_pidinfo(pid: int, flavor: int, _arg: int, buf: Any, size: int) -> int:
        assert (pid, flavor, size) == (70, 13, 64)
        buf[0:8] = named.to_bytes(4, "little") + (60).to_bytes(4, "little")
        return filled

    lib = SimpleNamespace(proc_pidinfo=proc_pidinfo)
    monkeypatch.setattr(ancestry, "_darwin_libproc_handle", lambda: lib)
    assert ancestry._darwin_parent(70) == parent
    monkeypatch.setattr(ancestry, "_darwin_libproc_handle", lambda: None)
    assert ancestry._darwin_parent(70) is None


# --- Windows -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "table,chain",
    [
        ({70: (60, 9), 60: (4, 5), 4: (0, 0)}, [70, 60, 4]),
        ({70: (60, 9)}, [70]),
        ({70: (60, 9), 60: (4, 10), 4: (0, 0)}, [70]),
    ],
    ids=["to-the-system", "parent-exited", "parent-pid-reused"],
)
def test_a_windows_chain_ends_at_the_last_real_parent(
    table: dict[int, tuple[int, int]], chain: list[int], ancestry: Any
) -> None:
    assert ancestry._chain_in_table(70, table) == chain


@pytest.mark.parametrize("table", [{}, {70: (60, 5), 60: (70, 5)}], ids=["absent", "loop"])
def test_a_windows_chain_that_cannot_be_read_is_an_error(
    table: dict[int, tuple[int, int]], ancestry: Any
) -> None:
    with pytest.raises(OSError):
        ancestry._chain_in_table(70, table)


def test_the_windows_table_is_parsed_entry_by_entry(ancestry: Any) -> None:
    size = ctypes.sizeof(ancestry._SystemProcessEntry) + 24
    buf = ctypes.create_string_buffer(2 * size)
    for at, following, pid, parent, created in ((0, size, None, None, 0), (size, 0, 70, 60, 9)):
        entry = ancestry._SystemProcessEntry.from_buffer(buf, at)
        entry.NextEntryOffset, entry.CreateTime = following, created
        entry.UniqueProcessId, entry.InheritedFromUniqueProcessId = pid, parent
    assert ancestry._parse_process_table(buf) == {0: (0, 0), 70: (60, 9)}


@pytest.mark.skipif(sys.platform != "win32", reason="reads the real Windows table")
def test_the_real_windows_table_dates_system_processes_too(ancestry: Any) -> None:
    table = ancestry._windows_process_table()
    parent, created = table[os.getpid()]
    assert parent == os.getppid()
    assert str(created) == platform_compat.process_start_time(os.getpid())
    # A chain is followed only through parents with a creation time no later than the child's.
    assert table[parent][1] and ancestry._chain_in_table(os.getpid(), table)[1] == parent
    # Every process but Idle (0) and System (4) is dated, those of other users too.
    others = {pid: at for pid, (_owner, at) in table.items() if pid > 4}
    assert len(others) > 2 and [pid for pid, at in others.items() if not at] == []


# --- The app lookup ------------------------------------------------------------------


class _Backend:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


def test_an_unread_chain_is_never_no_app(monkeypatch: pytest.MonkeyPatch) -> None:
    root_pid, caller = unallocatable_pids(2)

    def unreadable(_pid: int) -> list[int]:
        raise OSError("gap")

    monkeypatch.setattr(ports, "process_ancestry", unreadable)
    assert backend.spawned_child_app(caller) is None  # No backend runs: nothing to match.
    root = _Backend(root_pid)
    monkeypatch.setattr(ports, "_spawned_children", {root: "app"})
    assert backend.spawned_child_app(root_pid) == "app"
    with pytest.raises(OSError, match="gap"):
        backend.spawned_child_app(caller)


@pytest.mark.parametrize("below", [True, False])
def test_a_backend_that_exits_during_the_lookup_settles_nothing(
    monkeypatch: pytest.MonkeyPatch, below: bool
) -> None:
    root_pid, caller = unallocatable_pids(2)
    root = _Backend(root_pid)

    def exits_meanwhile(pid: int) -> list[int]:
        root.returncode = 0
        return [pid, root_pid, 1] if below else [pid, 1]

    monkeypatch.setattr(ports, "_spawned_children", {root: "app"})
    monkeypatch.setattr(ports, "process_ancestry", exits_meanwhile)
    with pytest.raises(OSError, match="exited while"):
        backend.spawned_child_app(caller)


@_POSIX_ONLY
@pytest.mark.parametrize("name", ["root-exited", "between-exited"])
def test_a_worker_below_an_orphan_in_the_backends_session_is_its_apps(
    tree: _Tree, name: str
) -> None:
    (root_pid,), (worker,) = (tree.pids()[f"{name}-{process}"] for process in ("root", "worker"))
    root = _Backend(root_pid)
    root.returncode = 0 if name == "root-exited" else None
    ports._attributed_spawn("app", lambda: root)
    assert os.getsid(worker) == worker
    assert backend.spawned_child_app(worker) == "app"
    assert backend.spawned_child_app(os.getpid()) is None


@_POSIX_ONLY
def test_a_session_record_counts_only_with_its_roots_start_id(
    monkeypatch: pytest.MonkeyPatch, tree: _Tree
) -> None:
    """The root's pid can be a later session leader's by the time the session is read."""
    leader = tree.root.pid
    monkeypatch.setattr(ports, "_prune_exited_children_locked", lambda: None)
    start_id = platform_compat.get_process_start_id(leader)
    for recorded, app in [(start_id, "app"), (f"{start_id}0", None), (None, None)]:
        monkeypatch.setattr(ports, "_spawned_sessions", {leader: ("app", recorded)})
        assert backend.spawned_child_app(leader) == app
        assert backend.spawned_child_app(tree.level(2)) == app


@_POSIX_ONLY
def test_a_parent_whose_session_cannot_be_read_settles_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_pid, caller, parent = unallocatable_pids(3)
    monkeypatch.setattr(ports, "_prune_exited_children_locked", lambda: None)
    monkeypatch.setattr(ports, "_spawned_sessions", {root_pid: ("app", "1")})
    monkeypatch.setattr(ports, "process_ancestry", lambda pid: [pid, parent, 1])

    def exited(pid: int) -> int:
        if pid == parent:
            raise ProcessLookupError
        return pid

    monkeypatch.setattr(ports.os, "getsid", exited)
    with pytest.raises(ProcessLookupError):
        backend.spawned_child_app(caller)


@_POSIX_ONLY
@pytest.mark.parametrize("taken_by", ["host", "other-app"])
def test_a_parent_whose_pid_is_taken_before_its_session_is_read_settles_nothing(
    monkeypatch: pytest.MonkeyPatch, taken_by: str
) -> None:
    """The session read is a later process's: it neither names an app nor clears the caller."""
    root_pid, caller, parent, adopter = unallocatable_pids(4)
    chains = iter([[caller, parent, 1], [caller, adopter, 1]])
    monkeypatch.setattr(ports, "_prune_exited_children_locked", lambda: None)
    monkeypatch.setattr(ports, "_spawned_sessions", {root_pid: ("other-app", "1")})
    monkeypatch.setattr(ports, "_leads_recorded_session", lambda *_a: True)
    monkeypatch.setattr(ports, "process_ancestry", lambda _pid: next(chains))
    session = root_pid if taken_by == "other-app" else parent
    monkeypatch.setattr(ports.os, "getsid", {caller: caller, parent: session, 1: 1}.get)
    with pytest.raises(OSError, match="changed while"):
        backend.spawned_child_app(caller)


@_POSIX_ONLY
def test_a_detached_worker_is_a_known_limit(tree: _Tree) -> None:
    """Neither its chain of parents nor any session in that chain leads to the backend."""
    (root_pid,), (worker,) = (tree.pids()[f"detached-{process}"] for process in ("root", "worker"))
    root = _Backend(root_pid)
    ports._attributed_spawn("app", lambda: root)
    assert backend.spawned_child_app(root_pid) == "app"
    assert backend.spawned_child_app(worker) is None
