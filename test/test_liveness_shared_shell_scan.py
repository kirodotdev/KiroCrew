"""The unmatched shell check reads a shared runtime's tree once for every session asking.

Each session's shell check on a shared runtime read every process under the runtime
(its children, then each one's ``stat`` and ``cmdline``) for itself. At 1000 live
workers on 7 engines those reads held the gateway's interpreter lock 38-68 % of the
time. ``fabric_liveness_proc.shared_shell_scan`` hands the checks that ask at
once one scan's rows, and only a scan that started reading after each of them asked,
so every verdict is the one its own reading would have given.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kiro_crew.acp import (
    fabric_liveness,
    fabric_liveness_owner,
    fabric_liveness_proc,
    liveness,
)
from kiro_crew.acp.fabric_liveness import DispatchLoopOracle
from kiro_crew.acp.liveness import LivenessOracle, ToolCallState, consult_offloaded
from kiro_crew.executors_fabric import LIVENESS_THREAD_PREFIX
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: Shared readings exist only with the runtime fabric on.
pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc walk"),
]

_RUNTIME = 100


class _Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _proc(root: Path, tree: dict[int, dict]) -> Path:
    """A fake ``/proc`` with *tree* as ``{pid: {"children", "cmdline", "state", "start"}}``."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "uptime").write_text("5000.00 9000.00\n")
    parents = {c: p for p, row in tree.items() for c in row.get("children", [])}
    for pid, row in tree.items():
        d = root / str(pid)
        (d / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
        (d / "task" / str(pid) / "children").write_text(
            " ".join(str(c) for c in row.get("children", []))
        )
        fields = ["0"] * 50
        fields[0] = row.get("state", "S")
        fields[1] = str(parents.get(pid, 0))
        fields[19] = str(int(row.get("start", 10_000_000)))
        (d / "stat").write_text(f"{pid} (fake) {' '.join(fields)}\n")
        if "cmdline" in row:
            (d / "cmdline").write_bytes(row["cmdline"].replace(" ", "\0").encode() + b"\0")
    return root


def _tool(command: str, clock: _Clock) -> ToolCallState:
    return ToolCallState(
        title="bash",
        command=command,
        dispatch_ts=clock.t,
        dispatch_boot_ts=clock.t,
        is_shell=True,
    )


def _oracle(root: Path, clock: _Clock) -> LivenessOracle:
    return LivenessOracle(str(root), now=clock)


#: Recorded shapes of a runtime's tree, each beside the command a session waits on.
_TREES: dict[str, tuple[dict[int, dict], str]] = {
    "matched fresh child": (
        {
            _RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"},
            200: {"cmdline": "bash -c make all"},
        },
        "make all",
    ),
    "older lookalike only": (
        {
            _RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"},
            200: {"cmdline": "bash -c make all", "start": 0},
        },
        "make all",
    ),
    "no child at all": ({_RUNTIME: {"children": [], "cmdline": "kiro-cli acp"}}, "make all"),
    "unrelated fresh child": (
        {_RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"}, 200: {"cmdline": "node server"}},
        "make all",
    ),
    "zombie only": (
        {
            _RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"},
            200: {"cmdline": "bash -c make all", "state": "Z"},
        },
        "make all",
    ),
    "unreadable cmdline": (
        {_RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"}, 200: {}},
        "make all",
    ),
    "two sibling matches": (
        {
            _RUNTIME: {"children": [200, 201], "cmdline": "kiro-cli acp"},
            200: {"cmdline": "bash -c make all"},
            201: {"cmdline": "bash -c make all"},
        },
        "make all",
    ),
    "shell and its exec child": (
        {
            _RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"},
            200: {"cmdline": "bash -c make all", "children": [300]},
            300: {"cmdline": "make all"},
        },
        "make all",
    ),
}


def _direct_scan(_proc_root, _pid, scan, **_kwargs):
    """Every check reads the tree for itself."""
    return scan()


@pytest.mark.parametrize("name", sorted(_TREES))
def test_every_recorded_tree_gives_the_verdict_its_own_reading_gave(tmp_path, monkeypatch, name):
    tree, command = _TREES[name]
    root = _proc(tmp_path / "proc", tree)
    clock = _Clock()

    shared_tool = _tool(command, clock)
    shared = _oracle(root, clock).check_tool(_RUNTIME, shared_tool)
    monkeypatch.setattr(fabric_liveness, "shared_shell_scan", _direct_scan)
    own_tool = _tool(command, clock)
    own = _oracle(root, clock).check_tool(_RUNTIME, own_tool)

    assert shared == own
    assert shared_tool.shell_cleanup_disqualified == own_tool.shell_cleanup_disqualified


@pytest.fixture
def held_scan(monkeypatch):
    """Reads of the runtime's tree, counted and held so the order is fixed.

    The first read waits for ``release``. The second waits until the checks that will
    share it have all arrived: the four that deferred on the first read, and three of
    them again on this one (the fourth is reading it). On code that does not share,
    every check reads for itself, so the second read goes on once all five have read.
    """
    reads: list[int] = []
    deferred: list[object] = []
    release = threading.Event()
    real = liveness.iter_descendants

    def held(proc_root: str, pid: int) -> list[int]:
        # Only the runtime's whole tree: a matched child's own subtree is read apart.
        if pid == _RUNTIME:
            reads.append(pid)
            if len(reads) == 1:
                assert release.wait(FALLBACK_TIMEOUT_SECS)
            elif len(reads) == 2:
                wait_until(lambda: len(deferred) >= 4 + 3 or len(reads) >= 5)
        return real(proc_root, pid)

    monkeypatch.setattr(liveness, "iter_descendants", held)
    real_init = fabric_liveness_proc.WalkInFlight.__init__

    def counted(self, done, *, joinable):
        deferred.append(done)
        real_init(self, done, joinable=joinable)

    monkeypatch.setattr(fabric_liveness_proc.WalkInFlight, "__init__", counted)
    return reads, deferred, release


class _Holder:
    _consult_future = None


def test_checks_that_ask_at_once_share_two_readings_and_keep_their_verdicts(tmp_path, held_scan):
    """One check reads; the four that arrive meanwhile wait on the loop, then share
    one reading that started after all of them asked."""
    reads, deferred, release = held_scan
    tree, command = _TREES["matched fresh child"]
    root = _proc(tmp_path / "proc", tree)
    clock = _Clock()
    pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix=f"{LIVENESS_THREAD_PREFIX}_t")

    async def run() -> list[tuple[str, str]]:
        consults = [
            asyncio.ensure_future(
                consult_offloaded(
                    _Holder(),
                    _oracle(root, clock).check_tool,
                    (_RUNTIME, _tool(command, clock)),
                    executor_factory=lambda: pool,
                )
            )
            for _ in range(5)
        ]
        # Every check is either reading the tree or waiting for the reading.
        await asyncio.to_thread(wait_until, lambda: len(reads) + len(deferred) >= 5)
        release.set()
        return list(await asyncio.gather(*consults))

    try:
        verdicts = asyncio.run(run())
    finally:
        release.set()
        pool.shutdown(wait=True)

    alone = _oracle(root, clock).check_tool(_RUNTIME, _tool(command, clock))
    assert verdicts == [alone] * 5
    assert len(reads) == 2 + 1  # the shared two, then the check alone above
    assert fabric_liveness_proc._running_scans == {}


@pytest.fixture
def scan_waiters(monkeypatch) -> list[object]:
    """Every wait on a running scan, recorded as it starts."""
    waits: list[object] = []
    real = fabric_liveness_proc.WalkDone.wait

    def counted(self) -> None:
        waits.append(self)
        real(self)

    monkeypatch.setattr(fabric_liveness_proc.WalkDone, "wait", counted)
    return waits


def test_a_scan_that_raises_leaves_nothing_and_its_waiters_share_the_next_reading(
    scan_waiters,
):
    started = threading.Event()
    release = threading.Event()
    scans: list[str] = []

    def broken() -> list[object]:
        scans.append("broken")
        started.set()
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        raise RuntimeError("read failed")

    def good() -> list[object]:
        scans.append("good")
        # The other two waiters have arrived again and wait on this reading.
        wait_until(lambda: len(scan_waiters) >= 3 + 2)
        return [1, 2]

    raised: list[BaseException] = []

    def first() -> None:
        try:
            fabric_liveness_proc.shared_shell_scan("/proc", 4242, broken)
        except RuntimeError as exc:
            raised.append(exc)

    answers: list[list[object]] = []
    reader = threading.Thread(target=first)
    reader.start()
    assert started.wait(FALLBACK_TIMEOUT_SECS)
    waiters = [
        threading.Thread(
            target=lambda: answers.append(
                fabric_liveness_proc.shared_shell_scan("/proc", 4242, good)
            )
        )
        for _ in range(3)
    ]
    for waiter in waiters:
        waiter.start()
    wait_until(lambda: len(scan_waiters) >= 3)
    release.set()
    wait_until(lambda: not any(t.is_alive() for t in (reader, *waiters)))

    assert len(raised) == 1
    assert answers == [[1, 2]] * 3
    assert scans == ["broken", "good"]
    assert fabric_liveness_proc._running_scans == {}


def test_a_scan_already_reading_when_a_check_asks_does_not_answer_it(scan_waiters):
    """Its reading began before the check asked, so the check waits for the next."""
    started = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def slow() -> list[str]:
        order.append("first")
        started.set()
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        return ["old"]

    first = threading.Thread(target=fabric_liveness_proc.shared_shell_scan, args=("/x", 7, slow))
    first.start()
    assert started.wait(FALLBACK_TIMEOUT_SECS)
    answer: list[list[str]] = []
    second = threading.Thread(
        target=lambda: answer.append(
            fabric_liveness_proc.shared_shell_scan(
                "/x", 7, lambda: order.append("second") or ["new"]
            )
        )
    )
    second.start()
    # Waiting on the first scan, not merely started: it arrived while that one read.
    wait_until(lambda: len(scan_waiters) >= 1)
    release.set()
    wait_until(lambda: not (first.is_alive() or second.is_alive()))
    assert answer == [["new"]] and order == ["first", "second"]


# ── A rerun is answered only by a walk of its own kind ──

_KEY = ("/x", 7)


@pytest.fixture
def waited():
    """The rerun's thread-local walks, cleared after each test."""
    yield fabric_liveness_proc._waited
    fabric_liveness_proc._waited.walk = None
    fabric_liveness_proc._waited.too_early = None


def test_a_rerun_after_a_tree_walk_is_not_answered_with_its_counters(waited):
    tree = fabric_liveness_proc.WalkDone(_KEY, 0.0)
    tree.set((1, True, 2))
    waited.walk = tree

    assert fabric_liveness_proc.shared_shell_scan(*_KEY, lambda: ["rows"]) == ["rows"]


def test_a_rerun_after_a_scan_is_not_answered_with_its_rows(waited):
    scan = fabric_liveness_proc.WalkDone(_KEY, 0.0, kind="scan")
    scan.set(["rows"])
    waited.walk = scan

    _started, sample = fabric_liveness_proc.shared_tree_sample(
        *_KEY, lambda: (5, True, 6), now=lambda: 100.0, may_defer=False
    )
    assert sample == (5, True, 6)


def test_a_tree_walk_that_ended_early_does_not_make_an_older_scan_joinable(waited):
    """Only a too-early SCAN's end moves the arrival back."""
    tree = fabric_liveness_proc.WalkDone(_KEY, 0.0)
    tree.ended_at = 0.5
    waited.too_early = tree
    running = fabric_liveness_proc.WalkDone(_KEY, 1.0, kind="scan")
    fabric_liveness_proc._running_scans[_KEY] = running
    raised: list[fabric_liveness_proc.WalkInFlight] = []

    def ask() -> None:
        fabric_liveness_proc._waited.too_early = tree
        try:
            fabric_liveness_proc.shared_shell_scan(*_KEY, lambda: ["rows"], now=lambda: 5.0)
        except fabric_liveness_proc.WalkInFlight as exc:
            raised.append(exc)
        finally:
            fabric_liveness_proc._waited.too_early = None

    try:
        thread = threading.Thread(target=ask, name=f"{LIVENESS_THREAD_PREFIX}_kind")
        thread.start()
        thread.join(FALLBACK_TIMEOUT_SECS)
    finally:
        fabric_liveness_proc._running_scans.pop(_KEY, None)

    assert len(raised) == 1 and raised[0].joinable is False


def _sharing(root: Path, clock: _Clock) -> LivenessOracle:
    """An oracle built as a session's dispatch loop builds it: it shares readings."""
    return DispatchLoopOracle(str(root), now=clock)


# ── A finished scan answers the checks of its runtime for SHELL_SCAN_SHARE_SECS ──
#
# Every check asks 60 s or more after its call's dispatch, so a reading that
# started after that dispatch and under the window ago still holds the call's child
# while it lives. Such a reading is trusted only for "no matching shell child": a
# match or an absence is read again, fresh.

_OTHER_RUNTIME = 101
_DISPATCHED = 1000.0
_ASKED = 1070.0


@pytest.fixture
def runtime_reads(monkeypatch) -> list[int]:
    """Every whole-runtime read of the tree, by runtime pid."""
    reads: list[int] = []
    real = liveness.iter_descendants

    def counted(proc_root: str, pid: int) -> list[int]:
        if pid in (_RUNTIME, _OTHER_RUNTIME):
            reads.append(pid)
        return real(proc_root, pid)

    monkeypatch.setattr(liveness, "iter_descendants", counted)
    return reads


def _two_runtimes(root: Path, name: str) -> tuple[Path, str]:
    tree, command = _TREES[name]
    other = {
        _OTHER_RUNTIME: {"children": [210], "cmdline": "kiro-cli acp"},
        210: {"cmdline": "node /srv/other-worker.js"},
    }
    return _proc(root, {**tree, **other}), command


def _asks(root: Path, command: str, clock: _Clock, n: int, pid: int = _RUNTIME) -> list:
    """*n* sessions' checks of calls dispatched at _DISPATCHED, asked at clock.t."""
    asked = clock.t
    clock.t = _DISPATCHED
    tools = [_tool(command, clock) for _ in range(n)]
    clock.t = asked
    return [_sharing(root, clock).check_tool(pid, tool) for tool in tools]


def _alone(root: Path, command: str, monkeypatch) -> tuple[str, str]:
    clock = _Clock(_DISPATCHED)
    tool = _tool(command, clock)
    clock.t = _ASKED
    with monkeypatch.context() as m:
        m.setattr(fabric_liveness, "shared_shell_scan", _direct_scan)
        return _sharing(root, clock).check_tool(_RUNTIME, tool)


def test_many_unmatched_checks_in_one_window_read_the_runtime_once(
    tmp_path, runtime_reads, monkeypatch
):
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_ASKED)
    verdicts = _asks(root, command, clock, 50)
    clock.t = _ASKED + fabric_liveness_proc.SHELL_SCAN_SHARE_SECS
    verdicts += _asks(root, command, clock, 50)

    assert runtime_reads == [_RUNTIME]
    assert verdicts == [_alone(root, command, monkeypatch)] * 100
    assert verdicts[0][1] == liveness.EVIDENCE_SHELL_CHILD_UNMATCHED


def test_two_runtimes_never_answer_each_other(tmp_path, runtime_reads):
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_ASKED)
    for pid in (_RUNTIME, _OTHER_RUNTIME, _RUNTIME, _OTHER_RUNTIME):
        _asks(root, command, clock, 3, pid)

    assert runtime_reads == [_RUNTIME, _OTHER_RUNTIME]


