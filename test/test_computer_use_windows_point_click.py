"""The Windows half of a coordinate ``auto`` click: the hit test, the checks, the rung.

``point_click`` resolves a left single or double ``auto`` click at x/y to the indexed
control the backend's live hit test finds on top there, and the Windows driver then
presses that control by element. Runs on every platform with every native seam faked
(the UIA hit test itself, ``point_hit_windows``, is pinned in its own file), and pins
what only the driver can:

* **The hit test asks about this window only**: ``point_target`` runs
  ``hwnd_owns_point`` inside the DPI scope first, so a point another window covers
  refuses before any hit test, and a native fault there is a refusal, never a raise.
* **The point is re-checked first at the press**: ``hwnd_owns_point`` runs inside the
  DPI scope, and a point another window now covers refuses with no pattern call.
* **The control on top is confirmed at the press**: ``point_hit_windows.confirm`` is
  asked about the live element resolved for the record, after it is resolved and
  before any pattern runs, and its refusal is the result.
* **A single click on a list or tree item selects it** and never runs ``Invoke``
  (an item's ``Invoke`` is its open action); a double click and every other role run
  the press ladder.
* **The result names the index, the control, the rung and the point.**
* **Nothing reaches ``SendInput``**: no mouse event, no keystroke, no focus move.
* **The live window rect is read in the DPI scope**, so it compares with the one the
  walk read.
"""

from __future__ import annotations

import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable

from kiro_crew import mcp_computer, platform_compat
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import commit_rule, disabled_windows
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import point_click, point_click_windows, point_hit_windows, served_call
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import snapshot_windows
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import windows_desktop, windows_driver, windows_ffi
from kiro_crew.computer_use.index import ReadAgain
from kiro_crew.computer_use.lookup_drift import DriftFact, fact_of, refused
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    ERROR_PREFIX,
    NEXT_CLICK_SETTLE_SECS,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_GET_STATE,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DriverResult,
    ElementRec,
    PartialPointerGesture,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock

_APP = AppRef(
    name="target", pid=99, bundle_id="target.exe", window_id=0x2222, window_title="Target"
)
_BOUNDS = (100.0, 50.0, 800.0, 600.0)
_ELEMENTS = (
    ElementRec(index=0, role="Window", title="Target", depth=0, frame=(0.0, 0.0, 800.0, 600.0)),
    ElementRec(index=1, role="List", title="Files", depth=1, frame=(10.0, 10.0, 300.0, 400.0)),
    ElementRec(index=2, role="ListItem", title="a.txt", depth=2, frame=(12.0, 20.0, 296.0, 24.0)),
    ElementRec(index=3, role="TreeItem", title="Docs", depth=1, frame=(400.0, 20.0, 200.0, 24.0)),
    ElementRec(index=4, role="Button", title="Save", depth=1, frame=(400.0, 100.0, 80.0, 30.0)),
)
_LIST_ITEM, _TREE_ITEM, _BUTTON = _ELEMENTS[2], _ELEMENTS[3], _ELEMENTS[4]
#: Screen points over each control: the window origin plus a window-local point.
_AT_LIST_ITEM = (_BOUNDS[0] + 50.0, _BOUNDS[1] + 30.0)
_AT_TREE_ITEM = (_BOUNDS[0] + 450.0, _BOUNDS[1] + 30.0)
_AT_BUTTON = (_BOUNDS[0] + 420.0, _BOUNDS[1] + 110.0)

#: What the hit test reports at each point: the record itself, live.
_HITS: "dict[tuple[float, float], PointHit | str]" = {
    point: PointHit(rec.role, rec.title, rec.frame, enabled=True, itself=(42, rec.index))
    for point, rec in (
        (_AT_LIST_ITEM, _LIST_ITEM),
        (_AT_TREE_ITEM, _TREE_ITEM),
        (_AT_BUTTON, _BUTTON),
    )
}

# The fixture below puts a tripwire in the place of each.
_POST_CLICK, _POST_DRAG = windows_ffi.post_mouse_click, windows_ffi.post_mouse_drag
#: The libraries as far as a double click needs them: the time the user set for one.
_DOUBLE_CLICK_500_MS = {"user32": SimpleNamespace(GetDoubleClickTime=lambda: 500)}
_RUNGS = ("invoke_element", "toggle_element", "select_element", "do_default_action")
_INPUT = ("post_mouse_click", "post_mouse_drag", "send_text", "send_key_chord", "set_element_focus")


