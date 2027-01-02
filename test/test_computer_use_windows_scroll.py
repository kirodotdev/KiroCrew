"""A Windows scroll goes through the nearest scroller and says what moved.

``computer_scroll`` names an element, and the element a model reads is often not the
one that scrolls (a file is a ``ListItem`` inside the ``List`` that scrolls). The driver
scrolls the element itself when its cached ``IsScrollPatternAvailable`` is True and the
axis scrolls there, otherwise its nearest container that scrolls on that axis, read
from the lookup's own walk, and the result names what scrolled and the position before
and after. The position read after the pages is the scroll's Effect fact: it goes
through the scroller the pages went to, so a position that moved is matched, one that
stayed is unchanged, and one that cannot be read is inconclusive, and no text says
what the Effect line says.

These tests run the real lookup (``walk_bounded`` and its ``parents``), the real
``scroll_percent`` and ``scroll_element`` and the real driver against a fake COM at the
``windows_ffi.vcall`` seam. Each fake object carries a reference count, so a leaked
pattern or element is visible, and every COM method the code calls is recorded, so a
scroll-into-view call would be too. They run on every platform.
"""

from __future__ import annotations

import contextlib
import ctypes
from dataclasses import dataclass, field
from typing import Any

import pytest

from kiro_crew.computer_use import effect, lookup_drift, served_call
from kiro_crew.computer_use import snapshot_windows as S
from kiro_crew.computer_use import stuck_windows, windows_driver
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    AppRef,
    EffectFact,
    ElementRec,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock

_CT = {role: control_type for control_type, role in S.CONTROL_TYPE_ROLES.items()}
_APP = AppRef(name="files", pid=7, bundle_id="files.exe", window_id=0x51, window_title="Files")
_E_FAIL = -2147467259
#: ``UIA_E_ELEMENTNOTAVAILABLE``, what a fetch on a torn-down element answers.
_E_ELEMENT_GONE = 0x80040201 - (1 << 32)
_NO = ffi.UIA_ScrollPatternNoScroll
_MOVED = EffectFact(readback=READBACK_MATCHED, same_handle=True)
_STAYED = EffectFact(readback=READBACK_UNCHANGED, same_handle=True)
_UNREAD = EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)
#: Words that would say in the driver's text what the Effect line says: every value and
#: reason, plus the stems of the sentences the line replaced.
_ECHOES = (
    *effect.VALUES,
    *effect.REASONS,
    "confirm",
    "no change",
    "nothing moved",
    "refreshed",
    "read back",
)


@dataclass(eq=False)
class _Node:
    """One control. ``v`` and ``h`` are its live scroll percents; ``None`` means no pattern."""

    role: str
    name: str = ""
    children: list["_Node"] = field(default_factory=list)
    secure: bool = False
    #: The cached ``IsScrollPatternAvailable``: True, False, or None for no answer.
    avail: Any = None
    v: "float | None" = None
    h: "float | None" = None
    #: How far one page moves an axis. Zero is a provider that accepts and ignores.
    step: float = 25.0
    #: The 1-based page whose ``Scroll`` answers E_FAIL.
    fail_page: "int | None" = None
    #: The HRESULT every position read answers.
    read_hr: int = ffi.S_OK
    #: The HRESULT ``GetCurrentPattern`` answers, a failure with no pattern set.
    fetch_hr: int = ffi.S_OK
    #: A position read after the first page lands answers E_FAIL.
    unreadable_after: bool = False
    #: How many position reads after a page still answer the old position. A page sent before
    #: that counts from the old one, as in a browser. The first *quick* pages are not late.
    late: int = 0
    quick: int = 0
    unread: int = 0
    coming: "tuple[float | None, float | None]" = (None, None)
    pages: int = 0
    #: The first page makes it longer: what it was until then is this part of it.
    was_part: float = 1.0


def _scroller(role: str, name: str = "", *, v: float = _NO, h: float = _NO, **kw: Any) -> _Node:
    """A node that caches True for the pattern and offers it live."""
    return _Node(role, name, avail=True, v=v, h=h, **kw)


@dataclass(eq=False)
class _Obj:
    kind: str
    node: "_Node | None" = None
    items: "list[_Node]" = field(default_factory=list)
    refs: int = 1


