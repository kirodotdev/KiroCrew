"""``computer_use.tools`` stays the import path and patch surface of the names it split out.

The argument vocabulary (the ``ARG_*`` wire names) and the readers that turn a validated
payload into values and pointer requests (``_opt_int``, ``_opt_bool``, ``_opt_point``,
``_build_click_request``, ``_build_drag_request``) live in ``tools_args``; the response
shaping (``_shape_desktop_sentence``, ``_render_apps``, ``_render_snapshot`` and the element
payload helpers) lives in ``tools_shape``; which of an app's windows a call may list, pin to
or count lives in ``tools_windows``. ``tools`` is a :mod:`kiro_crew._facade_mirror` facade
over the three. What these tests pin:

* ``__all__`` is the list the module had;
* every name the moved code defined resolves on the facade as the owner's object, and so
  does every name it imported for that code alone;
* a patch through the facade reaches the moved code and the facade's own code alike, and
  a patch of a name only the facade binds stays on the facade;
* no module outside the family imports the owner, since a patch through the facade would
  miss that module's bindings.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Mapping

import owner_import_scan
import pytest
import source_corpus

from kiro_crew.computer_use import tools, tools_args, tools_shape, tools_windows
from kiro_crew.computer_use.types import ClickRequest, DragRequest

#: Every top-level name the moved code defined, as it stood in ``tools`` before the split.
_MOVED = frozenset(
    {
        "ARG_ACTION",
        "ARG_APP",
        "ARG_CLICK_COUNT",
        "ARG_CLICK_METHOD",
        "ARG_DIRECTION",
        "ARG_DRAG_PATH",
        "ARG_DRAG_STEPS",
        "ARG_ELEMENT_INDEX",
        "ARG_FROM_X",
        "ARG_FROM_Y",
        "ARG_KEY",
        "ARG_MAX_TREE_DEPTH",
        "ARG_MAX_TREE_NODES",
        "ARG_MOUSE_BUTTON",
        "ARG_PAGES",
        "ARG_SCREENSHOT",
        "ARG_TEXT",
        "ARG_TEXT_LIMIT",
        "ARG_TO_X",
        "ARG_TO_Y",
        "ARG_VALUE",
        "ARG_X",
        "ARG_Y",
        "_build_click_request",
        "_build_drag_request",
        "_opt_bool",
        "_opt_int",
        "_opt_point",
    }
)
#: Names the argument owner defines that ``tools`` never held.
_ADDED_ARGS = frozenset({"ARG_WINDOW_ID"})
#: Names ``tools`` imported only for the moved code; the facade still answers them.
_IMPORTED_FOR_MOVED_CODE = frozenset(
    {
        "CLICK_METHOD_ACCESSIBILITY",
        "CLICK_METHOD_APP_POST",
        "CLICK_METHOD_AUTO",
        "CLICK_METHODS",
        "DEFAULT_CLICK_COUNT",
        "DEFAULT_CLICK_METHOD",
        "DEFAULT_DRAG_PATH",
        "DEFAULT_DRAG_STEPS",
        "DEFAULT_MOUSE_BUTTON",
        "DRAG_PATHS",
        "ERR_UNKNOWN_CLICK_METHOD",
        "ERR_UNKNOWN_DRAG_PATH",
    }
)

#: Every top-level name the response shaping defined, as it stood in ``tools``.
_MOVED_SHAPE = frozenset(
    {
        "_QUOTED_RUN_RE",
        "_element_from_payload",
        "_element_payload",
        "_frame_from_payload",
        "_render_apps",
        "_render_snapshot",
        "_shape_desktop_sentence",
        "_strip_desktop_detail",
        "_with_notes",
    }
)
#: Names the shaping owner defines that ``tools`` never held: the window list's shaping.
_ADDED_SHAPE = frozenset({"_PAYLOAD_WINDOWS", "_render_windows", "_shape_windows"})
#: Names the window owner defines: which of an app's windows a call may list, pin to or
#: count. ``_permitted_windows`` stood in ``tools``; the other two never did.
_WINDOWS = frozenset({"_multi_window_note", "_permitted_windows", "_pinned_target", "logger"})
#: Names ``tools`` imported only for the shaping code; the facade still answers them.
_IMPORTED_FOR_SHAPE = frozenset(
    {
        "GOVERNED_VALUE_PLACEHOLDER",
        "OBS_ELEMENT_VALUES",
        "OBS_SUPPRESSED_BY_POLICY",
        "OBS_SUPPRESSED_KEY",
        "Snapshot",
    }
)


def test_all_is_the_list_it_was_before_the_split() -> None:
    assert tools.__all__ == ["dispatch", "dispatch_tool", "refuse_while_stopping"]


@pytest.mark.parametrize("name", sorted(_MOVED | _ADDED_ARGS | _IMPORTED_FOR_MOVED_CODE))
def test_every_moved_name_resolves_on_the_facade_as_the_owners_object(name: str) -> None:
    assert getattr(tools, name) is getattr(tools_args, name)


@pytest.mark.parametrize("name", sorted(_MOVED_SHAPE | _ADDED_SHAPE | _IMPORTED_FOR_SHAPE))
def test_every_shaping_name_resolves_on_the_facade_as_the_owners_object(name: str) -> None:
    assert getattr(tools, name) is getattr(tools_shape, name)


@pytest.mark.parametrize("name", sorted(_WINDOWS - {"logger"}))
def test_every_window_name_resolves_on_the_facade_as_the_owners_object(name: str) -> None:
    assert getattr(tools, name) is getattr(tools_windows, name)


def _defined(path: Path) -> set[str]:
    """Top-level names a module defines (def, class, assignment)."""
    found: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found |= {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return found


def test_the_owner_defines_exactly_the_moved_names() -> None:
    assert _defined(Path(tools_args.__file__)) == _MOVED | _ADDED_ARGS
    assert _defined(Path(tools_shape.__file__)) == _MOVED_SHAPE | _ADDED_SHAPE
    assert _defined(Path(tools_windows.__file__)) == _WINDOWS


def test_the_facade_defines_none_of_them_again() -> None:
    """A second definition would be a second object, which the mirror refuses to serve."""
    moved = _MOVED | _ADDED_ARGS | _MOVED_SHAPE | _ADDED_SHAPE | (_WINDOWS - {"logger"})
    assert _defined(Path(tools.__file__)) & moved == set()


def test_a_patch_through_the_facade_reaches_the_shaping_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_render_snapshot`` reads ``_element_payload`` in the owner; the patch lands there."""
    seen: list[int] = []

    def counting(elem: Any) -> dict[str, Any]:
        seen.append(elem.index)
        return {"index": elem.index, "role": elem.role}

    monkeypatch.setattr(tools, "_element_payload", counting)
    assert tools_shape._element_payload is counting
    from kiro_crew.computer_use.types import AppRef, ElementRec, Snapshot, SnapshotRequest

    snap = Snapshot(
        app=AppRef(name="Files", pid=1, bundle_id="com.example.files", window_id=2),
        window_title="Docs",
        elements=(ElementRec(index=4, role="AXButton", title="Save"),),
    )
    tools._render_snapshot(snap, SnapshotRequest(), session_key="dashboard:main", agent="", app="")
    assert seen == [4]


