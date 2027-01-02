"""The Windows hit test behind a coordinate ``auto`` click finds the control ON TOP.

``point_hit_windows`` asks UI Automation which element is drawn at a point
(``ElementFromPointBuildCache``), climbs the control view to the nearest control of a
point-click role, refuses at a role where the point itself is the input, and at the
press asks ``CompareElements`` whether that control is the element about to be pressed.
These tests run the real module against a fake COM at the ``windows_ffi.vcall`` seam,
on every platform. Each fake object carries a reference count, so a leaked element,
walker or cache request is visible, and every cached property read is checked against
the one cache request the hit test registers:

* the climb (nearest wins, an ``Edit`` climbs to its row, a non-control element is
  passed over and only an explicit False passes it, the root is no control);
* the stop set (every stop role refuses, never pressing the row around it);
* the bounds (the depth limit and the walk's deadline on a frozen clock);
* every native failure refuses by name with nothing leaked;
* the answer is in the snapshot's terms (the clipped title, the window-local frame,
  the floor pixel, the enabled state);
* what a button with no word in its name says of itself, read live;
* the check at the press (same, different, failed, and the climb's own refusal), and
  its own text for a different control, naming both;
* a window that does not answer, and a hit test, parent read or comparison that times
  out, refuse as not responding with nothing leaked;
* the vtable rows and the property id the module dispatches through.
"""

from __future__ import annotations

import ctypes
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Iterator

import pytest

from kiro_crew.computer_use import point_click, point_hit_windows
from kiro_crew.computer_use import snapshot_windows as S
from kiro_crew.computer_use import stuck_windows
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.point_click_windows import POINT_CLICK_ROLES
from kiro_crew.computer_use.types import MAX_TREE_DEPTH_LIMIT, AppRef, ElementRec
from kiro_crew.testing.clock import ManualClock

_CT = {role: control_type for control_type, role in S.CONTROL_TYPE_ROLES.items()}
_APP = AppRef(name="files", pid=7, bundle_id="files.exe", window_id=0x51, window_title="Files")
_ORIGIN = (100.0, 50.0, 800.0, 600.0)
_POINT = (150.0, 80.0)
_E_FAIL = -2147467259
_E_INVALIDARG = -2147024809


@dataclass(eq=False)
class _Node:
    """One element. ``rect`` is UIA's screen ``[left, top, width, height]``."""

    role: str
    name: str = ""
    rect: Any = (140.0, 70.0, 60.0, 20.0)
    #: The cached ``IsControlElement``: True, False, or None for no answer.
    control: Any = True
    enabled: Any = True
    focused: Any = False
    runtime_id: "tuple[int, ...] | None" = None
    parent: "_Node | None" = None
    #: What ``GetParentElementBuildCache`` answers from this element.
    parent_hr: int = ffi.S_OK
    #: What a live read of each property answers. Without one the system does not know it.
    says: "dict[int, Any]" = field(default_factory=dict)


def _chain(*nodes: _Node) -> _Node:
    """Link *nodes* from the element at the point up to the root; return the first."""
    for child, parent in zip(nodes, nodes[1:]):
        child.parent = parent
    return nodes[0]


@dataclass(eq=False)
class _Obj:
    kind: str
    node: "_Node | None" = None
    refs: int = 1


