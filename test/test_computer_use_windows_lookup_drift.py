"""The Windows element lookup is the drift check, so the service makes no walk for it.

Before every element action the service re-walked the window to compare the record at
the index with the one the model was shown, and then the driver walked it again to the
element's position. The Windows driver declares ``lookup_checks_drift``: its lookup
(``snapshot_windows.addressed``) compares ``render.fingerprint`` of the element at the
position with the addressed record before any pattern call, and on a mismatch or a
missing position performs nothing and returns ``lookup_drift.refused``. What these
tests pin:

* the service makes no walk for the Windows driver, so an element action walks the
  window twice through the dispatcher (the lookup and the refresh), not three times;
* a drifted element is refused for every element verb with the record now there, and
  no pattern, focus write or input is sent;
* through the dispatcher the refusal is the drift text naming both records, the
  snapshot is dropped, and the window read again for the refusal takes its place;
* a secure control now at the position is named by its role, as a snapshot names it;
* the input-target policy runs first, so a secure field that also drifted gets the
  secure-field refusal; nothing acts either way.

The real ``build_snapshot``, ``addressed`` and ``walk_bounded`` run over the fake COM
from ``test_computer_use_windows_lookup_stop.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable
from test_computer_use_windows_lookup_stop import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _FakeCom,
    _Node,
    _window,
    com_fixture,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import lookup_drift, render
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import snapshot_windows as S
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import what_changed, windows_desktop, windows_driver
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_TYPE_TEXT,
    AppRef,
    ClickRequest,
    DriverResult,
    ElementRec,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import SUPPORTED_ACTIONS, WindowsBackend
from kiro_crew.testing.synthetic_credentials import B64, synth

#: Every native call that acts on an element or sends input.
_ACTING = (
    "invoke_element",
    "toggle_element",
    "select_element",
    "do_default_action",
    "expand_element",
    "set_element_value",
    "set_element_focus",
    "scroll_element",
    "send_text",
    "send_key_chord",
    "post_mouse_click",
    "post_mouse_drag",
)


def _form() -> _Node:
    """A window with a button, a text field and a field that masks its value."""
    return _Node(
        "Window",
        "root",
        children=[
            _Node("Button", "Save"),
            _Node("Edit", "Notes"),
            _Node("Edit", "PIN", secure=True),
            _Node("Button", "Close"),
        ],
    )


@pytest.fixture(name="acted")
def acted_fixture(com: _FakeCom, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The acting native calls made, by name; each one succeeds."""
    calls: list[str] = []

    def recorder(name: str) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            calls.append(name)
            return 1 if name == "send_text" else ffi.S_OK

        return call

    for name in _ACTING:
        monkeypatch.setattr(ffi, name, recorder(name))
    monkeypatch.setattr(ffi, "element_has_focus", lambda element: True)
    monkeypatch.setattr(ffi, "scroll_percent", lambda element, horizontal: 0.0)
    monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: None)
    return calls


