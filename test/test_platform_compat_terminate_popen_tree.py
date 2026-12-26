"""``terminate_popen_tree_pinned``: a child and its descendants stopped by pid, never by group.

Driven by mocks: the descendant read, the start-id reads and the signals are swapped
through the facade, and the grace runs on a ``ManualClock``, so no process is
started or signalled. The real-tree proof is the launcher test in
``test_cron_script_mcp_close.py``.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import platform_compat, platform_compat_kill
from kiro_crew.platform_compat import SIGKILL, SIGTERM
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import unallocatable_pids

ROOT, LAUNCHER, SERVER, HELPER = unallocatable_pids(4)
GRACE = 5  # the subject's default grace, which the ManualClock lets the tests run out


def _tree(monkeypatch, descendants, *, ends_on_term=(), pidfd_ends=0, linux=False):
    """Install a fake tree whose members live until signalled.

    *descendants* is what the read answers (a list, ``None``, or an exception to
    raise). SIGTERM ends a member in *ends_on_term*; SIGKILL ends any member. The
    returned record lists every ``(pid, sig)`` sent by pid, and ``alive`` maps a pid
    to its current start id, which a test may change to stand for a recycled pid.
    The host is macOS unless *linux*; on Linux the pidfd route
    (``terminate_pids_pinned``) is a stand-in that records its targets and reports
    *pidfd_ends* identities ended, ending that many members itself.
    """
    members = descendants if isinstance(descendants, list) else []
    alive = {pid: start_id for pid, start_id in members}
    record = SimpleNamespace(reads=[], signals=[], alive=alive, pidfd_calls=[])

    def pidfd_route(targets, *, protected_pids=(), grace_secs=3.0):
        record.pidfd_calls.append((list(targets), grace_secs))
        for pid, _start_id in list(targets)[:pidfd_ends]:
            alive.pop(pid, None)
        return pidfd_ends

    monkeypatch.setattr(platform_compat, "IS_LINUX", linux)
    monkeypatch.setattr(platform_compat, "terminate_pids_pinned", pidfd_route)

    def read(pid):
        record.reads.append(pid)
        if isinstance(descendants, Exception):
            raise descendants
        return descendants

    def kill(pid, sig):
        record.signals.append((pid, sig))
        if sig == SIGKILL or pid in ends_on_term:
            alive.pop(pid, None)
        return True

    monkeypatch.setattr(platform_compat, "pinned_descendants", read)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: alive.get(pid))
    monkeypatch.setattr(platform_compat, "kill_pid", kill)
    return record


def _proc(*, wait_times_out=False):
    proc = MagicMock(pid=ROOT)
    proc.returncode = None
    if wait_times_out:
        proc.wait.side_effect = [subprocess.TimeoutExpired("server", GRACE), None]
    return proc


def test_an_already_reaped_child_never_reads_or_signals_descendants(monkeypatch):
    tree = _tree(monkeypatch, [(SERVER, "s2")])
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)
    proc = _proc()
    proc.returncode = 0

    platform_compat.terminate_popen_tree_pinned(proc)

    assert tree.reads == []
    assert tree.signals == []
    assert clock.sleeps == ()
    proc.terminate.assert_called_once_with()
    proc.wait.assert_called_once()


def test_the_processes_the_caller_names_are_stopped_once_the_child_is_reaped(monkeypatch):
    tree = _tree(monkeypatch, [(HELPER, "s3")])
    ManualClock().install(monkeypatch, platform_compat_kill)
    proc = _proc()
    proc.returncode = 0

    platform_compat.terminate_popen_tree_pinned(proc, also=[(ROOT, "s0"), (HELPER, "s3")])

    assert tree.reads == []
    assert tree.signals == [(HELPER, SIGTERM), (HELPER, SIGKILL)], "and never the child's own pid"


def test_the_children_of_a_process_that_took_the_reaped_childs_pid_are_not_signalled(monkeypatch):
    tree = _tree(monkeypatch, [(SERVER, "s2")])
    ManualClock().install(monkeypatch, platform_compat_kill)
    tree.alive[ROOT] = "s0-recycled"

    platform_compat.terminate_popen_tree_pinned(_proc(), start_id="s0")

    assert (tree.reads, tree.signals) == ([ROOT], [])


def test_the_child_and_its_descendants_get_sigterm_then_the_survivors_sigkill(monkeypatch):
    tree = _tree(
        monkeypatch,
        [(LAUNCHER, "s1"), (SERVER, "s2"), (HELPER, "s3")],
        ends_on_term={LAUNCHER, SERVER},
    )
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)
    proc = _proc()

    platform_compat.terminate_popen_tree_pinned(proc)

    proc.terminate.assert_called_once_with()
    proc.wait.assert_called_once()
    proc.kill.assert_not_called()
    assert tree.signals == [
        (LAUNCHER, SIGTERM),
        (SERVER, SIGTERM),
        (HELPER, SIGTERM),
        (HELPER, SIGKILL),
    ]
    assert sum(clock.sleeps) == pytest.approx(GRACE), "a survivor is given the whole grace"


def test_a_pid_recycled_after_the_read_is_never_signalled(monkeypatch):
    tree = _tree(monkeypatch, [(LAUNCHER, "s1"), (SERVER, "s2")], ends_on_term={LAUNCHER})
    tree.alive[SERVER] = "s2-recycled"
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)

    platform_compat.terminate_popen_tree_pinned(_proc())

    assert tree.signals == [(LAUNCHER, SIGTERM)]
    assert clock.sleeps == (), "nothing of the read tree is left, so no grace is waited"


def test_on_linux_the_descendants_go_leaf_first_through_the_pidfd_route(monkeypatch):
    tree = _tree(monkeypatch, [(LAUNCHER, "s1"), (SERVER, "s2")], linux=True, pidfd_ends=2)
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)
    proc = _proc()

    platform_compat.terminate_popen_tree_pinned(proc)

    assert tree.pidfd_calls == [([(SERVER, "s2"), (LAUNCHER, "s1")], GRACE)]
    assert tree.signals == [], "nothing is signalled by bare pid once the pidfd route ended them"
    assert clock.sleeps == ()
    proc.terminate.assert_called_once_with()
    proc.wait.assert_called_once()


def test_on_linux_a_pidfd_route_that_delivered_nothing_falls_back_to_signalling_by_pid(monkeypatch):
    tree = _tree(monkeypatch, [(SERVER, "s2")], linux=True, pidfd_ends=0)
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)

    platform_compat.terminate_popen_tree_pinned(_proc())

    assert len(tree.pidfd_calls) == 1
    assert tree.signals == [(SERVER, SIGTERM), (SERVER, SIGKILL)]
    assert sum(clock.sleeps) == pytest.approx(GRACE)


def test_on_linux_a_descendant_the_pidfd_route_could_not_pin_is_still_signalled_by_pid(monkeypatch):
    tree = _tree(monkeypatch, [(LAUNCHER, "s1"), (SERVER, "s2")], linux=True, pidfd_ends=1)
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)

    platform_compat.terminate_popen_tree_pinned(_proc())

    assert SERVER not in tree.alive, "the route ended the leaf it pinned"
    assert tree.signals == [
        (LAUNCHER, SIGTERM),
        (LAUNCHER, SIGKILL),
    ], "the one it could not pin is not dropped with the one it ended"


def test_on_linux_the_grace_the_pidfd_route_used_is_not_waited_again(monkeypatch):
    tree = _tree(monkeypatch, [(SERVER, "s2")], linux=True, pidfd_ends=1)
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)
    route = platform_compat.terminate_pids_pinned

    def slow_route(targets, **kwargs):
        platform_compat_kill.time.sleep(kwargs["grace_secs"])  # the survivors took the whole grace
        return route(targets, **kwargs)

    monkeypatch.setattr(platform_compat, "terminate_pids_pinned", slow_route)
    proc = _proc()
    proc.wait.side_effect = [subprocess.TimeoutExpired("server", 0), None]

    platform_compat.terminate_popen_tree_pinned(proc)

    assert proc.wait.call_args_list[0].kwargs == {"timeout": 0.0}
    proc.kill.assert_called_once_with()
    assert tree.signals == []


def test_on_linux_descendants_already_gone_are_not_signalled_by_pid(monkeypatch):
    tree = _tree(monkeypatch, [(SERVER, "s2")], linux=True, pidfd_ends=0)
    tree.alive.clear()  # exited before the route could pin it
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)

    platform_compat.terminate_popen_tree_pinned(_proc())

    assert tree.signals == []
    assert clock.sleeps == ()


@pytest.mark.parametrize("reaped", [True, False])
def test_a_child_that_ignores_sigterm_is_killed_and_its_descendants_follow(monkeypatch, reaped):
    tree = _tree(monkeypatch, [(SERVER, "s2")])
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)
    proc = _proc(wait_times_out=True)
    if not reaped:  # the kernel holds the killed child in I/O
        proc.wait.side_effect = lambda timeout: (_ for _ in ()).throw(
            subprocess.TimeoutExpired("server", timeout)
        )

    reap_secs = None if reaped else 7
    platform_compat.terminate_popen_tree_pinned(proc, reap_secs=reap_secs)

    proc.kill.assert_called_once_with()
    assert proc.wait.call_count == 2
    assert proc.wait.call_args.kwargs == ({} if reaped else {"timeout": reap_secs})
    assert tree.signals == [(SERVER, SIGTERM), (SERVER, SIGKILL)]


@pytest.mark.parametrize("answer", [None, OSError("proc unreadable")], ids=["none", "raises"])
def test_a_failed_descendant_read_stops_the_direct_child_alone(monkeypatch, answer):
    tree = _tree(monkeypatch, answer)
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat_kill)
    proc = _proc()

    platform_compat.terminate_popen_tree_pinned(proc)

    proc.terminate.assert_called_once_with()
    proc.wait.assert_called_once()
    assert tree.signals == []
    assert clock.sleeps == ()


# ── the descendant read ─────────────────────────────────────────────────────


def _identities(monkeypatch, records, *, linux=True, child_map=None, darwin_children=None):
    """A host whose ``/proc`` (or kernel) answers *records*: pid -> (start_id, ppid)."""
    monkeypatch.setattr(platform_compat, "IS_LINUX", linux)
    monkeypatch.setattr(platform_compat, "IS_MACOS", not linux)
    monkeypatch.setattr(platform_compat, "proc_child_map", lambda: child_map)
    monkeypatch.setattr(
        platform_compat,
        "darwin_child_pids",
        lambda pid: None if darwin_children is None else darwin_children.get(pid),
    )

    def identity(pid, *, proc_root=None):
        row = records.get(pid)
        return None if row is None else platform_compat.ProcessStartIdentity(*row)

    monkeypatch.setattr(platform_compat, "get_process_start_identity", identity)
    return records


def test_the_read_binds_each_child_to_the_parent_that_listed_it(monkeypatch):
    _identities(
        monkeypatch,
        {ROOT: ("100", 1), LAUNCHER: ("100", ROOT), SERVER: ("100", LAUNCHER), HELPER: ("7", 1)},
        child_map={ROOT: [LAUNCHER], LAUNCHER: [SERVER, HELPER]},
    )
    found = platform_compat.pinned_descendants(ROOT)
    assert found == [(LAUNCHER, "100"), (SERVER, "100")], (
        "a child started in its parent's own tick is kept; a listed pid whose record now "
        "names another parent (recycled, or reparented to init) is dropped"
    )


def test_a_parent_whose_identity_changed_takes_its_listed_children_out(monkeypatch):
    records = _identities(
        monkeypatch,
        {ROOT: ("100", 1), LAUNCHER: ("100", ROOT), SERVER: ("100", LAUNCHER)},
        child_map={ROOT: [LAUNCHER], LAUNCHER: [SERVER]},
    )
    # The launcher as its parent's child, then re-read after its own children were listed.
    launcher_reads = iter([("100", ROOT), ("999", ROOT)])
    fake = platform_compat.get_process_start_identity

    def identity(pid, *, proc_root=None):
        if pid == LAUNCHER:
            return platform_compat.ProcessStartIdentity(*next(launcher_reads))
        return fake(pid, proc_root=proc_root)

    monkeypatch.setattr(platform_compat, "get_process_start_identity", identity)
    assert platform_compat.pinned_descendants(ROOT) == [(LAUNCHER, "100")], (
        "the server's record was readable, but the parent it names was not proven to be "
        "the launcher that was listed"
    )
    assert records[SERVER] == ("100", LAUNCHER)


def test_an_unreadable_host_answers_none(monkeypatch):
    _identities(monkeypatch, {ROOT: ("100", 1)}, child_map=None)
    assert platform_compat.pinned_descendants(ROOT) is None
    _identities(monkeypatch, {}, child_map={})
    assert platform_compat.pinned_descendants(ROOT) is None, "a root it cannot identify"
    assert platform_compat.pinned_descendants(1) is None


def test_macos_walks_the_kernel_child_lists_and_stops_on_an_unreadable_one(monkeypatch):
    records = {ROOT: ("100.5", 1), LAUNCHER: ("100.5", ROOT), SERVER: ("100.6", LAUNCHER)}
    _identities(
        monkeypatch,
        records,
        linux=False,
        darwin_children={ROOT: [LAUNCHER], LAUNCHER: [SERVER], SERVER: []},
    )
    assert platform_compat.pinned_descendants(ROOT) == [(LAUNCHER, "100.5"), (SERVER, "100.6")]
    _identities(monkeypatch, records, linux=False, darwin_children={ROOT: [LAUNCHER]})
    assert platform_compat.pinned_descendants(ROOT) is None, "the launcher's list was unreadable"
