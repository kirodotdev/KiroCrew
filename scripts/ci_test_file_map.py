"""pytest plugin: record which repository `.py` files each test executed.

SHADOW ONLY. Loaded by `.github/workflows/test-map.yml` alone, never by ci.yml:

    pytest -p scripts.ci_test_file_map --test-map-dir=DIR ...

Each process (xdist worker or a plain session) writes one
`DIR/part-<worker>.json`:

    {test file: {"nodes": N, "files": [path, ...],
                 "functions": [[path, qualname, first line, last line], ...],
                 "import_only": [path, ...]},
     "<import time>": [[path, qualname], ...],
     "<import edges>": {path: [path, ...]},
     "<preloaded>": [path, ...]}

`scripts/ci_test_map.py build` merges the parts into the map.

`functions` covers only the shared-core files listed in
`scripts/ci_test_map_core.txt` under the root (none when it is absent): for
those, a file-level link reaches most of the suite, so the recorder also keeps
which function ran, named by its code object's `co_qualname` and spanning
`co_firstlineno` to its last line. A module or class body, a lambda or a
generator expression is not recorded. `<import time>` names the functions that
ran while a repository module was being imported: what they built is module
state every later test reads without running them, so the map keeps them
file-level.

`import_only` names the files of `files` the test file reached only while a
repository module was being imported: a module or class body (the test
module's own included), or a function that body called. No function of theirs
started outside an import. Such a link may be the first-importer credit below,
not proof that the test uses the file.

Imports: while it records, the plugin wraps `builtins.__import__` and
`importlib.import_module`, so it also sees an import of a module that is
already loaded, which runs no code. An import it sees adds edges to
`<import edges>`, to the repository files `sys.modules` then holds for the
imported name, its parent packages and the submodules a `from` import takes.
One a repository module body makes, or one made inside another import (by a
function a module body called, say), is from the innermost repository module
whose body is on the stack; any other is from the test file being collected or
run (also for an import a thread makes then, even a thread an earlier test left
running), once per test file, else none. The edges cover only what it sees
while it records. It misses an import made before it started (`<preloaded>`
names the files already imported then: the plugins, the initial conftests and
the repository files they import), an `import_module` bound before then, a
module that put another file's module into `sys.modules`, an import made
through a function or class of a module body that runs outside any import it
sees (by `runpy`, `exec` or an `import_module` bound before the plugin
started), which is the test file's, and a second run of code that runs once per
process (a session fixture, a cached function), whose edges come only from
where it first ran. This file is never recorded: its import hook runs inside
every test.

Why not coverage contexts: with `--cov-context=test` coverage writes its SQLite
data at every context switch, which happens INSIDE a test's protocol. Tests that
patch `sqlite3.connect` to refuse opens then break coverage itself and crash the
xdist worker (a local full run: 133 failed, 49,844 errors, INTERNALERROR), and
the per-test arc data reached 35 GB. This plugin writes nothing until the session
ends and keeps only file names.

How: Python 3.12 `sys.monitoring` PY_START. The first time a function (or a
module body) starts during a test, its file is recorded and the event is turned
off for that code object (`DISABLE`); `restart_events()` turns them all back on
at the next test. So each code object costs one callback per test, except a
function that starts under an import, in a file no function of which has run
outside one in this test: it stays on until it does. Every thread the test
starts is seen. A child process is not.

Collection: the same switch is on while pytest collects each test module, so
every module body its import starts (a constant, a decorator, a table built at
import) is linked to that test file. A module already imported by an earlier
test file is cached in `sys.modules`, so its body is linked to the first one only;
the import edges reach it from the other test files that import it, within the
limits above.
"""

from __future__ import annotations

import builtins
import importlib
import inspect
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

# 5 is the interpreter's OPTIMIZER_ID, which no tool in this suite claims; 3 and 4
# stay free for test/denied_commands_security_helpers.py, which takes either.
TOOL_ID = 5

# Written by `scripts/ci_test_map.py core`, which names the same path.
CORE_LIST = "scripts/ci_test_map_core.txt"
# Read by `scripts/ci_test_map.py build`, which names the same keys.
IMPORT_TIME = "<import time>"
IMPORT_EDGES = "<import edges>"
PRELOADED = "<preloaded>"


# What a test ran: file paths, and `(path, qualname, first line)` for each
# function of a listed file.
Ran = set[str | tuple[str, str, int]]


