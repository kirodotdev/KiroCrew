"""The loop-silent guard step's "left" list must not name the processes it just stopped.

A worker's shell tool runs ``bash -c 'cd repo && pytest -n 2'``: the guard's scan
finds two candidate trees over the same pytest processes, the tier-1 ``pytest`` tree
and the tier-2 ``bash`` tree that holds it (or a tier-3 ``make test`` tree). When
``TreeHold.step`` stops the pytest tree, the trees it lists as left are measured
after the stop, so the watchdog's reason record does not tell the chat those
gigabytes are "Still running". Pure logic over a fake process view whose stop
removes the processes it ended, so it counts the same on every host.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import session_memory_guard as guard
from kiro_crew import session_memory_guard_hold as hold
from kiro_crew.dashboard import watchdog_reasons
from kiro_crew.session_memory_guard import ProcessView

RUNTIME = 100
PYTEST = b"/venv/bin/python\x00-m\x00pytest\x00-n\x002\x00test"
XDIST = b"/venv/bin/python\x00-c\x00import sys;exec(eval(sys.stdin.readline()))"
SHELL = b"/bin/bash\x00-c\x00cd repo && pytest -n 2"


class _Host:
    def __init__(self) -> None:
        self.procs: dict[int, tuple[bytes, float, list[int]]] = {
            RUNTIME: (b"/usr/bin/kiro-cli\x00acp", 50.0, [])
        }
        self.parents: dict[int, int] = {}

    def add(self, pid: int, cmd: bytes, rss: float, parent: int) -> None:
        self.procs[pid] = (cmd, rss, [])
        self.parents[pid] = parent
        self.procs[parent][2].append(pid)

    def end(self, pid: int) -> None:
        """The process exits: it leaves its parent's children and the host."""
        self.procs.pop(pid)
        self.procs[self.parents.pop(pid)][2].remove(pid)

    def view(self) -> ProcessView:
        return ProcessView(
            children=lambda pid: list(self.procs.get(pid, (b"", 0.0, []))[2]),
            cmdline=lambda pid: self.procs.get(pid, (b"", 0.0, []))[0],
            rss_mb=lambda pid: self.procs.get(pid, (b"", 0.0, []))[1],
            start_id=lambda pid: f"s{pid}" if pid in self.procs else None,
            leftovers=lambda _root: [],
            parent_of=lambda pid: self.parents.get(pid),
            verifies_parents=True,
            # The shell tool's marker: set on every tool process, not on the runtime.
            is_shell_tool=lambda pid: pid != RUNTIME,
        )


def _shell_running_pytest(host: _Host, pytest_mb: float = 100.0) -> None:
    host.add(110, SHELL, 5.0, RUNTIME)
    host.add(120, PYTEST, pytest_mb, 110)
    host.add(121, XDIST, 1200.0, 120)
    host.add(122, XDIST, 1200.0, 120)


def _inputs() -> hold.Inputs:
    return hold.Inputs(
        {RUNTIME: "worker-1"},
        frozenset({RUNTIME}),
        {RUNTIME: "x"},
        {RUNTIME: ["worker-1"]},
        {},
        lambda _key: "it_7",
    )


def _hold(
    host: _Host,
    *,
    ends: Callable[[guard.Candidate], list[int]] = lambda c: [pid for pid, _s in c.targets],
    scan: Callable[..., list[guard.Candidate] | None] | None = None,
) -> tuple[hold.TreeHold, list[int]]:
    """A hold over *host* whose stop ends the pids *ends* names for the chosen tree."""
    stopped: list[int] = []

    def _stop(c: guard.Candidate, _protected: frozenset[int]) -> tuple[int, str]:
        stopped.append(c.root_pid)
        gone = ends(c)
        for pid in gone:
            host.end(pid)
        return len(gone), "TERM"

    def _scan(runtimes, protected, _spawned):
        return guard.scan(runtimes, protected, host.view())

    th = hold.TreeHold(
        scan=scan or _scan,
        stop=_stop,
        can_stop=lambda: True,
        free_gb=lambda: 0.5,
        psi=lambda: 60.0,
        state=lambda: (_inputs(), 4.0, 1.0),
    )
    return th, stopped


def _left(step: hold.Step) -> list[tuple[str, int, int]]:
    return [(t.label, t.rss_mb, t.procs) for t in step.left]


def _notice(step: hold.Step) -> str:
    record: dict[str, Any] = {
        "event": "hold",
        "silence_secs": 40.0,
        "stopped": [t.as_record() for t in step.stopped],
        "failed": [t.as_record() for t in step.failed],
        "left": [t.as_record() for t in step.left],
    }
    trees = watchdog_reasons._trees_by_chat(record)["worker-1"]
    return watchdog_reasons.notice(record, trees)


def test_a_stopped_pytest_is_not_listed_as_left_inside_its_shell() -> None:
    host = _Host()
    _shell_running_pytest(host)
    th, stopped = _hold(host)

    step = th.step()

    assert stopped == [120]  # the tier-1 pytest tree, 2,500 MB
    assert [(t.label, t.rss_mb, t.procs) for t in step.stopped] == [("pytest", 2500, 3)]
    # What is left of the bash tree is bash itself, 5 MB: under the guard's floor.
    assert _left(step) == [], f"the step lists the processes it just stopped as left: {_left(step)}"
    notice = _notice(step)
    assert "Crew stopped `pytest` (2.4 GB, 3 processes)" in notice
    assert "Still running" not in notice