class _FakeCom:
    """COM objects behind integer addresses, each with a reference count."""

    def __init__(self) -> None:
        self._objects: dict[int, _Obj] = {}
        self._next = 0x2000
        self.faults: list[str] = []
        self.calls: list[tuple[str, str]] = []
        self.child_reads = 0
        #: ``(node name, horizontal amount, vertical amount)`` per ``Scroll``.
        self.scrolled: list[tuple[str, int, int]] = []
        self.pattern_ids: list[int] = []
        # Frozen, so the walk's ten-second deadline cannot fire on a slow worker.
        self.clock = ManualClock(monotonic_start=0.0)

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
            self.calls.append((interface, method))
            obj = self._live(ptr)
            if obj is None:
                return 0
            node = obj.node
            if method == "AddRef":
                obj.refs += 1
                return obj.refs
            if method == "Release":
                obj.refs -= 1
                return obj.refs
            if method == "BuildUpdatedCache":
                self.child_reads += 1
                args[1]._obj.value = self.mint("element", node).value
            elif method == "GetCachedChildren":
                if node is not None and node.children:
                    args[0]._obj.value = self.mint("array", items=node.children).value
            elif method == "get_Length":
                args[0]._obj.value = len(obj.items)
            elif method == "GetElement":
                args[1]._obj.value = self.mint("element", obj.items[args[0]]).value
            elif method == "GetCurrentPattern":
                self.pattern_ids.append(args[0])
                assert node is not None
                if node.fetch_hr != ffi.S_OK:
                    return node.fetch_hr
                if args[0] == ffi.UIA_ScrollPatternId and node.v is not None:
                    args[1]._obj.value = self.mint("pattern", node).value
            elif method in (
                "get_CurrentVerticalScrollPercent",
                "get_CurrentHorizontalScrollPercent",
            ):
                assert node is not None
                if node.unreadable_after and node.pages:
                    return _E_FAIL
                vertical = method == "get_CurrentVerticalScrollPercent"
                args[0]._obj.value = node.v if vertical else node.h
                if node.unread:
                    node.unread -= 1
                    if not node.unread:
                        node.h, node.v = node.coming
                return node.read_hr
            elif method == "Scroll":
                assert node is not None
                node.pages += 1
                self.scrolled.append((node.name, args[0], args[1]))
                if node.pages == node.fail_page:
                    return _E_FAIL
                h, v = _moved(node.h, args[0], node.step), _moved(node.v, args[1], node.step)
                part = node.was_part if node.pages == 1 else 1.0
                node.coming = (_part(h, part), _part(v, part))
                node.unread = node.late if node.pages > node.quick else 0
                if not node.unread:
                    node.h, node.v = node.coming
            else:
                raise AssertionError(f"unexpected COM call {interface}::{method}")
            return ffi.S_OK

        return call

    def cached_prop(self, element: Any, prop_id: int) -> Any:
        node = self.node_of(element)
        return {
            ffi.UIA_ControlTypePropertyId: _CT[node.role],
            ffi.UIA_NamePropertyId: node.name,
            ffi.UIA_IsScrollPatternAvailablePropertyId: node.avail,
        }.get(prop_id)


def _moved(percent: "float | None", amount: int, step: float) -> "float | None":
    if percent is None or percent == _NO or amount == ffi.ScrollAmount_NoAmount:
        return percent
    if amount == ffi.ScrollAmount_LargeIncrement:
        return min(100.0, percent + step)
    return max(0.0, percent - step)


def _part(percent: "float | None", part: float) -> "float | None":
    return percent if percent in (None, _NO) else percent * part


@pytest.fixture
def com(monkeypatch) -> _FakeCom:
    """The fake COM behind every native call the lookup, the snapshot and a scroll make."""
    fake = _FakeCom()

    def prop_value_ex(element: Any, prop_id: int):
        assert prop_id == ffi.UIA_IsPasswordPropertyId
        return ffi.S_OK, ffi.VT_BOOL, fake.node_of(element).secure

    def no_native_library() -> None:
        raise AssertionError("a scroll reached a flat Win32 call (SendInput, focus)")

    monkeypatch.setattr(ffi, "vcall", fake.vcall)
    monkeypatch.setattr(ffi, "cached_prop", fake.cached_prop)
    monkeypatch.setattr(ffi, "is_secure_element", lambda e: fake.node_of(e).secure)
    monkeypatch.setattr(ffi, "prop_value_ex", prop_value_ex)
    monkeypatch.setattr(ffi, "_libraries", no_native_library)
    monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
    monkeypatch.setattr(ffi, "window_is_live", lambda hwnd: True)
    monkeypatch.setattr(ffi, "window_responds", lambda hwnd: True)
    monkeypatch.setattr(ffi, "window_bounds", lambda hwnd: (0.0, 0.0, 800.0, 600.0))
    monkeypatch.setattr(ffi, "window_text", lambda hwnd: "Files")
    monkeypatch.setattr(ffi, "create_cache_request", lambda **kwargs: fake.mint("cache"))
    fake.clock.install(monkeypatch, ffi)
    fake.clock.install(monkeypatch, effect)
    return fake


