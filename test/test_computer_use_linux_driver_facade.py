"""``computer_use.linux_driver`` keeps its surface while its members live in owners.

``linux_driver`` is a :mod:`kiro_crew._facade_mirror` facade that keeps the one
``LinuxBackend`` class body and binds the members whose bodies moved to its owners. The
checks pin what callers, tests and ``patch.object`` rely on: every name an owner defines
is served through the facade as that owner's own object, each moved member is bound on
the class as its owner's function, no name is defined twice in the family, the owners
import each other in their layer order, the hand-written ``__all__`` is the list it was,
the family logs under the facade's name, and no module outside the family imports an
owner. The second-definition check runs on planted copies first, so it is seen to fail.
Every verb, wherever its body now lives, still answers a fault in its session or bus with
a result rather than an exception.
"""

from __future__ import annotations

import ast
import importlib
import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import owner_import_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    SCROLL_DOWN,
    AppRef,
    ClickRequest,
    DragRequest,
    DriverResult,
    ElementRec,
    SnapshotRequest,
)

_FACADE = ld.__name__
_PACKAGE = Path(ld.__file__).resolve().parent
_TEXTS = "kiro_crew.computer_use.linux_driver_texts"
_APPS = "kiro_crew.computer_use.linux_driver_apps"
_KEYS = "kiro_crew.computer_use.linux_driver_keys"
_POINTER = "kiro_crew.computer_use.linux_driver_pointer"
_ELEMENTS = "kiro_crew.computer_use.linux_driver_elements"

#: Each owner the class binds members from, and those members, frozen at the split.
_MOVED_MEMBERS: dict[str, frozenset[str]] = {
    _APPS: frozenset(
        {
            "_apps",
            "list_apps",
            "resolve_app",
            "list_windows",
            "_find_launched",
            "launch_app",
            "_await_tree",
        }
    ),
    _KEYS: frozenset({"_focus_for_keys", "type_text", "_type", "press_key"}),
    _POINTER: frozenset(
        {"click", "_press", "_button", "_posted_click", "_global_click", "drag", "_drag"}
    ),
    _ELEMENTS: frozenset({"set_value", "scroll", "perform_action"}),
}
#: Names more than one member of the family defines on purpose: each owner that logs
#: binds the facade's own logger, so every line names the module operators filter on.
_SHARED_DEFINITIONS = frozenset({"logger"})

#: ``linux_driver.__all__`` as it stood before the split, frozen.
_BASE_ALL = frozenset(
    {
        "ATSPI_LOCK_WAIT_SECS",
        "BOUNDS_DEADLINE_SECS",
        "DISPATCH_DEADLINE_SECS",
        "INDEX_MAX_AGE_SECS",
        "LAUNCH_TREE_POLL_SECS",
        "LAUNCH_TREE_WAIT_SECS",
        "MAX_WALKS_PER_THREAD",
        "POSTED_NOTE",
        "STATUS_DEADLINE_SECS",
        "LinuxBackend",
        "exe_is_trusted",
        "failure_text",
        "trusted_program_file",
    }
)


def _source(module: str) -> str:
    path = importlib.import_module(module).__file__
    assert path is not None
    return Path(path).read_text(encoding="utf-8")


def _family_sources() -> dict[str, str]:
    return {module: _source(module) for module in (_FACADE, *ld._OWNERS)}