@pytest.fixture(name="walks")
def walks_fixture(com: _FakeCom, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry per walk of the window, the lookup's and the snapshot's alike."""
    seen: list[int] = []
    real = ffi.walk_bounded

    def counted(*args: Any, **kwargs: Any) -> Any:
        seen.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(ffi, "walk_bounded", counted)
    return seen


def _shown(title: str) -> ElementRec:
    """The record a model walk of the current fake window gives *title*."""
    snapshot = S.build_snapshot(_APP, SnapshotRequest())
    return next(rec for rec in snapshot.elements if rec.title == title)


def _verbs(rec: ElementRec) -> "dict[str, Callable[[WindowsBackend], DriverResult]]":
    """Every Windows verb that resolves an index, called on *rec*."""
    budget = SnapshotRequest()
    actions = {
        f"perform_action:{action}": (
            lambda backend, action=action: backend.perform_action(_APP, rec, action, budget=budget)
        )
        for action in SUPPORTED_ACTIONS
    }
    return {
        "click": lambda backend: backend.click(
            _APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY), budget=budget
        ),
        "type_text": lambda backend: backend.type_text(_APP, rec, "x", budget=budget),
        "press_key": lambda backend: backend.press_key(_APP, rec, "enter", budget=budget),
        "set_value": lambda backend: backend.set_value(_APP, rec, "x", budget=budget),
        "scroll": lambda backend: backend.scroll(_APP, rec, "down", 1, budget=budget),
        **actions,
    }


_VERBS = sorted(_verbs(ElementRec(index=0, role="Button")))


class TestARowOfALongList:
    """A list past the child cap: which rows a walk reads depends on where it is scrolled."""

    @staticmethod
    def _scrolled(top: int, rows: _Node) -> None:
        for place, row in enumerate(rows.children):
            shown = top <= place < top + 3
            row.rect = [0, 20 * (place - top), 100, 20] if shown else [0, 0, 0, 0]

    def _shown_last(self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch) -> tuple:
        rows = _Node("List", "Log", rect=[0, 0, 100, 60])
        rows.children = [_Node("ListItem", "same text") for _ in range(600)]
        self._scrolled(550, rows)
        bar = _Node("Group", "Bar", children=[_Node("Button", "OK")])
        _window(com, _Node("Window", "root", children=[rows, bar]), monkeypatch)
        records = S.build_snapshot(_APP, SnapshotRequest()).elements
        return rows, records

    def test_a_row_in_view_is_acted_on(self, com, acted, monkeypatch) -> None:
        _, records = self._shown_last(com, monkeypatch)
        row = next(rec for rec in records if rec.walk_place == (0, 551))
        with S.addressed(_APP, row, WindowsBackend._action_budget()) as element:
            assert lookup_drift.fact_of(element) is None

    def test_another_row_with_its_text_at_its_position_is_refused(
        self, com, acted, monkeypatch
    ) -> None:
        rows, records = self._shown_last(com, monkeypatch)
        row = next(rec for rec in records if rec.walk_place == (0, 551))
        self._scrolled(551, rows)
        result = _verbs(row)["click"](WindowsBackend())
        assert lookup_drift.fact_of(result) is not None
        assert acted == []

    @pytest.mark.parametrize(("before", "after", "place"), [(510, 509, 510), (510, 509, 511)])
    def test_a_row_kept_beside_the_cap_is_known_by_its_own_place(
        self, com, acted, monkeypatch, before: int, after: int, place: int
    ) -> None:
        rows, _ = self._shown_last(com, monkeypatch)
        self._scrolled(before, rows)
        records = S.build_snapshot(_APP, SnapshotRequest()).elements
        row = next(rec for rec in records if rec.walk_place == (0, place))
        self._scrolled(after, rows)
        result = _verbs(row)["click"](WindowsBackend())
        assert lookup_drift.fact_of(result) is not None
        assert acted == []

    def test_a_list_cut_short_below_the_cap_still_refuses_its_old_row(
        self, com, acted, monkeypatch
    ) -> None:
        rows, records = self._shown_last(com, monkeypatch)
        row = next(rec for rec in records if rec.walk_place == (0, 550))
        del rows.children[511:]
        result = _verbs(row)["click"](WindowsBackend())
        assert lookup_drift.fact_of(result) is not None
        assert acted == []

    def test_scrolling_does_not_refuse_what_is_beside_the_list(
        self, com, acted, monkeypatch
    ) -> None:
        rows, records = self._shown_last(com, monkeypatch)
        button = next(rec for rec in records if rec.title == "OK")
        self._scrolled(0, rows)
        with S.addressed(_APP, button, WindowsBackend._action_budget()) as element:
            assert lookup_drift.fact_of(element) is None


class TestTheServiceMakesNoWalkForIt:
    def test_the_windows_driver_declares_the_check(self) -> None:
        assert WindowsBackend.lookup_checks_drift is True

    def test_the_drift_check_reads_nothing_before_the_action(self, monkeypatch) -> None:
        def no_walk(self: WindowsBackend, app: AppRef, req: SnapshotRequest) -> DriverResult:
            raise AssertionError("the service walked the window for its drift check")

        monkeypatch.setattr(WindowsBackend, "snapshot", no_walk)
        svc = ComputerUseService(backend=WindowsBackend(), idx=SnapshotIndex())
        rec = ElementRec(index=0, role="Button", title="Save", walk_position=0)
        svc.verify_fingerprint(_APP, rec, SnapshotRequest(), session_key="s")


class TestTheLookupRefusesWithTheFact:
    @pytest.mark.parametrize("verb", _VERBS)
    def test_a_renamed_control_is_refused_with_nothing_sent(
        self, verb: str, com: _FakeCom, acted: list[str], monkeypatch
    ) -> None:
        root = _form()
        _window(com, root, monkeypatch)
        rec = _shown("Save")
        root.children[0].name = "Delete"
        result = _verbs(rec)[verb](WindowsBackend())
        assert result.ok is False
        assert lookup_drift.fact_of(result) == lookup_drift.DriftFact(
            rec.index, ElementRec(index=rec.index, role="Button", title="Delete")
        )
        assert acted == []
        assert com.leaked() == [] and com.faults == []

    @pytest.mark.parametrize("verb", _VERBS)
    def test_a_position_the_walk_no_longer_reaches_is_refused(
        self, verb: str, com: _FakeCom, acted: list[str], monkeypatch
    ) -> None:
        root = _form()
        _window(com, root, monkeypatch)
        rec = _shown("Close")
        del root.children[3]
        result = _verbs(rec)[verb](WindowsBackend())
        assert lookup_drift.fact_of(result) == lookup_drift.DriftFact(rec.index, None)
        assert acted == []
        assert com.leaked() == [] and com.faults == []

    def test_an_unchanged_value_is_not_drift(
        self, com: _FakeCom, acted: list[str], monkeypatch
    ) -> None:
        """The fingerprint leaves the value out: typing into a field is not a new field."""
        root = _form()
        _window(com, root, monkeypatch)
        rec = _shown("Notes")
        root.children[1].value = "typed since the read"
        result = WindowsBackend().set_value(_APP, rec, "x", budget=SnapshotRequest())
        assert result.ok, result.text
        assert acted == ["set_element_value"]

    def test_a_secure_control_now_there_is_named_by_its_role(
        self, com: _FakeCom, acted: list[str], monkeypatch
    ) -> None:
        """As the snapshot names it, so the refusal shows what a read would show."""
        root = _form()
        _window(com, root, monkeypatch)
        rec = _shown("Notes")
        root.children[1] = _Node("Edit", "Card number", secure=True)
        shown_now = _shown("Card number")
        result = WindowsBackend().click(
            _APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY), budget=SnapshotRequest()
        )
        fact = lookup_drift.fact_of(result)
        assert fact is not None and fact.now is not None and fact.now.secure is True
        assert render.describe_record(fact.now) == render.describe_record(shown_now)
        assert "Card number" not in render.describe_record(fact.now)
        assert acted == []

    def test_a_scroll_whose_containers_changed_is_refused_with_nothing_sent(
        self, com: _FakeCom, acted: list[str], monkeypatch
    ) -> None:
        """The element matches, and an index read off the path above it would not."""
        root = _Node("Window", "root", children=[_Node("Pane", children=[_Node("Edit", "Body")])])
        _window(com, root, monkeypatch)
        rec = _shown("Body")
        root.children[0].name = "Form"
        result = WindowsBackend().scroll(_APP, rec, "down", 1, budget=SnapshotRequest())
        assert lookup_drift.fact_of(result) is None
        assert result.text == windows_driver._ERR_PATH_CHANGED.format(
            index=rec.index, app=_APP.bundle_id
        )
        assert acted == []


@pytest.fixture(name="windows")
def windows_fixture(
    keystone: Path,
    fake_backend: Any,
    com: _FakeCom,
    acted: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> _Node:
    """A signed-in Windows host behind the dispatcher, over the fake COM's window."""
    _enable(keystone)
    root = _form()
    _window(com, root, monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(ffi, "available", lambda: True)
    monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0)

    class _FixtureWindows(WindowsBackend):
        def resolve_app(self, query: str) -> DriverResult:
            return DriverResult(ok=True, app=_APP)

    instance = _FixtureWindows()
    cu_backend.register_computer_use_backend(lambda: instance)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    out = _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
    assert not out.startswith(ERROR_PREFIX), out
    return root


def _index_of(title: str) -> int:
    snapshot = cu_index.get_shared_index().get(_APP.window_key, session_key="dashboard:main")
    assert snapshot is not None
    return next(rec.index for rec in snapshot.elements if rec.title == title)


class TestThroughTheDispatcher:
    def test_a_click_walks_the_window_twice(
        self,
        windows: _Node,
        walks: list[int],
        acted: list[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The lookup and the refresh; no walk before them."""
        # Nothing changes here, so the refresh would be made again for a moment.
        monkeypatch.setattr(what_changed, "WAIT_SECS", 0.0)
        out = _dispatch(TOOL_CLICK, app=_APP.name, element_index=_index_of("Save"))
        assert not out.startswith(ERROR_PREFIX), out
        assert len(walks) == 2
        assert acted == ["invoke_element"]

    def test_a_drifted_click_is_refused_with_both_records(
        self, windows: _Node, acted: list[str]
    ) -> None:
        index = _index_of("Save")
        windows.children[0].name = "Delete"
        out = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)
        assert out.startswith(ERROR_PREFIX), out
        assert f"element_index {index} changed since the last computer_get_state" in out
        assert '(was Button "Save", now another Button)' in out
        assert '0 button "Delete"' in out
        assert acted == []

    def test_the_refusal_shows_and_caches_the_window_now(
        self, windows: _Node, acted: list[str]
    ) -> None:
        """The old snapshot is dropped and the read the refusal shows takes its place."""
        index = _index_of("Save")
        windows.children[0].name = "Delete"
        out = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)
        assert "\n\nCurrent state:\n" in out
        assert _index_of("Delete") == index
        assert acted == []

    def test_the_refusal_does_not_say_what_the_tree_withholds(
        self, windows: _Node, acted: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The control is now one line of a key, which only the rows around it tell."""
        index = _index_of("Save")
        line = synth(64, B64, 5)
        dashes, kind = "-" * 5, "RSA PRIVATE" + " KEY"
        windows.children[0].name = line
        windows.children.insert(1, _Node("Text", f"{dashes}END {kind}{dashes}"))
        monkeypatch.setattr(ffi, "window_text", lambda hwnd: f"{dashes}BEGIN {kind}{dashes}")
        out = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)
        assert out.startswith(ERROR_PREFIX), out
        assert line[8:30] not in out
        assert "now another Button)" in out
        assert acted == []

    def test_a_secure_field_that_drifted_gets_the_secure_refusal(
        self, windows: _Node, acted: list[str]
    ) -> None:
        """The input-target policy runs before the action, and so before the check."""
        index = _index_of("PIN")
        windows.children[2].name = "PIN renamed"
        out = _dispatch(TOOL_TYPE_TEXT, app=_APP.name, element_index=index, text="1234")
        assert out.startswith(ERROR_PREFIX), out
        assert "changed since" not in out
        assert "secure" in out.lower()
        assert acted == []
