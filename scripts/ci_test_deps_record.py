"""Record what each test of the backend suite uses: functions, files, listed classes.

    python -m pytest -p scripts.ci_fork_runner -n0 --fork-workers=auto \\
        -p scripts.ci_test_deps_record --test-deps-dir=DIR ...

A pytest plugin for the recording run (`.github/workflows/test-map.yml`),
on top of `scripts/ci_fork_runner.py`. `scripts/ci_test_deps_bundle.py` merges what
it writes, and `scripts/ci_test_deps_select.py` reads the merged record to find the
tests a change can affect.

Each test runs in a process of its own, forked from the one that imported its test
file, with the repository's `lru_cache`s empty. A test can therefore not hide what
the next one needs: a cache it filled, a fixture it set up or a module it imported
is filled, set up and imported again, and noted again.

Two phases are kept apart. `guard` is what every test runs whether it wants to or
not: the autouse fixtures of the conftests, and hooks. `own` is the rest: the test,
the fixtures it asks for, and what the import of its file runs, which counts for
every test in the file.

What a module runs when it is imported belongs to the statement that runs it, not to
the test that happened to import it first. It is written apart, one file per module
and content.

A test that failed or was killed here is marked: it may need what an earlier test of
its file leaves, so selection always runs the whole file. A skipped one is marked too:
another system may run it. One that started a Python the tracer cannot enter keeps
that as a use of its own, and selection always runs it.

Files written below DIR:

    tests/*.json     one per process that ran a test file (or a slice of one)
    imports/*.json   one per module: what the statements of its body used
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import gc
import hashlib
import json
import linecache
import os
import pickle
import select
import shutil
import signal
import sys
import traceback
import warnings
from collections import defaultdict
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

import pytest
from _pytest.fixtures import FixtureDef
from _pytest.pathlib import rm_rf

from scripts.ci_fork_runner import kill_trees
from scripts.ci_test_deps_trace import (
    PROCESSES,
    Key,
    Tracer,
    collect,
    owner_file,
    writer,
)

#: Seconds one test may take here; the tracer makes it slower than in a normal run.
TEST_SECONDS = 180.0
PHASES = ("guard", "own")
GUARD, OWN = 0, 1
#: The bits of a key every test of the file has.
ALL = "*"
_REPOSITORY_PACKAGES = frozenset({"kiro_crew", "test", "conftest", "scripts"})


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("test dependencies").addoption(
        "--test-deps-dir",
        metavar="DIR",
        help="Record what each test uses below DIR. Needs --fork-workers",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    """Start before the first conftest, and with it the product, is imported."""
    directory = getattr(early_config.known_args_namespace, "test_deps_dir", None)
    if directory:
        recorder = Recorder(Path(directory).absolute(), early_config.rootpath)
        early_config.pluginmanager.register(recorder, "ci-test-deps-recorder")


def pytest_configure(config: pytest.Config) -> None:
    directory = config.getoption("test_deps_dir")
    if not directory:
        return
    if not config.getoption("fork_workers", 0):
        raise pytest.UsageError("--test-deps-dir needs --fork-workers")
    if any(Path(directory, "tests").iterdir()):
        raise pytest.UsageError(f"{directory} holds an earlier recording, which would stay in it")
    config.pluginmanager.getplugin("ci-test-deps-recorder").have_to_itself()


class Recorder:
    """Lives in the parent, in each child that runs a file, and in each fork that runs a test."""

    def __init__(self, directory: Path, root: Path) -> None:
        self.directory = directory
        self.root = root
        for name in ("tests", "imports"):
            (directory / name).mkdir(parents=True, exist_ok=True)
        os.makedirs(PROCESSES, mode=0o700, exist_ok=True)
        #: Module -> (line, key) of its statements, while modules are imported.
        self.imported: dict[str, set[tuple[int, Key]]] = defaultdict(set)
        self.caches: list[Any] = []
        self.file: str | None = None
        #: How many tests the file has; this process can have a slice of them.
        self.in_file = 0
        self.guards: frozenset[str] = frozenset()
        #: Per test: its id in the file, CPU seconds, whether it did not fail by itself, and
        #: whether it was skipped.
        self.tests: list[tuple[str, float, bool, bool]] = []
        #: Per phase: key -> the tests that have it, one bit each.
        self.users: tuple[dict[Key, int], dict[Key, int]] = ({}, {})
        #: In the process of one test: the keys of each phase, and how it ended.
        self.keys: tuple[set[Key], set[Key]] = (set(), set())
        self.phase = GUARD
        self.in_test = False
        self.outcome = ""
        self.tracer = Tracer(str(root), self._imported)
        self.tracer.install()
        self.tracer.watch_imports()
        _watch_fixture_teardown(self)

    def have_to_itself(self) -> None:
        """A second recording on this machine would use the same `PROCESSES`. The lock goes with
        this process; a fork of it has the lock too, and has ended by then."""
        self.lock = os.open(PROCESSES, os.O_RDONLY)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise pytest.UsageError("another recording runs on this machine") from None

    def _imported(self, key: Key) -> None:
        module, line = self.tracer.statement()
        self.imported[module].add((line, key))

    # -- the parent: what it imports once for all ------------------------------------

    @pytest.hookimpl(trylast=True)
    def pytest_fork_parent_ready(self) -> None:
        self.tracer.on = False
        self._write_imports()
        self._empty_caches()

    def _write_imports(self) -> None:
        for module, uses in self.imported.items():
            rows = sorted([line, *key] for line, key in uses)
            text = json.dumps({"module": module, "uses": rows})
            _write(self.directory / "imports" / f"{_digest(text)}.json", text)
        self.imported.clear()

    def _empty_caches(self) -> None:
        """Forget what the imports left in function caches, so that each test computes it itself."""
        kind = type(functools.lru_cache(lambda: 0))
        self.caches += [
            found
            for found in gc.get_objects()
            if type(found) is kind
            and str(getattr(found, "__module__", "")).partition(".")[0] in _REPOSITORY_PACKAGES
        ]
        for cache in self.caches:
            cache.cache_clear()
        linecache.clearcache()

    # -- a child: import one test file -----------------------------------------------

    def pytest_fork_child_started(self) -> None:
        self.tracer.watch_imports()

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_make_collect_report(self, collector: pytest.Collector) -> Generator[None]:
        """What collecting a file runs outside any module body counts for that file."""
        with self._counting_for(
            collector.path if isinstance(collector, (pytest.Module, pytest.Class)) else None
        ):
            yield

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> Generator[None]:
        """So does what marks, sorts or drops its tests."""
        with self._counting_for(items[0].path if items else None):
            yield

    @contextlib.contextmanager
    def _counting_for(self, file: Path | None) -> Iterator[None]:
        stack = self.tracer.importing
        if stack is None or file is None:
            yield
            return
        depth = len(stack)
        stack.append(file.relative_to(self.root).as_posix())
        yield
        del stack[depth:]

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if not hasattr(session.config, "workerinput") or not session.items:
            return
        self.tracer.on = False
        self.file = session.items[0].path.relative_to(self.root).as_posix()
        self.in_file = session.config.workerinput["tests_in_file"]
        everyone = (1 << len(session.items)) - 1
        for _line, key in self.imported.pop(self.file, ()):
            self.users[OWN][key] = everyone
        self._write_imports()
        self._empty_caches()
        self.guards = _guard_fixtures(session.items[0])

    # -- one test, in a process of its own -------------------------------------------

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> bool | None:
        if self.in_test:
            return None
        # The limits that other plugins set for the test are for the process that runs it.
        signal.setitimer(signal.ITIMER_REAL, 0)
        scratch = _free_directory(Path(item.config.option.basetemp), len(self.tests))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
        if pid == 0:
            self._run(item, scratch)
        pidfd = os.pidfd_open(pid)
        ended = bool(select.select([pidfd], [], [], TEST_SECONDS)[0])
        if not ended:
            kill_trees([pid])
        _, status, used = os.wait4(pid, 0)
        os.close(pidfd)
        death = f"ended with status {status}" if ended else f"ran over {TEST_SECONDS:g} s"
        self._merge(item, pid, used.ru_utime + used.ru_stime, death)
        rm_rf(scratch)
        return True

    def _run(self, item: pytest.Item, scratch: Path) -> None:
        """Everything the forked process does. Never returns."""
        try:
            pid = os.getpid()
            self.in_test = True
            self.outcome = ""
            # Its own directory, also where tests of one run share things, so nothing is found ready.
            base = scratch / scratch.parent.name
            base.mkdir(parents=True, mode=0o700)
            factory = item.config._tmp_path_factory  # type: ignore[attr-defined]
            factory._basetemp = factory._given_basetemp = base
            item.config.option.basetemp = str(base)
            Path(owner_file(PROCESSES, pid)).write_text(str(self.root), encoding="utf-8")
            os.register_at_fork(after_in_child=lambda: self._follow_fork(pid))
            self.tracer.emit = self.keys[GUARD].add
            self.tracer.watch_tests()
            item.ihook.pytest_runtest_protocol(item=item, nextitem=None)
            self.tracer.on = False
            # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- for this process's own parent
            _result_file(pid).write_bytes(pickle.dumps((self.keys, self.outcome, "")))
        except BaseException:
            failed = (set(), set()), "", traceback.format_exc()
            # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- for this process's own parent
            _result_file(pid).write_bytes(pickle.dumps(failed))
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(0)

    def _follow_fork(self, owner: int) -> None:
        """A process the test forked has the tracer but not a way to hand over its keys."""
        self.tracer.emit = writer(PROCESSES, str(owner))

    def _merge(self, item: pytest.Item, pid: int, seconds: float, death: str) -> None:
        """Add the keys of the test that ran in process *pid*."""
        bit = 1 << len(self.tests)
        result = _result_file(pid)
        try:
            # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- this process's own child wrote it
            (guard, own), outcome, problem = pickle.loads(result.read_bytes())
        except (OSError, EOFError, pickle.UnpicklingError):
            guard, own, outcome, problem = set(), set(), "", death
        if problem:
            _report_death(item, problem)
        own |= collect(PROCESSES, pid)
        guard, own = known_by_probe_alone(guard), known_by_probe_alone(own)
        for path in (result, Path(owner_file(PROCESSES, pid))):
            path.unlink(missing_ok=True)
        usable = outcome in ("passed", "skipped")
        for users, keys in zip(self.users, (guard, own)):
            for key in keys:
                users[key] = users.get(key, 0) | bit
        name = item.nodeid.partition("::")[2]
        self.tests.append((name, round(seconds, 3), usable, outcome == "skipped"))

    def enter(self, phase: int) -> int:
        """Attribute to *phase* from now on; returns the phase until now."""
        before, self.phase = self.phase, phase
        if phase != before and self.tracer.on:
            self.tracer.emit = self.keys[phase].add
            self.tracer.restart()
        return before

    def phase_of(self, fixture: FixtureDef[Any]) -> int:
        in_test_file = ".py" in fixture.baseid and "conftest.py" not in fixture.baseid
        return GUARD if fixture.argname in self.guards and not in_test_file else OWN

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef: FixtureDef[Any]) -> Generator[None]:
        before = self.enter(self.phase_of(fixturedef))
        yield
        self.enter(before)

    @pytest.hookimpl(hookwrapper=True, trylast=True)
    def pytest_runtest_call(self) -> Generator[None]:
        before = self.enter(OWN)
        yield
        self.enter(before)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.failed:
            self.outcome = "failed"
        elif report.skipped and not hasattr(report, "wasxfail"):
            self.outcome = self.outcome or "skipped"
        elif report.when == "call":
            self.outcome = self.outcome or "passed"

    # -- the end of a child ------------------------------------------------------------

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if not hasattr(session.config, "workerinput"):
            shutil.rmtree(PROCESSES, ignore_errors=True)  # the parent, and every child has ended
        if not hasattr(session.config, "workerinput") or self.file is None:
            return
        part = {"file": self.file, "of": self.in_file, "tests": self.tests}
        for phase, users in zip(PHASES, self.users):
            part[phase] = grouped(users, len(self.tests))
        # The first half is the same for all slices of a file.
        name = f"{_digest(self.file)}-{_digest(self.tests[0][0])}" if self.tests else ""
        if name:
            _write(self.directory / "tests" / f"{name}.json", json.dumps(part))


def known_by_probe_alone(keys: set[Key]) -> set[Key]:
    """*keys* without each ("probed", path) that says nothing new: the same test read the file, or
    listed the directory it is in, and sees it come or go by that."""
    return {
        (kind, path, name)
        for kind, path, name in keys
        if kind != "probed"
        or ("read", path, "") not in keys
        and ("listed", path.rpartition("/")[0] or ".", "") not in keys
    }


def grouped(users: dict[Key, int], tests: int) -> dict[str, dict[str, dict[str, list[str]]]]:
    """``{kind: {path: {tests: [name]}}}``; *tests* as hexadecimal bits, or `ALL`."""
    everyone = (1 << tests) - 1
    found: dict[str, dict[str, dict[str, list[str]]]] = {}
    for (kind, path, name), bits in users.items():
        text = ALL if bits == everyone else f"{bits:x}"
        found.setdefault(kind, {}).setdefault(path, {}).setdefault(text, []).append(name)
    return found


def _guard_fixtures(item: pytest.Item) -> frozenset[str]:
    """Fixtures every test below the item's directory gets, and those they ask for."""
    manager = item.session._fixturemanager
    names = [
        name
        for node, autouse in manager._nodeid_autousenames.items()
        if "::" not in node and (not node.endswith(".py") or node.endswith("conftest.py"))
        for name in autouse
    ]
    assert item.parent is not None
    closure, _ = manager.getfixtureclosure(
        parentnode=item.parent, initialnames=tuple(dict.fromkeys(names)), ignore_args=()
    )
    return frozenset(closure)