@pytest.mark.parametrize(
    ("asked_after", "reads"),
    [
        (0.0, 1),
        (fabric_liveness_proc.SHELL_SCAN_SHARE_SECS, 1),
        (fabric_liveness_proc.SHELL_SCAN_SHARE_SECS + 0.001, 2),
    ],
)
def test_a_reading_older_than_the_window_is_never_used(tmp_path, runtime_reads, asked_after, reads):
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_ASKED)
    _asks(root, command, clock, 1)
    clock.t = _ASKED + asked_after
    _asks(root, command, clock, 1)

    assert len(runtime_reads) == reads


def test_one_session_reads_again_at_every_check(tmp_path, runtime_reads):
    """A runtime with one session: one consult, one scan, as before sharing."""
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_DISPATCHED)
    tool, oracle = _tool(command, clock), _sharing(root, clock)
    for t in (_ASKED, _ASKED + 1.0, _ASKED + 5.0):
        clock.t = t
        oracle.check_tool(_RUNTIME, tool)

    assert len(runtime_reads) == 3


@pytest.mark.parametrize("dispatched", [_ASKED, _ASKED + 1.0])
def test_a_call_dispatched_at_or_after_the_reading_reads_for_itself(
    tmp_path, runtime_reads, dispatched
):
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_ASKED)
    _asks(root, command, clock, 1)
    clock.t = dispatched
    late = _tool(command, clock)
    clock.t = _ASKED + 2.0
    _sharing(root, clock).check_tool(_RUNTIME, late)

    assert len(runtime_reads) == 2


