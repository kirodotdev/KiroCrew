"""A window whose tree was cut is checked for a password field to its end, then captured.

A cut tree does not say that the window holds no password field, so
``service._checked_whole`` walks on to the end by itself. What these tests pin:

* a window with much in it gives its picture in the one call, on every way a tree is cut,
  and the tree stays the one that was asked for;
* a password field past the cut, below the depth or as one of a thousand children keeps
  the picture back, and so does a walk that did not reach the end in time;
* nothing more is walked when the tree was not cut, holds a password field already, or no
  picture was asked for;
* each native walk made for the check alone reads every child and counts no list row that
  is out of view.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable
from test_computer_use_ffi import _Fakes
from test_computer_use_windows_lookup_stop import _APP as _WIN_APP
from test_computer_use_windows_lookup_stop import (  # noqa: F401 -- requested by name
    _FakeCom,
    _Node,
    _window,
    com_fixture,
)

from kiro_crew.computer_use import snapshot_macos, snapshot_windows
from kiro_crew.computer_use.types import (
    CHECK_MAX_NODES,
    ERROR_PREFIX,
    SECURE_SUBROLE,
    SECURE_WINDOW_NOTE,
    TOOL_GET_STATE,
    UNCHECKED_WINDOW_NOTE,
    AppRef,
    DriverResult,
    SnapshotRequest,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend, FakeNode

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_CHECK = SnapshotRequest(
    max_nodes=CHECK_MAX_NODES, max_depth=1_000, want_image=True, check_only=True
)
_NEW = FakeNode(role="AXButton", title="new", actions=("AXPress",))
_TEXT = FakeNode(role="AXStaticText", value="new")
_SECURE = FakeNode(role="AXTextField", subrole=SECURE_SUBROLE, title="Password", value="hunter")


def _crowded(*last: FakeNode, count: int = 40) -> FakeNode:
    rows = tuple(FakeNode(role="AXButton", title=f"b{n}") for n in range(count))
    return FakeNode(role="AXWindow", title="Documents", children=(*rows, *last))


@pytest.fixture(name="files")
def files_fixture(keystone: Path, fake_backend: FakeComputerUseBackend) -> FakeComputerUseBackend:
    _enable(keystone)
    return fake_backend


def _state(**args: Any) -> str:
    return _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, screenshot=True, **args)


def _walks(fake: FakeComputerUseBackend) -> "list[tuple[int, bool]]":
    return [(kw["max_nodes"], kw["want_image"]) for name, kw in fake.calls if name == "snapshot"]


@pytest.mark.parametrize(
    "budget", [{"max_tree_nodes": 5}, {"max_tree_depth": 1}], ids=["nodes", "depth"]
)
def test_a_window_with_much_in_it_gives_its_picture(
    files: FakeComputerUseBackend, budget: "dict[str, int]"
) -> None:
    deep = FakeNode(role="AXGroup", title="g", children=(FakeNode(role="AXButton", title="in"),))
    files.stage_tree(FAKE_FILES_APP.key, _crowded(deep))
    out = _state(**budget)
    assert not out.startswith(ERROR_PREFIX), out
    assert "Screenshot: " in out and UNCHECKED_WINDOW_NOTE not in out
    assert "b30" not in out if "max_tree_nodes" in budget else '"in"' not in out
    # The tree, the walk to the end with the picture, and whether the tree is the same still.
    assert [image for _nodes, image in _walks(files)] == [True, True, False]


@pytest.mark.parametrize("new", ["a control", "a password field", "no window", "a text"])
def test_a_window_that_was_drawn_anew_meanwhile_gives_no_picture(
    files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch, new: str
) -> None:
    """The picture could show one control where the tree has another."""
    files.stage_tree(FAKE_FILES_APP.key, _crowded())
    walk, checked = files.snapshot, []

    def redrawn(app: AppRef, req: SnapshotRequest) -> DriverResult:
        if checked and new == "no window":
            return DriverResult(ok=False, text="gone")
        result = walk(app, req)
        if req.check_only:
            checked.append(req)
            first = {"a password field": _SECURE, "a text": _TEXT}.get(new, _NEW)
            tree = replace(_crowded(), children=(first, *_crowded().children))
            files.stage_tree(FAKE_FILES_APP.key, tree)
        return result

    monkeypatch.setattr(files, "snapshot", redrawn)
    out = _state(max_tree_nodes=5)
    assert not out.startswith(ERROR_PREFIX) and len(checked) == 1
    assert "Screenshot: " not in out, out
    assert (SECURE_WINDOW_NOTE in out) is (new == "a password field")
    assert ('"new"' in out) is (new in ("a control", "a text")), "the tree is the last one read"


@pytest.mark.parametrize("deep", [False, True], ids=["past-the-nodes", "below-the-depth"])
def test_a_password_field_the_tree_does_not_reach_keeps_the_picture_back(
    files: FakeComputerUseBackend, deep: bool
) -> None:
    field = FakeNode(role="AXGroup", title="g", children=(_SECURE,)) if deep else _SECURE
    files.stage_tree(FAKE_FILES_APP.key, _crowded(field))
    out = _state(**({"max_tree_depth": 1} if deep else {"max_tree_nodes": 5}))
    assert SECURE_WINDOW_NOTE in out
    assert "Screenshot: " not in out and "hunter" not in out


@pytest.mark.parametrize("how", ["cut-again", "no-answer"])
def test_a_window_whose_end_was_not_reached_gives_none(
    files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    files.stage_tree(FAKE_FILES_APP.key, _crowded())
    walk = files.snapshot

    def slow(app: AppRef, req: SnapshotRequest) -> DriverResult:
        result = walk(app, req)
        if not req.check_only:
            return result
        if how == "no-answer":
            return DriverResult(ok=False, text="not responding")
        assert result.snapshot is not None
        cut = replace(result.snapshot, truncated=True, image_jpeg=b"left in by mistake")
        return replace(result, snapshot=cut)

    monkeypatch.setattr(files, "snapshot", slow)
    out = _state(max_tree_nodes=5)
    assert UNCHECKED_WINDOW_NOTE in out
    assert "Screenshot: " not in out and "max_tree_nodes / max_tree_depth" not in out


def test_nothing_more_is_walked_without_a_need(files: FakeComputerUseBackend) -> None:
    files.stage_tree(FAKE_FILES_APP.key, _crowded())
    _state()
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, screenshot=False, max_tree_nodes=5)
    files.stage_tree(FAKE_FILES_APP.key, _crowded(count=2))
    files.stage_tree(
        FAKE_FILES_APP.key, FakeNode(role="AXWindow", children=(_SECURE, *_crowded().children))
    )
    _state(max_tree_nodes=5)
    assert len(_walks(files)) == 3


# ── the native walks ──


def _mac_buttons(count: int) -> "list[dict]":
    return [{"role": "AXButton", "title": f"b{n}"} for n in range(count)]


def test_the_mac_check_reads_every_child_and_records_none(fakes: _Fakes) -> None:
    count = snapshot_macos.MAX_CHILDREN_PER_NODE + 40
    _stage_window(fakes, children=_mac_buttons(count))
    assert snapshot_macos.build_snapshot(_APP, _req()).truncated is True
    snap = snapshot_macos.build_snapshot(_APP, _CHECK)
    assert (snap.elements, snap.truncated, snap.has_secure) == ((), False, False)


def test_the_mac_check_finds_a_field_past_the_children_cap(fakes: _Fakes) -> None:
    count = snapshot_macos.MAX_CHILDREN_PER_NODE + 40
    field = {"role": "AXTextField", "subrole": SECURE_SUBROLE}
    _stage_window(fakes, children=[*_mac_buttons(count), field])
    assert snapshot_macos.build_snapshot(_APP, _CHECK).has_secure is True


def test_the_mac_check_that_met_its_own_bound_is_not_whole(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshot_macos, "CHECK_MAX_NODES", 20)
    _stage_window(fakes, children=_mac_buttons(40))
    assert snapshot_macos.build_snapshot(_APP, _CHECK).truncated is True


def test_the_mac_check_whose_last_read_got_no_answer_is_not_whole(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stack is empty then, so nothing else says that a subtree was not read."""
    _stage_window(fakes, children=_mac_buttons(30))
    window = snapshot_macos.macos_ffi
    asked = iter([False] * 31)
    monkeypatch.setattr(window, "ax_read_timed_out", lambda: next(asked, True))
    with window.ax_read_scope(), window.ax_application(_APP.pid) as app_elem:
        root, _err = snapshot_macos._frontmost_window(app_elem)
        asked = iter([False] * 31)
        _, stats, _ = snapshot_macos._walk(root, _CHECK)
    assert stats.truncated is True


def test_the_windows_check_reads_every_child(com: _FakeCom, monkeypatch) -> None:
    count = snapshot_windows.MAX_CHILDREN_PER_NODE + 40
    root = _Node("Window", "root", children=[_Node("Button", f"b{n}") for n in range(count)])
    _window(com, root, monkeypatch)
    assert snapshot_windows.build_snapshot(_WIN_APP, SnapshotRequest()).truncated is True
    snap = snapshot_windows.build_snapshot(_WIN_APP, _CHECK)
    assert (snap.elements, snap.truncated, snap.has_secure) == ((), False, False)
    root.children.append(_Node("Edit", "PIN", secure=True))
    assert snapshot_windows.build_snapshot(_WIN_APP, _CHECK).has_secure is True
    assert com.leaked() == []
