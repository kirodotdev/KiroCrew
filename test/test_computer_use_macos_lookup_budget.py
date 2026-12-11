"""A macOS element lookup numbers the tree at the budget the model's snapshot used.

The macOS walk is depth-first and records nothing below ``max_depth``. The same tree
numbered at a deeper budget gains a record for every deep node, and every index after
them shifts. A lookup at the schema ceiling then names a different node from the one
the model was shown. Two identical "Delete" buttons pass the driver's role, subrole
and title check, and the drift check walks at the model's budget, where the numbering
still matches, so nothing refuses and the neighbour is pressed.

These tests stage a branch one level deeper than the default depth, ahead of ten
identical "Delete" buttons, and drive the real macOS driver on the fake frameworks:

* through the dispatch chokepoint, every element tool acts on the twin the model was
  shown at the default budget;
* the driver alone, given no budget, keeps the ceiling and presses the neighbour,
  which proves the fixture reaches past the depth;
* every backend accepts the keyword the service passes.

The ``fakes`` fixture and the staging helpers live in
``computer_use_snapshot_macos_helpers.py``.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable

# The fake-framework harness is shared with ``test_computer_use_ffi`` and imported by
# module name, because ``test/`` is not a package (see the helpers module).
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import macos_driver
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import snapshot_macos
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.backend import ComputerUseBackend, UnsupportedBackend
from kiro_crew.computer_use.driver_runtime.backend import CuaBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    DEFAULT_MAX_TREE_DEPTH,
    DEFAULT_MAX_TREE_NODES,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    ClickRequest,
    DriverResult,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

# This file installs the fake frameworks, which replace ctypes.CDLL and find_library,
# so the shared macOS handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: One level past the model's default depth: the deepest group gets no record at the
#: default budget and one record at the ceiling, which is the whole shift.
_BRANCH_DEPTH = DEFAULT_MAX_TREE_DEPTH + 1
_TWIN_COUNT = 10
#: The 7th "Delete", the one the model is shown and addresses.
_SHOWN = 6

#: The AX calls that act on an element, as opposed to reading it.
_ACTING_CALLS = ("AXUIElementPerformAction", "AXUIElementSetAttributeValue")

#: Every element tool and its own required arguments.
_ELEMENT_TOOLS = {
    TOOL_CLICK: {},
    TOOL_TYPE_TEXT: {"text": "x"},
    TOOL_PRESS_KEY: {"key": "a"},
    TOOL_SET_VALUE: {"value": "x"},
    TOOL_SCROLL: {"direction": "down"},
    TOOL_PERFORM_ACTION: {"action": "AXPress"},
}

#: Every backend verb that resolves an ``ElementRec`` back to a live element.
_INDEX_VERBS = ("click", "type_text", "press_key", "set_value", "scroll", "perform_action")


def _branch() -> dict:
    """A chain of labelled groups whose last one sits at depth :data:`_BRANCH_DEPTH`.

    Labelled so no group is elided: an elided group hands its child its own depth,
    and the chain would never get deep enough to matter.
    """
    spec: dict = {"role": "AXGroup", "title": f"Level {_BRANCH_DEPTH}"}
    for level in range(_BRANCH_DEPTH - 1, 0, -1):
        spec = {"role": "AXGroup", "title": f"Level {level}", "children": [spec]}
    return spec


def _stage_twins(fakes: _Fakes) -> list[int]:
    """Stage the branch, then the twins, and return the twins' handles in order."""
    twins = [fakes.new_element() for _ in range(_TWIN_COUNT)]
    buttons = [
        {"handle": handle, "role": "AXButton", "title": "Delete", "actions": ["AXPress"]}
        for handle in twins
    ]
    _stage_window(fakes, children=[_branch(), *buttons])
    return twins


def _acted_on(fakes: _Fakes) -> list[int]:
    """The staged elements an AX write or action reached, in call order."""
    return [args[0] for name, args in fakes.ax.calls if name in _ACTING_CALLS]