def _window(com: _FakeCom, monkeypatch, *children: _Node) -> _Node:
    root = _Node("Window", "root", children=list(children))
    monkeypatch.setattr(ffi, "element_from_hwnd", lambda hwnd: com.mint("element", root))
    return root


def _rec(title: str) -> ElementRec:
    """The record the model was shown for *title*, from the real snapshot walk."""
    return next(
        rec for rec in S.build_snapshot(_APP, SnapshotRequest()).elements if rec.title == title
    )


def _scroll(com: _FakeCom, title: str, direction: str = "down", pages: float = 1):
    result = WindowsBackend().scroll(_APP, _rec(title), direction, pages)
    assert com.leaked() == [] and com.faults == []
    return result


class TestTheScrollerIsTheNearestOneThatScrollsOnThatAxis:
    def test_an_element_that_scrolls_scrolls_itself(self, com, monkeypatch) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0))
        result = _scroll(com, "Body")
        assert result.ok, result.text
        assert result.text == "scrolled element 0 down 1 page(s): vertical position 0% -> 25%"
        assert result.effect == _MOVED
        assert [name for name, *_ in com.scrolled] == ["Body"]

    def test_a_non_scrolling_child_of_a_list_scrolls_the_list(self, com, monkeypatch) -> None:
        files = _scroller(
            "List",
            "Files",
            v=0.0,
            children=[_Node("ListItem", "a.txt", avail=False), _Node("ListItem", "b.txt")],
        )
        _window(com, monkeypatch, files)
        result = _scroll(com, "b.txt")
        assert result.ok, result.text
        assert result.text == (
            "scrolled element 0 (List, the nearest container of element 2 that scrolls "
            "vertically) down 1 page(s): vertical position 0% -> 25%"
        )
        assert [name for name, *_ in com.scrolled] == ["Files"]

    def test_the_nearer_of_two_scrollers_wins(self, com, monkeypatch) -> None:
        inner = _scroller("List", "Files", v=0.0, children=[_Node("ListItem", "a.txt")])
        _window(com, monkeypatch, _scroller("Pane", "Page", v=0.0, children=[inner]))
        result = _scroll(com, "a.txt")
        assert result.ok, result.text
        assert [name for name, *_ in com.scrolled] == ["Files"]
        assert "element 1 (List, the nearest container of element 2" in result.text

    @pytest.mark.parametrize(
        ("direction", "scrolled", "named"),
        [
            (
                "down",
                "Doc",
                "element 0 (Document, the nearest container of element 2 that "
                "scrolls vertically)",
            ),
            (
                "right",
                "Strip",
                "element 1 (List, the nearest container of element 2 that " "scrolls horizontally)",
            ),
        ],
    )
    def test_the_choice_is_per_axis(self, com, monkeypatch, direction, scrolled, named) -> None:
        """A scroll down passes a nearer container that scrolls only sideways."""
        strip = _scroller("List", "Strip", h=0.0, children=[_Node("ListItem", "a.txt")])
        _window(com, monkeypatch, _scroller("Document", "Doc", v=0.0, children=[strip]))
        result = _scroll(com, "a.txt", direction)
        assert result.ok, result.text
        assert [name for name, *_ in com.scrolled] == [scrolled]
        assert named in result.text

    def test_an_unnamed_wrapper_is_named_by_its_role(self, com, monkeypatch) -> None:
        """A wrapper the snapshot elides has no index and no name, only a role."""
        _window(com, monkeypatch, _scroller("Pane", v=0.0, children=[_Node("Text", "Hello")]))
        result = _scroll(com, "Hello")
        assert result.ok, result.text
        assert result.text.startswith(
            "scrolled an unnamed Pane with no index (the nearest container of element 0 "
            "that scrolls vertically) down 1 page(s): vertical position 0% -> "
        )

    def test_a_cached_flag_with_no_live_pattern_is_passed_over(self, com, monkeypatch) -> None:
        """Nothing was attempted on it, so the next container out is asked."""
        stale = _Node("List", "Files", avail=True, children=[_Node("ListItem", "a.txt")])
        _window(com, monkeypatch, _scroller("Pane", "Page", v=0.0, children=[stale]))
        result = _scroll(com, "a.txt")
        assert result.ok, result.text
        assert [name for name, *_ in com.scrolled] == ["Page"]

    def test_a_container_that_cannot_scroll_costs_no_live_call(self, com, monkeypatch) -> None:
        """Only a cached True makes a candidate, so the rest need no pattern probe."""
        files = _Node("List", "Files", avail=False, children=[_Node("ListItem", "a.txt")])
        _window(com, monkeypatch, _Node("Pane", "Page", children=[files]))
        result = _scroll(com, "a.txt")
        assert not result.ok
        assert com.pattern_ids == []


