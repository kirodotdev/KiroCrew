"""The Windows element lookup ends its walk at the element it wants, and leaks nothing.

An element action re-walks the window to find the element the model named
(``snapshot_windows.addressed``), at the driver's ceiling of 5,000 nodes. Before the
walk had a ``stop`` callback, finding element 5 walked the whole window first, so a
click on the first button of a large page paid for every node after it. The walk now
stops at the position the model's walk reached the element at (``walk_position``).

These tests run the real ``walk_bounded``, ``_cached_children``, ``add_ref``,
``release`` and ``release_all`` against a fake COM installed at the
``windows_ffi.vcall`` seam. Every object it hands out has a reference count, so a
leaked element, a double release and a read off a released element are all visible.
They run on every platform, because the fake replaces the only native call.
"""

from __future__ import annotations

import contextlib
import ctypes
from dataclasses import dataclass, field
from typing import Any

import pytest

from kiro_crew.computer_use import lookup_drift
from kiro_crew.computer_use import snapshot_windows as S
from kiro_crew.computer_use import stuck_windows, windows_desktop, windows_driver
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    DEFAULT_TEXT_LIMIT,
    AppRef,
    ClickRequest,
    ElementRec,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock

_CT = {role: control_type for control_type, role in S.CONTROL_TYPE_ROLES.items()}
_APP = AppRef(name="fixture", pid=1, bundle_id="fixture.exe", window_id=0x77, window_title="F")


@dataclass(eq=False)
class _Node:
    """One control in the fake window."""

    role: str
    name: str = ""
    value: str = ""
    secure: bool = False
    children: list["_Node"] = field(default_factory=list)


@dataclass(eq=False)
class _Obj:
    """One COM object: an element over a node, a cache request, or a child array."""

    kind: str
    node: "_Node | None" = None
    items: "list[_Node]" = field(default_factory=list)
    refs: int = 1


class _FakeCom:
    """COM objects behind integer addresses, with a reference count on each.

    ``BuildUpdatedCache`` hands back a new cached element, ``GetCachedChildren`` a new
    array, and ``GetElement`` a new element for that child, each owned by the caller
    with one reference, as UIA does. A Release past zero, or any call on an object
    already released, is recorded in ``faults`` rather than raised, because
    ``windows_ffi.release`` swallows exceptions.
    """

    def __init__(self) -> None:
        self._objects: dict[int, _Obj] = {}
        self._next = 0x1000
        self.faults: list[str] = []
        self.child_reads = 0
        self.secure_reads: list[str] = []
        # Frozen, so the walk's ten-second deadline cannot fire on a slow worker; each
        # child read moves it on by ``read_cost``.
        self.clock = ManualClock(monotonic_start=0.0)
        self.read_cost = 0.0

    def mint(self, kind: str, node: "_Node | None" = None, items: "list[_Node] | None" = None):
        address = self._next
        self._next += 0x10
        self._objects[address] = _Obj(kind, node, list(items or ()))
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

    def leaked(self) -> list[str]:
        return [
            f"{obj.kind} {obj.node.name if obj.node else ''!r} holds {obj.refs}"
            for obj in self._objects.values()
            if obj.refs > 0
        ]

    def vcall(self, ptr: Any, interface: str, method: str):
        def call(this: Any, *args: Any) -> int:
            obj = self._live(ptr)
            if obj is None:
                return 0
            if method == "AddRef":
                obj.refs += 1
                return obj.refs
            if method == "Release":
                obj.refs -= 1
                return obj.refs
            if method == "BuildUpdatedCache":
                self.child_reads += 1
                self.clock.advance(self.read_cost)
                args[1]._obj.value = self.mint("element", obj.node).value
            elif method == "GetCachedChildren":
                if obj.node is not None and obj.node.children:
                    args[0]._obj.value = self.mint("array", items=obj.node.children).value
            elif method == "get_Length":
                args[0]._obj.value = len(obj.items)
            elif method == "GetElement":
                args[1]._obj.value = self.mint("element", obj.items[args[0]]).value
            else:
                raise AssertionError(f"unexpected COM call {interface}::{method}")
            return ffi.S_OK

        return call

    def cached_prop(self, element: Any, prop_id: int) -> Any:
        node = self.node_of(element)
        return {
            ffi.UIA_ControlTypePropertyId: _CT[node.role],
            ffi.UIA_NamePropertyId: node.name,
            ffi.UIA_ValueValuePropertyId: node.value,
        }.get(prop_id)

    def secure_read(self, element: Any) -> bool:
        node = self.node_of(element)
        self.secure_reads.append(node.name)
        return node.secure