class _Native:
    """Every native seam a resolved click can reach, faked and journalled in order."""

    def __init__(self) -> None:
        self.log: list[Any] = []
        self.in_scope = 0
        self.owned = True
        self.outcomes: dict[str, "int | None"] = {"invoke_element": windows_ffi.S_OK}
        self.bounds: "tuple[float, float, float, float] | None" = _BOUNDS
        self.live = True
        self.gone = False
        self.hits = dict(_HITS)
        #: What the check at the press answers: ``None`` is "the same control".
        self.on_top: "str | None" = None
        #: The record each check at the press was handed.
        self.confirmed: list[ElementRec] = []
        #: What it was told the control by.
        self.told_by: list[object] = []

    @contextmanager
    def scope(self) -> Iterator[None]:
        self.in_scope += 1
        self.log.append("scope")
        try:
            yield
        finally:
            self.in_scope -= 1
            self.log.append("/scope")

    def owns(self, app: AppRef, x: float, y: float) -> bool:
        self.log.append(("owns", (x, y), self.in_scope > 0))
        return self.owned

    def window_bounds(self, hwnd: int) -> "tuple[float, float, float, float] | None":
        self.log.append(("bounds", hwnd, self.in_scope > 0))
        return self.bounds

    def window_is_live(self, hwnd: int) -> bool:
        self.log.append(("live", hwnd, self.in_scope > 0))
        return self.live

    @contextmanager
    def addressed(self, app: AppRef, rec: ElementRec, req: Any, *, for_write: bool = False):
        self.log.append(("addressed", rec.index, for_write))
        yield refused(rec.index, None) if self.gone else ("element", rec.index)

    def hit(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        *,
        origin: "tuple[float, float, float, float]",
    ) -> "PointHit | str":
        self.log.append(("hit", point, self.in_scope > 0, origin))
        return self.hits.get(
            point, point_click.ERR_NO_CONTROL_AT_POINT.format(app=app.bundle_id, x=0, y=0)
        )

    def confirm(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        element: Any,
        rec: ElementRec,
        itself: object = None,
    ) -> "str | None":
        self.log.append(("confirm", point, element))
        self.confirmed.append(rec)
        self.told_by.append(itself)
        return self.on_top

    def rung(self, name: str) -> Any:
        def run(_element: Any) -> "int | None":
            self.log.append(name)
            return self.outcomes.get(name)

        return run

    def tripwire(self, name: str) -> Any:
        def trip(*_args: Any, **_kwargs: Any) -> Any:  # pragma: no cover - reaching it fails
            self.log.append(("SENT", name))
            raise AssertionError(f"{name} ran for a point resolved to a control")

        return trip

    def called(self, *names: str) -> "list[str]":
        return [entry for entry in self.log if isinstance(entry, str) and entry in names]

    def sent(self) -> "list[Any]":
        return [e for e in self.log if isinstance(e, tuple) and e[0] in ("SENT", "addressed")]