class TestRefusals:
    @pytest.mark.parametrize("avail", [False, None], ids=["cached-false", "no-answer"])
    def test_no_scroller_on_the_path_refuses(self, com, monkeypatch, avail) -> None:
        files = _Node("List", "Files", avail=avail, children=[_Node("ListItem", "a.txt")])
        _window(com, monkeypatch, files)
        result = _scroll(com, "a.txt")
        assert result.ok is False
        assert result.text == windows_driver._ERR_NO_SCROLL.format(
            index=1, app="files.exe", direction="down"
        )
        assert "nor any container" in result.text
        assert com.scrolled == []

    def test_an_axis_that_scrolls_nowhere_refuses(self, com, monkeypatch) -> None:
        """A container that scrolls only sideways is no scroller for a scroll down."""
        _window(com, monkeypatch, _scroller("List", "Strip", h=0.0, children=[_Node("Text", "a")]))
        result = _scroll(com, "a")
        assert result.ok is False and "can scroll down" in result.text
        assert com.scrolled == []

    def test_a_failed_position_read_refuses_and_tries_nothing_further_out(
        self, com, monkeypatch
    ) -> None:
        broken = _scroller("List", "Files", v=0.0, read_hr=_E_FAIL)
        broken.children = [_Node("ListItem", "a.txt")]
        _window(com, monkeypatch, _scroller("Pane", "Page", v=0.0, children=[broken]))
        result = _scroll(com, "a.txt")
        assert result.ok is False
        assert result.text.startswith("could not read the vertical scroll position of element 1")
        assert "(0x80004005)" in result.text
        assert com.scrolled == []

    def test_a_failed_pattern_fetch_refuses_and_tries_nothing_further_out(
        self, com, monkeypatch
    ) -> None:
        """A fetch that fails is no answer about the pattern, so it is not passed over."""
        gone = _scroller("List", "Files", v=0.0, fetch_hr=_E_ELEMENT_GONE)
        gone.children = [_Node("ListItem", "a.txt")]
        _window(com, monkeypatch, _scroller("Pane", "Page", v=0.0, children=[gone]))
        result = _scroll(com, "a.txt")
        assert result.ok is False
        assert result.text.startswith("could not read the vertical scroll position of element 1")
        assert "(0x80040201)" in result.text
        assert com.scrolled == []

    def test_a_secure_scroller_is_refused_not_passed_over(self, com, monkeypatch) -> None:
        masked = _scroller("Custom", v=0.0, secure=True, children=[_Node("Text", "Inside")])
        _window(com, monkeypatch, _scroller("Pane", "Page", v=0.0, children=[masked]))
        result = _scroll(com, "Inside")
        assert result.ok is False
        assert result.text.startswith("refusing to scroll element 1 (Custom, the nearest")
        assert "secure (Custom) field" in result.text
        assert com.scrolled == []

    def test_an_element_gone_since_the_snapshot_refuses(self, com, monkeypatch) -> None:
        root = _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0))
        rec = _rec("Body")
        root.children = [_scroller("Edit", "Other", v=0.0)]
        result = WindowsBackend().scroll(_APP, rec, "down", 1)
        assert result.ok is False
        fact = lookup_drift.fact_of(result)
        assert fact is not None and fact.now.title == "Other"
        assert com.scrolled == []
        assert com.leaked() == [] and com.faults == []

    def test_an_unknown_direction_lists_the_supported_ones_before_any_walk(
        self, com, monkeypatch
    ) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0))
        rec = _rec("Body")
        reads = com.child_reads
        result = WindowsBackend().scroll(_APP, rec, "sideways", 1)
        assert result.ok is False
        for name in ("up", "down", "left", "right"):
            assert name in result.text
        assert com.child_reads == reads