@pytest.mark.parametrize("name", ["matched fresh child", "no child at all", "zombie only"])
def test_a_shared_reading_that_matches_or_finds_nothing_is_read_again(
    tmp_path, runtime_reads, monkeypatch, name
):
    """Only "unmatched" is taken from a shared reading; the rest read fresh, so the
    verdict and the cleanup authority are those of the check's own reading."""
    root, command = _two_runtimes(tmp_path / "proc", name)
    clock = _Clock(_ASKED)
    first = _asks(root, command, clock, 1)
    clock.t = _ASKED + 1.0
    clock_t, dispatch = clock.t, _Clock(_DISPATCHED)
    tool = _tool(command, dispatch)
    second = _sharing(root, clock).check_tool(_RUNTIME, tool)
    own_tool = _tool(command, dispatch)
    with monkeypatch.context() as m:
        m.setattr(fabric_liveness, "shared_shell_scan", _direct_scan)
        own = _sharing(root, _Clock(clock_t)).check_tool(_RUNTIME, own_tool)

    assert len(runtime_reads) == 3
    assert first == [second] and second == own
    assert tool.shell_cleanup_disqualified == own_tool.shell_cleanup_disqualified


def test_a_replaced_child_is_found_by_the_fresh_reading(tmp_path, runtime_reads):
    """The shared reading names pid 200; the call's command now runs as pid 202."""
    root, command = _two_runtimes(tmp_path / "proc", "matched fresh child")
    clock = _Clock(_ASKED)
    _asks(root, command, clock, 1)
    tree = {
        _RUNTIME: {"children": [202], "cmdline": "kiro-cli acp"},
        202: {"cmdline": "bash -c make all"},
    }
    root = _proc(tmp_path / "proc2", tree)
    with_new = _asks(root, command, clock, 1)

    assert with_new == [(liveness.VERDICT_WORKING, "shell child 202 matched command")]


