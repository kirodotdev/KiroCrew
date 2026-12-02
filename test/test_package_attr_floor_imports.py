"""The package-attribute floor leaves an import another thread is still running to it.

The import system puts a module in ``sys.modules`` before its body runs and binds it
on its parent package only after, holding the module's import lock until then. A
thread can be importing while the floor reads the module graph between tests: the
security event log's writer loads the redaction engine on its first flush. Each test
runs a real import of a probe module on a thread of its own, pauses it at one point
of that sequence, and drives the rootdir conftest's floor there.
"""

from __future__ import annotations

import importlib
import importlib._bootstrap
import importlib.machinery
import re
import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path

import pytest

import kiro_crew

#: Bound on every wait for the importing thread. Only a broken run reaches it.
_JOIN_CEILING_SECS = 30.0

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _root_conftest(request):
    """The live rootdir ``conftest.py`` plugin, whose floor these tests drive."""
    return request.config.pluginmanager.get_plugin(str(_REPO_ROOT / "conftest.py"))


class _Importing:
    """One import of a probe module on a thread of its own, paused until released."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.error: Exception | None = None
        self._paused = threading.Event()
        self._released = threading.Event()
        self._tracer: Callable | None = None
        self._thread = threading.Thread(target=self._run, name="floor-probe-import", daemon=True)

    def pause(self) -> None:
        """Hold the importing thread here, where the test reads the floor."""
        self._paused.set()
        if not self._released.wait(_JOIN_CEILING_SECS):
            raise TimeoutError("the test never released the probe import")

    def start(self, tracer: Callable | None = None) -> _Importing:
        self._tracer = tracer
        self._thread.start()
        assert self._paused.wait(_JOIN_CEILING_SECS), "the probe import never paused"
        return self

    def finish(self) -> None:
        self._released.set()
        self._thread.join(_JOIN_CEILING_SECS)
        assert not self._thread.is_alive(), "the probe import did not end"

    def _run(self) -> None:
        if self._tracer is not None:
            sys.settrace(self._tracer)
        try:
            importlib.import_module(self.name)
        except Exception as exc:  # noqa: BLE001 - a probe body that fails is a case
            self.error = exc
        finally:
            if self._tracer is not None:
                sys.settrace(None)


class _ProbeFinder:
    """Finds and loads the probe modules; each body is a function the test supplies."""

    def __init__(self) -> None:
        self.bodies: dict[str, Callable[[types.ModuleType], None]] = {}
        self.packages: set[str] = set()

    def find_spec(self, name, path=None, target=None):
        if name not in self.bodies:
            return None
        return importlib.machinery.ModuleSpec(name, self, is_package=name in self.packages)

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        self.bodies[module.__name__](module)


class _ProbeImports:
    """A probe module under ``kiro_crew``, imported on another thread and paused."""

    def __init__(self, request, monkeypatch) -> None:
        self.name = "kiro_crew._floor_probe_" + re.sub(r"\W", "_", request.node.name)
        self.leaf = self.name.rpartition(".")[2]
        self.submodule = f"{self.name}.shadowed"
        self.facade_value = object()
        self._finder = _ProbeFinder()
        self._started: list[_Importing] = []
        monkeypatch.setattr(sys, "meta_path", [self._finder, *sys.meta_path])
        for name in (self.name, self.submodule):
            monkeypatch.setitem(sys.modules, name, None)
            monkeypatch.delitem(sys.modules, name)  # undo leaves the entry absent
        monkeypatch.setattr(kiro_crew, self.leaf, None, raising=False)
        monkeypatch.delattr(kiro_crew, self.leaf)  # undo leaves the attribute absent

    def paused_in_its_body(self, *, fails: bool = False) -> _Importing:
        importing = _Importing(self.name)

        def body(module: types.ModuleType) -> None:
            importing.pause()
            if fails:
                raise RuntimeError("the probe body fails")
            module.finished = True

        self._finder.bodies[self.name] = body
        return self._start(importing)

    def paused_before_its_binding(self) -> _Importing:
        """Paused once the body has run and before the import binds it on ``kiro_crew``."""
        importing = _Importing(self.name)

        def body(module: types.ModuleType) -> None:
            module.finished = True

        self._finder.bodies[self.name] = body
        load_unlocked = importlib._bootstrap._load_unlocked.__code__
        name = self.name

        def tracer(frame, event, _arg):
            if frame.f_code is not load_unlocked:
                return None
            if event == "return" and frame.f_locals["spec"].name == name:
                importing.pause()
            return tracer

        return self._start(importing, tracer)

    def package_paused_after_importing_its_submodule(self) -> _Importing:
        """A package whose body imports ``shadowed``, pauses, then rebinds that name."""
        importing = _Importing(self.name)
        facade_value = self.facade_value

        def package_body(package: types.ModuleType) -> None:
            importlib.import_module(self.submodule)
            importing.pause()
            package.shadowed = facade_value

        self._finder.packages.add(self.name)
        self._finder.bodies[self.name] = package_body
        self._finder.bodies[self.submodule] = lambda module: None
        return self._start(importing)

    def finish_all(self) -> None:
        for importing in self._started:
            importing.finish()

    def _start(self, importing: _Importing, tracer: Callable | None = None) -> _Importing:
        self._started.append(importing)
        return importing.start(tracer)


@pytest.fixture
def probe_import(request, monkeypatch):
    probes = _ProbeImports(request, monkeypatch)
    yield probes
    probes.finish_all()


def test_the_strict_floor_passes_a_test_that_leaves_an_import_running(
    request, monkeypatch, probe_import
):
    conftest = _root_conftest(request)
    findings: list = []
    monkeypatch.setattr(conftest, "_FLOOR_FINDINGS", findings)
    monkeypatch.setattr(conftest, "_PACKAGE_TABLE", conftest._PackageTable())
    monkeypatch.setenv("KIROCREW_PKG_ATTR_STRICT", "1")
    floor = conftest._kiro_crew_package_attr_floor(
        types.SimpleNamespace(node=types.SimpleNamespace(nodeid="probe::test"))
    )
    next(floor)
    importing = probe_import.paused_in_its_body()
    with pytest.raises(StopIteration):
        next(floor)
    assert findings == []
    assert probe_import.leaf not in vars(kiro_crew), "the floor bound a half-built module"
    importing.finish()
    module = sys.modules[probe_import.name]
    assert module.finished is True
    assert vars(kiro_crew)[probe_import.leaf] is module


def test_a_module_whose_body_has_run_is_left_to_its_import_to_bind(request, probe_import):
    conftest = _root_conftest(request)
    importing = probe_import.paused_before_its_binding()
    module = sys.modules[probe_import.name]
    assert module.__spec__._initializing is False and module.finished is True
    assert probe_import.leaf not in vars(kiro_crew)
    unbound = conftest._bind_unbound_kiro_crew_modules()
    assert f"{probe_import.name} was unbound" not in unbound
    assert probe_import.leaf not in vars(kiro_crew)
    importing.finish()
    assert vars(kiro_crew)[probe_import.leaf] is module


@pytest.mark.parametrize("fails", [False, True], ids=["bound", "failed"])
def test_an_import_that_ends_after_the_missing_binding_is_read_is_not_bound_by_the_floor(
    request, probe_import, fails
):
    # The floor reads a module's lock only after it found the binding missing; end the
    # import in that gap, the way a thread that finishes or fails just then would.
    conftest = _root_conftest(request)
    importing = probe_import.paused_in_its_body(fails=fails)
    module = sys.modules[probe_import.name]
    lock_read = conftest._bind_unbound_kiro_crew_modules.__globals__.get("_being_imported")
    lock_read_code = getattr(lock_read, "__code__", None)

    def end_the_import_at_the_lock_read(frame, event, _arg):
        if frame.f_code is lock_read_code and frame.f_locals.get("name") == importing.name:
            importing.finish()
        return None

    previous = sys.gettrace()
    sys.settrace(end_the_import_at_the_lock_read)
    try:
        unbound = conftest._bind_unbound_kiro_crew_modules()
    finally:
        sys.settrace(previous)
    assert f"{probe_import.name} was unbound" not in unbound
    if fails:
        assert isinstance(importing.error, RuntimeError)
        assert probe_import.name not in sys.modules
        assert probe_import.leaf not in vars(kiro_crew)
    else:
        assert importing.error is None
        assert vars(kiro_crew)[probe_import.leaf] is module


@pytest.mark.parametrize("pause", ["in_its_body", "before_its_binding"])
def test_a_snapshot_taken_while_a_leaf_import_runs_is_retaken_once_it_ends(
    request, probe_import, pause
):
    conftest = _root_conftest(request)
    importing = getattr(probe_import, f"paused_{pause}")()
    table = conftest._PackageTable()
    table.rebuild()
    assert probe_import.name not in table.names
    importing.finish()
    module = sys.modules[probe_import.name]
    assert vars(kiro_crew)[probe_import.leaf] is module
    assert len(sys.modules) != table.modules_len, "the floor would not rebuild before the next test"
    table.rebuild()
    assert probe_import.name in table.names
    vars(kiro_crew)[probe_import.leaf] = types.ModuleType(probe_import.name)
    assert not table.intact(), "a later test's replacement of the module would go unseen"
    table.restore()
    assert vars(kiro_crew)[probe_import.leaf] is module


def test_the_snapshot_takes_no_row_under_a_package_whose_body_is_still_running(
    request, probe_import
):
    conftest = _root_conftest(request)
    importing = probe_import.package_paused_after_importing_its_submodule()
    package = sys.modules[probe_import.name]
    submodule = sys.modules[probe_import.submodule]
    assert vars(package)["shadowed"] is submodule
    table = conftest._PackageTable()
    table.rebuild()
    assert probe_import.submodule not in table.names
    importing.finish()
    assert package.shadowed is probe_import.facade_value
    if not table.intact():
        table.restore()
    assert package.shadowed is probe_import.facade_value, "the floor undid the package's own name"
    assert len(sys.modules) != table.modules_len, "the floor would not rebuild before the next test"