class TestWhatMoved:
    def test_an_unchanged_percent_at_the_end_names_the_end(self, com, monkeypatch) -> None:
        _window(
            com, monkeypatch, _scroller("List", "Files", v=100.0, children=[_Node("Text", "a")])
        )
        result = _scroll(com, "a")
        assert result.ok, result.text
        assert result.text == (
            "sent 1 page(s) down to element 0 (List, the nearest container of element 1 that "
            "scrolls vertically), which is at the bottom (vertical position 100%)"
        )
        assert result.effect == _STAYED
        assert com.clock.sleeps == (), "it stays there, so there is nothing to wait for"

    @pytest.mark.parametrize(
        ("step", "late", "text", "fact"),
        [
            (25.0, 3, "scrolled element 0 down 1 page(s): vertical position 100% -> 100%", _MOVED),
            (
                0.0,
                0,
                "sent 1 page(s) down to element 0 (vertical position 100% before and after)",
                _STAYED,
            ),
        ],
        ids=["a page with a little left", "the file list of Explorer at its bottom"],
    )
    def test_just_short_of_the_end_is_not_the_end(
        self, com, monkeypatch, step: float, late: int, text: str, fact: EffectFact
    ) -> None:
        """Both print as 100%, and only time tells whether something is left to scroll."""
        _window(com, monkeypatch, _scroller("Document", "Page", v=99.98, step=step, late=late))
        result = _scroll(com, "Page")
        assert result.ok, result.text
        assert (result.text, result.effect) == (text, fact)
        assert sum(com.clock.sleeps) == pytest.approx(
            effect.LATE_POLL_SECS * late or effect.LATE_SECS
        )

    def test_a_page_that_moves_after_it_said_yes_is_read_until_it_has(
        self, com, monkeypatch
    ) -> None:
        """A browser scrolls in the page's own process, once ``Scroll`` has answered."""
        _window(com, monkeypatch, _scroller("Document", "Page", v=0.0, late=3))
        result = _scroll(com, "Page")
        assert result.ok, result.text
        assert result.text == "scrolled element 0 down 1 page(s): vertical position 0% -> 25%"
        assert result.effect == _MOVED
        assert com.clock.sleeps == (effect.LATE_POLL_SECS,) * 3

    @pytest.mark.parametrize(
        ("direction", "start", "end"),
        [("down", 0.0, 80.0), ("up", 100.0, 20.0), ("right", 0.0, 80.0), ("left", 100.0, 20.0)],
    )
    def test_the_next_page_goes_out_when_the_one_before_has_arrived(
        self, com, monkeypatch, direction: str, start: float, end: float
    ) -> None:
        """A browser counts a page from where it was, so of twenty sent at once one is left."""
        upright = direction in ("up", "down")
        page = _scroller("Document", "Page", step=4.0, late=3)
        page.v, page.h = (start, 30.0) if upright else (30.0, start)
        _window(com, monkeypatch, page)
        result = _scroll(com, "Page", direction, 20)
        assert result.ok, result.text
        axis = "vertical" if upright else "horizontal"
        assert result.text == (
            f"scrolled element 0 {direction} 20 page(s): {axis} position {start:g}% -> {end:g}%"
        )
        assert result.effect == _MOVED
        assert com.clock.sleeps == (effect.LATE_POLL_SECS,) * 3 * 20

    def test_a_page_that_is_there_at_once_says_nothing_of_the_next(self, com, monkeypatch) -> None:
        """The first page after a while can be that fast in a browser."""
        page = _scroller("Document", "Page", v=0.0, step=4.0, late=3, quick=1)
        _window(com, monkeypatch, page)
        result = _scroll(com, "Page", "down", 5)
        assert result.ok, result.text
        assert result.text == "scrolled element 0 down 5 page(s): vertical position 0% -> 20%"

    def test_a_page_that_gets_longer_meanwhile_is_scrolled_on(self, com, monkeypatch) -> None:
        """One that loads more when its end comes near then reads a smaller position."""
        page = _scroller("Document", "Page", v=60.0, step=10.0, late=3, was_part=0.5)
        _window(com, monkeypatch, page)
        result = _scroll(com, "Page", "down", 5)
        assert result.ok, result.text
        assert result.text == "scrolled element 0 down 5 page(s): vertical position 60% -> 75%"

    def test_the_rest_is_not_sent_once_the_end_is_reached(self, com, monkeypatch) -> None:
        _window(com, monkeypatch, _scroller("Document", "Page", v=80.0, late=3))
        result = _scroll(com, "Page", "down", 20)
        assert result.ok, result.text
        assert result.text == (
            "scrolled element 0 down 1 of 20 page(s): vertical position 80% -> 100%"
        )
        assert result.effect == _MOVED
        assert len(com.scrolled) == 1
        assert com.clock.sleeps == (effect.LATE_POLL_SECS,) * 3

    def test_a_long_scroll_keeps_no_other_call_out_of_the_window(self, com, monkeypatch) -> None:
        """The window answers all the while, so it is not one that is stuck."""
        com.clock.install(monkeypatch, stuck_windows)
        _window(com, monkeypatch, _scroller("Document", "Page", v=0.0, step=4.0, late=25))
        position = ffi.scroll_percent

        def read_meanwhile(*args: Any, **kwargs: Any) -> Any:
            assert S.build_snapshot(_APP, SnapshotRequest()).elements
            return position(*args, **kwargs)

        monkeypatch.setattr(ffi, "scroll_percent", read_meanwhile)
        result = _scroll(com, "Page", "down", 20)
        assert result.ok, result.text
        assert result.text == "scrolled element 0 down 20 page(s): vertical position 0% -> 80%"
        assert sum(com.clock.sleeps) == pytest.approx(2 * stuck_windows.STUCK_AFTER_SECS)

    @pytest.mark.parametrize("late", [3, 0], ids=["while it arrives", "after one that was fast"])
    def test_no_page_goes_out_after_a_stop(self, com, monkeypatch, late: int) -> None:
        _window(com, monkeypatch, _scroller("Document", "Page", v=0.0, late=late))
        rec = _rec("Page")
        call = served_call.ServedCall(refusal=lambda: "stopped" if com.scrolled else None)
        with served_call.serving(call):
            result = WindowsBackend().scroll(_APP, rec, "down", 3)
        assert (result.ok, result.text) == (False, "stopped")
        assert len(com.scrolled) == 1, "a page was sent after the stop"
        assert com.leaked() == [] and com.faults == []

    def test_an_unchanged_percent_short_of_the_end_is_unchanged(self, com, monkeypatch) -> None:
        """A provider that accepts the page and ignores it. It is waited for once."""
        _window(com, monkeypatch, _scroller("Edit", "Body", v=40.0, step=0.0))
        result = _scroll(com, "Body", "up", 2)
        assert result.ok, result.text
        assert result.text == (
            "sent 2 page(s) up to element 0 (vertical position 40% before and after)"
        )
        assert result.effect == _STAYED
        assert sum(com.clock.sleeps) == pytest.approx(effect.LATE_SECS), "the wait has an end"

    def test_a_multi_page_scroll_stops_at_the_first_failure(self, com, monkeypatch) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0, fail_page=2))
        result = _scroll(com, "Body", "down", 3)
        assert len(com.scrolled) == 2, "a page was sent after the one that failed"
        assert result.ok, result.text
        assert result.text == (
            "scrolled element 0 down 1 of 3 page(s): vertical position 0% -> 25%. "
            "Page 2 failed (0x80004005), so the rest were not sent"
        )
        assert result.effect == _MOVED
        assert com.clock.sleeps == (), "the page before it has arrived"

    def test_a_failed_first_page_refuses(self, com, monkeypatch) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0, fail_page=1))
        result = _scroll(com, "Body", "down", 3)
        assert len(com.scrolled) == 1
        assert result.ok is False
        assert result.text == (
            "could not scroll element 0 in files.exe down: the first page failed (0x80004005)"
        )

    def test_a_position_unreadable_afterwards_is_not_reported_as_moved(
        self, com, monkeypatch
    ) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=10.0, unreadable_after=True))
        result = _scroll(com, "Body")
        assert result.ok, result.text
        assert result.text == (
            "scrolled element 0 down 1 page(s); its vertical position was 10% and could not "
            "be read afterwards"
        )
        assert result.effect == _UNREAD
        assert effect.resolve(result.effect) == (
            effect.COULD_NOT_CONFIRM,
            effect.REASON_UNREADABLE,
        )

    @pytest.mark.parametrize(
        ("direction", "amounts"),
        [
            ("down", (ffi.ScrollAmount_NoAmount, ffi.ScrollAmount_LargeIncrement)),
            ("up", (ffi.ScrollAmount_NoAmount, ffi.ScrollAmount_LargeDecrement)),
            ("right", (ffi.ScrollAmount_LargeIncrement, ffi.ScrollAmount_NoAmount)),
            ("left", (ffi.ScrollAmount_LargeDecrement, ffi.ScrollAmount_NoAmount)),
        ],
    )
    def test_the_idle_axis_is_NoAmount_never_zero(
        self, com, monkeypatch, direction, amounts
    ) -> None:
        """Zero is ``LargeDecrement``, so a zero on the idle axis would scroll it back."""
        _window(com, monkeypatch, _scroller("Edit", "Body", v=50.0, h=50.0))
        assert _scroll(com, "Body", direction).ok
        assert com.scrolled == [("Body", *amounts)]

    def test_pages_become_that_many_scroll_calls(self, com, monkeypatch) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0, step=10.0))
        result = _scroll(com, "Body", "down", 3.7)
        assert len(com.scrolled) == 3
        assert result.text == (
            "scrolled element 0 down 3 page(s) for pages=3.7: vertical position 0% -> 30%"
        )

    @pytest.mark.parametrize(
        ("pages", "sent"),
        [
            (0.5, "1 page(s) for pages=0.5"),
            (1, "1 page(s)"),
            (2, "2 page(s)"),
            (4.5, "4 page(s) for pages=4.5"),
        ],
    )
    def test_the_result_gives_the_pages_sent_and_the_position_before_and_after(
        self, com, monkeypatch, pages, sent
    ) -> None:
        """A page is the provider's own (``LargeIncrement``), so how far it moves is the
        provider's choice: the result names the whole pages sent, the ``pages`` asked for
        when that was not whole, and the position before and after."""
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0, step=0.5))
        result = _scroll(com, "Body", "down", pages)
        whole = max(1, int(pages))
        assert len(com.scrolled) == whole
        assert result.text == (
            f"scrolled element 0 down {sent}: vertical position 0% -> {0.5 * whole:g}%"
        )


