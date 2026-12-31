"""A cut tree says why its walk stopped and what lifts the cut.

``[tree truncated at N nodes]`` read the same for a full ``max_tree_nodes`` budget and
for an app too slow to answer the walk within its time limit, so the model raised the
budget in both cases, and in the second one that only makes the next walk longer.
These tests pin the reason each walk records (macOS through the fake frameworks from
``test_computer_use_ffi.py``, Windows through a fake child reader), the note the
renderer picks for it, and the plain note a walk that records no reason still gets.
A whole walk that lists nothing past the window's frame ends with a note naming the
coordinate route instead.
"""

from __future__ import annotations

import contextlib
import dataclasses

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import render, snapshot_macos, snapshot_windows, walk_stop
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.types import (
    MAX_TREE_NODES_LIMIT,
    TRUNCATED_WINDOW_NOTE,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.testing.clock import ManualClock

# The macOS cases install the fake frameworks through the ``fakes`` fixture, which
# replaces ctypes.CDLL and find_library, so the shared macOS handle caches are put back
# after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_TEXT_LIMIT = 500


def _snap(count: int, **kw) -> Snapshot:
    elements = tuple(ElementRec(index=i, role="AXButton", title=f"b{i}") for i in range(count))
    return Snapshot(
        app=AppRef(name="Fixture", pid=4242, bundle_id="dev.kirocrew.fixture", window_id=77),
        elements=elements,
        truncated=True,
        **kw,
    )


def _notes(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("[tree truncated")]


class TestTheNoteNamesTheCut:
    def test_a_full_budget_names_max_tree_nodes_and_how_far_it_goes(self):
        text = render.render_tree(_snap(40, walk_stop=walk_stop.NODES), text_limit=_TEXT_LIMIT)
        assert _notes(text) == [
            "[tree truncated at 40 nodes: the max_tree_nodes budget is full. "
            "computer_get_state with a larger max_tree_nodes, up to "
            f"{MAX_TREE_NODES_LIMIT}, shows more]"
        ]

    def test_a_budget_at_its_limit_suggests_nothing_larger(self):
        snap = _snap(MAX_TREE_NODES_LIMIT, walk_stop=walk_stop.NODES)
        note = walk_stop.truncated_note(snap, response_cut=False)
        assert note == (
            f"[tree truncated at {MAX_TREE_NODES_LIMIT} nodes: the max_tree_nodes budget is full]"
        )

    def test_a_tree_cut_to_the_response_size_says_what_a_larger_budget_does(self):
        """A larger walk does not lengthen the reply, but it can reach what is shown first."""
        snap = _snap(30, walk_stop=walk_stop.NODES)
        assert walk_stop.truncated_note(snap, response_cut=True) == (
            "[tree truncated at 30 nodes: the max_tree_nodes budget is full. A larger "
            f"max_tree_nodes, up to {MAX_TREE_NODES_LIMIT}, does not make the reply longer, but "
            "it can reach the focus or content that is not here, which is then shown first]"
        )

    def test_a_rendered_tree_cut_by_both_says_so(self):
        elements = tuple(
            ElementRec(index=i, role="AXStaticText", title="x" * 450) for i in range(400)
        )
        snap = dataclasses.replace(_snap(0, walk_stop=walk_stop.NODES), elements=elements)
        text = render.render_tree(snap, text_limit=_TEXT_LIMIT)
        assert text.shown is not None, "the fixture no longer overflows the response size"
        assert _notes(text) == [walk_stop.truncated_note(snap, response_cut=True)]
        assert "does not make the reply longer" in text

    def test_a_time_cut_names_the_limit_and_the_unread_branches_and_no_budget(self):
        text = render.render_tree(
            _snap(12, walk_stop=walk_stop.TIME, walk_pending=31), text_limit=_TEXT_LIMIT
        )
        assert _notes(text) == [
            "[tree truncated at 12 nodes: the app did not answer the walk within its time "
            "limit, and 31 branches of the tree were not read. Read it again once the app "
            "is idle; a larger max_tree_nodes does not help]"
        ]

    @pytest.mark.parametrize(
        ("stop", "reads"),
        [
            (walk_stop.CHILDREN, "more children than one read takes"),
            (walk_stop.UNREAD, "did not list the children of an element"),
        ],
    )
    def test_a_cut_no_budget_lifts_says_so(self, stop: str, reads: str):
        (note,) = _notes(render.render_tree(_snap(9, walk_stop=stop), text_limit=_TEXT_LIMIT))
        assert note.startswith("[tree truncated at 9 nodes: ")
        assert reads in note
        assert "larger max_tree_nodes" not in note

    def test_a_depth_cut_leaves_the_explaining_to_the_depth_note(self):
        """The Windows walk also sets ``truncated`` on a depth cut."""
        snap = _snap(6, walk_stop=walk_stop.DEPTH, depth_truncated=True)
        text = render.render_tree(snap, text_limit=_TEXT_LIMIT)
        assert _notes(text) == []
        assert "[subtree elided below depth 0]" in text

    def test_a_walk_that_records_no_reason_keeps_the_plain_note(self):
        text = render.render_tree(_snap(7), text_limit=_TEXT_LIMIT)
        assert _notes(text) == ["[tree truncated at 7 nodes]"]

    @pytest.mark.parametrize(
        "stop",
        [walk_stop.NODES, walk_stop.TIME, walk_stop.CHILDREN, walk_stop.UNREAD, walk_stop.DEPTH],
    )
    def test_no_note_reads_as_a_failed_call(self, stop: str):
        text = render.render_tree(
            _snap(5, walk_stop=stop, walk_pending=3, depth_truncated=stop == walk_stop.DEPTH),
            text_limit=_TEXT_LIMIT,
        )
        assert not [line for line in text.splitlines() if line.startswith("Error: ")]


class TestTheScreenshotNoteAgreesWithTheTreeNote:
    @staticmethod
    def _image_note(stop: str) -> str:
        snap = _snap(
            5,
            walk_stop=stop,
            walk_budget=SnapshotRequest(
                max_nodes=5, max_depth=32, text_limit=_TEXT_LIMIT, want_image=True
            ),
        )
        return render._render_image_note(snap)

    @pytest.mark.parametrize("stop", [walk_stop.TIME, walk_stop.CHILDREN, walk_stop.UNREAD])
    def test_a_cut_a_budget_does_not_lift_does_not_ask_for_one(self, stop: str):
        note = self._image_note(stop)
        assert note == walk_stop.CUT_WINDOW_NOTE
        assert "max_tree_nodes" not in note

    @pytest.mark.parametrize("stop", [walk_stop.NODES, walk_stop.DEPTH, ""])
    def test_a_budget_cut_still_names_the_budget(self, stop: str):
        assert self._image_note(stop) == TRUNCATED_WINDOW_NOTE


class TestTheMacWalkRecordsItsReason:
    @staticmethod
    def _buttons(count: int) -> list[dict]:
        return [{"role": "AXButton", "title": f"b{i}"} for i in range(count)]

    def test_a_whole_walk_records_none(self, fakes: _Fakes):
        window = _stage_window(fakes, children=self._buttons(5))
        _, stats, _ = snapshot_macos._walk(window, _req())
        assert stats.truncated is False
        assert stats.stop == ""

    def test_a_full_budget_records_nodes_on_the_snapshot(self, fakes: _Fakes):
        _stage_window(fakes, children=self._buttons(40))
        snap = snapshot_macos.build_snapshot(_APP, _req(max_nodes=10))
        assert snap.truncated is True
        assert snap.walk_stop == walk_stop.NODES
        assert "max_tree_nodes budget is full" in render.render_tree(snap, text_limit=_TEXT_LIMIT)

    def test_a_time_cut_records_time_and_the_branches_left_on_the_stack(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        window = _stage_window(fakes, children=self._buttons(40))
        # Each reading costs a second of the walk's time limit.
        ManualClock(monotonic_start=0.0, tick=1.0).install(monkeypatch, snapshot_macos)
        records, stats, _ = snapshot_macos._walk(window, _req())
        assert stats.time_truncated is True
        assert stats.stop == walk_stop.TIME
        read = sum(rec.role == "AXButton" for rec in records)
        assert 0 < read < 40
        assert stats.pending == 40 - read

    def test_a_time_cut_reaches_the_snapshot_without_an_electron_retry(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """A walk cut early by time visits few nodes, which also reads as an Electron stub.

        The opt-in's retry then waited and walked again, and returned whatever the app
        answered once it recovered, so the time cut never reached the model.
        """
        _stage_window(fakes, children=self._buttons(40))
        ManualClock(monotonic_start=0.0, tick=1.0).install(monkeypatch, snapshot_macos)
        retries: list[object] = []
        real = snapshot_macos._retry_with_manual_accessibility
        monkeypatch.setattr(
            snapshot_macos,
            "_retry_with_manual_accessibility",
            lambda *a, **kw: retries.append(a) or real(*a, **kw),
        )
        snap = snapshot_macos.build_snapshot(_APP, _req())
        assert len(snap.elements) < snapshot_macos.ELECTRON_STUB_NODE_THRESHOLD
        assert snap.walk_stop == walk_stop.TIME
        assert retries == []

    def test_a_full_budget_outranks_a_time_cut_in_the_scan_past_it(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """The rows shown end at the budget; the time limit only stopped the scan after."""
        window = _stage_window(fakes, children=self._buttons(40))
        ManualClock(monotonic_start=0.0, tick=1.0).install(monkeypatch, snapshot_macos)
        records, stats, _ = snapshot_macos._walk(window, _req(max_nodes=2))
        assert len(records) == 2
        assert stats.time_truncated is True
        assert stats.stop == walk_stop.NODES

    def test_a_capped_child_list_records_children(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(snapshot_macos, "MAX_CHILDREN_PER_NODE", 4)
        window = _stage_window(fakes, children=self._buttons(10))
        _, stats, _ = snapshot_macos._walk(window, _req())
        assert stats.truncated is True
        assert stats.stop == walk_stop.CHILDREN


class _Node:
    def __init__(self, name: str, level: int = 0) -> None:
        self.name = name
        self.level = level


class TestTheWindowsWalkRecordsItsReason:
    @staticmethod
    def _tree(
        monkeypatch: pytest.MonkeyPatch, fanout: int, depth_limit: int, fail: str = ""
    ) -> None:
        """Every node has *fanout* children down to *depth_limit*; *fail*'s read fails."""

        def children(parent, cache, limit, scratch, **asked):
            if parent.name == fail:
                return [], False, True
            if parent.level >= depth_limit:
                return [], False, False
            kids = [
                _Node(f"{parent.name}.{i}", parent.level + 1) for i in range(min(fanout, limit))
            ]
            asked.get("places", []).extend(range(len(kids)))
            return kids, fanout >= limit, False

        monkeypatch.setattr(ffi, "_cached_children", children)
        monkeypatch.setattr(ffi, "_any_has_children", lambda frontier, cache, scratch: True)
        monkeypatch.setattr(ffi, "release_all", lambda ptrs: None)
        monkeypatch.setattr(ffi, "release", lambda ptr: None)

    @staticmethod
    def _walk(**kw) -> ffi.WalkResult:
        budgets = dict(max_nodes=10_000, max_depth=64, max_children_per_node=512)
        budgets.update(kw)
        return ffi.walk_bounded(_Node("root"), None, **budgets)

    def test_a_whole_walk_records_none(self, monkeypatch: pytest.MonkeyPatch):
        self._tree(monkeypatch, fanout=2, depth_limit=2)
        result = self._walk()
        assert result.truncated is False
        assert result.stop == ""

    @pytest.mark.parametrize("max_nodes", [50, 18])
    def test_a_full_budget_records_nodes(self, monkeypatch: pytest.MonkeyPatch, max_nodes: int):
        """At 50 the budget runs out with parents left on level 3; at 18 it runs out in
        the last parent of level 2, so only the child loop sees it."""
        self._tree(monkeypatch, fanout=4, depth_limit=99)
        result = self._walk(max_nodes=max_nodes)
        assert len(result.elements) == max_nodes
        assert result.stop == walk_stop.NODES

    def test_a_time_cut_between_parents_counts_every_unread_branch(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """The limit runs out after level 1's first parent is read.

        Readings at 2 s apart against the 10 s limit: the deadline (0), level 0 (2),
        the root (4), level 1 (6), its first parent (8), its second parent (10).
        Three level-1 parents and the four children of the first are left unread.
        """
        self._tree(monkeypatch, fanout=4, depth_limit=99)
        ManualClock(monotonic_start=0.0, tick=ffi.MAX_WALK_SECS / 5).install(monkeypatch, ffi)
        result = self._walk()
        assert result.time_truncated is True
        assert result.stop == walk_stop.TIME
        assert len(result.elements) == 8
        assert result.pending == 7

    def test_a_time_cut_at_a_level_counts_that_level(self, monkeypatch: pytest.MonkeyPatch):
        self._tree(monkeypatch, fanout=4, depth_limit=99)
        ManualClock(monotonic_start=0.0, tick=ffi.MAX_WALK_SECS / 3).install(monkeypatch, ffi)
        result = self._walk()
        assert result.stop == walk_stop.TIME
        assert len(result.elements) == 4
        assert result.pending == 4

    def test_a_capped_child_list_records_children(self, monkeypatch: pytest.MonkeyPatch):
        self._tree(monkeypatch, fanout=64, depth_limit=1)
        assert self._walk(max_children_per_node=8).stop == walk_stop.CHILDREN

    def test_a_failed_child_read_records_unread(self, monkeypatch: pytest.MonkeyPatch):
        self._tree(monkeypatch, fanout=2, depth_limit=3, fail="root.1")
        result = self._walk()
        assert result.truncated is True
        assert result.stop == walk_stop.UNREAD

    def test_a_depth_cut_alone_records_depth(self, monkeypatch: pytest.MonkeyPatch):
        self._tree(monkeypatch, fanout=2, depth_limit=99)
        result = self._walk(max_depth=3)
        assert result.depth_truncated is True
        assert result.stop == walk_stop.DEPTH

    def test_a_capped_list_outranks_a_depth_cut(self, monkeypatch: pytest.MonkeyPatch):
        self._tree(monkeypatch, fanout=64, depth_limit=99)
        result = self._walk(max_depth=2, max_children_per_node=8)
        assert result.depth_truncated is True
        assert result.stop == walk_stop.CHILDREN

    def test_the_lookup_stop_records_no_reason(self, monkeypatch: pytest.MonkeyPatch):
        """Only the element lookup stops the walk early, and its walk is never shown."""
        self._tree(monkeypatch, fanout=4, depth_limit=99)
        result = self._walk(stop=lambda element: element.name == "root.2")
        assert result.truncated is True
        assert result.stop == ""


class TestTheWindowsSnapshotCarriesTheReason:
    def test_build_snapshot_copies_the_walks_reason_and_count(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        walk = ffi.WalkResult(
            elements=["save"],
            parents=[None],
            places=[(0,)],
            truncated=True,
            time_truncated=True,
            stop=walk_stop.TIME,
            pending=3,
        )
        props = {"save": {ffi.UIA_ControlTypePropertyId: 50000, ffi.UIA_NamePropertyId: "Save"}}
        monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
        monkeypatch.setattr(ffi, "window_is_live", lambda hwnd: True)
        monkeypatch.setattr(ffi, "window_responds", lambda hwnd: True)
        monkeypatch.setattr(ffi, "window_bounds", lambda hwnd: (10.0, 20.0, 800.0, 600.0))
        monkeypatch.setattr(ffi, "window_text", lambda hwnd: "The Window")
        monkeypatch.setattr(ffi, "element_from_hwnd", lambda hwnd: "ROOT")
        monkeypatch.setattr(ffi, "create_cache_request", lambda **kw: "CACHE")
        monkeypatch.setattr(ffi, "walk_bounded", lambda *a, **kw: walk)
        monkeypatch.setattr(ffi, "owned", contextlib.nullcontext)
        monkeypatch.setattr(ffi, "cached_prop", lambda e, pid: props.get(e, {}).get(pid))
        monkeypatch.setattr(snapshot_windows, "_secure_for_role", lambda e, role: False)
        monkeypatch.setattr(ffi, "release_all", lambda ptrs: None)
        app = AppRef(name="app", pid=1, bundle_id="app.exe", window_id=0x77, window_title="T")
        snap = snapshot_windows.build_snapshot(app, _req())
        assert [rec.title for rec in snap.elements] == ["Save"]
        assert (snap.walk_stop, snap.walk_pending) == (walk_stop.TIME, 3)


def _drawn(*recs: dict, title: str = "Canvas", **kw) -> Snapshot:
    """A whole walk of a window titled *title* that lists *recs* in walk order."""
    elements = tuple(ElementRec(index=i, **rec) for i, rec in enumerate(recs))
    app = AppRef(name="Fixture", pid=4242, bundle_id="dev.kirocrew.fixture", window_id=77)
    return Snapshot(app=app, elements=elements, window_title=title, **kw)


def _drawn_note(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("(no accessible elements")]


#: What the macOS walk lists for a window whose content is one drawn view, as read on
#: a canvas-only test window: the window, its three title-bar buttons (the zoom button
#: holds a group) and the title text.
_MAC_FRAME = (
    dict(role="AXWindow", subrole="AXStandardWindow", title="Canvas", depth=0),
    dict(role="AXButton", subrole="AXCloseButton", depth=1),
    dict(role="AXButton", subrole="AXZoomButton", depth=1),
    dict(role="AXGroup", depth=2),
    dict(role="AXButton", subrole="AXMinimizeButton", depth=1),
    dict(role="AXStaticText", value="Canvas", depth=1),
)
#: What the Windows walk lists for a Win32 window that paints its own client area.
_WIN_FRAME = (
    dict(role="TitleBar", title="Canvas", depth=1),
    dict(role="MenuBar", title="System", depth=2),
    dict(role="MenuItem", title="System", depth=3),
    dict(role="Button", title="Minimize", depth=2),
    dict(role="Button", title="Maximize", depth=2),
    dict(role="Button", title="Close", depth=2),
)
_BESIDES = render.DRAWN_CONTENT_NOTE.format(besides=render.FRAME_BESIDES)


class TestADrawnWindowNamesTheWayIn:
    """A window whose walk lists nothing past its own frame says how to act on it.

    Both walks list a window's frame, so the old empty-tree line never printed on a
    canvas, a game or a remote screen, and the tree read as a working window with no
    controls.
    """

    @pytest.mark.parametrize("frame", [_MAC_FRAME, _WIN_FRAME], ids=["macos", "windows"])
    def test_a_frame_only_walk_names_the_causes_and_the_coordinate_route(self, frame):
        text = render.render_tree(_drawn(*frame), text_limit=_TEXT_LIMIT)
        assert _drawn_note(text) == [_BESIDES]
        assert "click by screen x and y from the screenshot" in _BESIDES

    def test_an_empty_walk_gets_the_same_note_without_the_frame(self):
        text = render.render_tree(_drawn(), text_limit=_TEXT_LIMIT)
        assert _drawn_note(text) == [render.DRAWN_CONTENT_NOTE.format(besides="")]

    @pytest.mark.parametrize(
        "frame, row",
        [
            (_MAC_FRAME, dict(role="AXButton", title="Press", depth=1)),
            (_WIN_FRAME, dict(role="Button", title="Press", depth=1)),
        ],
        ids=["macos", "windows"],
    )
    def test_one_content_row_after_the_frame_is_a_window_with_controls(self, frame, row):
        text = render.render_tree(_drawn(*frame, row), text_limit=_TEXT_LIMIT)
        assert _drawn_note(text) == []

    def test_a_row_inside_the_window_but_not_a_frame_control_is_content(self):
        """A group under the window is content, though the zoom button's group is not."""
        recs = list(_MAC_FRAME)
        recs.insert(4, dict(role="AXGroup", title="Board", depth=1))
        assert _drawn_note(render.render_tree(_drawn(*recs), text_limit=_TEXT_LIMIT)) == []

    def test_a_text_that_is_not_the_window_title_is_content(self):
        recs = _MAC_FRAME[:-1] + (dict(role="AXStaticText", value="Score 3", depth=1),)
        assert _drawn_note(render.render_tree(_drawn(*recs), text_limit=_TEXT_LIMIT)) == []

    def test_an_untitled_window_does_not_read_its_text_as_the_title(self):
        recs = (dict(role="AXWindow", depth=0), dict(role="AXStaticText", value="Hi", depth=1))
        text = render.render_tree(_drawn(*recs, title=""), text_limit=_TEXT_LIMIT)
        assert _drawn_note(text) == []

    @pytest.mark.parametrize(
        "cut",
        [
            dict(truncated=True, walk_stop=walk_stop.TIME),
            dict(truncated=True, walk_stop=walk_stop.NODES),
            dict(depth_truncated=True),
        ],
        ids=["time", "nodes", "depth"],
    )
    def test_a_cut_walk_keeps_its_own_note(self, cut):
        """The content may lie past the cut, which the walk's own note already says."""
        text = render.render_tree(_drawn(*_MAC_FRAME, **cut), text_limit=_TEXT_LIMIT)
        assert _drawn_note(text) == []

    def test_a_frame_only_tree_is_not_cut_into_rows_for_a_changed_rows_refresh(self):
        tree = render.render_tree(_drawn(*_WIN_FRAME), text_limit=_TEXT_LIMIT)
        assert tree.lines is None

    def test_the_macos_walk_of_a_drawn_window_reaches_the_note(self, fakes: _Fakes):
        _stage_window(
            fakes,
            children=[
                {"role": "AXButton", "subrole": "AXCloseButton", "actions": ["AXPress"]},
                {"role": "AXButton", "subrole": "AXMinimizeButton", "actions": ["AXPress"]},
                {"role": "AXStaticText", "value": "Fixture Window"},
            ],
        )
        snap = snapshot_macos.build_snapshot(_APP, _req())
        assert [rec.role for rec in snap.elements] == [
            "AXWindow",
            "AXButton",
            "AXButton",
            "AXStaticText",
        ]
        assert _drawn_note(render.render_tree(snap, text_limit=_TEXT_LIMIT)) == [_BESIDES]

    def test_the_windows_walk_of_a_drawn_window_reaches_the_note(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        parts = ("bar", "menu", "item", "min", "max", "close")
        walk = ffi.WalkResult(
            elements=list(parts),
            parents=[None, 0, 1, 0, 0, 0],
            places=[(0,), (0, 0), (0, 0, 0), (0, 1), (0, 2), (0, 3)],
        )
        types = dict(bar=50037, menu=50010, item=50011, min=50000, max=50000, close=50000)
        props = {
            name: {ffi.UIA_ControlTypePropertyId: types[name], ffi.UIA_NamePropertyId: name}
            for name in parts
        }
        monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
        monkeypatch.setattr(ffi, "window_is_live", lambda hwnd: True)
        monkeypatch.setattr(ffi, "window_responds", lambda hwnd: True)
        monkeypatch.setattr(ffi, "window_bounds", lambda hwnd: (10.0, 20.0, 800.0, 600.0))
        monkeypatch.setattr(ffi, "window_text", lambda hwnd: "Canvas")
        monkeypatch.setattr(ffi, "element_from_hwnd", lambda hwnd: "ROOT")
        monkeypatch.setattr(ffi, "create_cache_request", lambda **kw: "CACHE")
        monkeypatch.setattr(ffi, "walk_bounded", lambda *a, **kw: walk)
        monkeypatch.setattr(ffi, "owned", contextlib.nullcontext)
        monkeypatch.setattr(ffi, "cached_prop", lambda e, pid: props.get(e, {}).get(pid))
        monkeypatch.setattr(snapshot_windows, "_secure_for_role", lambda e, role: False)
        monkeypatch.setattr(ffi, "release_all", lambda ptrs: None)
        app = AppRef(name="app", pid=1, bundle_id="app.exe", window_id=0x77, window_title="Canvas")
        snap = snapshot_windows.build_snapshot(app, _req())
        assert [(rec.role, rec.depth) for rec in snap.elements] == [
            ("TitleBar", 1),
            ("MenuBar", 2),
            ("MenuItem", 3),
            ("Button", 2),
            ("Button", 2),
            ("Button", 2),
        ]
        assert _drawn_note(render.render_tree(snap, text_limit=_TEXT_LIMIT)) == [_BESIDES]