def test_a_lookalike_that_exits_after_the_reading_is_seen_within_the_window(
    tmp_path, runtime_reads, monkeypatch
):
    """The one later answer: the reading still shows a lookalike, so "unmatched"
    (the longer window) instead of "absent", for at most SHELL_SCAN_SHARE_SECS."""
    root, command = _two_runtimes(tmp_path / "proc", "older lookalike only")
    clock = _Clock(_ASKED)
    _asks(root, command, clock, 1)
    (root / "200" / "stat").write_text((root / "200" / "stat").read_text().replace(" S ", " Z ", 1))
    clock.t = _ASKED + 1.0
    within = _asks(root, command, clock, 1)
    clock.t = _ASKED + fabric_liveness_proc.SHELL_SCAN_SHARE_SECS + 1.0
    after = _asks(root, command, clock, 1)

    assert within[0][1] == liveness.EVIDENCE_SHELL_CHILD_UNMATCHED
    assert after[0][1].startswith(liveness.EVIDENCE_SHELL_CHILD_ABSENT)


def test_a_scan_that_raises_is_kept_for_no_one():
    clock = _Clock(_ASKED)

    def broken() -> list[object]:
        raise RuntimeError("engine gone")

    with pytest.raises(RuntimeError):
        fabric_liveness_proc.shared_shell_scan(*_KEY, broken, since=_DISPATCHED, clock=clock)
    assert fabric_liveness_proc._last_scans == {} and fabric_liveness_proc._running_scans == {}
    assert fabric_liveness_proc.shared_shell_scan(
        *_KEY, lambda: ["new"], since=_DISPATCHED, clock=clock
    ) == ["new"]


