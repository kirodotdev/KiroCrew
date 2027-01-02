"""Run each test file in its own process, forked from one parent that already imported the product.

``--fork-workers=N`` (with ``-n0``) replaces the pytest-xdist workers on Linux.
An xdist worker imports every test file of its run before its first test and
keeps all of them, and what their tests left behind, until the end. Here one
parent imports what the files share, once. It forks a child per file; the child
imports that one file, runs it, sends its reports back and exits. So nothing is
imported twice, a worker's memory does not grow over the run, and a file cannot
see what another file left in the process.

What stays the same: discovery, hooks, fixtures, markers and reports. A child
looks to plugins, fixtures and tests like an xdist worker (``config.workerinput``,
``PYTEST_XDIST_WORKER``, its own ``popen-gwN`` temporary directory). Files that
share an ``xdist_group`` never run at the same time.

What differs: a file's tests run in one process, in order, so a file of more
than ``SPLIT_SECONDS`` is cut into slices that run as files do, and fixtures wider
than a module are set up once per file.

Nothing is lost silently. A child that dies fails the test it was running, and
the file's other tests run in a new child. A child that sends nothing for twice
its test's timeout is killed with what it started, and treated the same way. A
file whose child ends without a result for every test it collected, or whose
slices collected different tests, fails the run.

What a dead child had started is killed before the file's other tests run. A
process that left its tree is found by the worker's name in its environment, and
one that was given another environment goes on. A process group of its own would
find that one too, but a test sees the difference: some leave out a case when they
lead their group. When the run stops early, each child first has ``EXIT_SECONDS``
to end its fixtures, as an xdist worker has.

Two hooks let a plugin take part: ``pytest_fork_parent_ready`` runs in the
parent before the first fork, ``pytest_fork_child_started`` first thing in each
child. Both are optional for a plugin to implement.
"""

from __future__ import annotations

import atexit
import contextlib
import gc
import hashlib
import marshal
import os
import re
import selectors
import signal
import socket
import statistics
import struct
import sys
import threading
import time
import traceback
import uuid
import warnings
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _pytest.junitxml import xml_key

from scripts import ci_file_shards

#: A file whose tests killed this many children is not tried again.
MAX_CRASHES = 3
#: A file with more measured seconds than this is cut into slices.
SPLIT_SECONDS = 15.0
#: A file with more slices than this gains nothing: each one imports the file again.
MAX_SLICES = 64
#: Seconds between two progress lines.
REPORT_EVERY = 30.0
#: What a child may take beyond twice its test's timeout before it counts as hung.
HANG_GRACE = 60.0
#: What the children have for their fixtures when the run stops early. A cancelled job has 7.5.
EXIT_SECONDS = 5
_HEADER = struct.Struct("!I")
#: Taken now: a report is sent while the test's patches are in place, and one test removes this.
_set_signal_mask: Any = getattr(signal, "pthread_sigmask", None)


class Hooks:
    """The hook specifications this plugin adds."""

    def pytest_fork_parent_ready(self, session: pytest.Session) -> None:
        """Import or compute, once, what every child would otherwise do for itself."""

    def pytest_fork_child_started(self, session: pytest.Session, worker: str, run: str) -> None:
        """Give per-process state of a plugin to this child; *run* is shared by one worker slot."""


@dataclass(frozen=True)
class Unit:
    """One child's work: a test file, or one slice of it."""

    path: str
    collector: pytest.File
    weight: float
    index: int = 0
    slices: int = 1
    #: Node ids an earlier child of this unit already has a result for.
    done: frozenset[str] = frozenset()
    crashes: int = 0

    def __str__(self) -> str:
        return self.path if self.slices == 1 else f"{self.path} [{self.index + 1}/{self.slices}]"


@dataclass
class Child:
    """A running child, as its parent sees it."""

    pid: int
    pidfd: int
    sock: socket.socket
    unit: Unit
    slot: int
    started: float
    deadline: float | None
    buffer: bytearray = field(default_factory=bytearray)
    collected: int | None = None
    collected_at: float | None = None
    ran_until: float | None = None
    groups: frozenset[str] = frozenset()
    waiting: bool = False
    running: str | None = None
    location: tuple[str, int | None, str] | None = None
    #: Node ids with a final report, and how many tests have ended.
    results: set[str] = field(default_factory=set)
    ended: int = 0
    finished: bool = False
    #: It reported an error outside any test; the file already fails the run for it.
    broken: bool = False
    killed: str | None = None

    def place(self) -> str:
        """What it is at, without the parameters of the test: they can hold any text."""
        if self.running is None or self.location is None:
            return str(self.unit)
        path, line, _ = self.location
        return path if line is None else f"{path}:{line + 1}"