def test_a_shell_whose_other_work_is_over_the_floor_is_left_at_its_remaining_size() -> None:
    host = _Host()
    _shell_running_pytest(host)
    host.add(130, b"/usr/bin/node\x00build.js", 1000.0, 110)
    th, stopped = _hold(host)

    step = th.step()

    assert stopped == [120]
    assert _left(step) == [("node", 1005, 2)]
    assert "Still running: `node` (1.0 GB, 2 processes)" in _notice(step)


def test_an_engine_child_make_holding_the_stopped_pytest_is_not_left() -> None:
    host = _Host()
    host.add(110, b"/usr/bin/make\x00test", 20.0, RUNTIME)
    host.add(120, PYTEST, 100.0, 110)
    host.add(121, XDIST, 1200.0, 120)
    host.add(122, XDIST, 1200.0, 120)
    before = guard.scan({RUNTIME: "worker-1"}, frozenset({RUNTIME}), host.view())
    assert sorted((c.tier, c.root_pid) for c in before) == [
        (guard.TIER_ENGINE_CHILD, 110),
        (guard.TIER_TEST, 120),
    ]
    th, stopped = _hold(host)

    step = th.step()

    assert stopped == [120]
    assert _left(step) == []


def test_a_stop_that_ends_nothing_still_counts_the_tree_around_it() -> None:
    """A tree the stop could not end is still alive inside the shell that holds it."""
    host = _Host()
    _shell_running_pytest(host)
    reads: list[int] = []

    def _scan(runtimes, protected, _spawned):
        reads.append(1)
        return guard.scan(runtimes, protected, host.view())

    th, stopped = _hold(host, ends=lambda _c: [], scan=_scan)

    step = th.step()

    assert stopped == [120] and step.failed and not step.stopped
    assert _left(step) == [("python", 2505, 4)]
    assert len(reads) == 2, "the trees are read again after every stop"


def test_a_tree_that_exits_before_its_stop_is_not_left_inside_its_shell() -> None:
    """The stop signals nothing (it returns 0) because the run exited on its own."""
    host = _Host()
    _shell_running_pytest(host)

    def _exits_first(_c: guard.Candidate) -> list[int]:
        for pid in (121, 122, 120):
            host.end(pid)
        return []

    th, stopped = _hold(host, ends=_exits_first)

    step = th.step()

    assert stopped == [120] and step.failed and not step.stopped
    assert _left(step) == []


def test_a_partial_stop_counts_the_members_it_did_not_end() -> None:
    """The workers end, the pytest parent does not: the shell still holds that parent."""
    host = _Host()
    _shell_running_pytest(host, pytest_mb=600.0)
    th, stopped = _hold(host, ends=lambda _c: [121, 122])

    step = th.step()

    assert stopped == [120] and step.stopped[0].ended == 2
    assert _left(step) == [("python", 605, 2)]


def test_without_a_second_read_a_full_stop_is_taken_out_of_the_trees_around_it() -> None:
    host = _Host()
    _shell_running_pytest(host)
    host.add(130, b"/usr/bin/node\x00build.js", 1000.0, 110)
    reads = iter([guard.scan({RUNTIME: "worker-1"}, frozenset({RUNTIME}), host.view()), None])
    th, stopped = _hold(host, scan=lambda *_a: next(reads))

    step = th.step()

    assert stopped == [120]
    assert _left(step) == [("node", 1005, 2)]


def test_without_a_second_read_small_shares_are_summed_before_they_are_rounded() -> None:
    """400 forked workers at 1.5 MB each hold 600 MB, not the 400 MB of their whole parts."""
    host = _Host()
    _shell_running_pytest(host)
    for pid in range(1000, 1400):
        host.add(pid, b"/usr/bin/python3\x00pool.py", 1.5, 110)
    reads = iter([guard.scan({RUNTIME: "worker-1"}, frozenset({RUNTIME}), host.view()), None])
    th, stopped = _hold(host, scan=lambda *_a: next(reads))

    step = th.step()

    assert stopped == [120]
    assert _left(step) == [("bash", 605, 401)]


def test_a_second_read_that_raises_still_reports_the_stop() -> None:
    host = _Host()
    _shell_running_pytest(host)
    first = guard.scan({RUNTIME: "worker-1"}, frozenset({RUNTIME}), host.view())
    calls: list[int] = []

    def _scan(*_a: Any) -> list[guard.Candidate]:
        calls.append(1)
        if len(calls) > 1:
            raise OSError("proc unreadable")
        return first

    th, stopped = _hold(host, scan=_scan)

    step = th.step()

    assert stopped == [120] and [t.label for t in step.stopped] == ["pytest"]
    assert _left(step) == []


def test_a_stop_that_raises_after_ending_some_reads_the_trees_again() -> None:
    host = _Host()
    _shell_running_pytest(host, pytest_mb=600.0)

    def _ends_workers_then_raises(_c: guard.Candidate) -> list[int]:
        host.end(121)
        host.end(122)
        raise OSError("pidfd refused")

    th, stopped = _hold(host, ends=_ends_workers_then_raises)

    step = th.step()

    assert stopped == [120] and step.failed and step.failed[0].ended == 0
    assert _left(step) == [("python", 605, 2)]


def test_the_survey_still_lists_both_trees_before_any_stop() -> None:
    host = _Host()
    _shell_running_pytest(host)
    th, stopped = _hold(host)

    survey = [(t.label, t.rss_mb, t.procs) for t in th.survey()]

    assert stopped == []
    assert survey == [("python", 2505, 4), ("pytest", 2500, 3)]