class _FakeCom:
    """COM objects behind integer addresses, each with a reference count."""

    def __init__(self) -> None:
        self._objects: dict[int, _Obj] = {}
        self._next = 0x3000
        self.faults: list[str] = []
        self.calls: list[tuple[str, str, int]] = []
        self.scope = 0
        self.at: "_Node | None" = None
        self.hit_hr = ffi.S_OK
        self.walker_hr = ffi.S_OK
        self.walker_null = False
        self.compare_hr = ffi.S_OK
        self.points: list[tuple[int, int]] = []
        self.parents_read: list[str] = []
        self.read_live: list[int] = []
        self.compared: list[tuple[_Node, _Node]] = []
        self.caches: list[tuple[tuple[int, ...], int]] = []
        self.on_parent: Any = None
        #: What the window's ``WM_NULL`` probe answers.
        self.responds = True
        self.client = self.mint("automation")

    def mint(self, kind: str, node: "_Node | None" = None) -> ctypes.c_void_p:
        address = self._next
        self._next += 0x10
        self._objects[address] = _Obj(kind, node)
        return ctypes.c_void_p(address)

    def _live(self, ptr: Any) -> "_Obj | None":
        address = ptr.value if isinstance(ptr, ctypes.c_void_p) else int(ptr)
        obj = self._objects.get(address)
        if obj is None or obj.refs <= 0:
            self.faults.append(f"call on a released or unknown object 0x{address:X}")
            return None
        return obj

    def node_of(self, ptr: Any) -> _Node:
        obj = self._live(ptr)
        assert obj is not None and obj.node is not None, "not a live element"
        return obj.node

    def refs_of(self, ptr: Any) -> int:
        return self._objects[ptr.value].refs

    def leaked(self) -> list[str]:
        return [
            f"{obj.kind} {obj.node.name if obj.node else ''!r} holds {obj.refs}"
            for obj in self._objects.values()
            if obj.refs > 0 and obj.kind != "automation"
        ]

    def cache_request(self, prop_ids: Any, *, scope: int) -> ctypes.c_void_p:
        self.caches.append((tuple(prop_ids), scope))
        return self.mint("cache")

    def vcall(self, ptr: Any, interface: str, method: str):
        def call(this: Any, *args: Any) -> int:
            self.calls.append((interface, method, self.scope))
            obj = self._live(ptr)
            if obj is None:
                return 0
            if method == "AddRef":
                obj.refs += 1
                return obj.refs
            if method == "Release":
                obj.refs -= 1
                return obj.refs
            if (interface, method) == ("IUIAutomation", "get_ControlViewWalker"):
                assert obj.kind == "automation"
                if self.walker_hr != ffi.S_OK:
                    return self.walker_hr
                if not self.walker_null:
                    args[0]._obj.value = self.mint("walker").value
            elif (interface, method) == ("IUIAutomation", "ElementFromPointBuildCache"):
                assert obj.kind == "automation"
                cache = self._live(args[1])
                assert cache is not None and cache.kind == "cache"
                self.points.append((args[0].x, args[0].y))
                if self.hit_hr != ffi.S_OK:
                    return self.hit_hr
                if self.at is not None:
                    args[2]._obj.value = self.mint("element", self.at).value
            elif (interface, method) == ("IUIAutomationTreeWalker", "GetParentElementBuildCache"):
                assert obj.kind == "walker"
                cache = self._live(args[1])
                assert cache is not None and cache.kind == "cache"
                node = self.node_of(args[0])
                self.parents_read.append(node.name or node.role)
                if self.on_parent is not None:
                    self.on_parent()
                if node.parent_hr != ffi.S_OK:
                    return node.parent_hr
                if node.parent is not None:
                    args[2]._obj.value = self.mint("element", node.parent).value
            elif (interface, method) == ("IUIAutomation", "CompareElements"):
                assert obj.kind == "automation"
                first, second = self.node_of(args[0]), self.node_of(args[1])
                self.compared.append((first, second))
                if self.compare_hr != ffi.S_OK:
                    return self.compare_hr
                args[2]._obj.value = int(first is second)
            else:
                raise AssertionError(f"unexpected COM call {interface}::{method}")
            return ffi.S_OK

        return call

    def cached_prop(self, element: Any, prop_id: int) -> Any:
        assert prop_id in point_hit_windows.HIT_PROPERTIES, f"{prop_id} is not in the cache"
        node = self.node_of(element)
        return {
            ffi.UIA_ControlTypePropertyId: _CT.get(node.role, -1),
            ffi.UIA_NamePropertyId: node.name,
            ffi.UIA_IsEnabledPropertyId: node.enabled,
            ffi.UIA_BoundingRectanglePropertyId: node.rect,
            ffi.UIA_IsControlElementPropertyId: node.control,
            ffi.UIA_HasKeyboardFocusPropertyId: node.focused,
        }[prop_id]

    def prop_value_ex(self, element: Any, prop_id: int) -> "tuple[int, int, Any]":
        says = self.node_of(element).says
        self.read_live.append(prop_id)
        if prop_id not in says:
            return _E_INVALIDARG, 0, None
        return ffi.S_OK, 0, says[prop_id]


