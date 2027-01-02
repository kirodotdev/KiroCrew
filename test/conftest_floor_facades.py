"""Import every ``kiro_crew._facade_mirror`` facade once per worker, before any test.

A mirrored facade and its owners each bind a name they share with ``from <source> import
name``, which copies the object. A module that runs its body for the FIRST time while a
test has replaced that source -- a lazy import of the facade inside the code under test,
say -- binds the replacement, and the source patch's undo restores the source alone, so
the copied binding keeps the stand-in. When one member of a family captures a patch this
way and another holds the original, the family's ``install`` refuses with "names bound to
different objects across the family", which surfaces as a crash in whichever test imports
the facade first on that xdist worker, not in the test that left the stand-in.

MEASURED on this suite: ``test/test_mcp_body_fields.py`` patches ``kiro_crew.sel.sel`` while
the tool gate runs; the gate's first import of ``kiro_crew.slack.gateway`` loads the
``kiro_crew.dashboard.handlers_instances`` facade under that patch, while the owner
``handlers_instances_gate`` imported earlier holds the real ``sel`` -- so the facade's
install raises, and seven tests in that file fail "the safety check crashed" on a Windows
shard whose diff never touched them. The same shape has hit ``kiro_crew.mcp_cron`` and
``kiro_crew.apps.routes``.

The fix for one such family is to import the module before any patch, so the name it binds
is the real object. This floor does it for every family at once. Importing a facade
imports its owners, so
importing every facade imports every family member; once a member is in ``sys.modules`` a
later ``from <source> import name`` is a lookup, not a fresh bind, so no patch can be
captured and no install can disagree. The imports are pure -- importing every facade with
no data home configured creates nothing on disk -- so this runs at session scope, before
the per-test home pin, and costs one import of the ~30 facades a worker's collection did
not already load.

This does not touch ``kiro_crew._facade_mirror``: the install still refuses a genuine
divergence loudly, here and at collection. It removes the one way a transient test patch
could be read as that divergence.

The owner gates have the same hazard with no install to catch it: a module that binds one
by name while a test has replaced it answers every later request with the stand-in. The
same fixture imports every such module first (``owner_gate_binding_module_names``). That
import is best effort, so a binder it misses can still be first imported under a test's
patch; ``_restore_owner_gate_bindings`` puts the real gate back on every loaded binder
after each test, so a stand-in captured that way dies with the test that captured it.

Part of the rootdir ``conftest.py``, which loads it by path and binds its fixture and the
discovery into its own namespace. Plain module, never collected.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path

import pytest
from conftest_floor_git import load_helper
from conftest_floor_guards import floor_guard

#: ``src`` under the repo root: this file is ``<repo>/test/conftest_floor_facades.py``.
_SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

#: The marker a facade's body carries. Discovery is by this call, not a name list, so a
#: facade added or removed is covered on the commit that adds or removes it.
_INSTALL_MARKER = "_facade_mirror.install("

_DISCOVERED: tuple[str, ...] | None = None


def _sources_with(*words: str) -> Iterator[tuple[Path, str]]:
    """Each file of ``src`` that holds one of *words*, as a question: a test that starts a
    pytest of its own runs this floor, and a walk here would tie it to every file."""
    return load_helper("source_corpus").texts_with(words, under="src")


def mirrored_facade_module_names() -> tuple[str, ...]:
    """Every ``src/kiro_crew`` module whose body calls ``_facade_mirror.install``, dotted.

    Found by scanning the source for the install call rather than importing, so it names
    the facades without loading them, and excludes ``_facade_mirror`` itself. Computed
    once per process.
    """
    global _DISCOVERED
    if _DISCOVERED is not None:
        return _DISCOVERED
    names: list[str] = []
    for path, _ in _sources_with(_INSTALL_MARKER):
        parts = path.relative_to(_SRC_ROOT).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        dotted = ".".join(parts)
        if dotted != "kiro_crew._facade_mirror":
            names.append(dotted)
    _DISCOVERED = tuple(sorted(names))
    return _DISCOVERED


def import_every_mirrored_facade() -> None:
    """Import every facade not yet loaded, so its whole family is bound before any patch.

    Best effort: a facade that cannot import (a partial checkout) or whose clean install
    genuinely refuses is left to ``test_facade_preimport_floor.py`` and
    ``test_facade_mirror_guards.py``, which import the same set and assert on it. Swallowing
    here keeps one odd module from erroring every test on the worker; it does not hide the
    problem, because those guards do not swallow.
    """
    _import_unloaded(mirrored_facade_module_names())


#: The owner gates a test replaces on their source module to let its request through.
OWNER_GATE_NAMES = frozenset(
    {
        "require_owner_dashboard_request",
        "require_owner_for_dashboard_caller",
        "is_owner_dashboard_request",
        "is_host_owner_dashboard_request",
    }
)

#: The module that defines each owner gate. Every binder's copy is this object.
OWNER_GATE_DEFINERS = {
    "require_owner_dashboard_request": "kiro_crew.dashboard.handlers._shared_access",
    "require_owner_for_dashboard_caller": "kiro_crew.dashboard.handlers._shared_access",
    "is_owner_dashboard_request": "kiro_crew.dashboard.owner_identity",
    "is_host_owner_dashboard_request": "kiro_crew.dashboard.owner_identity",
}

_GATE_BINDERS: tuple[str, ...] | None = None
#: Each binder's dotted name -> the owner gates its body binds by name.
_GATE_BINDINGS: dict[str, tuple[str, ...]] = {}
#: The real gates, read off their defining modules once, before any test patches them.
_REAL_GATES: dict[str, object] = {}


def owner_gate_binding_module_names() -> tuple[str, ...]:
    """Every ``src/kiro_crew`` module that binds an owner gate by name when its body runs.

    A module-level ``from ... import require_owner_dashboard_request`` copies the gate.
    When that body first runs while a test has replaced the gate on its source -- a lazy
    import inside a card press, say -- the module keeps the test's stand-in after the
    patch is undone, and every later test on the worker that routes through it gets the
    stand-in's answer. MEASURED: ``test_crewmate_import_route.py`` replaces
    ``handlers._shared.require_owner_dashboard_request``, its card press first imports
    ``handlers.agent_capabilities``, and ``test_mate_capabilities_field_types.py`` then gets
    the stand-in's 403 on the worker. Found by parsing the source, so a new binder is
    covered on the commit that adds it. Computed once per process.
    """
    global _GATE_BINDERS
    if _GATE_BINDERS is not None:
        return _GATE_BINDERS
    names: list[str] = []
    for path, text in _sources_with(*sorted(OWNER_GATE_NAMES)):
        try:
            body = ast.parse(text).body
        except SyntaxError:
            continue
        bound = sorted(
            {
                alias.asname or alias.name
                for node in body
                if isinstance(node, ast.ImportFrom)
                for alias in node.names
                if alias.name in OWNER_GATE_NAMES
            }
        )
        if bound:
            parts = path.relative_to(_SRC_ROOT).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            dotted = ".".join(parts)
            names.append(dotted)
            _GATE_BINDINGS[dotted] = tuple(bound)
    _GATE_BINDERS = tuple(sorted(names))
    return _GATE_BINDERS


def _snapshot_real_owner_gates() -> None:
    """Read each owner gate off its defining module, once, before any test patches it."""
    if _REAL_GATES:
        return
    for gate, definer in OWNER_GATE_DEFINERS.items():
        try:
            _REAL_GATES[gate] = getattr(import_module(definer), gate)
        except Exception:  # noqa: BLE001 -- a partial checkout; the guards are the real check
            continue


def restore_owner_gate_bindings() -> list[str]:
    """Put the real gate back on every loaded binder that holds anything else.

    Returns the ``module.gate`` bindings it put back. A binder first imported while a
    test had replaced a gate copied the stand-in; nothing else undoes that copy.
    """
    restored: list[str] = []
    for name in owner_gate_binding_module_names():
        module = sys.modules.get(name)
        if module is None:
            continue
        namespace = vars(module)
        for gate in _GATE_BINDINGS.get(name, ()):
            real = _REAL_GATES.get(gate)
            if real is None or gate not in namespace or namespace[gate] is real:
                continue
            setattr(module, gate, real)
            restored.append(f"{name}.{gate}")
    return restored


@floor_guard
def _restore_owner_gate_bindings():
    """After each test, put the real owner gate back on any binder holding a stand-in.

    The session preimport loads every binder before any patch, but it swallows an import
    that fails there. A binder it misses and a test then imports lazily under a patched
    gate keeps the stand-in after the patch is undone: MEASURED on Linux by forcing that
    miss for ``handlers.agent_capabilities``, ``test_mate_capabilities_field_types.py``
    then got the stand-in's 45-byte ``owner_only`` 403 in place of its 409.

    Restoring rather than failing: the capture is a side effect of an ordinary lazy
    import, and the damage is to LATER tests, so stopping it spreading is the whole job.
    Runs after the test's own ``monkeypatch`` undo, so a test that patches a binder on
    purpose keeps its patch for its whole body. The target is the gate read off its
    defining module at session start; no fixture wider than a test patches a gate.
    """
    yield
    restore_owner_gate_bindings()


def _import_unloaded(names: tuple[str, ...]) -> None:
    for name in names:
        if name in sys.modules:
            continue
        try:
            import_module(name)
        except Exception:  # noqa: BLE001 -- see the docstring; the guards are the real check
            pass


def preimport_facades_and_gates() -> None:
    """Load every mirrored facade and owner-gate binder this process has not loaded yet."""
    import_every_mirrored_facade()
    _snapshot_real_owner_gates()
    _import_unloaded(owner_gate_binding_module_names())


@pytest.fixture(autouse=True, scope="session")
def _preimport_mirrored_facades() -> Iterator[None]:
    """Load them once per worker, before any patch."""
    preimport_facades_and_gates()
    yield


@pytest.hookimpl(optionalhook=True)
def pytest_fork_parent_ready() -> None:
    """Load them once before ``scripts/ci_fork_runner.py`` forks, for all its children."""
    preimport_facades_and_gates()
