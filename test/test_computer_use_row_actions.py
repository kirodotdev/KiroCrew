"""A row leaves out AXShowMenu, AXScrollToVisible and a 0x0 frame; the record keeps them.

A web page in Chromium or WebKit advertises AXShowMenu and AXScrollToVisible on nearly
every node, so listing them repeated the same 31 characters on most rows of a page. The
row leaves both names out. The record behind the row keeps its whole action list, so
``computer_perform_action`` still takes either name, the click ladders still read it,
and an element without the action still refuses. A frame that prints as ``0x0`` has no
point to click and is not printed. What these tests pin:

* a row lists every other action in its order, verbatim, and prints no empty brackets;
* the cached record keeps both names, and ``computer_perform_action`` runs them;
* an element that does not advertise the action still refuses it;
* a ``0x0`` frame is left out, and a frame with one side of a pixel or more is printed.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    AX_SHOW_MENU_ACTION,
    DEFAULT_TEXT_LIMIT,
    ERROR_PREFIX,
    TOOL_GET_STATE,
    TOOL_PERFORM_ACTION,
    ElementRec,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FakeComputerUseBackend,
    FakeNode,
)

_SCROLL = "AXScrollToVisible"
_FRAME = (10.0, 20.0, 30.0, 40.0)


def _row(**fields: object) -> str:
    rec = ElementRec(index=3, role="AXLink", title="Docs", depth=1, **fields)  # type: ignore[arg-type]
    snap = Snapshot(app=FAKE_FILES_APP, elements=(rec,), captured_at=time.monotonic())
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    return next(line for line in text.splitlines() if line.strip().startswith("3 "))


class TestTheRow:
    def test_the_two_names_are_left_out_and_the_rest_kept_in_order(self):
        row = _row(actions=(AX_SHOW_MENU_ACTION, AX_PRESS_ACTION, _SCROLL, "AXIncrement"))
        assert row == '  3 link "Docs" [AXPress, AXIncrement]'

    def test_a_row_with_only_the_two_names_prints_no_brackets(self):
        assert _row(actions=(_SCROLL, AX_SHOW_MENU_ACTION)) == '  3 link "Docs"'

    def test_names_from_other_platforms_are_listed_as_they_are(self):
        row = _row(actions=("press", "expand", "ShowMenu", "axshowmenu"))
        assert row.endswith("[press, expand, ShowMenu, axshowmenu]")

    def test_a_0x0_frame_is_left_out(self):
        assert _row(frame=(12.0, 40.0, 0.0, 0.0)) == '  3 link "Docs"'
        assert _row(frame=(12.0, 40.0, 0.4, 0.4)) == '  3 link "Docs"'

    @pytest.mark.parametrize("size", [(1.0, 0.0), (0.0, 1.0), (0.6, 0.0), (30.0, 40.0)])
    def test_a_frame_with_a_side_is_printed(self, size: tuple[float, float]):
        width, height = size
        row = _row(frame=(12.0, 40.0, width, height))
        assert row.endswith(f"@ x=12,y=40 {round(width)}x{round(height)}")


def _window() -> FakeNode:
    return FakeNode(
        role="AXWindow",
        title="Documents",
        children=(
            FakeNode(
                role="AXLink",
                title="Docs",
                actions=(AX_PRESS_ACTION, AX_SHOW_MENU_ACTION, _SCROLL),
                frame=_FRAME,
            ),
            FakeNode(role="AXButton", title="Plain", actions=(AX_PRESS_ACTION,)),
        ),
    )


@pytest.fixture(name="files")
def files_fixture(keystone: Path, fake_backend: FakeComputerUseBackend) -> FakeComputerUseBackend:
    _enable(keystone)
    fake_backend.stage_tree(FAKE_FILES_APP.key, _window())
    return fake_backend


def _record(title: str) -> ElementRec:
    snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key="dashboard:main")
    assert snap is not None, "no snapshot is cached"
    return next(rec for rec in snap.elements if rec.title == title)


class TestTheRecord:
    def test_the_record_keeps_both_names_the_row_leaves_out(self, files):
        shown = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
        link = _record("Docs")
        assert f'{link.index} link "Docs" [AXPress] @ x=10,y=20 30x40' in shown
        assert AX_SHOW_MENU_ACTION not in shown and _SCROLL not in shown
        assert link.actions == (AX_PRESS_ACTION, AX_SHOW_MENU_ACTION, _SCROLL)

    @pytest.mark.parametrize("action", [AX_SHOW_MENU_ACTION, _SCROLL])
    def test_perform_action_runs_a_name_the_row_left_out(self, files, action: str):
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
        link = _record("Docs")
        reply = _dispatch(
            TOOL_PERFORM_ACTION, app=FAKE_FILES_APP.name, element_index=link.index, action=action
        )
        assert not reply.startswith(ERROR_PREFIX), reply
        assert f"performed {action} on element {link.index}" in reply
        acted = [c for c in files.calls if c[0] == "perform_action"]
        assert acted and acted[-1][1]["action"] == action

    def test_an_element_without_the_action_still_refuses_it(self, files):
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
        plain = _record("Plain")
        reply = _dispatch(
            TOOL_PERFORM_ACTION,
            app=FAKE_FILES_APP.name,
            element_index=plain.index,
            action=AX_SHOW_MENU_ACTION,
        )
        assert reply.startswith(ERROR_PREFIX)
        assert "not advertised" in reply