class _Recorder:
    def __init__(self, root: Path, out_dir: Path, core: frozenset[str]) -> None:
        self.root = str(root) + os.sep
        self.out_dir = out_dir
        self.core = core
        self.current: Ran | None = None
        # The files of `current` a function of which started outside an import.
        self.called: set[str] | None = None
        self.by_test_file: dict[str, dict[str, Any]] = {}
        self.collected: dict[str, tuple[Ran, set[str]]] = {}
        self._seen_code: dict[str, str | None] = {}
        self._last_lines: dict[tuple[str, str, int], int] = {}
        self.import_time: set[tuple[str, str]] = set()
        # The test file being collected or run, which an import outside a module body is from.
        self.importer: str | None = None
        self.edges: dict[str, set[str]] = {}
        # (importer, name, fromlist) of the imports credited to the test file, recorded once.
        self._seen_imports: set[tuple[str, str, tuple[str, ...]]] = set()
        self.preloaded: list[str] = []
        self._hooked: tuple[Any, Any] | None = None

    def _rel(self, filename: str) -> str | None:
        """Repository-relative POSIX path of a `.py` under the root, else None (cached)."""
        cached = self._seen_code.get(filename, "")
        if cached != "":
            return cached
        rel = None
        if filename.startswith(self.root) and filename.endswith(".py") and filename != __file__:
            rel = filename[len(self.root) :].replace(os.sep, "/")
            if rel.startswith((".venv/", "build/")):
                rel = None
        self._seen_code[filename] = rel
        return rel

    def on_start(self, code: Any, _offset: int) -> Any:
        rel = self._rel(code.co_filename)
        if rel is None:
            return sys.monitoring.DISABLE
        if self.current is not None:
            self.current.add(rel)
        function = code.co_flags & inspect.CO_OPTIMIZED
        if rel in self.core and function and code.co_name[:1] != "<":
            key = (rel, code.co_qualname, code.co_firstlineno)
            if key not in self._last_lines:
                lines = [line for _, _, line in code.co_lines() if line is not None]
                self._last_lines[key] = max(lines, default=key[2])
            if self.current is not None:
                self.current.add(key)
            # Also outside a test: a conftest's imports run while pytest collects a directory.
            # Frame 1 is the function starting; its callers are above it.
            if key[:2] not in self.import_time and self._loading(sys._getframe(1)):
                self.import_time.add(key[:2])
        if self.called is not None and function and rel not in self.called:
            if self._loading(sys._getframe(1)):
                # Left on, so a start outside the import later in this test still counts.
                return None
            self.called.add(rel)
        return sys.monitoring.DISABLE

    def _loading(self, frame: Any) -> str | None:
        """The innermost repository module whose body is on the stack (being imported)."""
        while frame is not None:
            code = frame.f_code
            if code.co_name == "<module>" and (rel := self._rel(code.co_filename)):
                return rel
            frame = frame.f_back
        return None

    def on_import(self, name: str, fromlist: Any, frame: Any, nested: bool) -> None:
        """Record an import of module `name` (and the submodules of `fromlist`) from `frame`.

        Only an import a module body makes, or one `nested` in another import, can be a
        module body's; any other is the test file's, recorded once per test file."""
        importer = self.importer
        if not nested and frame.f_code.co_name == "<module>":
            nested = self._rel(frame.f_code.co_filename) is not None
        if not nested:
            if importer is None:
                return
            key = (importer, name, tuple(fromlist or ()))
            if key in self._seen_imports:
                return
            self._seen_imports.add(key)
        names = [name[:i] for i, c in enumerate(name) if c == "."] + [name]
        names += [f"{name}.{sub}" for sub in fromlist or () if sub != "*"]
        files = set()
        for imported in names:
            path = getattr(sys.modules.get(imported), "__file__", None)
            if isinstance(path, str) and (rel := self._rel(path)):
                files.add(rel)
        if not files:
            return
        loader = (nested and self._loading(frame)) or importer
        files.discard(loader)
        if loader is not None and files:
            self.edges.setdefault(loader, set()).update(files)

    def start(self) -> None:
        monitoring = sys.monitoring
        if monitoring.get_tool(TOOL_ID) is not None:
            raise pytest.UsageError(f"sys.monitoring tool id {TOOL_ID} is already in use")
        monitoring.use_tool_id(TOOL_ID, "ci_test_map")
        loaded = (getattr(m, "__file__", None) for m in list(sys.modules.values()))
        self.preloaded = sorted({r for p in loaded if isinstance(p, str) and (r := self._rel(p))})
        monitoring.register_callback(TOOL_ID, monitoring.events.PY_START, self.on_start)
        monitoring.set_events(TOOL_ID, monitoring.events.PY_START)
        original_import, original_import_module = builtins.__import__, importlib.import_module
        self._hooked = (original_import, original_import_module)
        # How many imports this thread is inside: a module body runs only inside one.
        local = threading.local()

        def run(original: Any, *args: Any) -> tuple[Any, bool]:
            depth = getattr(local, "depth", 0)
            local.depth = depth + 1
            try:
                return original(*args), depth > 0
            finally:
                local.depth = depth

        def hooked_import(
            name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0
        ) -> Any:
            module, nested = run(original_import, name, globals, locals, fromlist, level)
            # A `from` import returns the module it names; `import a.b` returns `a`, so
            # its name is known only when it is absolute.
            if fromlist:
                name = getattr(module, "__name__", name)
                self.on_import(name, fromlist, sys._getframe(1), nested)
            elif not level:
                self.on_import(name, (), sys._getframe(1), nested)
            return module

        def hooked_import_module(name: str, package: str | None = None) -> Any:
            module, nested = run(original_import_module, name, package)
            self.on_import(getattr(module, "__name__", name), (), sys._getframe(1), nested)
            return module

        builtins.__import__ = hooked_import
        importlib.import_module = hooked_import_module

    def stop(self) -> None:
        if self._hooked is not None:
            builtins.__import__, importlib.import_module = self._hooked
        monitoring = sys.monitoring
        monitoring.set_events(TOOL_ID, monitoring.events.NO_EVENTS)
        monitoring.register_callback(TOOL_ID, monitoring.events.PY_START, None)
        monitoring.free_tool_id(TOOL_ID)

    def record(self, nodeid: str, files: Ran, called: set[str]) -> None:
        test_file = nodeid.split("::", 1)[0]
        entry = self.by_test_file.setdefault(
            test_file, {"nodes": 0, "files": set(), "called": set()}
        )
        entry["nodes"] += 1
        entry["files"].update(files)
        entry["called"].update(called)

    def record_collection(self, nodeid: str, files: Ran, called: set[str]) -> None:
        ran, seen = self.collected.setdefault(nodeid.split("::", 1)[0], (set(), set()))
        ran.update(files)
        seen.update(called)

    def write(self) -> Path:
        worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"part-{worker}.json"
        # A test file that collected but ran no test here (deselected, or another
        # xdist worker ran it) stays out: its collection links travel with its tests.
        doc = {}
        for name, entry in sorted(self.by_test_file.items()):
            collected, collected_called = self.collected.get(name, (set(), set()))
            ran = entry["files"] | collected
            called = entry["called"] | collected_called
            files = sorted(p for p in ran if isinstance(p, str))
            doc[name] = {
                "nodes": entry["nodes"],
                "files": files,
                "functions": [
                    [*key, self._last_lines[key]]
                    for key in sorted(k for k in ran if isinstance(k, tuple))
                ],
                "import_only": [p for p in files if p not in called],
            }
        doc[IMPORT_TIME] = [list(key) for key in sorted(self.import_time)]
        doc[IMPORT_EDGES] = {path: sorted(to) for path, to in sorted(self.edges.items())}
        doc[PRELOADED] = self.preloaded
        path.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
        return path