def test_a_reading_of_a_runtime_gone_a_minute_is_dropped():
    clock = _Clock(_ASKED)
    fabric_liveness_proc.shared_shell_scan("/x", 1, lambda: ["a"], since=_DISPATCHED, clock=clock)
    clock.t += fabric_liveness_proc._TREE_SAMPLE_KEEP_SECS + 1.0
    fabric_liveness_proc.shared_shell_scan("/x", 2, lambda: ["b"], since=_DISPATCHED, clock=clock)

    assert list(fabric_liveness_proc._last_scans) == [("/x", 2)]


def test_what_finished_scans_keep_is_bounded_in_size_and_number():
    """The command lines outlive the build; nothing drops the last ones until a new scan."""
    clock = _Clock(_ASKED)

    def ask(pid: int, rows: list[object]) -> list[object]:
        return fabric_liveness_proc.shared_shell_scan(
            "/x", pid, lambda: rows, since=_DISPATCHED, clock=clock
        )

    big = ["c" * (fabric_liveness_proc._LAST_SCAN_MAX_CHARS + 1)]
    assert ask(1, ["a"]) == ["a"]
    clock.t += fabric_liveness_proc.SHELL_SCAN_SHARE_SECS + 1.0
    assert ask(1, big) == big  # answered whole, and the older reading does not stay
    assert fabric_liveness_proc._last_scans == {}
    for pid in range(2, 4 + fabric_liveness_proc._LAST_SCANS_MAX):
        ask(pid, ["b"])
    assert len(fabric_liveness_proc._last_scans) == fabric_liveness_proc._LAST_SCANS_MAX
    assert ("/x", 2) not in fabric_liveness_proc._last_scans