def test_a_patch_through_the_facade_reaches_the_moved_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_build_click_request`` reads ``_opt_int`` in the owner; the patch lands there."""

    def two(args: Mapping[str, Any], name: str) -> "int | None":
        return 2 if name == tools.ARG_CLICK_COUNT else None

    monkeypatch.setattr(tools, "_opt_int", two)
    assert tools_args._opt_int is two
    request = tools._build_click_request({tools.ARG_X: 1, tools.ARG_Y: 2})
    assert isinstance(request, ClickRequest)
    assert request.count == 2


def test_a_patch_through_the_facade_reaches_the_facades_own_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_dispatch`` calls ``_build_drag_request`` from the facade's own namespace."""
    sentinel = DragRequest(start=(0.0, 0.0), end=(1.0, 1.0))
    monkeypatch.setattr(tools, "_build_drag_request", lambda clean: sentinel)
    assert vars(tools)["_build_drag_request"]({}) is sentinel
    assert tools_args._build_drag_request({}) is sentinel


def test_a_name_only_the_facade_binds_is_patched_on_the_facade_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tools, "POST_ACTION_SETTLE_SECS", 0)
    assert tools.POST_ACTION_SETTLE_SECS == 0
    assert "POST_ACTION_SETTLE_SECS" not in vars(tools_args)


def test_only_the_family_imports_the_owner() -> None:
    """A module outside the family that imported the owner would hold bindings the
    facade's mirror never indexes, so a patch through the facade would miss it."""
    owners = frozenset(tools._OWNERS)
    family = {
        f"{name.removeprefix('kiro_crew.').replace('.', '/')}.py"
        for name in (tools.__name__, *owners)
    }
    sources = source_corpus.iter_candidate_sources(
        require_any=tuple(name.rpartition(".")[2] for name in owners)
    )
    importers = owner_import_scan.owner_importers(
        sources, source_corpus.src_root(), lambda name: name in owners
    )
    # The facade importing its owner proves the scan reads real imports.
    assert "computer_use/tools.py" in importers
    assert importers - family == set()