_RECORDER: _Recorder | None = None


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--test-map-dir",
        default=None,
        help="directory for per-process test -> executed-files parts (shadow test map)",
    )


def pytest_configure(config: pytest.Config) -> None:
    global _RECORDER
    out = config.getoption("--test-map-dir")
    # No `sys.monitoring` before Python 3.12: record nothing rather than fail the run.
    if not out or _RECORDER is not None or not hasattr(sys, "monitoring"):
        return
    # The xdist controller runs no test; only the processes that do record.
    if os.environ.get("PYTEST_XDIST_WORKER") is None and _uses_xdist(config):
        return
    root = Path(str(config.rootpath))
    _RECORDER = _Recorder(root, Path(out), _core_files(root / CORE_LIST))
    _RECORDER.start()


def _core_files(listed: Path) -> frozenset[str]:
    if not listed.is_file():
        return frozenset()
    lines = listed.read_text(encoding="utf-8").splitlines()
    return frozenset(line for line in lines if line and not line.startswith("#"))


def _uses_xdist(config: pytest.Config) -> bool:
    numprocesses = getattr(config.option, "numprocesses", None)
    return bool(numprocesses) and numprocesses != 0


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    recorder = _RECORDER
    if recorder is None:
        yield
        return
    recorder.current, recorder.called = set(), set()
    recorder.importer = item.nodeid.split("::", 1)[0]
    sys.monitoring.restart_events()
    try:
        yield
    finally:
        files, recorder.current = recorder.current, None
        called, recorder.called = recorder.called, None
        recorder.importer = None
        recorder.record(item.nodeid, files, called)


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector: pytest.Collector):
    recorder = _RECORDER
    if recorder is None or not isinstance(collector, pytest.Module):
        yield
        return
    outer, recorder.current = recorder.current, set()
    outer_called, recorder.called = recorder.called, set()
    outer_importer, recorder.importer = recorder.importer, collector.nodeid.split("::", 1)[0]
    sys.monitoring.restart_events()
    try:
        yield
    finally:
        files, recorder.current = recorder.current, outer
        called, recorder.called = recorder.called, outer_called
        recorder.importer = outer_importer
        recorder.record_collection(collector.nodeid, files, called)
        # A collection inside a test (an in-process pytester run) is that test's work too.
        if outer is not None and outer_called is not None:
            outer.update(files)
            outer_called.update(called)


def pytest_unconfigure(config: pytest.Config) -> None:
    global _RECORDER
    recorder, _RECORDER = _RECORDER, None
    if recorder is not None:
        recorder.stop()
        recorder.write()


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    """On the xdist controller: mark a worker that died, since its part is never written.

    A crashed worker loses every record it held, so the shard's map would be
    missing tests. The workflow refuses a shard with a `crashed-*` marker.
    """
    out = node.config.getoption("--test-map-dir")
    if error is None or not out:
        return
    worker = getattr(getattr(node, "gateway", None), "id", "unknown")
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / f"crashed-{worker}").write_text(str(error)[:500], encoding="utf-8")