def supported() -> bool:
    """Whether this host can run it: Linux, with a file descriptor for a process."""
    try:
        os.close(os.pidfd_open(os.getpid()))
    except (AttributeError, OSError):  # another system, or a sandbox that refuses the call
        return False
    return True


def auto_workers() -> int:
    """One worker per usable CPU, as long as each has a gibibyte after the parent's own."""
    cpus = len(os.sched_getaffinity(0))
    with contextlib.suppress(OSError, ValueError):
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return max(1, min(cpus, int(line.split()[1]) // (1 << 20) - 1))
    return max(1, cpus)


def _workers(value: str) -> int:
    return auto_workers() if value == "auto" else int(value)


def pytest_addhooks(pluginmanager: pytest.PytestPluginManager) -> None:
    pluginmanager.add_hookspecs(Hooks)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("forked test files")
    group.addoption(
        "--fork-workers",
        type=_workers,
        default=0,
        metavar="N",
        help="Run each test file in a process forked from this one, N at a time ('auto': one "
        "per CPU that memory allows). Linux only, with -n0. Default 0: off",
    )


def pytest_configure(config: pytest.Config) -> None:
    workers = config.getoption("fork_workers")
    if not workers or config.getoption("collectonly"):
        return
    if workers < 0:
        raise pytest.UsageError("--fork-workers needs a positive number or 'auto'")
    if not supported():
        raise pytest.UsageError("--fork-workers needs Linux and os.pidfd_open; use -n instead")
    if getattr(config.option, "numprocesses", None):
        raise pytest.UsageError("--fork-workers replaces the xdist workers; pass -n0 with it")
    if any("::" in str(arg) for arg in config.args):
        raise pytest.UsageError("--fork-workers takes files and directories, not node ids")
    config.pluginmanager.register(ForkRunner(config, workers), "ci-fork-runner")


def read_weights() -> dict[str, float]:
    """Measured seconds per test file, from the list the CI shards are planned with."""
    path = ci_file_shards.default_weights_path()
    if not path.is_file():
        return {}
    return {name: ms / 1000 for name, ms in ci_file_shards.read_weights(path).items()}


def group_of(item: pytest.Item) -> str | None:
    """The item's ``xdist_group`` name, read as pytest-xdist reads it."""
    mark = item.get_closest_marker("xdist_group")
    if mark is None:
        return None
    return str(mark.args[0] if mark.args else mark.kwargs.get("name", "default"))


def slice_items(items: list[pytest.Item], index: int, slices: int) -> list[pytest.Item]:
    """Slice *index* of *slices*: an even run of the items; the first also takes every grouped one."""
    if slices == 1:
        return items
    free = [item for item in items if group_of(item) is None]
    kept = set(free[len(free) * index // slices : len(free) * (index + 1) // slices])
    if index == 0:
        kept.update(item for item in items if group_of(item) is not None)
    return [item for item in items if item in kept]


#: A statement at the left margin: `from a.b import c, d`, with or without brackets, or `import a.b`.
_IMPORT = re.compile(
    r"^(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]*)|import[ \t]+([^\n#]*))",
    re.MULTILINE,
)


def shared_imports(paths: Iterable[Path]) -> dict[str, set[str]]:
    """Modules that at least two of the files import, with the names they take from each."""
    modules: Counter[str] = Counter()
    names: Counter[tuple[str, str]] = Counter()
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # the file's own child reports it
        found = set()
        for source, taken, plain in _IMPORT.findall(text):
            if source and not source.startswith("."):
                found |= {
                    (source, word.split()[0])
                    for word in taken.strip("()").split(",")
                    if word.split()
                }
            found |= {(word.split()[0], "") for word in plain.split(",") if word.split()}
        modules.update({module for module, _ in found})
        names.update(found)
    shared: dict[str, set[str]] = defaultdict(set)
    for (module, name), count in names.items():
        if modules[module] > 1:
            shared[module].update({name} if count > 1 and name else ())
    return shared


def import_shared(paths: Iterable[Path]) -> None:
    """Import once, in the parent, what several files would each import in their own child."""
    for module, names in sorted(shared_imports(paths).items()):
        # A module that cannot be imported here fails, or skips, the files that import it.
        with contextlib.suppress(Exception, pytest.skip.Exception):
            __import__(module, fromlist=sorted(names))


class ForkRunner:
    """The parent's half: takes the files pytest discovered and runs each in a child."""

    def __init__(self, config: pytest.Config, workers: int) -> None:
        self.config = config
        self.workers = workers
        self.root = config.rootpath
        self.collectors: list[pytest.File] = []
        self.queue: deque[Unit] = deque()
        self.children: dict[int, Child] = {}
        self.slices: dict[str, tuple[int, str]] = {}
        self.runs = [f"{os.getpid()}-{uuid.uuid4().hex}" for _ in range(2 * workers)]
        self.units = self.units_done = 0
        #: Estimated seconds of all units, and of the units that ended.
        self.planned = self.done = 0.0
        #: Seconds the children spent importing their file, running its tests, and closing.
        self.spent = [0.0, 0.0, 0.0]
        self.reported_at = time.monotonic()
        self.selector = selectors.DefaultSelector()
        #: What a SIGTERM did before the run, and whether one came since.
        self.on_sigterm: Any = signal.SIG_DFL
        self.terminated = False

    # -- collection: note the files, import none of them ------------------------

    def pytest_make_collect_report(
        self, collector: pytest.Collector
    ) -> pytest.CollectReport | None:
        if not isinstance(collector, pytest.File):
            return None
        self.collectors.append(collector)
        return pytest.CollectReport(collector.nodeid, "passed", None, [])

    def plan(self) -> list[Unit]:
        """Every file as one unit or several slices, heaviest first."""
        weights = read_weights()
        default = statistics.median(weights.values()) if weights else 1.0
        sharder = self.config.pluginmanager.getplugin("ci-file-shards")
        units = []
        for collector in self.collectors:
            path = collector.path.relative_to(self.root).as_posix()
            weight = weights.get(path, default)
            if sharder is not None:
                weight = sharder.selected_seconds(path, weight)
            slices = min(MAX_SLICES, int(weight / SPLIT_SECONDS) + 1)
            units += [Unit(path, collector, weight / slices, i, slices) for i in range(slices)]
        return sorted(units, key=lambda unit: (-unit.weight, unit.path, unit.index))

    # -- the run ----------------------------------------------------------------

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session: pytest.Session) -> bool | None:
        if not self.collectors or session.testsfailed:
            return None  # nothing discovered, or an error while discovering: pytest's loop says so
        self.queue.extend(self.plan())
        self.units = len(self.queue)
        self.planned = sum(unit.weight for unit in self.queue)
        self.set_up_terminal()
        self.warm_up(session)
        self.on_sigterm = signal.signal(signal.SIGTERM, self.note_sigterm)
        try:
            while self.queue or self.children:
                self.start_children(session)
                self.wait(session)
                if self.terminated:
                    pytest.exit("SIGTERM received", returncode=128 + signal.SIGTERM)
                if session.shouldfail:
                    raise session.Failed(session.shouldfail)
                if session.shouldstop:
                    raise session.Interrupted(session.shouldstop)
        finally:
            try:
                self.stop_children()
            finally:
                self.selector.close()
                signal.signal(signal.SIGTERM, self.on_sigterm)
        self.say(
            "fork-runner: {} processes; seconds summed over them: {:.0f} importing the files, "
            "{:.0f} running the tests, {:.0f} closing".format(self.units_done, *self.spent)
        )
        return True

    def note_sigterm(self, _signum: int, _frame: Any) -> None:
        """Let the loop end the run: dying here would leave behind a child that hangs."""
        self.terminated = True

    def warm_up(self, session: pytest.Session) -> None:
        """Do once, here, what each child would otherwise repeat; then stop scanning it for garbage."""
        began = time.monotonic()
        # Made here so that every child's own directory is below the same one.
        self.config._tmp_path_factory.getbasetemp()  # type: ignore[attr-defined]
        import_shared([collector.path for collector in self.collectors])
        self.config.hook.pytest_fork_parent_ready(session=session)
        others = [t.name for t in threading.enumerate() if t is not threading.main_thread()]
        if others:
            # A lock another thread holds at the fork stays locked in the child for good.
            self.say(f"::warning::fork-runner: the parent has other threads at the fork: {others}")
        controller = _coverage_controller(self.config)
        if controller is not None:
            # Saved once here, so that no child carries the imports' lines into its own file.
            controller.cov.stop()
            controller.cov.save()
            controller.cov.start()
        gc.collect()
        gc.freeze()
        self.say(
            f"fork-runner: {len(self.collectors)} files in {self.units} processes, "
            f"{self.workers} at a time; the parent was ready in {time.monotonic() - began:.1f} s"
        )

    def set_up_terminal(self) -> None:
        """Results of several files arrive mixed: name no file, and count planned time as progress."""
        reporter = self.config.pluginmanager.getplugin("terminalreporter")
        if reporter is not None:
            reporter.showfspath = False
            reporter._get_progress_information_message = lambda: (
                f" [{100 * min(1.0, self.done / self.planned) if self.planned else 100:3.0f}%]"
            )

    def say(self, line: str) -> None:
        reporter = self.config.pluginmanager.getplugin("terminalreporter")
        if reporter is not None:
            reporter.ensure_newline()
            reporter.write_line(line)
            reporter.flush()

    def start_children(self, session: pytest.Session) -> None:
        # A child that waits for its group runs nothing, so it does not hold a worker's place.
        while self.queue and len(self.children) < 2 * self.workers:
            if sum(not child.waiting for child in self.children.values()) >= self.workers:
                return
            self.fork(session, self.queue.popleft())

    def fork(self, session: pytest.Session, unit: Unit) -> None:
        used = {child.slot for child in self.children.values()}
        slot = next(i for i in range(2 * self.workers) if i not in used)
        ours, theirs = socket.socketpair()
        sys.stdout.flush()
        sys.stderr.flush()
        with warnings.catch_warnings():
            # Python 3.12 warns on a fork with other threads alive; warm_up() reports them itself.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
        if pid == 0:
            ours.close()
            for child in self.children.values():
                child.sock.close()
                os.close(child.pidfd)
            _child_main(session, self, unit, slot, theirs)
        theirs.close()
        ours.setblocking(False)
        now = time.monotonic()
        child = Child(pid, os.pidfd_open(pid), ours, unit, slot, now, self.deadline(None))
        self.children[pid] = child
        self.selector.register(ours, selectors.EVENT_READ, child)
        self.selector.register(child.pidfd, selectors.EVENT_READ, child)

    def deadline(self, timeout: float | None) -> float | None:
        """When a child that sends nothing more counts as hung; None when nothing sets a timeout."""
        if timeout is None:
            timeout = self.config.getoption("timeout", default=None)
        return time.monotonic() + 2 * timeout + HANG_GRACE if timeout else None

    def wait(self, session: pytest.Session) -> None:
        ended = []
        for key, _ in self.selector.select(timeout=1.0):
            child = key.data
            if key.fileobj == child.pidfd:
                ended.append(child)
            else:
                self.read(session, child)
        for child in ended:
            while self.read(session, child):
                pass
            self.reap(session, child)
        now = time.monotonic()
        for child in self.children.values():
            if child.deadline is not None and now > child.deadline and child.killed is None:
                self.kill(child, "it sent nothing for longer than twice the test's timeout")
        if now - self.reported_at >= REPORT_EVERY:
            self.reported_at = now
            oldest = min(self.children.values(), key=lambda c: c.started, default=None)
            longest = "" if oldest is None else f"; longest: {oldest.place()}"
            self.say(
                f"fork-runner: {self.units_done}/{self.units} processes done, "
                f"{session.testscollected} tests{longest}"
            )

    def kill(self, child: Child, why: str) -> None:
        child.killed = child.killed or why
        with contextlib.suppress(KeyError):
            self.selector.unregister(child.sock)
        kill_trees([child.pid])

    def read(self, session: pytest.Session, child: Child) -> bool:
        """Handle what *child* has sent; False when there is nothing more to read now."""
        if child.killed is not None:
            return False
        try:
            data = child.sock.recv(1 << 20)
        except BlockingIOError:
            return False
        except OSError:
            data = b""
        if not data:
            with contextlib.suppress(KeyError):
                self.selector.unregister(child.sock)
            return False
        buffer = child.buffer
        buffer += data
        start = 0
        while len(buffer) - start >= _HEADER.size:
            (size,) = _HEADER.unpack_from(buffer, start)
            end = start + _HEADER.size + size
            if len(buffer) < end:
                break
            try:
                # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- from this run's own child
                kind, *args = marshal.loads(bytes(buffer[start + _HEADER.size : end]))
                handler = getattr(self, f"on_{kind}")
            except (ValueError, TypeError, EOFError, AttributeError):
                self.kill(child, "it sent something that is not a report")
                return False
            handler(session, child, *args)
            start = end
        del buffer[:start]
        return True

    # -- what a child sends -----------------------------------------------------

    def on_collected(
        self,
        session: pytest.Session,
        child: Child,
        total: int,
        digest: str,
        mine: int,
        groups: list,
    ) -> None:
        """The child has its tests. Slices of one file must have seen the same ones."""
        seen = self.slices.setdefault(child.unit.path, (total, digest))
        if seen != (total, digest):
            self.fail_file(
                child.unit,
                f"two processes collected different tests from this file ({seen[0]} and {total}), "
                "so some of them may not have run. Make the collection deterministic.",
            )
        child.collected = mine
        child.collected_at = time.monotonic()
        if not child.unit.crashes:
            session.testscollected += mine
        child.groups = frozenset(groups)
        if child.groups:
            child.waiting = True
            child.deadline = None
            self.grant_groups()
        else:
            child.deadline = self.deadline(None)

    def grant_groups(self) -> None:
        """Let each waiting child start whose groups no started child holds.

        A child asks once, for all its groups, before its first test. It holds
        none while it waits, so children cannot wait for each other. Its place went
        to another child meanwhile, so it also waits until fewer than ``workers`` run.
        """
        children = self.children.values()
        running = [child for child in children if not child.waiting]
        held = {group for child in running for group in child.groups}
        free = self.workers - len(running)
        for child in children:
            if free > 0 and child.waiting and not child.groups & held:
                child.waiting = False
                held |= child.groups
                free -= 1
                child.deadline = self.deadline(None)
                with contextlib.suppress(OSError):
                    child.sock.send(b"g")

    def on_start(
        self, session: pytest.Session, child: Child, nodeid: str, location: tuple, timeout: float
    ) -> None:
        child.running, child.location = nodeid, location
        child.deadline = self.deadline(timeout)
        self.config.hook.pytest_runtest_logstart(nodeid=nodeid, location=location)

    def on_report(self, session: pytest.Session, child: Child, data: dict) -> None:
        report = self.config.hook.pytest_report_from_serializable(config=self.config, data=data)
        if report.when == "teardown":
            child.results.add(report.nodeid)
        self.config.hook.pytest_runtest_logreport(report=report)

    def on_finish(
        self, session: pytest.Session, child: Child, nodeid: str, location: tuple
    ) -> None:
        child.running = None
        child.ended += 1
        child.ran_until = time.monotonic()
        self.config.hook.pytest_runtest_logfinish(nodeid=nodeid, location=location)

    def on_collectreport(self, session: pytest.Session, child: Child, data: dict) -> None:
        report = self.config.hook.pytest_report_from_serializable(config=self.config, data=data)
        # Every slice of a skipped file says it was skipped; one is enough.
        if report.failed or child.unit.index == 0:
            self.config.hook.pytest_collectreport(report=report)

    def on_deselected(self, session: pytest.Session, child: Child, count: int) -> None:
        if not child.unit.crashes and child.unit.index == 0:
            # Stand-ins with the one field a report and an item share: plugins that close the run
            # with a summary walk these beside the reports.
            items = [SimpleNamespace(nodeid=child.unit.path) for _ in range(count)]
            self.config.hook.pytest_deselected(items=items)

    def on_warning(
        self,
        session: pytest.Session,
        child: Child,
        message: dict,
        when: str,
        nodeid: str,
        location: tuple | None,
    ) -> None:
        self.config.hook.pytest_warning_recorded.call_historic(
            kwargs=dict(
                warning_message=_load_warning(message), when=when, nodeid=nodeid, location=location
            )
        )

    def on_internal_error(self, session: pytest.Session, child: Child, text: str) -> None:
        child.broken = True
        self.fail_file(child.unit, text)

    def on_end(self, session: pytest.Session, child: Child) -> None:
        child.finished = True

    # -- how a child ends -------------------------------------------------------

    def reap(self, session: pytest.Session, child: Child) -> None:
        _, status = os.waitpid(child.pid, 0)
        del self.children[child.pid]
        for source in (child.sock, child.pidfd):
            with contextlib.suppress(KeyError):
                self.selector.unregister(source)
        child.sock.close()
        os.close(child.pidfd)
        code = os.waitstatus_to_exitcode(status)
        if child.broken:
            pass  # another process would meet the same error
        elif child.finished and code == 0:
            if child.collected not in (None, child.ended) and not session.shouldfail:
                self.fail_file(
                    child.unit,
                    f"{child.collected} tests were collected but only {child.ended} ran",
                )
        else:
            self.recover(child, code)
        self.units_done += 1
        self.done += child.unit.weight
        now = time.monotonic()
        collected = child.collected_at or now
        ran_until = child.ran_until or collected
        for i, seconds in enumerate(
            (collected - child.started, ran_until - collected, now - ran_until)
        ):
            self.spent[i] += seconds
        self.grant_groups()

    def recover(self, child: Child, code: int) -> None:
        """A child died: fail what it was running, then run the file's other tests in a new one."""
        kill_trees(self.left_by([child]))
        unit = child.unit
        why = child.killed or (
            f"it was killed by {signal.Signals(-code).name}"
            if code < 0
            else f"it exited with {code}"
        )
        if child.collected is None:
            self.fail_file(unit, f"the process importing this file died: {why}")
            return
        if child.running is None or child.location is None:
            # Nothing says which test did it, so nothing says the rest is safe to skip.
            self.fail_file(unit, f"the process running this file died between tests: {why}")
            crashed = set()
        else:
            crashed = {child.running}
            report = pytest.TestReport(
                child.running,
                child.location,
                {},
                "failed",
                f"The process running this test died: {why}.",
                "???",  # type: ignore[arg-type]  # as xdist reports a crashed worker's test
            )
            self.config.hook.pytest_runtest_logreport(report=report)
            self.config.hook.pytest_runtest_logfinish(nodeid=child.running, location=child.location)
        done = unit.done | child.results | crashed
        left = child.collected - len(child.results | crashed)
        if left <= 0:
            return
        if unit.crashes + 1 >= MAX_CRASHES:
            self.fail_file(unit, f"{MAX_CRASHES} processes died; {left} tests did not run")
            return
        self.units += 1
        self.queue.appendleft(replace(unit, done=done, crashes=unit.crashes + 1))

    def fail_file(self, unit: Unit, why: str) -> None:
        report = pytest.CollectReport(unit.path, "failed", f"{unit}: {why}", [])
        self.config.hook.pytest_collectreport(report=report)

    def stop_children(self) -> None:
        """End the children of a run that stops early, after a moment for their fixtures."""
        children = self.children.values()
        started: dict[int, str] = {}
        try:
            started = trees(self.children)
            for child in children:
                with contextlib.suppress(KeyError):
                    self.selector.unregister(child.sock)
                child.sock.close()  # so none waits for this process to read a report
                with contextlib.suppress(OSError):
                    signal.pidfd_send_signal(child.pidfd, signal.SIGINT)
            give_up = time.monotonic() + EXIT_SECONDS
            while self.selector.get_map() and (left := give_up - time.monotonic()) > 0:
                for key, _ in self.selector.select(timeout=left):
                    self.selector.unregister(key.fileobj)
        finally:  # also when a second Ctrl-C says not to wait; a third changes nothing
            answer = signal.signal(signal.SIGINT, signal.SIG_IGN)
            kill({**started, **trees([*self.children, *self.left_by(children)])})
            for child in children:
                with contextlib.suppress(OSError):
                    os.waitpid(child.pid, 0)
                os.close(child.pidfd)
            self.children.clear()
            signal.signal(signal.SIGINT, answer)

    def left_by(self, children: Iterable[Child]) -> list[int]:
        """Processes that outlive these children, by the worker's name they were started with."""
        workers = {f"PYTEST_XDIST_WORKER=gw{child.slot}".encode() for child in children}
        run = f"PYTEST_XDIST_TESTRUNUID={self.runs[0]}".encode()
        found = []
        for entry in os.scandir("/proc") if workers else ():
            if entry.name.isdigit():
                with contextlib.suppress(OSError):  # it ended, or it belongs to another user
                    names = set(Path(entry.path, "environ").read_bytes().split(b"\0"))
                    if run in names and names & workers:
                        found.append(int(entry.name))
        return found


def kill_trees(pids: Iterable[int]) -> None:
    """Kill these processes and all they started: a test that is killed cannot end its own."""
    kill(trees(pids))


def trees(pids: Iterable[int]) -> dict[int, str]:
    """These processes and all they started, each with the time it began."""
    running = _running()
    started: dict[int, list[int]] = {}
    for pid, (parent, _) in running.items():
        started.setdefault(parent, []).append(pid)
    found = [pid for pid in pids if pid in running]
    for pid in found:  # it grows on the way
        found += started.get(pid, ())
    return {pid: running[pid][1] for pid in found}


def kill(processes: Mapping[int, str]) -> None:
    """Kill what `trees` found, unless the process is gone and another one has its number."""
    running = _running()
    for pid, began in processes.items():
        if pid in running and running[pid][1] == began:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


def _running() -> dict[int, tuple[int, str]]:
    """The parent of each process, and when it began, in clock ticks since the boot."""
    found = {}
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            with contextlib.suppress(OSError):
                with open(f"{entry.path}/stat", encoding="utf-8", errors="replace") as file:
                    fields = file.read().rpartition(")")[2].split()
                found[int(entry.name)] = int(fields[1]), fields[19]
    return found


# -- the child ------------------------------------------------------------------


def _child_main(
    session: pytest.Session, runner: ForkRunner, unit: Unit, slot: int, sock: socket.socket
) -> None:
    """Everything a child does. Never returns: the parent's stack is not the child's to unwind."""
    code = 1
    link = Link(session.config, sock)
    try:
        _become_worker(session, runner, slot)
        run_unit(session, unit, link)
        link.send("end")
        code = 0
    except BaseException as error:  # noqa: BLE001 - reported to the parent, which fails the run
        if not isinstance(error, BrokenPipeError):  # or nobody is there to read it
            with contextlib.suppress(BaseException):
                link.send("internal_error", traceback.format_exc())
        with contextlib.suppress(BaseException):
            _end_fixtures(session)
    finally:
        with contextlib.suppress(BaseException):
            sys.stdout.flush()
            sys.stderr.flush()
        os._exit(code)


def _end_fixtures(session: pytest.Session) -> None:
    """Let the tests end what they began, for as long as the parent waits for it."""
    # Ctrl-C reaches this process twice: from the terminal, and from the parent.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
    signal.alarm(EXIT_SECONDS)
    session._setupstate.teardown_exact(None)
    atexit._run_exitfuncs()


def _become_worker(session: pytest.Session, runner: ForkRunner, slot: int) -> None:
    """Turn this copy of the parent into what plugins, fixtures and tests know as an xdist worker."""
    config = session.config
    worker = f"gw{slot}"
    # The parent's exit handlers, and its answer to a signal, are the parent's.
    atexit._clear()
    signal.signal(signal.SIGTERM, runner.on_sigterm)
    # The parent stops a worker with it, and a shell has what runs in the background ignore it.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    # CPython keeps the parent's native thread id after a fork.
    threading.main_thread()._set_native_id()  # type: ignore[attr-defined]
    runs = runner.runs
    os.environ["PYTEST_XDIST_TESTRUNUID"] = runs[0]
    os.environ["PYTEST_XDIST_WORKER"] = worker
    os.environ["PYTEST_XDIST_WORKER_COUNT"] = str(runner.workers)
    config.workerinput = {  # type: ignore[attr-defined]
        "workerid": worker,
        "workercount": runner.workers,
        "testrunuid": runs[0],
        "mainargv": sys.argv,
    }
    config.workeroutput = {}  # type: ignore[attr-defined]
    config.pluginmanager.unregister(runner)

    factory = config._tmp_path_factory  # type: ignore[attr-defined]
    base = factory.getbasetemp() / f"popen-{worker}"
    base.mkdir(mode=0o700, exist_ok=True)
    factory._basetemp = factory._given_basetemp = base
    config.option.basetemp = str(base)

    # Siblings share the parent's capture files, read position included; take new ones.
    capture = config.pluginmanager.getplugin("capturemanager")
    if capture.is_globally_capturing():
        capture.stop_global_capturing()
        capture.start_global_capturing()
        capture.suspend_global_capture()
    # The parent prints the reports; here the reporter only answers plugins that ask for it.
    reporter = config.pluginmanager.getplugin("terminalreporter")
    if reporter is not None:
        reporter._tw._file = open(os.devnull, "w", encoding="utf-8")
        reporter.stats.clear()

    # The parent writes the one report file, from the reports it gets.
    junit = config.stash.get(xml_key, None)
    if junit is not None:
        config.pluginmanager.unregister(junit)

    controller = _coverage_controller(config)
    if controller is not None:
        # The parent's object measures on: a new one would examine every code object again, which
        # took 0.19 s per file. pytest-cov fixes the name of the data file; each child needs its own.
        controller.cov._data._suffix = True
        # pytest-cov before 7 measures a second time in a process other than this one.
        config.pluginmanager.getplugin("_cov").pid = os.getpid()
        controller.cov._warn_unimported_source = False
        controller.cov._warn_no_data = False
        # The parent also lists the files nothing ran. Once is enough: 5,800 rows in the data of
        # each child cost 0.13 s to write and 0.03 s to combine.
        controller.cov._inorout.find_possibly_unexecuted_files = lambda: ()
    config.hook.pytest_fork_child_started(
        session=session, worker=worker, run=f"{worker}-{runs[slot]}"
    )


def run_unit(session: pytest.Session, unit: Unit, link: Link) -> None:
    """Collect one file as pytest would, run its tests in order, and end the session."""
    config = session.config
    config.pluginmanager.register(link, "ci-fork-runner-link")
    link.registered = True
    items = list(session.genitems(unit.collector))
    config.hook.pytest_collection_modifyitems(session=session, config=config, items=items)
    total = len(items)
    config.workerinput["tests_in_file"] = total  # type: ignore[attr-defined]
    digest = hashlib.sha256("\n".join(item.nodeid for item in items).encode("utf-8", "replace"))
    items = [
        item for item in slice_items(items, unit.index, unit.slices) if item.nodeid not in unit.done
    ]
    session.items = items
    session.testscollected = len(items)
    config.hook.pytest_collection_finish(session=session)
    groups = {group for item in items if (group := group_of(item)) is not None}
    link.send("collected", total, digest.hexdigest(), len(items), sorted(groups))
    if groups:
        link.wait_for_groups()
    for item, following in zip(items, [*items[1:], None]):
        link.item = item
        config.hook.pytest_runtest_protocol(item=item, nextitem=following)
        if session.shouldfail or session.shouldstop:
            break
    exitstatus = pytest.ExitCode.TESTS_FAILED if session.testsfailed else pytest.ExitCode.OK
    session.exitstatus = exitstatus
    config.hook.pytest_sessionfinish(session=session, exitstatus=exitstatus)
    controller = _coverage_controller(config)
    if controller is not None:
        controller.cov.stop()
        controller.cov.save()
    # What this file's tests registered; the parent's handlers were cleared at the start.
    atexit._run_exitfuncs()


class Link:
    """The child's end of the connection: turns pytest's reporting hooks into messages."""

    def __init__(self, config: pytest.Config, sock: socket.socket) -> None:
        self.config = config
        self.sock = sock
        self.item: pytest.Item | None = None
        #: pytest replays every earlier warning to a plugin while it registers.
        self.registered = False

    def send(self, kind: str, *args: Any) -> None:
        try:
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- to this run's own parent
            data = marshal.dumps((kind, *args))
        except ValueError:
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- to this run's own parent
            data = marshal.dumps((kind, *_plain(args)))
        # pytest-timeout raises from SIGALRM wherever the test is; half a message would break the link.
        blocked = _set_signal_mask(signal.SIG_BLOCK, {signal.SIGALRM})
        try:
            self.sock.sendall(_HEADER.pack(len(data)) + data)
        finally:
            _set_signal_mask(signal.SIG_SETMASK, blocked)

    def wait_for_groups(self) -> None:
        if not self.sock.recv(1):
            raise BrokenPipeError

    def pytest_runtest_logstart(self, nodeid: str, location: tuple) -> None:
        self.send("start", nodeid, location, _timeout_of(self.item))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.send("report", self.serialize(report))

    def pytest_runtest_logfinish(self, nodeid: str, location: tuple) -> None:
        self.send("finish", nodeid, location)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if not report.passed:
            self.send("collectreport", self.serialize(report))

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.send("deselected", len(items))

    def pytest_warning_recorded(
        self, warning_message: warnings.WarningMessage, when: str, nodeid: str, location: tuple
    ) -> None:
        if self.registered:
            self.send("warning", _dump_warning(warning_message), when, nodeid, location)

    def serialize(self, report: pytest.TestReport | pytest.CollectReport) -> dict:
        return self.config.hook.pytest_report_to_serializable(config=self.config, report=report)


def _plain(value: Any) -> Any:
    """*value* with everything ``marshal`` cannot hold replaced by its text."""
    if value is None or isinstance(value, (bool, int, float, complex, bytes)):
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, dict):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        plain = [_plain(v) for v in value]
        return tuple(plain) if isinstance(value, tuple) else plain
    return repr(value)


def _timeout_of(item: pytest.Item | None) -> float | None:
    """The seconds pytest-timeout gives *item*, or None when nothing limits it."""
    plugin = sys.modules.get("pytest_timeout")
    if item is None or plugin is None:
        return None
    return plugin._get_item_settings(item).timeout


def _dump_warning(warning: warnings.WarningMessage) -> dict:
    return {
        "message": str(warning.message),
        "module": warning.category.__module__,
        "category": warning.category.__qualname__,
        "filename": str(warning.filename),
        "lineno": warning.lineno,
        "line": warning.line,
    }


def _load_warning(data: dict) -> warnings.WarningMessage:
    """The warning as the terminal prints it; a category the parent never imported keeps its name."""
    category = getattr(sys.modules.get(data["module"]), data["category"], None)
    if not (isinstance(category, type) and issubclass(category, Warning)):
        category = type(data["category"], (Warning,), {"__module__": data["module"]})
    return warnings.WarningMessage(
        message=data["message"],
        category=category,
        filename=data["filename"],
        lineno=data["lineno"],
        line=data["line"],
    )


def _coverage_controller(config: pytest.Config) -> Any:
    """pytest-cov's controller while it measures, else None."""
    controller = getattr(config.pluginmanager.getplugin("_cov"), "cov_controller", None)
    return controller if getattr(controller, "cov", None) is not None else None