@pytest.fixture(autouse=True)
def input_desktop_unread(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The input-desktop probe answers as off Windows, so a covered point gets the
    ownership refusal whatever the host's own session state, and a locked or
    disconnected Windows shard never swaps in the session's refusal.
    ``test_computer_use_windows_input_desktop`` owns the probe and that refusal.
    Patched through the floor's own instance, so a test's ``monkeypatch.undo()`` keeps it."""
    _floor_monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: None)


@pytest.fixture(name="native")
def native_fixture(monkeypatch: pytest.MonkeyPatch) -> _Native:
    fake = _Native()
    monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", fake.scope)
    monkeypatch.setattr(windows_ffi, "window_bounds", fake.window_bounds)
    monkeypatch.setattr(windows_ffi, "window_is_live", fake.window_is_live)
    monkeypatch.setattr(windows_driver.apps_windows, "hwnd_owns_point", fake.owns)
    monkeypatch.setattr(
        windows_driver.apps_windows, "point_in_owned_popup", lambda app, x, y: False
    )
    monkeypatch.setattr(snapshot_windows, "addressed", fake.addressed)
    monkeypatch.setattr(point_hit_windows, "hit", fake.hit)
    monkeypatch.setattr(point_hit_windows, "confirm", fake.confirm)
    for name in _RUNGS:
        monkeypatch.setattr(windows_ffi, name, fake.rung(name))
    for name in _INPUT:
        monkeypatch.setattr(windows_ffi, name, fake.tripwire(name))
    return fake


def _resolved(point: "tuple[float, float]", *, count: int = 1) -> ClickRequest:
    """The request ``point_click.resolve`` hands the driver."""
    return ClickRequest(
        method=CLICK_METHOD_ACCESSIBILITY,
        count=count,
        requested_method=CLICK_METHOD_AUTO,
        resolved_from=point,
    )


def _no_input(native: _Native) -> None:
    assert [e for e in native.log if isinstance(e, tuple) and e[0] == "SENT"] == []


def _entries(native: _Native, kind: str) -> "list[Any]":
    return [e for e in native.log if isinstance(e, tuple) and e[0] == kind]


_ORIGIN = _BOUNDS


class TestTheHitTestAsksAboutThisWindowOnly:
    def test_ownership_is_checked_in_the_scope_before_the_hit_test(self, native: _Native) -> None:
        answer = WindowsBackend().point_target(_APP, _AT_BUTTON, origin=_ORIGIN)
        assert answer == _HITS[_AT_BUTTON]
        assert native.log == [
            "scope",
            ("owns", _AT_BUTTON, True),
            ("hit", _AT_BUTTON, True, _ORIGIN),
            "/scope",
        ]

    def test_a_covered_point_refuses_with_no_hit_test(self, native: _Native) -> None:
        native.owned = False
        answer = WindowsBackend().point_target(_APP, _AT_BUTTON, origin=_ORIGIN)
        assert isinstance(answer, str)
        assert "(520, 160) is not owned by target.exe's own window" in answer
        assert _entries(native, "hit") == []

    def test_the_hit_tests_refusal_is_the_answer(self, native: _Native) -> None:
        native.hits[_AT_BUTTON] = "the hit test found no element there"
        answer = WindowsBackend().point_target(_APP, _AT_BUTTON, origin=_ORIGIN)
        assert answer == "the hit test found no element there"

    @pytest.mark.parametrize("seam", ["owns", "hit"])
    def test_a_native_fault_is_a_refusal_never_a_raise(
        self, native: _Native, monkeypatch: pytest.MonkeyPatch, seam: str
    ) -> None:
        def boom(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("uiautomationcore went away")

        if seam == "owns":
            monkeypatch.setattr(windows_driver.apps_windows, "hwnd_owns_point", boom)
        else:
            monkeypatch.setattr(point_hit_windows, "hit", boom)
        answer = WindowsBackend().point_target(_APP, _AT_BUTTON, origin=_ORIGIN)
        assert answer == "click failed unexpectedly (OSError)"


class TestThePointIsReCheckedFirst:
    def test_a_covered_point_refuses_with_no_pattern_call(self, native: _Native) -> None:
        native.owned = False
        result = WindowsBackend().click(_APP, _BUTTON, _resolved(_AT_BUTTON))
        assert result.ok is False
        assert "(520, 160) is not owned by target.exe's own window" in result.text
        assert native.called(*_RUNGS) == []
        assert native.sent() == [], "nothing was looked up or sent"
        assert _entries(native, "confirm") == []

    def test_the_check_runs_inside_the_dpi_scope_and_before_the_press(
        self, native: _Native
    ) -> None:
        WindowsBackend().click(_APP, _BUTTON, _resolved(_AT_BUTTON))
        assert native.log[:3] == ["scope", ("owns", _AT_BUTTON, True), "/scope"]
        assert native.log[3] == ("addressed", _BUTTON.index, False)


class TestTheControlOnTopIsConfirmedAtThePress:
    @pytest.mark.parametrize(
        ("rec", "point"),
        [(_LIST_ITEM, _AT_LIST_ITEM), (_BUTTON, _AT_BUTTON)],
        ids=["select", "ladder"],
    )
    def test_the_live_element_is_confirmed_before_any_pattern(
        self, native: _Native, rec: ElementRec, point: "tuple[float, float]"
    ) -> None:
        native.outcomes = {name: windows_ffi.S_OK for name in _RUNGS}
        assert WindowsBackend().click(_APP, rec, _resolved(point)).ok is True
        after = native.log[3:]
        assert after[:2] == [
            ("addressed", rec.index, False),
            ("confirm", point, ("element", rec.index)),
        ]
        assert after[2] in _RUNGS
        assert native.confirmed == [rec], "the check was not handed the matched record"

    @pytest.mark.parametrize(
        ("rec", "point"),
        [(_LIST_ITEM, _AT_LIST_ITEM), (_BUTTON, _AT_BUTTON)],
        ids=["select", "ladder"],
    )
    def test_another_control_on_top_refuses_with_no_pattern_call(
        self, native: _Native, rec: ElementRec, point: "tuple[float, float]"
    ) -> None:
        native.outcomes = {name: windows_ffi.S_OK for name in _RUNGS}
        refusal = point_hit_windows.ERR_POINT_NOW_ANOTHER.format(
            x=int(point[0]),
            y=int(point[1]),
            app=_APP.bundle_id,
            control="Button 'Overlay'",
            index=rec.index,
            record=point_click.describe(rec.role, rec.title),
        )
        native.on_top = refusal
        result = WindowsBackend().click(_APP, rec, _resolved(point))
        assert result.ok is False
        assert result.text == refusal
        assert native.called(*_RUNGS) == []
        _no_input(native)

    @pytest.mark.parametrize(
        ("rec", "point"),
        [(_LIST_ITEM, _AT_LIST_ITEM), (_BUTTON, _AT_BUTTON)],
        ids=["select", "ladder"],
    )
    def test_the_hit_test_is_the_last_read_before_the_pattern(
        self,
        native: _Native,
        monkeypatch: pytest.MonkeyPatch,
        rec: ElementRec,
        point: "tuple[float, float]",
    ) -> None:
        """The live ``IsEnabled`` read is a call into the app too, so it comes first."""
        native.outcomes = {name: windows_ffi.S_OK for name in _RUNGS}

        def enabled(element: Any) -> bool:
            native.log.append(("is-enabled", element))
            return False

        monkeypatch.setattr(disabled_windows, "reports_disabled", enabled)
        assert WindowsBackend().click(_APP, rec, _resolved(point)).ok is True
        after = native.log[3:]
        assert after[:3] == [
            ("addressed", rec.index, False),
            ("is-enabled", ("element", rec.index)),
            ("confirm", point, ("element", rec.index)),
        ]
        assert after[3] in _RUNGS

    def test_a_disabled_control_refuses_with_no_hit_test(
        self, native: _Native, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(disabled_windows, "reports_disabled", lambda _element: True)
        result = WindowsBackend().click(_APP, _BUTTON, _resolved(_AT_BUTTON))
        assert result.ok is False
        assert "disabled" in result.text
        assert _entries(native, "confirm") == []
        assert native.called(*_RUNGS) == []
        _no_input(native)

    def test_a_gone_element_is_not_confirmed(self, native: _Native) -> None:
        native.gone = True
        result = WindowsBackend().click(_APP, _BUTTON, _resolved(_AT_BUTTON))
        assert result.ok is False
        assert fact_of(result) == DriftFact(_BUTTON.index, None)
        assert _entries(native, "confirm") == []
        assert native.called(*_RUNGS) == []


class TestTheRung:
    @pytest.mark.parametrize("rec", [_LIST_ITEM, _TREE_ITEM], ids=["list-item", "tree-item"])
    def test_a_single_click_on_an_item_only_selects_it(
        self, native: _Native, rec: ElementRec
    ) -> None:
        native.outcomes = {name: windows_ffi.S_OK for name in _RUNGS}
        point = _AT_LIST_ITEM if rec is _LIST_ITEM else _AT_TREE_ITEM
        result = WindowsBackend().click(_APP, rec, _resolved(point))
        assert result.ok is True, result.text
        assert native.called(*_RUNGS) == ["select_element"]
        x, y = int(point[0]), int(point[1])
        assert result.text == (
            f"pressed element {rec.index} ({rec.role} '{rec.title}') via SelectionItem.Select, "
            f"the control under ({x}, {y})"
        )
        _no_input(native)

    def test_an_item_without_the_selection_pattern_refuses_rather_than_invoking(
        self, native: _Native
    ) -> None:
        native.outcomes = {"invoke_element": windows_ffi.S_OK}
        result = WindowsBackend().click(_APP, _LIST_ITEM, _resolved(_AT_LIST_ITEM))
        assert result.ok is False
        assert result.text == point_click_windows.ERR_NO_SELECT.format(
            index=_LIST_ITEM.index, app=_APP.bundle_id
        )
        assert native.called(*_RUNGS) == ["select_element"]
        _no_input(native)

    def test_a_double_click_on_an_item_runs_the_ladder(self, native: _Native) -> None:
        result = WindowsBackend().click(_APP, _LIST_ITEM, _resolved(_AT_LIST_ITEM, count=2))
        assert result.ok is True
        assert native.called(*_RUNGS) == ["invoke_element"]
        assert result.text == (
            f"pressed element {_LIST_ITEM.index} (ListItem 'a.txt') via Invoke, "
            "the control under (150, 80)"
        )
        _no_input(native)

    def test_a_button_runs_the_ladder_and_names_the_rung_that_won(self, native: _Native) -> None:
        native.outcomes = {"toggle_element": windows_ffi.S_OK}
        result = WindowsBackend().click(_APP, _BUTTON, _resolved(_AT_BUTTON))
        assert result.ok is True
        assert native.called(*_RUNGS) == ["invoke_element", "toggle_element"]
        assert result.text == (
            f"pressed element {_BUTTON.index} (Button 'Save') via Toggle, "
            "the control under (520, 160)"
        )
        _no_input(native)

    def test_a_failed_press_is_reported_as_it_was(self, native: _Native) -> None:
        native.outcomes = {"invoke_element": -2147467259}
        result = WindowsBackend().click(_APP, _BUTTON, _resolved(_AT_BUTTON))
        assert result.ok is False
        assert "failed (0x80004005)" in result.text
        assert "the control under" not in result.text
        assert "(Button 'Save')" not in result.text


class TestTheLiveWindowRect:
    def test_it_is_read_inside_the_dpi_scope(self, native: _Native) -> None:
        assert WindowsBackend().window_bounds(_APP) == _BOUNDS
        assert native.log == [
            "scope",
            ("live", _APP.window_id, True),
            ("bounds", _APP.window_id, True),
            "/scope",
        ]

    def test_a_window_that_is_gone_reads_as_unknown(self, native: _Native) -> None:
        native.live = False
        assert WindowsBackend().window_bounds(_APP) is None
        assert ("bounds", _APP.window_id, True) not in native.log

    def test_a_fault_reads_as_unknown(
        self, native: _Native, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(hwnd: int) -> None:
            raise OSError("user32 went away")

        monkeypatch.setattr(windows_ffi, "window_bounds", boom)
        assert WindowsBackend().window_bounds(_APP) is None


class TestTheRoles:
    def test_every_role_is_one_the_walk_emits(self) -> None:
        emitted = set(snapshot_windows.CONTROL_TYPE_ROLES.values())
        assert point_click_windows.POINT_CLICK_ROLES <= emitted
        assert point_click_windows.SELECT_ROLES <= point_click_windows.POINT_CLICK_ROLES

    @pytest.mark.parametrize("role", ["Slider", "Edit", "Document", "List", "Window"])
    def test_a_role_where_the_point_carries_meaning_is_left_out(self, role: str) -> None:
        assert role not in point_click_windows.POINT_CLICK_ROLES

    #: How the click tool's description names each role. A split button is a button.
    #: A role added to the set has no entry here, so this test fails until the
    #: description names it too.
    _NAMED_AS = {
        "Button": "button",
        "CheckBox": "check box",
        "RadioButton": "radio button",
        "MenuItem": "menu item",
        "ListItem": "list or tree item",
        "TreeItem": "list or tree item",
        "TabItem": "tab",
        "Hyperlink": "link",
        "SplitButton": "button",
    }

    def test_the_click_description_names_every_role(self) -> None:
        """The model learns which controls a point presses from the click_method text."""
        tool = next(t for t in mcp_computer._tool_definitions() if t["name"] == TOOL_CLICK)
        text = " ".join(tool["inputSchema"]["properties"]["click_method"]["description"].split())
        unnamed = sorted(
            role
            for role in point_click_windows.POINT_CLICK_ROLES
            if self._NAMED_AS[role] not in text
        )
        assert unnamed == []


# ── through the dispatcher ──


class _FixtureWindows(WindowsBackend):
    """The real driver, with app resolution and the walk replaced by :data:`_ELEMENTS`."""

    def resolve_app(self, query: str) -> DriverResult:
        return DriverResult(ok=True, app=_APP)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        snap = Snapshot(
            app=app,
            elements=_ELEMENTS,
            window_title=app.window_title,
            captured_at=time.monotonic(),
            window_bounds=_BOUNDS,
        )
        return DriverResult(ok=True, app=app, snapshot=snap)


@pytest.fixture(name="windows")
def windows_fixture(
    keystone: Path,
    fake_backend: Any,
    native: _Native,
    monkeypatch: pytest.MonkeyPatch,
) -> _Native:
    """A signed-in Windows host behind the dispatcher, with the fixture walk read."""
    _enable(keystone)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_ffi, "available", lambda: True)
    monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0)
    instance = _FixtureWindows()
    cu_backend.register_computer_use_backend(lambda: instance)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    out = _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
    assert not out.startswith(ERROR_PREFIX), out
    native.log.clear()
    return native


def _click(point: "tuple[float, float]", **extra: Any) -> str:
    return _dispatch(TOOL_CLICK, app=_APP.name, x=point[0], y=point[1], **extra)


class TestTheWholeCall:
    def test_a_point_on_a_list_item_selects_it_without_sending_input(
        self, windows: _Native
    ) -> None:
        windows.outcomes = {name: windows_ffi.S_OK for name in _RUNGS}
        out = _click(_AT_LIST_ITEM)
        assert not out.startswith(ERROR_PREFIX), out
        assert (
            "pressed element 2 (ListItem 'a.txt') via SelectionItem.Select, "
            "the control under (150, 80)"
        ) in out
        assert ("owns", _AT_LIST_ITEM, True) in windows.log
        assert windows.called(*_RUNGS) == ["select_element"]
        _no_input(windows)

    def test_a_point_on_a_button_presses_it(self, windows: _Native) -> None:
        out = _click(_AT_BUTTON)
        assert "pressed element 4 (Button 'Save') via Invoke, the control under (520, 160)" in out
        _no_input(windows)

    def test_the_hit_test_runs_at_resolve_and_the_check_at_the_press(
        self, windows: _Native
    ) -> None:
        _click(_AT_BUTTON)
        assert _entries(windows, "hit") == [("hit", _AT_BUTTON, True, _BOUNDS)]
        assert _entries(windows, "confirm") == [("confirm", _AT_BUTTON, ("element", _BUTTON.index))]
        kinds = [e if isinstance(e, str) else e[0] for e in windows.log]
        assert kinds.index("hit") < kinds.index("confirm") < kinds.index("invoke_element")
        assert windows.told_by == [None]  # no card was for that very one

    def test_a_control_the_snapshot_does_not_hold_refuses_with_nothing_sent(
        self, windows: _Native
    ) -> None:
        windows.hits[_AT_BUTTON] = PointHit(
            role="Button", title="Save as", frame=_BUTTON.frame, enabled=True
        )
        out = _click(_AT_BUTTON)
        assert point_click.ERR_POINT_NOT_INDEXED.format(app=_APP.bundle_id, x=520, y=160) in out
        assert _entries(windows, "addressed") == []
        assert windows.called(*_RUNGS) == []
        _no_input(windows)

    def test_a_covered_point_refuses_at_resolve(self, windows: _Native) -> None:
        windows.owned = False
        out = _click(_AT_BUTTON)
        assert "(520, 160) is not owned by target.exe's own window" in out
        assert _entries(windows, "hit") == []
        assert windows.called(*_RUNGS) == []
        _no_input(windows)

    def test_a_moved_window_refuses_before_the_driver_is_asked(self, windows: _Native) -> None:
        windows.bounds = (_BOUNDS[0] + 40.0, _BOUNDS[1], _BOUNDS[2], _BOUNDS[3])
        out = _click(_AT_BUTTON)
        assert point_click.ERR_POINT_WINDOW_MOVED.format(app=_APP.bundle_id, x=520, y=160) in out
        assert _entries(windows, "owns") == []
        assert _entries(windows, "hit") == []
        assert windows.called(*_RUNGS) == []
        _no_input(windows)

    @pytest.mark.parametrize("there", ["Save", "another", "none"])
    def test_the_card_names_the_control_and_the_yes_is_for_that_one(
        self, windows: _Native, there: str
    ) -> None:
        args = {"app": _APP.name, "x": _AT_BUTTON[0], "y": _AT_BUTTON[1]}
        named = cu_tools.control_at_point(args, session_key=_SESSION)
        assert named is not None
        assert (named.name, named.app, named.at) == ("Save", _APP.name, _BUTTON.index)
        assert windows.called(*_RUNGS) == []
        _no_input(windows)
        if there == "another":
            windows.hits[_AT_BUTTON] = PointHit("Button", "Send", _BUTTON.frame, True)
        elif there == "none":
            windows.hits[_AT_BUTTON] = "nothing here"
        out = cu_tools.dispatch_tool(TOOL_CLICK, args, session_key=_SESSION, allowed=named)
        assert out.startswith(ERROR_PREFIX) is (there != "Save")
        assert ("is not at that point of" in out) is (there != "Save")
        assert bool(windows.called(*_RUNGS)) is (there == "Save")
        assert windows.told_by == ([(42, _BUTTON.index)] if there == "Save" else [])
        _no_input(windows)

    def test_where_no_control_is_found_the_card_names_none(self, windows: _Native) -> None:
        windows.owned = False
        args = {"app": _APP.name, "x": _AT_BUTTON[0], "y": _AT_BUTTON[1]}
        named = cu_tools.control_at_point(args, session_key=_SESSION)
        assert named is not None and (named.name, named.at) == ("", None)
        assert len(named.readings) == 1

    @pytest.mark.parametrize(
        ("allowed", "count"),
        [(True, 2), (True, 3), (False, 2)],
        ids=["a card was answered", "a card for three", "nobody asked"],
    )
    @pytest.mark.parametrize("then", ["Save", "Submit", "another window"])
    def test_what_the_first_click_brought_there_gets_no_further_one(
        self,
        windows: _Native,
        monkeypatch: pytest.MonkeyPatch,
        then: str,
        allowed: bool,
        count: int,
    ) -> None:
        """With the real cursor, which presses whatever is at the point by then. Another app's
        window gets none in any mode, another control none when nobody was asked."""
        clicks: "list[int]" = []

        def send(records: "list[windows_ffi.INPUT]") -> "tuple[int, int]":
            clicks.append(len(records))
            windows.hits[_AT_BUTTON] = PointHit("Button", then, _BUTTON.frame, True)
            windows.owned = then != "another window"
            return len(records), 0

        monkeypatch.setattr(windows_ffi, "post_mouse_click", _POST_CLICK)
        monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
        monkeypatch.setattr(windows_ffi, "_send", send)
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: _DOUBLE_CLICK_500_MS)
        clock = ManualClock(monotonic_start=0.0)
        clock.install(monkeypatch, windows_ffi)
        args = {"app": _APP.name, "x": _AT_BUTTON[0], "y": _AT_BUTTON[1], "click_count": count}
        args["click_method"] = CLICK_METHOD_GLOBAL
        yes = None if allowed else commit_rule.judged(_SESSION, TOOL_CLICK, args)
        assert allowed or yes is not None
        out = cu_tools.dispatch_tool(TOOL_CLICK, args, session_key=_SESSION, allowed=yes)
        whole = then == "Save" or (allowed and then == "Submit")
        assert clicks == [3] * (count if whole else 1)
        waited = (count - 1 if whole else 1) * NEXT_CLICK_SETTLE_SECS
        assert clock.monotonic() == pytest.approx(waited)
        assert out.startswith(ERROR_PREFIX) is not whole, out
        assert (f"1 of {count} clicks had gone out by then." in out) is not whole
        if not whole:
            other = "is not owned by" if windows.owned is False else "needs the person's yes"
            assert other in out

    @pytest.mark.parametrize(("says", "clicks"), [("ended", 1), ("over", 2)])
    def test_between_two_clicks_a_stop_holds_the_second_back_and_the_persons_hands_do_not(
        self, windows: _Native, monkeypatch: pytest.MonkeyPatch, says: str, clicks: int
    ) -> None:
        """For a call that an Allow or its mode let go, which brings no question of its own."""
        sent: "list[int]" = []
        monkeypatch.setattr(windows_ffi, "post_mouse_click", _POST_CLICK)
        monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: _DOUBLE_CLICK_500_MS)
        monkeypatch.setattr(
            windows_ffi, "_send", lambda records: (sent.append(len(records)) or len(records), 0)
        )
        clock = ManualClock(monotonic_start=0.0)
        clock.install(monkeypatch, windows_ffi)
        call = served_call.ServedCall(ended=lambda: None)
        call = replace(call, **{says: lambda: "stopped" if sent else None})
        twice = ClickRequest(point=_AT_BUTTON, count=2, method=CLICK_METHOD_GLOBAL)
        with served_call.serving(call):
            result = WindowsBackend().click(_APP, None, twice)
        assert (sent, clock.monotonic()) == ([3] * clicks, NEXT_CLICK_SETTLE_SECS), result.text
        assert result.ok is (clicks == 2)
        assert result.ok or result.text == "stopped. 1 of 2 clicks had gone out by then."

    def test_a_right_click_at_a_point_keeps_the_auto_refusal(self, windows: _Native) -> None:
        out = _click(_AT_BUTTON, mouse_button="right")
        assert windows_driver._REFUSE_AUTO_POINT in out
        assert _entries(windows, "hit") == []
        assert windows.called(*_RUNGS) == []
        _no_input(windows)

    @pytest.mark.parametrize("method", ["app_post", "sky_click"])
    def test_a_named_macos_method_still_refuses_by_name(
        self, windows: _Native, method: str
    ) -> None:
        out = _click(_AT_BUTTON, click_method=method)
        assert f"click_method '{method}' is macOS-only" in out
        assert windows.called(*_RUNGS) == []
        _no_input(windows)

    @pytest.mark.parametrize("then", ["Docs", "Recycle Bin", "another window"])
    def test_a_drag_goes_by_what_is_at_its_ends_right_before_it_takes_hold(
        self, windows: _Native, monkeypatch: pytest.MonkeyPatch, then: str
    ) -> None:
        """The look before that waits for the app. The list can move meanwhile, and another app's
        window come up, which the real cursor would press."""
        sent: "list[int]" = []

        def screen() -> "tuple[int, int, int, int]":
            """Asked for once the driver has checked the points and builds the press."""
            windows.hits[_AT_TREE_ITEM] = PointHit("TreeItem", then, _TREE_ITEM.frame, True)
            windows.owned = then != "another window"
            return 0, 0, 1920, 1200

        def send(records: "list[windows_ffi.INPUT]") -> "tuple[int, int]":
            sent.append(len(records))
            return len(records), 0

        monkeypatch.setattr(windows_ffi, "post_mouse_drag", _POST_DRAG)
        monkeypatch.setattr(windows_ffi, "_virtual_screen", screen)
        monkeypatch.setattr(windows_ffi, "_send", send)
        ends = zip(("from_x", "from_y", "to_x", "to_y"), (*_AT_LIST_ITEM, *_AT_TREE_ITEM))
        args = {"app": _APP.name, **dict(ends), "click_method": CLICK_METHOD_GLOBAL}
        nobody_asked = commit_rule.judged(_SESSION, TOOL_DRAG, args)
        assert nobody_asked is not None
        out = cu_tools.dispatch_tool(TOOL_DRAG, args, session_key=_SESSION, allowed=nobody_asked)
        goes = then == "Docs"
        assert sent == ([2, 1, 2] if goes else []), "the press, the move and the release"
        assert out.startswith(ERROR_PREFIX) is not goes, out
        other = {"Recycle Bin": "needs the person's yes", "another window": "is not owned by"}
        assert goes or other[then] in out


@pytest.fixture
def sent_clicks(monkeypatch: pytest.MonkeyPatch) -> "list[int]":
    """The record counts of the batches ``post_mouse_click`` hands to ``SendInput``."""
    batches: "list[int]" = []

    def send(records: "list[windows_ffi.INPUT]") -> "tuple[int, int]":
        batches.append(len(records))
        return len(records), 0

    monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
    monkeypatch.setattr(windows_ffi, "_send", send)
    monkeypatch.setattr(windows_ffi, "_libraries", lambda: _DOUBLE_CLICK_500_MS)
    return batches


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, windows_ffi)
    return clock


def _another_control() -> str:
    return "another control is there."


def _read_again() -> str:
    raise ReadAgain("the window was read again.", budget=None)


def _unreadable() -> str:
    raise OSError("/its/own/path")


@pytest.mark.parametrize(
    ("sent", "no", "words"),
    [
        *((sent, _another_control, "another control is there.") for sent in (0, 1, 2)),
        *(
            (sent, _read_again, "the window was read again. Call computer_get_state again.")
            for sent in (0, 1)
        ),
        (1, _unreadable, "click failed unexpectedly (OSError)."),
    ],
)
def test_a_click_that_may_not_go_out_any_more_is_not_sent(
    sent_clicks: "list[int]",
    clock: ManualClock,
    sent: int,
    no: "Callable[[], str]",
    words: str,
) -> None:
    """A call that asked nobody is asked again right before each press. However that stops a
    further one, the model is told how many went out."""
    asked: "list[int]" = []

    def press() -> "str | None":
        asked.append(len(sent_clicks))
        return no() if len(sent_clicks) == sent else None

    with served_call.serving(served_call.ServedCall(press=press)):
        with pytest.raises(ComputerUseError) as raised:
            windows_ffi.post_mouse_click(10.0, 20.0, button="left", count=3)
    assert (len(sent_clicks), asked) == (sent, list(range(sent + 1)))
    said = f"{words} {sent} of 3 clicks had gone out by then."
    assert str(raised.value) == (said if sent else words)
    assert getattr(raised.value, "pointer_moved", False) is bool(sent)


@pytest.mark.parametrize("fails", ["_send", "_virtual_screen", "_libraries"])
def test_a_further_click_that_cannot_be_sent_says_how_many_went_out(
    sent_clicks: "list[int]", clock: ManualClock, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """Its input, its place on the screen or the user's double-click time. The error alone reads
    as if nothing had been clicked."""
    works, released = getattr(windows_ffi, fails), []

    def after_the_first(*args: Any) -> Any:
        if len(sent_clicks) == 1:
            raise OSError("/its/own/path")
        return works(*args)

    monkeypatch.setattr(windows_ffi, fails, after_the_first)
    monkeypatch.setattr(
        windows_ffi, "_send_release", lambda records, **_: released.append(len(records))
    )
    with pytest.raises(PartialPointerGesture) as raised:
        windows_ffi.post_mouse_click(10.0, 20.0, button="left", count=2)
    assert str(raised.value) == (
        "click failed unexpectedly (OSError). 1 of 2 clicks had gone out by then."
    )
    assert raised.value.pointer_moved and sent_clicks == [3]
    assert released == [1] * (fails == "_send"), "what went down is not known then"


@pytest.mark.parametrize("took", [0.0, 0.3, 0.6], ids=["at once", "in time", "too late"])
def test_a_next_click_is_part_of_a_double_click_or_is_not_sent(
    sent_clicks: "list[int]", clock: ManualClock, took: float
) -> None:
    asked: "list[float]" = []

    def press() -> None:
        asked.append(clock.monotonic())
        clock.advance(took if sent_clicks else 9.0)

    late = pytest.raises(PartialPointerGesture, match="too late .* 1 of 2 clicks had gone out")
    with served_call.serving(served_call.ServedCall(press=press)):
        with late if took > 0.5 else nullcontext():
            windows_ffi.post_mouse_click(10.0, 20.0, button="left", count=2)
    settled = 9.0 + NEXT_CLICK_SETTLE_SECS
    assert asked == pytest.approx([0.0, settled]), "the app gets its time before the question"
    assert len(sent_clicks) == (1 if took > 0.5 else 2)