class TestTheTextNeverSaysWhatTheEffectLineSays:
    @pytest.mark.parametrize(
        ("node", "direction", "fact"),
        [
            (_scroller("Edit", "Body", v=0.0), "down", _MOVED),
            (_scroller("Edit", "Body", v=100.0), "down", _STAYED),
            (_scroller("Edit", "Body", v=40.0, step=0.0), "up", _STAYED),
            (_scroller("Edit", "Body", v=10.0, unreadable_after=True), "down", _UNREAD),
            (_scroller("Edit", "Body", v=50.0, step=-25.0), "down", _UNREAD),
        ],
        ids=["moved", "at-the-end", "ignored", "unreadable", "the-other-way"],
    )
    def test_each_reading_has_its_fact_and_no_echo(
        self, com, monkeypatch, node, direction, fact
    ) -> None:
        _window(com, monkeypatch, node)
        result = _scroll(com, "Body", direction)
        assert result.ok, result.text
        assert result.effect == fact
        folded = result.text.casefold()
        assert [word for word in _ECHOES if word.casefold() in folded] == []

    def test_a_position_that_went_the_other_way_says_so(self, com, monkeypatch) -> None:
        """A page down that left the position higher up is not the scroll asked for."""
        _window(com, monkeypatch, _scroller("Edit", "Body", v=50.0, step=-25.0))
        result = _scroll(com, "Body", "down")
        assert result.text == (
            "sent 1 page(s) down to element 0, and its vertical position went the other "
            "way: 50% -> 25%"
        )

    def test_a_refusal_carries_no_fact(self, com, monkeypatch) -> None:
        _window(com, monkeypatch, _scroller("Edit", "Body", v=0.0, fail_page=1))
        result = _scroll(com, "Body")
        assert result.ok is False and result.effect is None