def _watch_fixture_teardown(recorder: Recorder) -> None:
    """pytest has no hook around a fixture's teardown, so wrap the method that runs it."""
    finish = FixtureDef.finish

    @functools.wraps(finish)
    def finish_in_phase(self: FixtureDef[Any], request: Any) -> None:
        if not recorder.in_test:
            return finish(self, request)
        before = recorder.enter(recorder.phase_of(self))
        try:
            return finish(self, request)
        finally:
            recorder.enter(before)

    FixtureDef.finish = finish_in_phase  # type: ignore[method-assign]


def _free_directory(base: Path, number: int) -> Path:
    """A directory that is not there yet; the name is short, because a socket's path has a limit.

    What a test made unremovable stays behind, for the next file this worker runs to find.
    """
    while (path := base / f"t{number}").exists():
        number += 1000
    return path


def _report_death(item: pytest.Item, problem: str) -> None:
    """The process of a test gave no result; say so, or the run counts the test as lost."""
    report = pytest.TestReport(
        item.nodeid,
        item.location,
        {},
        "failed",
        f"The process recording this test gave no result: {problem}",
        "call",
    )
    item.ihook.pytest_runtest_logreport(report=report)
    item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:24]


def _result_file(pid: int) -> Path:
    return Path(PROCESSES, f"result-{pid}")


def _write(path: Path, text: str) -> None:
    """Write *text* unless another process wrote the same file."""
    if not path.exists():
        part = path.with_suffix(f".{os.getpid()}")
        part.write_text(text, encoding="utf-8", errors="surrogateescape")
        part.replace(path)
