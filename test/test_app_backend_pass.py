"""The check of a named internal call costs the backends' processes, not the host's.

``platform_compat_ancestry.child_map_below`` reads only what is below a backend, and
``dashboard.app_backend_pass`` lets calls that wait together share one list of them. Each
call is still decided by its own owner lookup.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import select
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, Callable, Iterator
from unittest.mock import MagicMock

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew import (
    platform_compat,
    platform_compat_ancestry,
    platform_compat_proctable,
)
from kiro_crew.apps.backend_runtime import ports
from kiro_crew.dashboard import app_backend_pass
from kiro_crew.dashboard import token_auth_sessionless as sessionless
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

APP = "demo-app"

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")


def _task_children_readable() -> bool:
    """Whether this kernel has a readable ``/proc/<pid>/task/<tid>/children`` file."""
    try:
        os.close(os.open(f"/proc/self/task/{threading.get_native_id()}/children", os.O_RDONLY))
    except OSError:
        return False
    return True


#: The walk down reads ``children`` files; without them the whole table is read instead.
walks_down = pytest.mark.skipif(
    sys.platform != "linux" or not _task_children_readable(),
    reason="needs /proc/<pid>/task/<tid>/children",
)
#: The module's tests share one running tree, so they run on one xdist worker.
pytestmark = pytest.mark.xdist_group(name="app_backend_pass_tree")

#: Prints its pid, a child in a session of its own, that child's child, and a session
#: member whose parent has exited; then waits for stdin to close.
_TREE = """
import os, sys
def fork(body):
    pid = os.fork()
    if pid == 0:
        body()
        os._exit(0)
    return pid
def hold():
    os.close(out)
    sys.stdin.buffer.read()
def say(*pids):
    os.write(out, (" ".join(map(str, pids)) + "\\n").encode())
back, out = os.pipe()
def own_session():
    os.setsid()
    grandchild = fork(hold)
    say(os.getpid(), grandchild)
    hold()
    os.waitpid(grandchild, 0)
def leave_an_orphan():
    say(fork(hold))
session = fork(own_session)
try:
    os.waitpid(fork(leave_an_orphan), 0)
    os.close(out)
    pids = b""
    while pids.count(b"\\n") < 2:
        chunk = os.read(back, 4096)
        if not chunk:
            break
        pids += chunk
    print(os.getpid(), *pids.decode().split(), flush=True)
    sys.stdin.buffer.read()
finally:
    os.waitpid(session, 0)
"""


def _reap_group(pgid: int) -> None:
    """Reap this process's children in group *pgid* until none is left."""

    def none_left() -> bool:
        try:
            os.waitpid(-pgid, os.WNOHANG)
        except ChildProcessError:
            return True
        return False

    wait_until(none_left, timeout=FALLBACK_TIMEOUT_SECS)


@contextlib.contextmanager
def _session_of(command: list[str]) -> Iterator[subprocess.Popen[bytes]]:
    """*command* as the leader of a session whose processes all end when its stdin closes.

    Inside, a process below this one whose parent exits becomes this one's child, and
    is reaped at the end. An init that reaps nothing, as in some containers, would
    keep it as a zombie.
    """
    prctl, set_child_subreaper, get_child_subreaper = (
        ctypes.CDLL(None, use_errno=True).prctl,
        36,
        37,
    )
    before = ctypes.c_int()
    assert prctl(get_child_subreaper, ctypes.byref(before), 0, 0, 0) == 0
    assert prctl(set_child_subreaper, 1, 0, 0, 0) == 0, os.strerror(ctypes.get_errno())
    try:
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        ) as leader:
            assert leader.stdin is not None
            try:
                yield leader
            finally:
                leader.stdin.close()
                leader.wait(timeout=FALLBACK_TIMEOUT_SECS)
                _reap_group(leader.pid)
    finally:
        prctl(set_child_subreaper, before.value, 0, 0, 0)


@pytest.fixture(scope="module")
def _tree() -> Iterator[tuple[subprocess.Popen[bytes], list[int]]]:
    """The running tree, started once for the module, and its pids, root first."""
    with _session_of([sys.executable, "-I", "-c", _TREE]) as child:
        assert child.stdout is not None
        # Leftover children hold stdout, so a parent that died early gives no EOF.
        ready, _, _ = select.select([child.stdout], [], [], FALLBACK_TIMEOUT_SECS)
        assert ready, "the tree did not print its pids"
        pids = [int(pid) for pid in child.stdout.readline().split()]
        assert len(pids) == 4, pids
        yield child, pids


@pytest.fixture
def backend_tree(_tree: tuple[subprocess.Popen[bytes], list[int]]) -> list[int]:
    """The running tree as this test's backend of ``APP``, as its pids, root first."""
    child, pids = _tree
    ports._attributed_spawn(APP, lambda: child)
    return pids


@pytest.fixture
def of_this_test() -> Callable[[], bool]:
    """Whether the running thread is this test's own or one it started."""
    others = set(threading.enumerate()) - {threading.current_thread()}
    return lambda: threading.current_thread() not in others