@pytest.fixture
def com(monkeypatch: pytest.MonkeyPatch) -> _FakeCom:
    """The fake COM behind every native call the hit test makes."""
    fake = _FakeCom()

    @contextmanager
    def scope() -> Iterator[None]:
        fake.scope += 1
        try:
            yield
        finally:
            fake.scope -= 1

    def no_native_library() -> None:
        raise AssertionError("the hit test reached a flat Win32 call")

    monkeypatch.setattr(ffi, "vcall", fake.vcall)
    monkeypatch.setattr(ffi, "cached_prop", fake.cached_prop)
    monkeypatch.setattr(ffi, "prop_value_ex", fake.prop_value_ex)
    monkeypatch.setattr(ffi, "runtime_id", lambda element: fake.node_of(element).runtime_id)
    monkeypatch.setattr(ffi, "create_cache_request", fake.cache_request)

    @contextmanager
    def held_client() -> Iterator[ctypes.c_void_p]:
        ffi.add_ref(fake.client)
        with ffi.owned(fake.client):
            yield fake.client

    monkeypatch.setattr(ffi, "held_automation", held_client)
    monkeypatch.setattr(ffi, "dpi_awareness_scope", scope)
    monkeypatch.setattr(ffi, "window_is_live", lambda hwnd: True)
    monkeypatch.setattr(ffi, "window_responds", lambda hwnd: fake.responds)
    monkeypatch.setattr(ffi, "_libraries", no_native_library)
    return fake


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """Frozen at zero on the module's own binding, so the deadline fires only when told."""
    frozen = ManualClock(monotonic_start=0.0)
    frozen.install(monkeypatch, point_hit_windows)
    return frozen


def _hit(com: _FakeCom, point: "tuple[float, float]" = _POINT) -> Any:
    answer = point_hit_windows.hit(_APP, point, origin=_ORIGIN)
    assert com.leaked() == [] and com.faults == []
    return answer


def _failed(why: str, point: "tuple[float, float]" = _POINT) -> str:
    return point_hit_windows.ERR_POINT_HIT_FAILED.format(
        app=_APP.bundle_id, x=int(point[0]), y=int(point[1]), why=why
    )


def _no_control() -> str:
    return point_click.ERR_NO_CONTROL_AT_POINT.format(app=_APP.bundle_id, x=150, y=80)


def _found(node: _Node) -> PointHit:
    left, top, width, height = node.rect
    return PointHit(
        role=node.role,
        title=node.name,
        frame=(left - _ORIGIN[0], top - _ORIGIN[1], width, height),
        enabled=True,
        writes=False,
    )