def _member_functions(tree: ast.Module) -> set[str]:
    """The module-level functions of an owner that take ``self``: the class's members."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.args.args
        and node.args.args[0].arg == "self"
    }


def _class_body_functions(tree: ast.Module) -> set[str]:
    """The members ``LinuxBackend``'s own body defines with ``def``, not by binding."""
    [cls] = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "LinuxBackend"]
    return {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def second_definitions(sources: Mapping[str, str], facade: str) -> list[str]:
    """Each name the family defines in more than one place, with the places.

    A module name counts where a module defines it (:func:`_facade_mirror._defined_names`),
    and a class member where the facade's class body defines it or an owner defines it as
    a function taking ``self``. Binding a member by name is not a definition.
    """
    places: dict[str, list[str]] = {}
    for module, text in sources.items():
        tree = ast.parse(text)
        members = _class_body_functions(tree) if module == facade else _member_functions(tree)
        module_names = _facade_mirror._defined_names(tree) - (
            set() if module == facade else members
        )
        for name in module_names:
            places.setdefault(name, []).append(module)
        for name in members:
            places.setdefault(f"LinuxBackend.{name}", []).append(module)
    return sorted(
        f"{name}: {holders}"
        for name, holders in places.items()
        if len(holders) > 1 and name not in _SHARED_DEFINITIONS
    )


def test_the_owners_are_every_sibling_module_in_layer_order() -> None:
    assert ld._OWNERS == (_TEXTS, _APPS, _KEYS, _POINTER, _ELEMENTS)
    siblings = {
        f"kiro_crew.computer_use.{path.stem}" for path in _PACKAGE.glob("linux_driver_*.py")
    }
    assert siblings == set(ld._OWNERS)
    assert ld._MEMBER_OWNERS == frozenset(_MOVED_MEMBERS)


def test_an_owner_imports_only_owners_before_it_and_never_its_facade() -> None:
    family = {_FACADE, *ld._OWNERS}
    for position, owner in enumerate(ld._OWNERS):
        tree = ast.parse(_source(owner))
        typing_only = {
            id(sub)
            for node in tree.body
            if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING"
            for sub in ast.walk(node)
        }
        imported = {
            name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom)) and id(node) not in typing_only
            for name in owner_import_scan.imported_modules(node, owner)
            if name in family
        }
        assert imported <= set(ld._OWNERS[:position]), owner


def test_every_name_an_owner_defines_is_served_as_that_owners_object() -> None:
    for owner in ld._OWNERS:
        module = importlib.import_module(owner)
        tree = ast.parse(_source(owner))
        names = _facade_mirror._defined_names(tree) - _member_functions(tree)
        assert names, owner
        assert [n for n in sorted(names) if getattr(ld, n) is not vars(module)[n]] == [], owner


def test_each_moved_member_is_bound_on_the_class_as_its_owners_function() -> None:
    for owner, members in _MOVED_MEMBERS.items():
        module = importlib.import_module(owner)
        assert _member_functions(ast.parse(_source(owner))) == members, owner
        for name in sorted(members):
            bound = vars(LinuxBackend)[name]
            assert bound is vars(module)[name], name
            assert bound.__qualname__ == f"LinuxBackend.{name}"
            # A moved member was never a module name, so the facade does not serve one.
            assert not hasattr(ld, name), name


def test_no_name_is_defined_twice_in_the_family() -> None:
    assert second_definitions(_family_sources(), _FACADE) == []


@pytest.mark.parametrize(
    "owner,planted,reported",
    [
        (_POINTER, "\n\ndef _label(app):\n    return ''\n", "_label"),
        (_ELEMENTS, "\n\ndef click(self, app, rec, req):\n    return None\n", "LinuxBackend.click"),
        (
            _FACADE,
            "\n\nLAUNCH_TREE_POLL_SECS = 0.2\n",
            "LAUNCH_TREE_POLL_SECS",
        ),
    ],
)
def test_a_planted_second_definition_is_reported(owner: str, planted: str, reported: str) -> None:
    sources = _family_sources()
    sources[owner] += planted
    assert [line.split(":")[0] for line in second_definitions(sources, _FACADE)] == [reported]


def test_a_member_defined_again_in_the_class_body_is_reported() -> None:
    sources = _family_sources()
    anchor = "    perform_action = _ld_elements.perform_action\n"
    assert anchor in sources[_FACADE]
    sources[_FACADE] = sources[_FACADE].replace(
        anchor,
        anchor + "\n    def scroll(self, app, rec, direction, pages):\n        return None\n",
    )
    assert second_definitions(sources, _FACADE) == [f"LinuxBackend.scroll: {[_FACADE, _ELEMENTS]}"]


def test_a_patch_through_the_facade_reaches_every_owner_that_reads_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = vars(ld)[_facade_mirror.INDEX_ATTRIBUTE]
    holders = index.holders["_label"]
    assert set(holders) == {_TEXTS, _APPS, _KEYS, _POINTER, _ELEMENTS}

    def fake(app: object) -> str:
        return "patched"

    monkeypatch.setattr(ld, "_label", fake)
    assert [o for o in holders if vars(importlib.import_module(o))["_label"] is not fake] == []
    assert ld._label is fake


def test_all_is_the_list_it_was_before_the_split() -> None:
    assert len(ld.__all__) == len(set(ld.__all__))
    assert set(ld.__all__) == _BASE_ALL
    assert [name for name in ld.__all__ if not hasattr(ld, name)] == []