def test_a_scan_ending_on_another_thread_is_never_read_before_its_rows(monkeypatch):
    """Between storing a finished scan and setting its rows, a check on another
    thread must not take it: it reads for itself instead."""
    clock = _Clock(_ASKED)
    entered, release = threading.Event(), threading.Event()
    real = fabric_liveness_proc.WalkDone.set
    calls: list[object] = []

    def held_back(self, sample=None):
        calls.append(sample)
        if len(calls) == 1:
            entered.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS)
        real(self, sample)

    monkeypatch.setattr(fabric_liveness_proc.WalkDone, "set", held_back)
    first = threading.Thread(
        target=fabric_liveness_proc.shared_shell_scan,
        args=(*_KEY, lambda: ["old"]),
        kwargs={"since": _DISPATCHED, "clock": clock},
    )
    first.start()
    try:
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        rows = fabric_liveness_proc.shared_shell_scan(
            *_KEY, lambda: ["new"], since=_DISPATCHED, clock=clock, trusted=lambda r: r
        )
    finally:
        release.set()
        first.join(FALLBACK_TIMEOUT_SECS)

    assert rows == ["new"] and not first.is_alive()


def test_a_shared_reading_is_judged_once(tmp_path, monkeypatch):
    """The answer worked out to accept a shared reading is the check's answer, and
    the reading's owners were read by the check that made it: the second check reads
    none (it read each twice before the answer was handed back)."""
    lookalikes = [200, 201, 202]
    tree = {_RUNTIME: {"children": lookalikes, "cmdline": "kiro-cli acp"}}
    tree.update({pid: {"cmdline": "bash -c make all"} for pid in lookalikes})
    root = _proc(tmp_path / "proc", tree)
    for pid in lookalikes:
        (root / str(pid) / "environ").write_bytes(b"KIRO_SESSION_ID=sess-elsewhere\0")
    reads: list[int] = []
    real = fabric_liveness_owner.linux_session_id

    def counted(pid: int, proc: str = "/proc"):
        reads.append(pid)
        return real(pid, proc)

    monkeypatch.setattr(fabric_liveness_owner, "linux_session_id", counted)
    clock = _Clock(_DISPATCHED)
    tools = [_tool("make all", clock) for _ in range(2)]
    verdicts = []
    for at, (sid, tool) in zip((_ASKED, _ASKED + 1.0), zip(("sess-a", "sess-b"), tools)):
        clock.t = at
        reads.clear()
        oracle = DispatchLoopOracle(str(root), now=clock, cleanup_session_id=lambda sid=sid: sid)
        verdicts.append(oracle.check_tool(_RUNTIME, tool))

    assert verdicts == [(liveness.VERDICT_UNKNOWN, liveness.EVIDENCE_SHELL_CHILD_UNMATCHED)] * 2
    assert reads == []


# ── One reading's owner answers are read once, by whoever reads them first ──


def _lookalike_tree(root: Path, owner: bytes = b"sess-elsewhere") -> tuple[Path, list[int]]:
    pids = [200, 201, 202]
    tree = {_RUNTIME: {"children": pids, "cmdline": "kiro-cli acp"}}
    tree.update({pid: {"cmdline": "bash -c make all"} for pid in pids})
    root = _proc(root, tree)
    for pid in pids:
        (root / str(pid) / "environ").write_bytes(b"KIRO_SESSION_ID=" + owner + b"\0")
    return root, pids


@pytest.fixture
def environ_reads(monkeypatch) -> list[int]:
    reads: list[int] = []
    real = fabric_liveness_owner.linux_session_id

    def counted(pid: int, proc: str = "/proc"):
        reads.append(pid)
        return real(pid, proc)

    monkeypatch.setattr(fabric_liveness_owner, "linux_session_id", counted)
    return reads


def _check(root: Path, clock: _Clock, sid: str, asked: float, dispatched: float = _DISPATCHED):
    clock.t = dispatched
    tool = _tool("make all", clock)
    clock.t = asked
    oracle = DispatchLoopOracle(str(root), now=clock, cleanup_session_id=lambda: sid)
    return oracle.check_tool(_RUNTIME, tool)


def test_every_check_on_one_reading_reads_each_owner_once(tmp_path, environ_reads):
    root, pids = _lookalike_tree(tmp_path / "proc")
    clock = _Clock()
    verdicts = [_check(root, clock, f"sess-{i}", _ASKED + i) for i in range(5)]

    assert verdicts == [(liveness.VERDICT_UNKNOWN, liveness.EVIDENCE_SHELL_CHILD_UNMATCHED)] * 5
    assert sorted(environ_reads) == pids  # 3 reads for 5 checks, not 15