@pytest.fixture(name="com")
def com_fixture(monkeypatch) -> _FakeCom:
    """The fake COM behind every native call the lookup and the snapshot make."""
    fake = _FakeCom()

    def prop_value_ex(element: Any, prop_id: int):
        assert prop_id == ffi.UIA_IsPasswordPropertyId
        return ffi.S_OK, ffi.VT_BOOL, fake.secure_read(element)

    monkeypatch.setattr(ffi, "vcall", fake.vcall)
    monkeypatch.setattr(ffi, "cached_prop", fake.cached_prop)
    monkeypatch.setattr(ffi, "is_secure_element", fake.secure_read)
    monkeypatch.setattr(ffi, "prop_value_ex", prop_value_ex)
    monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
    monkeypatch.setattr(ffi, "window_is_live", lambda hwnd: True)
    monkeypatch.setattr(ffi, "window_responds", lambda hwnd: True)
    monkeypatch.setattr(ffi, "window_bounds", lambda hwnd: (0.0, 0.0, 800.0, 600.0))
    monkeypatch.setattr(ffi, "window_text", lambda hwnd: "Fixture")
    monkeypatch.setattr(ffi, "create_cache_request", lambda **kwargs: fake.mint("cache"))
    fake.clock.install(monkeypatch, ffi)
    return fake


def _window(com: _FakeCom, root: _Node, monkeypatch) -> None:
    monkeypatch.setattr(ffi, "element_from_hwnd", lambda hwnd: com.mint("element", root))


def _wide() -> _Node:
    """Ten rows, each with fifty items: 510 nodes, and rows 0 to 9 are walked first.

    Listed in containment order, row N is index 51 * N, its items right after it.
    """
    return _Node(
        "Window",
        "root",
        children=[
            _Node(
                "Button",
                f"Row {row}",
                children=[_Node("ListItem", f"Row {row} item {item}") for item in range(50)],
            )
            for row in range(10)
        ],
    )


def _mixed() -> _Node:
    """Wrappers that take no index, a secure node kept without a name, and deep rows."""
    return _Node(
        "Window",
        "root",
        children=[
            _Node("Button", "Save"),
            _Node(
                "Pane",
                children=[
                    _Node("Edit", "User"),
                    _Node("Edit", "Password", secure=True),
                    _Node("Custom", secure=True),
                    _Node("Group", children=[_Node("Text", "Deep"), _Node("Pane")]),
                ],
            ),
            _Node(
                "Group",
                "Toolbar",
                children=[_Node("Button", f"Tool {n}") for n in range(4)]
                + [_Node("Pane", children=[_Node("Text", f"Note {n}") for n in range(3)])],
            ),
            _Node("Custom"),
            _Node("Button", "Close"),
        ],
    )


def _walk(com: _FakeCom, root: _Node, **kwargs: Any) -> tuple[ffi.WalkResult, Any, Any]:
    root_ptr, cache = com.mint("element", root), com.mint("cache")
    budget = dict(max_nodes=5000, max_depth=128, max_children_per_node=512)
    budget.update(kwargs)
    return ffi.walk_bounded(root_ptr, cache, **budget), root_ptr, cache


def _names(com: _FakeCom, walk: ffi.WalkResult) -> list[str]:
    return [com.node_of(element).name for element in walk.elements]