def test_the_family_logs_under_the_facade_name() -> None:
    loggers = {
        module: vars(importlib.import_module(module))["logger"]
        for module in (_FACADE, *ld._OWNERS)
        if "logger" in vars(importlib.import_module(module))
    }
    assert set(loggers) == {_FACADE, _TEXTS, _APPS}
    assert {log.name for log in loggers.values()} == {_FACADE}
    assert all(log is logging.getLogger(_FACADE) for log in loggers.values())


def test_only_the_family_imports_an_owner() -> None:
    """A module outside the family that imported an owner would hold bindings the
    facade's mirror never indexes, so a patch through the facade would miss it."""
    owners = frozenset(ld._OWNERS)
    family = {
        f"{name.removeprefix('kiro_crew.').replace('.', '/')}.py" for name in (_FACADE, *owners)
    }
    sources = source_corpus.iter_candidate_sources(
        require_any=tuple(name.rpartition(".")[2] for name in owners)
    )
    importers = owner_import_scan.owner_importers(
        sources, source_corpus.src_root(), lambda name: name in owners
    )
    # The facade importing its owners proves the scan reads real imports.
    assert "computer_use/linux_driver.py" in importers
    assert importers - family == set()


_APP = AppRef(name="calculator", pid=3101, bundle_id="gnome-calculator", window_id=0x00600002)
_REC = ElementRec(index=1, role="push button")
#: The ``ComputerUseBackend`` members that answer with something other than a result.
_NOT_VERBS = frozenset({"platform_id", "status", "probe_permissions", "close"})
#: Verbs the seam gives a refusing default, which this driver overrides.
_DEFAULTED_VERBS = frozenset({"list_windows"})
#: Each verb, called with arguments its own checks accept, so it reaches its session or bus.
_VERB_CALLS: dict[str, Callable[[LinuxBackend], DriverResult]] = {
    "list_apps": lambda b: b.list_apps(),
    "resolve_app": lambda b: b.resolve_app("calculator"),
    "list_windows": lambda b: b.list_windows(_APP),
    "launch_app": lambda b: b.launch_app("gnome-calculator"),
    "snapshot": lambda b: b.snapshot(_APP, SnapshotRequest(want_image=False)),
    "click": lambda b: b.click(_APP, _REC, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)),
    "drag": lambda b: b.drag(_APP, DragRequest(start=(110.0, 60.0), end=(150.0, 90.0))),
    "type_text": lambda b: b.type_text(_APP, _REC, "abc"),
    "press_key": lambda b: b.press_key(_APP, _REC, "return"),
    "set_value": lambda b: b.set_value(_APP, _REC, "7"),
    "scroll": lambda b: b.scroll(_APP, _REC, SCROLL_DOWN, 1.0),
    "perform_action": lambda b: b.perform_action(_APP, _REC, "press"),
}


def test_the_verb_table_names_every_verb_of_the_seam() -> None:
    abstract = set(ComputerUseBackend.__abstractmethods__) - _NOT_VERBS
    assert set(_VERB_CALLS) == abstract | _DEFAULTED_VERBS
    assert all(LinuxBackend.__dict__.get(verb) is not None for verb in _DEFAULTED_VERBS)


@pytest.mark.parametrize("verb", sorted(_VERB_CALLS))
def test_every_verb_answers_a_plumbing_fault_with_a_result(verb: str) -> None:
    """The verbs run in four owners now; each must still run inside the shared guard."""
    opened: list[str] = []

    def no_session(*args: Any, **kwargs: Any) -> Any:
        opened.append("x11")
        raise RuntimeError("x11-fault")

    def no_bus(*args: Any, **kwargs: Any) -> Any:
        opened.append("atspi")
        raise RuntimeError("bus-fault")

    def no_sleep(secs: float) -> None:
        raise AssertionError("a faulted call must not wait")

    backend = LinuxBackend(
        env={"DISPLAY": ":97"},
        clock=lambda: 1000.0,
        sleep=no_sleep,
        open_session=no_session,
        open_atspi=no_bus,
    )
    result = _VERB_CALLS[verb](backend)
    assert opened, verb
    assert result == DriverResult(ok=False, text=f"{verb} failed unexpectedly (RuntimeError)")