def test_a_new_reading_starts_with_no_answers(tmp_path, environ_reads):
    root, pids = _lookalike_tree(tmp_path / "proc")
    clock = _Clock()
    _check(root, clock, "sess-a", _ASKED)
    _check(root, clock, "sess-b", _ASKED + fabric_liveness_proc.SHELL_SCAN_SHARE_SECS + 1.0)

    assert sorted(environ_reads) == sorted(pids * 2)


def test_a_pid_taken_by_a_new_process_inside_the_window_keeps_the_readings_answer(
    tmp_path, environ_reads
):
    """The answer belongs to the process the reading saw: a process that takes the pid
    later is read by the next reading, never handed the old one's answer or its own
    answer paired with the old row."""
    root, pids = _lookalike_tree(tmp_path / "proc")
    clock = _Clock()
    _check(root, clock, "sess-a", _ASKED)
    (root / "200" / "environ").write_bytes(b"KIRO_SESSION_ID=sess-b\0")  # pid 200 reused
    within = _check(root, clock, "sess-b", _ASKED + 1.0)
    reads_within = sorted(environ_reads)
    after = _check(root, clock, "sess-b", _ASKED + fabric_liveness_proc.SHELL_SCAN_SHARE_SECS + 1.0)

    assert reads_within == pids and within[1] == liveness.EVIDENCE_SHELL_CHILD_UNMATCHED
    assert after == (liveness.VERDICT_WORKING, "shell child 200 matched command")


def test_the_answers_die_with_their_reading(tmp_path):
    import gc
    import inspect

    root, _pids = _lookalike_tree(tmp_path / "proc")
    clock = _Clock()
    _check(root, clock, "sess-a", _ASKED)
    owners = fabric_liveness_proc._last_scans[(str(root), _RUNTIME)].owners
    assert owners  # filled by the check that read it
    clock.t = _ASKED + fabric_liveness_proc._TREE_SAMPLE_KEEP_SECS + 1.0
    fabric_liveness_proc.shared_shell_scan("/x", 1, lambda: [], since=_DISPATCHED, clock=clock)
    gc.collect()

    holders = [r for r in gc.get_referrers(owners) if not inspect.isframe(r)]
    assert holders == [] and (str(root), _RUNTIME) not in fabric_liveness_proc._last_scans


def test_a_check_that_reads_for_itself_reads_every_owner_as_before(tmp_path, environ_reads):
    root, pids = _lookalike_tree(tmp_path / "proc")
    clock = _Clock()
    for at in (_ASKED, _ASKED + 5.0):
        _check(root, clock, "sess-a", at, dispatched=at - 1.0)  # dispatched after any reading

    assert sorted(environ_reads) == sorted(pids * 2)


@pytest.mark.parametrize(("read_after_dispatch", "reads"), [(5.0, 2), (10.0, 2), (10.5, 1)])
def test_a_reading_too_close_to_the_dispatch_answers_no_check_of_that_call(
    tmp_path, runtime_reads, read_after_dispatch, reads
):
    """A reading a moment after the dispatch may predate the call's child: within the
    dispatch-start tolerance it answers no check of that call."""
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_DISPATCHED)
    late, early = _tool(command, clock), _tool(command, clock)
    clock.t = _DISPATCHED + read_after_dispatch
    _sharing(root, clock).check_tool(_RUNTIME, late)
    clock.t += 1.0
    _sharing(root, clock).check_tool(_RUNTIME, early)

    assert len(runtime_reads) == reads


@pytest.mark.parametrize(("lead", "seen_at"), [(8.0, 1250.0), (12.0, 1190.0)])
def test_a_lookalike_that_exits_is_seen_as_absent_at_most_one_pace_later(tmp_path, lead, seen_at):
    """The stated limit: session B checks once a minute and A's readings land *lead*
    before each of B's checks. At 8 s B takes them and sees an exit at 1186 s one pace
    (60 s) after its own reading would: absent at 1250 s, where reading for itself gives
    1190 s. At 12 s the readings are older than the window, so B reads for itself.
    Longer than one pace, or a window that reaches 12 s, is a regression."""
    root = _proc(
        tmp_path / "proc",
        {
            _RUNTIME: {"children": [200], "cmdline": "kiro-cli acp"},
            200: {"cmdline": "bash -c make all", "start": 0},
        },
    )
    clock = _Clock(_DISPATCHED)
    a_tool, b_tool = _tool("make all", clock), _tool("make all", clock)
    a, b = (
        DispatchLoopOracle(str(root), now=clock, cleanup_session_id=lambda s=s: s)
        for s in ("a", "b")
    )
    exit_at, seen = 1186.0, None
    for at in (1070.0, 1130.0, 1190.0, 1250.0, 1310.0):
        for t, oracle, tool in ((at - lead, a, a_tool), (at, b, b_tool)):
            clock.t = t
            if t >= exit_at:
                stat = root / "200" / "stat"
                stat.write_text(stat.read_text().replace(" S ", " Z ", 1))
            verdict = oracle.check_tool(_RUNTIME, tool)
        if seen is None and verdict[1].startswith(liveness.EVIDENCE_SHELL_CHILD_ABSENT):
            seen = at

    assert seen == seen_at