class TestTheWalkStopsWhereItsCallerSays:
    """``walk_bounded``'s ``stop``: asked about each element in order, ends the walk on True."""

    def test_stop_sees_every_element_in_walk_order_and_changes_nothing_else(self, com) -> None:
        plain, *owned_plain = _walk(com, _mixed())
        seen: list[str] = []
        asked, *owned_asked = _walk(com, _mixed(), stop=lambda e: seen.append(com.node_of(e).name))
        assert seen == _names(com, asked) == _names(com, plain)
        assert asked.parents == plain.parents
        assert (asked.truncated, asked.depth_truncated) == (plain.truncated, plain.depth_truncated)
        for walk, owned in ((plain, owned_plain), (asked, owned_asked)):
            ffi.release_all(walk.elements)
            ffi.release_all(owned)
        assert com.leaked() == [] and com.faults == []

    def test_a_stop_ends_the_walk_at_that_element_and_marks_it_truncated(self, com) -> None:
        """Truncated, because a stopped walk did not see the whole tree."""
        walk, *owned = _walk(com, _wide(), stop=lambda e: com.node_of(e).name == "Row 3")
        assert _names(com, walk) == ["Row 0", "Row 1", "Row 2", "Row 3"]
        assert walk.truncated is True
        assert com.child_reads == 1, "the walk read the children of a node past the stop"
        ffi.release_all(walk.elements)
        ffi.release_all(owned)
        assert com.leaked() == [], "the stopped element's later siblings were not released"
        assert com.faults == []

    def test_a_stop_that_raises_releases_every_reference_it_held(self, com) -> None:
        def stop(element: Any) -> bool:
            if com.node_of(element).name == "Row 3":
                raise RuntimeError("stop failed")
            return False

        root_ptr, cache = com.mint("element", _wide()), com.mint("cache")
        with pytest.raises(RuntimeError, match="stop failed"):
            ffi.walk_bounded(
                root_ptr, cache, max_nodes=5000, max_depth=128, max_children_per_node=512, stop=stop
            )
        ffi.release_all([root_ptr, cache])
        assert com.leaked() == [] and com.faults == []


class TestTheLookupStopsAtItsIndex:
    """``addressed`` ends the walk once it reaches ``rec.walk_position``."""

    def test_row_5_is_found_without_walking_the_rest_of_the_window(self, com, monkeypatch) -> None:
        _window(com, _wide(), monkeypatch)
        rec = ElementRec(index=255, role="Button", title="Row 5", walk_position=5)
        with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
            assert com.node_of(element).name == "Row 5"
        # One child read: the window's own. No row's fifty items were fetched, and no
        # secure flag was read live, as a press writes no value.
        assert com.child_reads == 1
        assert com.secure_reads == []
        assert com.leaked() == [] and com.faults == []

    def test_a_missing_index_still_walks_to_the_ceiling_and_is_refused(
        self, com, monkeypatch
    ) -> None:
        _window(com, _wide(), monkeypatch)
        rec = ElementRec(index=510, role="ListItem", title="Row 9 item 49", walk_position=510)
        with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
            assert lookup_drift.fact_of(element) == lookup_drift.DriftFact(510, None)
        # The window's, each row's and each item's children were asked for.
        assert com.child_reads == 511
        assert com.leaked() == [] and com.faults == []

    def test_a_walk_its_time_limit_ended_before_the_position_is_not_drift(
        self, com, monkeypatch
    ) -> None:
        """The walk stopped short of the position, so it says nothing about what is there.

        Reading the window's own children takes the whole time limit, so the walk ends
        before the first row's items, where the record sits. The action refuses as not
        responding, with every reference released, rather than as "no element there".
        """
        _window(com, _wide(), monkeypatch)
        com.read_cost = ffi.MAX_WALK_SECS
        rec = ElementRec(index=1, role="ListItem", title="Row 0 item 0", walk_position=10)
        with pytest.raises(stuck_windows.WindowNotResponding):
            with S.addressed(_APP, rec, WindowsBackend._action_budget()):
                pass
        assert com.child_reads == 1
        assert com.leaked() == [] and com.faults == []

        result = WindowsBackend().click(
            _APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY), budget=SnapshotRequest()
        )
        assert result.ok is False
        assert lookup_drift.fact_of(result) is None
        assert result.text == stuck_windows.ERR_NOT_RESPONDING.format(app=_APP.bundle_id)
        assert com.leaked() == [] and com.faults == []

    def test_another_control_at_the_index_is_refused_where_the_walk_stopped(
        self, com, monkeypatch
    ) -> None:
        """The role and name check runs on the element the walk stopped at."""
        _window(com, _wide(), monkeypatch)
        rec = ElementRec(index=255, role="Button", title="Row 6", walk_position=5)
        with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
            fact = lookup_drift.fact_of(element)
            assert fact is not None and fact.now.title == "Row 5"
        assert com.child_reads == 1
        assert com.leaked() == [] and com.faults == []

    def test_a_field_that_masks_its_value_now_still_refuses_a_write(self, com, monkeypatch) -> None:
        root = _Node("Window", "root", children=[_Node("Edit", "User"), _Node("Edit", "PIN")])
        _window(com, root, monkeypatch)
        rec = ElementRec(index=1, role="Edit", title="PIN", walk_position=1)
        root.children[1].secure = True
        with pytest.raises(S.SecureTargetError):
            with S.addressed(_APP, rec, WindowsBackend._action_budget(), for_write=True):
                pass
        assert com.leaked() == [] and com.faults == []

    @pytest.mark.parametrize(
        "model_budget",
        [
            SnapshotRequest(),
            SnapshotRequest(max_nodes=9, max_depth=2),
        ],
        ids=["default", "small"],
    )
    def test_every_index_names_the_control_the_model_was_shown(
        self, com, monkeypatch, model_budget
    ) -> None:
        """Each record resolves to its own node.

        The model's tree is walked at its own budget and the lookup at the driver's
        ceiling, as in production. Every name in the fixture is distinct, so a lookup
        that numbered one node differently would land on a node whose name differs
        from the record's, and the role and name check would refuse it.
        """
        _window(com, _mixed(), monkeypatch)
        snapshot = S.build_snapshot(_APP, model_budget)
        assert len(snapshot.elements) >= 5
        assert any(rec.secure and not rec.title for rec in snapshot.elements)
        for rec in snapshot.elements:
            with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
                assert element is not None, f"index {rec.index} ({rec.title!r}) not found"
                node = com.node_of(element)
                assert (node.role, node.name) == (rec.role, rec.title)
        assert com.leaked() == [] and com.faults == []

    @pytest.mark.parametrize(
        "text_limit", [8, DEFAULT_TEXT_LIMIT + 100], ids=["below-default", "above-default"]
    )
    def test_a_long_name_resolves_at_the_text_limit_the_model_was_shown(
        self, com, monkeypatch, text_limit
    ) -> None:
        """The lookup clips the live name where the model's walk clipped ``rec.title``.

        A name longer than the model's limit is shown clipped. Clipped at any other
        length, the name the lookup reads differs from that title, so a click on an
        unchanged control is refused as drift.
        """
        long_name = " ".join(f"part {n}" for n in range(120))
        assert len(long_name) > DEFAULT_TEXT_LIMIT + 100
        root = _Node(
            "Window", "root", children=[_Node("Button", "Open"), _Node("Button", long_name)]
        )
        _window(com, root, monkeypatch)
        model_budget = SnapshotRequest(text_limit=text_limit)
        rec = S.build_snapshot(_APP, model_budget).elements[1]
        assert rec.title == long_name[:text_limit]
        invoked: list[str] = []

        def invoke(element: Any) -> int:
            invoked.append(com.node_of(element).name)
            return ffi.S_OK

        monkeypatch.setattr(ffi, "invoke_element", invoke)
        result = WindowsBackend().click(
            _APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY), budget=model_budget
        )
        assert result.ok, result.text
        assert invoked == [long_name]
        assert com.leaked() == [] and com.faults == []