@pytest.fixture
def files_read(monkeypatch: pytest.MonkeyPatch, of_this_test: Callable[[], bool]) -> list[str]:
    """Every process file that a listing of processes in this test opens, in order."""
    read: list[str] = []
    real = platform_compat_proctable._read_proc_file
    real_children = platform_compat_ancestry._read_children

    def _counted(path: str) -> bytes:
        if of_this_test():
            read.append(path)
        return real(path)

    def _children(path: str) -> bytes:
        if of_this_test():
            read.append(path)
        return real_children(path)

    monkeypatch.setattr(platform_compat_proctable, "_read_proc_file", _counted)
    monkeypatch.setattr(platform_compat_ancestry, "_read_children", _children)
    return read


@walks_down
def test_only_the_backends_own_processes_are_read(
    backend_tree: list[int], files_read: list[str]
) -> None:
    """A child in another session, its child and an orphaned member are all found."""
    root = backend_tree[0]
    assert len(backend_tree) == 4
    assert ports.backend_process_candidates() == set(backend_tree)
    assert {int(path.split("/")[2]) for path in files_read} == set(backend_tree)
    # Two walks, one file for each of the four single-threaded processes.
    assert len(files_read) == 8

    below = platform_compat_ancestry.child_map_below([root])
    table = platform_compat.proc_child_map(session_members=True)
    assert below is not None and table is not None
    assert below == {pid: sorted(table.get(pid, ())) for pid in backend_tree}


@walks_down
def test_a_children_list_is_read_to_its_end(backend_tree: list[int]) -> None:
    """A list the kernel hands over a few bytes at a time still comes back whole."""
    whole = platform_compat_ancestry.child_map_below([backend_tree[0]])
    real = os.read
    with patch_on_this_thread("os.read", side_effect=lambda fd, n: real(fd, min(n, 3))) as reads:
        piecemeal = platform_compat_ancestry.child_map_below([backend_tree[0]])
    assert reads.called
    assert whole is not None and piecemeal == whole


@linux_only
@pytest.mark.parametrize("unread", ["always", "changing"])
def test_a_tree_that_cannot_be_read_reliably_reads_the_whole_table(
    monkeypatch: pytest.MonkeyPatch,
    backend_tree: list[int],
    of_this_test: Callable[[], bool],
    unread: str,
) -> None:
    walks: list[None] = []

    def _walk(_roots: list[int]) -> dict[int, list[int]]:
        if of_this_test():
            walks.append(None)
        if unread == "always":
            raise FileNotFoundError("no children file")
        return {1: [len(walks)]}

    monkeypatch.setattr(platform_compat_ancestry, "_walk_down", _walk)
    assert ports.backend_process_candidates() == set(backend_tree)
    assert len(walks) == platform_compat_ancestry._WALKS


def test_one_walk_that_missed_a_child_is_not_believed(monkeypatch: pytest.MonkeyPatch) -> None:
    walks: list[Any] = [{1: [2]}, {1: [2, 3]}, {1: [2, 3]}]
    monkeypatch.setattr(platform_compat_ancestry, "_walk_down", lambda _roots: walks.pop(0))
    assert platform_compat_ancestry.child_map_below([1]) == {1: [2, 3]}

    walks[:] = [{1: [2]}, OSError("a process exited"), {1: [2]}]

    def _walk(_roots: list[int]) -> Any:
        answer = walks.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(platform_compat_ancestry, "_walk_down", _walk)
    assert platform_compat_ancestry.child_map_below([1]) is None


@linux_only
def test_a_root_the_listing_hides_is_not_taken_for_an_exited_one(backend_tree: list[int]) -> None:
    root = str(backend_tree[0])
    real = os.listdir

    def _hidden(path: Any) -> list[str]:
        if str(path) == "/proc":
            return [name for name in real(path) if name != root]
        if str(path) == f"/proc/{root}/task":
            raise FileNotFoundError(path)
        return real(path)

    with patch_on_this_thread("os.listdir", side_effect=_hidden):
        assert platform_compat_ancestry.child_map_below([int(root)]) is None


@walks_down
def test_an_exited_backends_session_is_still_reached() -> None:
    with _session_of(["/bin/sh", "-c", "exec 3<&0; cat <&3 3<&- & exit 0"]) as leader:
        leader.wait(timeout=FALLBACK_TIMEOUT_SECS)
        below = platform_compat_ancestry.child_map_below([leader.pid])
        assert below is not None
        (worker,) = below[leader.pid]
        assert os.getsid(worker) == leader.pid


@walks_down
@pytest.mark.parametrize("adopting", [0, 1])
def test_a_failed_start_leaves_no_process_and_no_setting(adopting: int) -> None:
    prctl, setting = ctypes.CDLL(None).prctl, ctypes.c_int()
    prctl(37, ctypes.byref(setting), 0, 0, 0)
    ours = setting.value
    prctl(36, adopting, 0, 0, 0)
    try:
        with pytest.raises(RuntimeError, match="did not start"):
            with _session_of(["/bin/sh", "-c", "exec 3<&0; cat <&3 3<&- & exit 0"]) as leader:
                raise RuntimeError("did not start")
        with pytest.raises(ProcessLookupError):
            os.killpg(leader.pid, 0)
        prctl(37, ctypes.byref(setting), 0, 0, 0)
        assert setting.value == adopting
    finally:
        prctl(36, ours, 0, 0, 0)