class TestTheClimbFindsTheNearestControl:
    def test_an_edit_inside_a_row_selects_the_row(self, com: _FakeCom, clock: Any) -> None:
        """Explorer's name cell is an ``Edit`` inside the row's ``ListItem``."""
        row = _Node("ListItem", "a.txt", rect=(112.0, 70.0, 296.0, 24.0))
        com.at = _chain(_Node("Edit", "a.txt"), row, _Node("List", "Files"), _Node("Window"))
        assert _hit(com) == _found(row)
        assert com.parents_read == ["a.txt"]

    @pytest.mark.parametrize(
        ("fields", "writes"),
        [
            ({}, False),
            ({"Edit": True}, True),
            ({"Edit": False}, False),
            ({"Edit": None}, None),
            ({"ComboBox": False}, True),
            ({"Edit": None, "ComboBox": False}, True),
        ],
        ids=["none", "has the focus", "has it not", "no answer", "a list", "in a list"],
    )
    def test_a_field_on_the_way_says_whether_a_drag_stays_in_it(
        self, com: _FakeCom, clock: Any, fields: "dict[str, bool | None]", writes: "bool | None"
    ) -> None:
        """From a name that is being written it marks the text, and from one that is only shown it
        takes the file. A list to choose from takes each drag itself."""
        inner = (_Node(role, "a.txt", focused=focused) for role, focused in fields.items())
        row = _Node("ListItem", "a.txt", focused=True)
        com.at = _chain(*inner, row, _Node("Window"))
        assert _hit(com).writes is writes

    def test_the_nearest_of_nested_controls_wins(self, com: _FakeCom, clock: Any) -> None:
        button = _Node("Button", "Save")
        com.at = _chain(
            _Node("Text", "Save"),
            button,
            _Node("ListItem", "Row", rect=(100.0, 60.0, 400.0, 40.0)),
            _Node("TabItem", "Home", rect=(100.0, 50.0, 80.0, 20.0)),
            _Node("Window"),
        )
        assert _hit(com) == _found(button)
        assert com.parents_read == ["Save"]

    def test_the_element_at_the_point_is_taken_when_it_is_one(
        self, com: _FakeCom, clock: Any
    ) -> None:
        button = _Node("Button", "Save")
        com.at = _chain(button, _Node("Window"))
        assert _hit(com) == _found(button)
        assert com.parents_read == []

    @pytest.mark.parametrize("role", ["Button", "ScrollBar"])
    def test_an_element_outside_the_control_view_is_passed_over(
        self, com: _FakeCom, clock: Any, role: str
    ) -> None:
        """The control-view walk cannot have indexed it, so it neither wins nor stops."""
        row = _Node("ListItem", "Row")
        com.at = _chain(_Node(role, "ghost", control=False), row, _Node("Window"))
        assert _hit(com) == _found(row)

    def test_two_buttons_that_are_just_alike_are_told_apart(
        self, com: _FakeCom, clock: Any
    ) -> None:
        answers = []
        for number in (7, 7, 8):
            button = _Node("Button", "Delete", runtime_id=(42, number))
            com.at = _chain(_Node("Text", "Delete"), button, _Node("Window"))
            answers.append(_hit(com))
        first, again, other = answers
        assert first == again and first.itself == (42, 7)
        assert replace(other, itself=first.itself) == first != other

    @pytest.mark.parametrize("name", ["Delete", "\ue724"], ids=["named", "an icon"])
    def test_one_whose_identity_does_not_come_in_time_is_still_known_by_its_name(
        self, com: _FakeCom, clock: Any, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """Under Approve for me the name alone decides whether the person is asked."""

        def late(element: Any) -> Any:
            raise ffi.UiaTimedOut("a property read")

        monkeypatch.setattr(ffi, "runtime_id", late)
        says = {ffi.UIA_HelpTextPropertyId: "Delete"}
        button = _Node("Button", name, runtime_id=(42, 7), says=says)
        com.at = _chain(button, _Node("Window"))
        answer = _hit(com)
        assert isinstance(answer, point_click.PointHit)
        assert "Delete" in (answer.title, *answer.texts)
        assert answer.itself is None
        assert com.leaked() == []

    @pytest.mark.parametrize(
        ("vt", "value", "expected"),
        [
            (ffi.VT_ARRAY_I4, [42, 7], (42, 7)),
            (ffi.VT_ARRAY_I4, None, None),
            (ffi.VT_UNKNOWN, 0x1234, None),
        ],
        ids=["known", "not read", "not supported"],
    )
    def test_what_an_element_is_told_by(
        self, monkeypatch: pytest.MonkeyPatch, vt: int, value: Any, expected: Any
    ) -> None:
        asked: list[int] = []

        def read(_element: Any, prop_id: int) -> "tuple[int, int, Any]":
            asked.append(prop_id)
            return ffi.S_OK, vt, value

        monkeypatch.setattr(ffi, "prop_value_ex", read)
        assert ffi.runtime_id(object()) == expected
        assert asked == [ffi.UIA_RuntimeIdPropertyId]

    def test_an_unanswered_is_control_element_counts_as_a_control(
        self, com: _FakeCom, clock: Any
    ) -> None:
        """The property's default is True: only an explicit False passes an element."""
        button = _Node("Button", "Save", control=None)
        com.at = _chain(button, _Node("ListItem", "Row"), _Node("Window"))
        assert _hit(com) == _found(button)

    def test_reaching_the_root_is_no_control_there(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(_Node("Text", "label"), _Node("Pane", "body"), _Node("Window", "top"))
        assert _hit(com) == _no_control()
        assert com.parents_read == ["label", "body", "top"]

    def test_every_climb_runs_inside_the_dpi_scope(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(_Node("Edit", "a.txt"), _Node("ListItem", "a.txt"), _Node("Window"))
        _hit(com)
        assert com.calls and all(depth > 0 for _iface, _method, depth in com.calls)


_HELP, _FULL = ffi.UIA_HelpTextPropertyId, ffi.UIA_FullDescriptionPropertyId


class TestWhatAnIconSaysItDoes:
    """Its help text, or else its description, is told beside its name, which stays as it was read."""

    def test_the_ids_are_the_ones_of_the_system(self) -> None:
        assert (_HELP, _FULL) == (30013, 30159)

    @pytest.mark.parametrize("name", ["", "\u27a4", "\ue724"], ids=["none", "arrow", "icon font"])
    @pytest.mark.parametrize(
        ("says", "told"),
        [
            ({_HELP: "Send"}, ("Send",)),
            ({_HELP: "", _FULL: "Send"}, ("Send",)),
            ({_HELP: "\ue724", _FULL: "Send"}, ("Send",)),
            ({_HELP: ctypes.c_void_p(1), _FULL: None}, ()),
            ({}, ()),
        ],
        ids=["help", "description", "a sign as help", "not supported", "not known to the system"],
    )
    def test_a_button_with_no_word_in_its_name_is_told_by_them(
        self,
        com: _FakeCom,
        clock: Any,
        name: str,
        says: "dict[int, Any]",
        told: "tuple[str, ...]",
    ) -> None:
        button = _Node("Button", name, says=says)
        com.at = _chain(_Node("Image", "plane"), button, _Node("Window"))
        assert _hit(com) == replace(_found(button), texts=told)

    def test_beside_a_word_for_it_the_rest_is_not_read(self, com: _FakeCom, clock: Any) -> None:
        """A tooltip tells of more than the press."""
        more = "See how it looks before you send it."
        named = _Node("Button", "Preview", says={_HELP: more})
        com.at = _chain(named, _Node("Window"))
        assert _hit(com) == _found(named)
        assert com.read_live == []
        icon = _Node("Button", "\ue724", says={_HELP: "Preview", _FULL: more})
        com.at = _chain(icon, _Node("Window"))
        assert _hit(com) == replace(_found(icon), texts=("Preview",))
        assert com.read_live == [_HELP]

    def test_one_that_does_not_answer_in_time_refuses_the_click(
        self, com: _FakeCom, clock: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def late(element: Any, prop_id: int) -> Any:
            raise ffi.UiaTimedOut("a property read")

        monkeypatch.setattr(ffi, "prop_value_ex", late)
        com.at = _chain(_Node("Button"), _Node("Window"))
        with pytest.raises(stuck_windows.WindowNotResponding):
            _hit(com)
        assert com.leaked() == []


class TestTheStopSet:
    @pytest.mark.parametrize("role", sorted(point_hit_windows.STOP_ROLES))
    def test_a_stop_role_refuses_rather_than_pressing_around_it(
        self, com: _FakeCom, clock: Any, role: str
    ) -> None:
        com.at = _chain(_Node(role, "where"), _Node("ListItem", "Row"), _Node("Window"))
        assert _hit(com) == point_hit_windows.ERR_POINT_POSITIONAL.format(
            app=_APP.bundle_id, x=150, y=80, role=role
        )
        assert com.parents_read == []

    def test_a_stop_role_above_the_element_refuses_too(self, com: _FakeCom, clock: Any) -> None:
        """A thumb's label climbs to the slider, not past it to the pane's button."""
        com.at = _chain(
            _Node("Text", "50"), _Node("Slider", "Volume"), _Node("Button"), _Node("Window")
        )
        answer = _hit(com)
        assert isinstance(answer, str) and "is on a Slider" in answer

    def test_the_set_is_roles_the_walk_emits_and_none_it_presses(self) -> None:
        emitted = set(S.CONTROL_TYPE_ROLES.values())
        assert point_hit_windows.STOP_ROLES <= emitted
        assert not point_hit_windows.STOP_ROLES & POINT_CLICK_ROLES
        assert "Edit" not in point_hit_windows.STOP_ROLES


class TestTheClimbIsBounded:
    def test_by_depth(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(*(_Node("Pane", f"p{level}") for level in range(MAX_TREE_DEPTH_LIMIT + 5)))
        assert _hit(com) == _failed(
            f"no control it can press lies within {MAX_TREE_DEPTH_LIMIT} levels of it"
        )
        assert len(com.parents_read) == MAX_TREE_DEPTH_LIMIT

    def test_by_the_walks_deadline(self, com: _FakeCom, clock: ManualClock) -> None:
        com.at = _chain(
            _Node("Text", "a"), _Node("Pane", "b"), _Node("Pane", "c"), _Node("Button", "far")
        )
        com.on_parent = lambda: clock.advance(ffi.MAX_WALK_SECS + 1)
        assert _hit(com) == _failed("the controls around it did not answer within 10 s")
        assert com.parents_read == ["a"]


class TestEveryNativeFailureRefusesByName:
    def test_the_control_view_walker_fails(self, com: _FakeCom, clock: Any) -> None:
        com.walker_hr = _E_FAIL
        assert _hit(com) == _failed("the control view could not be read (0x80004005)")
        assert com.points == []

    def test_the_control_view_walker_is_null(self, com: _FakeCom, clock: Any) -> None:
        com.walker_null = True
        assert _hit(com) == _failed("the control view could not be read (0x00000000)")

    def test_the_hit_test_fails(self, com: _FakeCom, clock: Any) -> None:
        com.hit_hr = _E_FAIL
        assert _hit(com) == _failed("the hit test answered 0x80004005")

    def test_the_hit_test_finds_nothing(self, com: _FakeCom, clock: Any) -> None:
        com.at = None
        assert _hit(com) == _failed("the hit test found no element there")

    def test_a_parent_read_fails(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(
            _Node("Text", "a", parent_hr=_E_FAIL), _Node("ListItem", "Row"), _Node("Window")
        )
        assert _hit(com) == _failed("reading the control around it answered 0x80004005")


class TestTheAnswerIsInTheSnapshotsTerms:
    def test_the_title_is_the_name_as_the_walk_reads_it(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(_Node("Button", "  Save the\r\nfile  "), _Node("Window"))
        answer = _hit(com)
        assert isinstance(answer, PointHit)
        assert answer.title == S._text("  Save the\r\nfile  ") == "  Save the\r\nfile  "

    def test_the_frame_is_window_local(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(_Node("Button", "Save", rect=(150.0, 80.0, 296.0, 24.0)), _Node("Window"))
        answer = _hit(com)
        assert isinstance(answer, PointHit) and answer.frame == (50.0, 30.0, 296.0, 24.0)

    @pytest.mark.parametrize("rect", [(150.0, 80.0, 0.0, 0.0), None, (1.0, 2.0)])
    def test_an_unusable_rect_gives_no_frame(self, com: _FakeCom, clock: Any, rect: Any) -> None:
        com.at = _chain(_Node("Button", "Save", rect=rect), _Node("Window"))
        answer = _hit(com)
        assert isinstance(answer, PointHit) and answer.frame is None

    @pytest.mark.parametrize(("enabled", "expected"), [(False, False), (True, True), (None, True)])
    def test_only_an_explicit_false_is_disabled(
        self, com: _FakeCom, clock: Any, enabled: Any, expected: bool
    ) -> None:
        com.at = _chain(_Node("Button", "Save", enabled=enabled), _Node("Window"))
        answer = _hit(com)
        assert isinstance(answer, PointHit) and answer.enabled is expected

    @pytest.mark.parametrize(
        ("point", "pixel"),
        [((150.7, 80.2), (150, 80)), ((-100.5, 3.0), (-101, 3))],
        ids=["positive", "left-of-primary"],
    )
    def test_the_hit_test_asks_at_the_floor_pixel(
        self, com: _FakeCom, clock: Any, point: "tuple[float, float]", pixel: "tuple[int, int]"
    ) -> None:
        com.at = _chain(_Node("Button", "Save"), _Node("Window"))
        _hit(com, point=point)
        assert com.points == [pixel]

    def test_one_element_scope_cache_carries_every_read(self, com: _FakeCom, clock: Any) -> None:
        com.at = _chain(_Node("Edit", "a"), _Node("ListItem", "Row"), _Node("Window"))
        _hit(com)
        assert com.caches == [(point_hit_windows.HIT_PROPERTIES, ffi.TreeScope_Element)]


#: The record the point matched when it was resolved.
_MATCHED = ElementRec(index=9, role="Hyperlink", title="Docs")


class TestTheCheckAtThePress:
    def _confirm(self, com: _FakeCom, element: Any, itself: Any = None) -> Any:
        answer = point_hit_windows.confirm(_APP, _POINT, element, _MATCHED, itself)
        ffi.release(element)
        assert com.leaked() == [] and com.faults == []
        return answer

    def test_the_same_control_on_top_confirms(self, com: _FakeCom, clock: Any) -> None:
        row = _Node("ListItem", "Row")
        com.at = _chain(_Node("Edit", "a"), row, _Node("Window"))
        assert self._confirm(com, com.mint("element", row)) is None
        assert com.compared == [(row, row)]

    def test_one_just_like_it_in_its_place_and_with_its_number_does_not(
        self, com: _FakeCom, clock: Any
    ) -> None:
        """The row above went away after the point was matched: the lookup and the hit test
        both find the next one."""
        button = _Node("Button", "Delete", runtime_id=(42, 8))
        com.at = _chain(button, _Node("Window"))
        assert self._confirm(com, com.mint("element", button), (42, 8)) is None
        answer = self._confirm(com, com.mint("element", button), (42, 7))
        assert "is now Button, not element 9" in answer

    def test_another_control_on_top_is_named_with_the_record(
        self, com: _FakeCom, clock: Any
    ) -> None:
        """Both causes, both controls, and the measured recovery: on a fresh Edge window
        the first point click was refused here, and the same click again pressed. The one
        on top goes by its role: nothing around it was read that would tell a credential."""
        button, link = _Node("Button", "Overlay"), _Node("Hyperlink", "Docs")
        com.at = _chain(_Node("Text", "label"), button, _Node("Window"))
        assert self._confirm(com, com.mint("element", link)) == (
            "the control under (150, 80) in 'files.exe' is now Button, not "
            "element 9 (Hyperlink 'Docs') that the point matched a moment ago: the window "
            "changed, or the app's hit test first answered another control, so nothing was "
            "sent. Click the same point again, or address the control by element_index"
        )
        assert com.compared == [(button, link)]

    def test_the_press_check_never_answers_with_the_resolve_text(
        self, com: _FakeCom, clock: Any
    ) -> None:
        """The resolve text names only drift since the walk, so the two sites differ."""
        row, other = _Node("ListItem", "Row"), _Node("ListItem", "Row")
        com.at = _chain(row, _Node("Window"))
        answer = self._confirm(com, com.mint("element", other))
        assert answer != point_click.ERR_POINT_NOT_INDEXED.format(app=_APP.bundle_id, x=150, y=80)
        assert "is now ListItem, not element 9" in answer

    def test_an_unnamed_control_on_top_is_named_by_its_role(
        self, com: _FakeCom, clock: Any
    ) -> None:
        button, link = _Node("Button"), _Node("Hyperlink", "Docs")
        com.at = _chain(button, _Node("Window"))
        assert "is now Button, not element 9" in self._confirm(com, com.mint("element", link))

    def test_a_failed_comparison_refuses(self, com: _FakeCom, clock: Any) -> None:
        row = _Node("ListItem", "Row")
        com.at = _chain(row, _Node("Window"))
        com.compare_hr = _E_FAIL
        assert self._confirm(com, com.mint("element", row)) == _failed(
            "comparing it with the control about to be pressed answered 0x80004005"
        )

    def test_the_climbs_refusal_is_the_answer(self, com: _FakeCom, clock: Any) -> None:
        slider = _Node("Slider", "Volume")
        com.at = _chain(slider, _Node("Window"))
        answer = self._confirm(com, com.mint("element", slider))
        assert isinstance(answer, str) and "is on a Slider" in answer
        assert com.compared == []

    def test_the_callers_element_stays_the_callers(self, com: _FakeCom, clock: Any) -> None:
        row = _Node("ListItem", "Row")
        com.at = _chain(row, _Node("Window"))
        element = com.mint("element", row)
        point_hit_windows.confirm(_APP, _POINT, element, _MATCHED)
        assert com.refs_of(element) == 1
        ffi.release(element)
        assert com.leaked() == []

    def test_the_check_runs_inside_the_dpi_scope(self, com: _FakeCom, clock: Any) -> None:
        row = _Node("ListItem", "Row")
        com.at = _chain(row, _Node("Window"))
        self._confirm(com, com.mint("element", row))
        assert ("IUIAutomation", "CompareElements", 1) in com.calls


_NOT_RESPONDING = stuck_windows.ERR_NOT_RESPONDING.format(app=_APP.bundle_id)


class TestAWindowThatDoesNotAnswer:
    """The hit test runs inside the checks a walk runs first, and a call in it that times
    out is the not-responding refusal: nothing has been sent at either moment."""

    def test_the_hit_test_is_never_sent_to_a_window_that_does_not_answer(
        self, com: _FakeCom, clock: Any
    ) -> None:
        com.responds = False
        com.at = _chain(_Node("ListItem", "Row"), _Node("Window"))
        with pytest.raises(stuck_windows.WindowNotResponding) as refused:
            point_hit_windows.hit(_APP, _POINT, origin=_ORIGIN)
        assert str(refused.value) == _NOT_RESPONDING
        assert com.calls == [] and com.caches == []
        assert _APP.window_id not in stuck_windows._held

    def test_a_hit_test_that_times_out_is_not_responding(self, com: _FakeCom, clock: Any) -> None:
        com.hit_hr = ffi.UIA_E_TIMEOUT
        with pytest.raises(stuck_windows.WindowNotResponding) as refused:
            point_hit_windows.hit(_APP, _POINT, origin=_ORIGIN)
        assert str(refused.value) == _NOT_RESPONDING
        assert com.leaked() == [] and com.faults == []

    def test_a_parent_read_that_times_out_is_not_responding(
        self, com: _FakeCom, clock: Any
    ) -> None:
        com.at = _chain(
            _Node("Text", "a", parent_hr=ffi.UIA_E_TIMEOUT),
            _Node("ListItem", "Row"),
            _Node("Window"),
        )
        with pytest.raises(stuck_windows.WindowNotResponding) as refused:
            point_hit_windows.hit(_APP, _POINT, origin=_ORIGIN)
        assert str(refused.value) == _NOT_RESPONDING
        assert com.leaked() == [] and com.faults == []

    def test_a_comparison_that_times_out_leaves_to_the_lookups_checks(
        self, com: _FakeCom, clock: Any
    ) -> None:
        """``confirm`` runs inside the driver's lookup, whose checks name the refusal."""
        row = _Node("ListItem", "Row")
        com.at = _chain(row, _Node("Window"))
        com.compare_hr = ffi.UIA_E_TIMEOUT
        element = com.mint("element", row)
        with pytest.raises(ffi.UiaTimedOut):
            point_hit_windows.confirm(_APP, _POINT, element, _MATCHED)
        with pytest.raises(stuck_windows.WindowNotResponding) as refused:
            with S._answering(_APP):
                point_hit_windows.confirm(_APP, _POINT, element, _MATCHED)
        assert str(refused.value) == _NOT_RESPONDING
        ffi.release(element)
        assert com.leaked() == [] and com.faults == []


class TestTheSlots:
    @pytest.mark.parametrize(
        ("row", "slot"),
        [
            (("IUIAutomation", "CompareElements"), 3),
            (("IUIAutomation", "ElementFromPointBuildCache"), 11),
            (("IUIAutomation", "get_ControlViewWalker"), 14),
            (("IUIAutomationTreeWalker", "GetParentElementBuildCache"), 9),
        ],
    )
    def test_the_hit_test_dispatches_through_its_declared_slot(
        self, row: "tuple[str, str]", slot: int
    ) -> None:
        assert ffi._VTABLE[row][0] == slot

    def test_the_point_is_passed_by_value(self) -> None:
        argtypes = ffi._VTABLE[("IUIAutomation", "ElementFromPointBuildCache")][2]
        assert argtypes[0] is ffi.POINT

    def test_compare_returns_a_four_byte_bool(self) -> None:
        argtypes = ffi._VTABLE[("IUIAutomation", "CompareElements")][2]
        assert ctypes.sizeof(argtypes[2]._type_) == 4

    def test_is_control_element_is_its_own_property_id(self) -> None:
        """30017 is IsContentElement, False on control-view elements such as a ScrollBar."""
        assert ffi.UIA_IsControlElementPropertyId == 30016
        assert ffi.UIA_IsControlElementPropertyId in point_hit_windows.HIT_PROPERTIES