def _twin_numbers(twins: list[int], acted: list[int]) -> list[int]:
    """The 1-based twin each acted handle is, for a readable failure."""
    return [twins.index(handle) + 1 for handle in acted if handle in twins]


class _FixtureMac(macos_driver.MacOSBackend):
    """The real macOS driver, resolving every query to the staged fixture app.

    App resolution reads the window server and running processes, which the fake
    frameworks do not model; everything an element tool does after it is the
    production path.
    """

    def resolve_app(self, query: str) -> DriverResult:
        return DriverResult(ok=True, app=_APP)


@pytest.fixture(name="mac")
def mac_fixture(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Fakes]:
    """Register :class:`_FixtureMac` behind the dispatcher with clean singletons."""
    instance = _FixtureMac()
    cu_backend.register_computer_use_backend(lambda: instance)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    # The post-action repaint wait is a real sleep and the fakes repaint nothing.
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    yield fakes
    cu_backend.register_computer_use_backend(None)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


class TestAnElementToolActsOnTheTwinTheModelWasShown:
    @pytest.mark.parametrize("tool", sorted(_ELEMENT_TOOLS))
    def test_at_the_default_budget(self, tool: str, keystone: Path, mac: _Fakes):
        _enable(keystone)
        twins = _stage_twins(mac)
        shown = _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
        assert not shown.startswith(ERROR_PREFIX), shown
        cached = cu_index.get_shared_index().get(_APP.window_key, session_key=_SESSION)
        assert cached is not None and cached.depth_truncated, "the branch is not too deep"
        deletes = [rec for rec in cached.elements if rec.title == "Delete"]
        assert len(deletes) == _TWIN_COUNT
        mac.ax.calls.clear()

        result = _dispatch(
            tool, app=_APP.name, element_index=deletes[_SHOWN].index, **_ELEMENT_TOOLS[tool]
        )

        assert not result.startswith(ERROR_PREFIX), result
        acted = _acted_on(mac)
        assert acted, f"{tool} reached no element"
        assert set(acted) == {twins[_SHOWN]}, (
            f"{tool} acted on twin {_twin_numbers(twins, acted)}, but the model was "
            f"shown twin {_SHOWN + 1} at index {deletes[_SHOWN].index}"
        )


def test_with_no_budget_the_lookup_keeps_the_ceiling_and_presses_the_neighbour(
    fakes: _Fakes,
):
    """The hazard the budget removes, and proof the fixture reaches it.

    At the ceiling the deepest group gets a record, so every later index moves by one
    and the shown index names the twin before it. If the fixture stopped reaching
    past the depth, this test would go red rather than leave the one above passing
    for the wrong reason.
    """
    twins = _stage_twins(fakes)
    snap = snapshot_macos.build_snapshot(
        _APP, _req(max_nodes=DEFAULT_MAX_TREE_NODES, max_depth=DEFAULT_MAX_TREE_DEPTH)
    )
    rec: ElementRec = [r for r in snap.elements if r.title == "Delete"][_SHOWN]
    fakes.ax.calls.clear()

    result = macos_driver.MacOSBackend().click(
        _APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
    )

    assert result.ok is True, result.text
    assert _acted_on(fakes) == [twins[_SHOWN - 1]]


_BACKENDS: tuple[type[ComputerUseBackend], ...] = (
    UnsupportedBackend,
    LinuxBackend,
    macos_driver.MacOSBackend,
    WindowsBackend,
    CuaBackend,
    FakeComputerUseBackend,
)


@pytest.mark.parametrize("verb", _INDEX_VERBS)
@pytest.mark.parametrize("backend", _BACKENDS, ids=lambda cls: cls.__name__)
def test_every_backend_accepts_the_budget_keyword(backend: type, verb: str):
    """The service passes ``budget=`` to every backend, so each must take it."""
    parameter = inspect.signature(getattr(backend, verb)).parameters.get("budget")
    assert parameter is not None, f"{backend.__name__}.{verb} takes no budget"
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None