def _request(server: Any, client: Any) -> Any:
    ends = {"sockname": server, "peername": client}
    return SimpleNamespace(
        transport=SimpleNamespace(get_extra_info=lambda name, default=None: ends.get(name)),
        protocol=None,
    )


#: A pid no test process has, as a backend's.
_PID = 2**22 + 1


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch, of_this_test: Callable[[], bool]) -> SimpleNamespace:
    """This test's passes over the backends (``count``); each answers ``answer()``."""
    from kiro_crew.apps import backend

    state = SimpleNamespace(count=0, answer=lambda: frozenset({_PID}))

    def _candidates() -> frozenset[int] | None:
        if of_this_test():
            state.count += 1
        return state.answer()

    monkeypatch.setattr(backend, "backend_process_candidates", _candidates)
    monkeypatch.setattr(app_backend_pass, "_last", None)
    return state


def test_calls_that_wait_together_share_one_list(
    monkeypatch: pytest.MonkeyPatch, looks: SimpleNamespace
) -> None:
    """Forty calls during one pass: the pass they arrived in is not theirs, the next is.

    Each call still makes its own owner lookup, among the shared list.
    """
    looking, go_on = threading.Event(), threading.Event()

    def _slow() -> frozenset[int]:
        looking.set()
        assert go_on.wait(FALLBACK_TIMEOUT_SECS)
        return frozenset({_PID})

    looks.answer = _slow
    own = MagicMock(return_value=frozenset())
    monkeypatch.setattr("kiro_crew.member_memory_auth._request_peer_pids", own)
    request = _request(("127.0.0.1", 1), ("127.0.0.1", 2))
    with ThreadPoolExecutor(2) as pool:
        before = app_backend_pass.passes_begun()
        first = pool.submit(sessionless._named_session_app, request, before)
        assert looking.wait(FALLBACK_TIMEOUT_SECS)
        during = app_backend_pass.passes_begun()
        burst = [pool.submit(sessionless._named_session_app, request, during) for _ in range(40)]
        go_on.set()
        assert [call.result(FALLBACK_TIMEOUT_SECS) for call in (first, *burst)] == [""] * 41
    assert looks.count == 2
    assert own.call_count == 41
    assert all(
        call.args == (request, frozenset({_PID, os.getpid()})) for call in own.call_args_list
    )


def test_a_later_call_never_gets_an_earlier_list(looks: SimpleNamespace) -> None:
    looks.answer = lambda: frozenset({looks.count})
    for expected in (1, 2, 3):
        assert app_backend_pass.backend_pass(app_backend_pass.passes_begun()) == {expected}
        assert looks.count == expected


def test_a_call_held_by_a_backend_process_is_matched_with_the_shared_list(
    monkeypatch: pytest.MonkeyPatch, looks: SimpleNamespace
) -> None:
    from kiro_crew.apps import backend

    asked: list[Any] = []

    def _peers(_request: Any, among: Any = None) -> frozenset[int]:
        asked.append(among)
        return frozenset({_PID})

    monkeypatch.setattr("kiro_crew.member_memory_auth._request_peer_pids", _peers)
    monkeypatch.setattr(backend, "backend_process_apps", lambda _pid: {APP})
    monkeypatch.setattr(sessionless, "_still_running", lambda *_: True)
    request = _request(("127.0.0.1", 1), ("127.0.0.1", 2))
    assert sessionless._named_session_app(request, app_backend_pass.passes_begun()) == APP
    assert asked == [frozenset({_PID, os.getpid()}), frozenset({_PID})]


@pytest.mark.parametrize(
    ("listed", "asked_among"),
    [(frozenset(), []), (None, [None])],
    ids=["no-backend", "unlisted"],
)
def test_an_empty_list_needs_no_lookup_and_none_asks_over_every_process(
    monkeypatch: pytest.MonkeyPatch,
    looks: SimpleNamespace,
    listed: frozenset[int] | None,
    asked_among: list[Any],
) -> None:
    looks.answer = lambda: listed
    asked: list[Any] = []

    def _peers(_request: Any, among: Any = None) -> frozenset[int]:
        asked.append(among)
        return frozenset()

    monkeypatch.setattr("kiro_crew.member_memory_auth._request_peer_pids", _peers)
    request = _request(("127.0.0.1", 1), ("127.0.0.1", 2))
    assert sessionless._named_session_app(request, app_backend_pass.passes_begun()) == ""
    assert asked == asked_among


def test_a_failed_pass_is_not_kept(looks: SimpleNamespace) -> None:
    looks.answer = MagicMock(side_effect=OSError("gone"))
    before = app_backend_pass.passes_begun()
    for _ in range(2):
        with pytest.raises(OSError):
            app_backend_pass.backend_pass(before)
    assert looks.count == 2