_TEXT_LIMIT = 37


def _element_verbs(budget: SnapshotRequest) -> "dict[str, Any]":
    """Every Windows verb that resolves an index, each called with the model's *budget*."""
    rec = ElementRec(index=1, role="Button", title="Save")
    actions = {
        f"perform_action:{action}": (
            lambda backend, action=action: backend.perform_action(_APP, rec, action, budget=budget)
        )
        for action in windows_driver.SUPPORTED_ACTIONS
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


@pytest.mark.parametrize("verb", sorted(_element_verbs(SnapshotRequest())))
def test_every_element_verb_looks_up_at_the_models_text_limit_and_depth(
    monkeypatch, verb: str
) -> None:
    """Each verb hands its lookup the model's text limit and depth, and the ceiling's node cap."""
    seen: list[SnapshotRequest] = []

    @contextlib.contextmanager
    def gone(app: AppRef, rec: ElementRec, req: SnapshotRequest, *, for_write: bool = False):
        seen.append(req)
        yield lookup_drift.refused(rec.index, None)

    @contextlib.contextmanager
    def gone_chain(app: AppRef, rec: ElementRec, req: SnapshotRequest):
        seen.append(req)
        yield lookup_drift.refused(rec.index, None)

    monkeypatch.setattr(S, "addressed", gone)
    # type_text asks the input desktop before its lookup: answer as off Windows.
    monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: None)
    # A scroll looks its element up with the containers around it.
    monkeypatch.setattr(S, "addressed_chain", gone_chain)
    model = SnapshotRequest(text_limit=_TEXT_LIMIT, max_depth=9)
    result = _element_verbs(model)[verb](WindowsBackend())
    assert not result.ok
    ceiling = WindowsBackend._action_budget()
    assert [(r.text_limit, r.max_nodes, r.max_depth) for r in seen] == [
        (_TEXT_LIMIT, ceiling.max_nodes, model.max_depth)
    ]