def test_a_check_not_going_through_the_shared_scan_takes_no_earlier_answer(tmp_path, monkeypatch):
    """The answer a shared reading handed out is taken once, by the check it was for:
    a later check that reads for itself (here past the shared scan) gets its own."""
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_ASKED)
    _asks(root, command, clock, 2)  # the second takes a shared "unmatched" answer
    absent = _proc(tmp_path / "proc-empty", {_RUNTIME: {"children": [], "cmdline": "kiro-cli acp"}})
    monkeypatch.setattr(fabric_liveness, "shared_shell_scan", _direct_scan)
    own = _asks(absent, command, clock, 1)[0]

    assert own[1].startswith(liveness.EVIDENCE_SHELL_CHILD_ABSENT)


def test_an_oracle_built_with_defaults_never_takes_a_sibling_reading(tmp_path, runtime_reads):
    """Only an oracle built to share (a session's dispatch loop's) takes another's
    reading; every other reads the tree for itself, as before sharing existed."""
    root, command = _two_runtimes(tmp_path / "proc", "unrelated fresh child")
    clock = _Clock(_ASKED)
    _asks(root, command, clock, 1)  # a dispatch-loop oracle's reading, kept
    clock.t = _DISPATCHED
    tool = _tool(command, clock)
    clock.t = _ASKED + 1.0
    own = LivenessOracle(str(root), now=clock).check_tool(_RUNTIME, tool)

    assert len(runtime_reads) == 2 and own[1] == liveness.EVIDENCE_SHELL_CHILD_UNMATCHED
    assert LivenessOracle(str(root)).fresh().shares_readings is False
    assert DispatchLoopOracle(str(root)).fresh().shares_readings is True


@pytest.mark.asyncio
async def test_the_sub_agent_stall_sweep_reads_for_itself(tmp_path, close_subagent_managers):
    """The sweep's own oracle reads the tree: a sub-agent whose command started after
    the parent session's reading is WORKING, not badged as stalled."""
    from unittest.mock import patch

    from test_subagent_stall_attribution import _event, _info, _make_manager

    from kiro_crew.subagent import SubagentManager

    tree = {
        _RUNTIME: {"children": [210], "cmdline": "kiro-cli acp"},
        210: {"cmdline": "node other.js"},
    }
    root = _proc(tmp_path / "proc", tree)
    mgr = _make_manager(stall_idle_secs=10)
    now = 1_000.0
    info = _info(turns=1, _pid=_RUNTIME, last_activity=now - 25, _stall_suspect_at=now - 60)
    SubagentManager._note_tool_dispatch(info, _event())  # command "sleep 600"
    info._inflight_tool.dispatch_ts -= 100.0
    info._inflight_tool.dispatch_boot_ts = 0.0
    parent_tool = _tool("make all", _Clock(0.0))
    parent_tool.dispatch_ts = info._inflight_tool.dispatch_ts
    DispatchLoopOracle(str(root), cleanup_session_id=lambda: "sess-parent").check_tool(
        _RUNTIME, parent_tool
    )
    tree[_RUNTIME]["children"] = [210, 220]
    tree[220] = {"cmdline": "bash -c sleep 600"}  # the sub-agent's command starts
    _proc(root, tree)
    verdicts = []

    def sweep_oracle(*_a, **_k):
        oracle = LivenessOracle(str(root))
        real = oracle.check_tool
        oracle.check_tool = lambda *a: verdicts.append(real(*a)) or verdicts[-1]
        return oracle

    with (
        patch("kiro_crew.subagent.LivenessOracle", side_effect=sweep_oracle),
        patch("kiro_crew.subagent.record_slow_command"),
    ):
        await mgr._maybe_flag_stall("a1b2c3d4", info, now)

    assert verdicts == [(liveness.VERDICT_WORKING, "shell child 220 matched command")]
    assert info.stalled is False and mgr._fire_event.await_count == 0