class TestTheWalk:
    def test_the_cache_request_carries_is_scroll_pattern_available(self, monkeypatch) -> None:
        """30034 is registered before the walk, since a built cache cannot be extended."""
        added: list[int] = []

        def vcall(ptr: Any, interface: str, method: str):
            def call(this: Any, *args: Any) -> int:
                if method == "CreateCacheRequest":
                    args[0]._obj.value = 0x10
                elif method == "AddProperty":
                    added.append(args[0])
                return ffi.S_OK

            return call

        monkeypatch.setattr(
            ffi, "held_automation", lambda: contextlib.nullcontext(ctypes.c_void_p(0x8))
        )
        monkeypatch.setattr(ffi, "vcall", vcall)
        ffi.create_cache_request(scope=ffi.TreeScope_Children)
        assert ffi.UIA_IsScrollPatternAvailablePropertyId == 30034
        assert 30034 in added
        assert added == list(ffi.CACHED_WALK_PROPERTIES)

    def test_the_walk_records_each_elements_parent(self, com) -> None:
        a, b = _Node("ListItem", "a"), _Node("ListItem", "b")
        files = _Node("List", "Files", children=[a, b])
        root = _Node("Window", "root", children=[files, _Node("Button", "Close")])
        root_ptr, cache = com.mint("element", root), com.mint("cache")
        walk = ffi.walk_bounded(
            root_ptr, cache, max_nodes=50, max_depth=8, max_children_per_node=512
        )
        nodes = [com.node_of(element) for element in walk.elements]
        assert [n.name for n in nodes] == ["Files", "Close", "a", "b"]
        assert walk.parents == [None, None, 0, 0]
        stopped = ffi.walk_bounded(
            root_ptr,
            cache,
            max_nodes=50,
            max_depth=8,
            max_children_per_node=512,
            stop=lambda e: com.node_of(e).name == "a",
        )
        assert len(stopped.parents) == len(stopped.elements) == 3
        ffi.release_all(walk.elements + stopped.elements + [root_ptr, cache])
        assert com.leaked() == [] and com.faults == []

    @pytest.mark.parametrize(
        "model_budget", [SnapshotRequest(), SnapshotRequest(max_nodes=9, max_depth=3)]
    )
    def test_the_lookup_numbering_equals_build_snapshots(
        self, com, monkeypatch, model_budget
    ) -> None:
        """Each record resolves to its own node, and so does every container on its path.

        Every name is distinct, so a container numbered differently from the model's
        tree would carry an index that names a different node.
        """
        deep = _Node("Group", children=[_Node("Text", "Deep"), _Node("Pane")])
        form = _Node(
            "Pane",
            children=[_Node("Edit", "User"), _Node("Edit", "PIN", secure=True), deep],
        )
        files = _scroller(
            "List", "Files", v=0.0, children=[_Node("ListItem", f"f{n}") for n in range(3)]
        )
        root = _window(
            com,
            monkeypatch,
            _Node("Button", "Save"),
            form,
            files,
            _Node("Custom"),
            _Node("Button", "Close"),
        )
        parent_of: dict[int, _Node] = {}
        frontier = [root]
        while frontier:
            node = frontier.pop()
            for child in node.children:
                parent_of[id(child)] = node
                frontier.append(child)

        snapshot = S.build_snapshot(_APP, model_budget)
        index_of = {rec.title: rec.index for rec in snapshot.elements}
        assert len(snapshot.elements) >= 5
        for rec in snapshot.elements:
            with S.addressed_chain(_APP, rec, WindowsBackend._action_budget()) as chain:
                assert chain, f"index {rec.index} ({rec.title!r}) not found"
                nodes = [com.node_of(link.element) for link in chain]
                assert (nodes[0].role, nodes[0].name) == (rec.role, rec.title)
                assert chain[0].index == rec.index
                for node, upper in zip(nodes, nodes[1:]):
                    assert parent_of[id(node)] is upper
                assert parent_of[id(nodes[-1])] is root
                for link, node in zip(chain[1:], nodes[1:]):
                    if link.index is None:
                        assert node.role in S.ELIDABLE_WINDOWS_ROLES and not node.name
                    else:
                        assert index_of[node.name] == link.index
                    assert link.role == node.role
        assert com.leaked() == [] and com.faults == []

    def test_addressed_still_yields_the_element_alone(self, com, monkeypatch) -> None:
        """The lookup every other verb uses is unchanged by the chain."""
        _window(com, monkeypatch, _scroller("List", "Files", v=0.0, children=[_Node("Text", "a")]))
        rec = _rec("a")
        with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
            assert com.node_of(element).name == "a"
        assert com.leaked() == [] and com.faults == []


class TestNoScrollIntoView:
    def test_no_scroll_into_view_slot_is_bound(self) -> None:
        assert [key for key in ffi._VTABLE if "ScrollIntoView" in key[1]] == []
        assert not hasattr(ffi, "scroll_into_view")

    def test_a_scroll_calls_none_and_asks_only_for_the_scroll_pattern(
        self, com, monkeypatch
    ) -> None:
        files = _scroller("List", "Files", v=0.0, children=[_Node("ListItem", "a.txt")])
        _window(com, monkeypatch, files)
        assert _scroll(com, "a.txt", "down", 2).ok
        assert [call for call in com.calls if "IntoView" in call[1]] == []
        assert set(com.pattern_ids) == {ffi.UIA_ScrollPatternId}


def test_scroll_percent_reads_the_named_axis_and_releases_the_pattern(com) -> None:
    element = com.mint("element", _scroller("Edit", "Body", v=12.5, h=_NO))
    assert ffi.scroll_percent(element, horizontal=False) == (ffi.S_OK, 12.5)
    assert ffi.scroll_percent(element, horizontal=True) == (ffi.S_OK, _NO)
    plain = com.mint("element", _Node("Text", "Label"))
    assert ffi.scroll_percent(plain, horizontal=False) is None
    gone = com.mint("element", _scroller("Edit", "Gone", v=0.0, fetch_hr=_E_ELEMENT_GONE))
    assert ffi.scroll_percent(gone, horizontal=False) == (_E_ELEMENT_GONE, _NO)
    ffi.release_all([element, plain, gone])
    assert com.leaked() == [] and com.faults == []
