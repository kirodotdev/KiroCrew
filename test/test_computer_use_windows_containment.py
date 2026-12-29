"""The Windows tree lists each element under its container, as the macOS tree does.

The walk is breadth-first. Listed in that order, every control one level down comes
before every control two levels down, so a toolbar's buttons sit far from the toolbar
and the indentation does not show what contains what. The tree is listed in
containment order instead, with a depth that counts only the containers listed, and
the element lookup walks to the position the model's walk reached the element at,
since an index in containment order is not a prefix of a larger walk's numbering.

These tests drive the real ``build_snapshot``, ``addressed`` and ``addressed_chain``
over the fake COM from ``test_computer_use_windows_lookup_stop.py``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from typing import Any

import pytest
from test_computer_use_windows_lookup_stop import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _FakeCom,
    _mixed,
    _Node,
    _wide,
    _window,
    com_fixture,
)

from kiro_crew.computer_use import lookup_drift, render
from kiro_crew.computer_use import snapshot_windows as S
from kiro_crew.computer_use import walk_stop
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.types import ElementRec, Snapshot, SnapshotRequest
from kiro_crew.computer_use.windows_driver import WindowsBackend

_TEXT_LIMIT = 200


def _listing(snapshot: Snapshot) -> list[tuple[str, int]]:
    return [(rec.title or rec.role, rec.depth) for rec in snapshot.elements]


class TestTheTreeIsListedByContainment:
    def test_each_element_is_listed_under_its_container_and_before_the_next(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An elided wrapper takes no index and no level: what it holds is listed in its place."""
        _window(com, _mixed(), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        assert _listing(snapshot) == [
            ("Save", 1),
            ("User", 1),
            ("Password", 1),
            ("Custom", 1),
            ("Deep", 1),
            ("Toolbar", 1),
            *[(f"Tool {n}", 2) for n in range(4)],
            *[(f"Note {n}", 2) for n in range(3)],
            ("Close", 1),
        ]
        assert [rec.index for rec in snapshot.elements] == list(range(len(snapshot.elements)))
        assert com.leaked() == [] and com.faults == []

    def test_the_rendered_indentation_is_containment(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _mixed(), monkeypatch)
        text = render.render_tree(S.build_snapshot(_APP, SnapshotRequest()), text_limit=80)
        lines = [line for line in text.splitlines() if '"Tool' in line or '"Note' in line]
        indent = [len(line) - len(line.lstrip()) for line in lines]
        assert lines[0].lstrip().startswith('5 group "Toolbar"')
        assert indent[1:] == [indent[0] + len(render.TREE_INDENT)] * 7, lines

    def test_each_record_names_its_listed_containers_nearest_first(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _mixed(), monkeypatch)
        by_title = {rec.title: rec for rec in S.build_snapshot(_APP, SnapshotRequest()).elements}
        toolbar = by_title["Toolbar"].index
        assert by_title["Tool 2"].containers == (toolbar,)
        assert by_title["Note 1"].containers == (toolbar,)
        assert by_title["Deep"].containers == ()
        assert by_title["Save"].containers == ()

    def test_each_record_carries_the_position_the_walk_reached_it_at(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Breadth-first: the ten rows first, then each row's fifty items in turn."""
        _window(com, _wide(), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        for rec in snapshot.elements:
            row, _, item = rec.title.removeprefix("Row ").partition(" item ")
            want = int(row) if not item else 10 + 50 * int(row) + int(item)
            assert rec.walk_position == want, rec.title
        assert snapshot.elements[51].title == "Row 1"

    def test_a_cut_walk_keeps_the_nearest_controls_and_lists_them_by_containment(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _wide(), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest(max_nodes=13))
        assert snapshot.truncated is True
        assert snapshot.walk_stop == walk_stop.NODES
        assert [rec.title for rec in snapshot.elements] == [
            "Row 0",
            *[f"Row 0 item {item}" for item in range(3)],
            *[f"Row {row}" for row in range(1, 10)],
        ]
        assert com.leaked() == [] and com.faults == []


class TestTheLookupWalksToThePosition:
    def test_a_record_no_windows_walk_made_is_refused_without_a_walk(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _wide(), monkeypatch)
        rec = ElementRec(index=0, role="Button", title="Row 0")
        with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
            assert lookup_drift.fact_of(element) == lookup_drift.DriftFact(0, None)
        assert com.child_reads == 0
        assert com.leaked() == [] and com.faults == []

    def test_an_element_past_the_models_walk_is_found_at_the_ceiling(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """At a larger walk the index of a row moves, and its position does not."""
        _window(com, _wide(), monkeypatch)
        small = S.build_snapshot(_APP, SnapshotRequest(max_nodes=13))
        row_3 = next(rec for rec in small.elements if rec.title == "Row 3")
        assert row_3.index == 6
        whole = S.build_snapshot(_APP, SnapshotRequest())
        assert next(rec.index for rec in whole.elements if rec.title == "Row 3") == 153
        with S.addressed(_APP, row_3, WindowsBackend._action_budget()) as element:
            assert com.node_of(element).name == "Row 3"
        assert com.leaked() == [] and com.faults == []

    def test_a_write_reads_the_secure_flag_of_the_addressed_element_only(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _Node("Window", "root", children=[_Node("Edit", "User"), _Node("Edit", "PIN")])
        _window(com, root, monkeypatch)
        rec = ElementRec(index=1, role="Edit", title="PIN", walk_position=1)
        with S.addressed(_APP, rec, WindowsBackend._action_budget(), for_write=True) as element:
            assert com.node_of(element).name == "PIN"
        assert com.secure_reads == ["PIN"]
        assert com.leaked() == [] and com.faults == []


class TestTheScrollPathKeepsTheModelsIndices:
    @staticmethod
    def _chain_of(rec: ElementRec) -> list[tuple["int | None", str]]:
        with S.addressed_chain(_APP, rec, WindowsBackend._action_budget()) as chain:
            return [(link.index, link.role) for link in chain]

    def test_a_listed_container_gives_the_index_the_model_was_shown(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _mixed(), monkeypatch)
        by_title = {rec.title: rec for rec in S.build_snapshot(_APP, SnapshotRequest()).elements}
        note = by_title["Note 0"]
        assert self._chain_of(note) == [
            (note.index, "Text"),
            (None, "Pane"),
            (by_title["Toolbar"].index, "Group"),
        ]
        assert com.leaked() == [] and com.faults == []

    @pytest.mark.parametrize(
        ("title", "change"),
        [
            # The elided form above "User" gains a name, so the walk lists it now.
            ("User", lambda root: setattr(root.children[1], "name", "Form")),
            # The toolbar loses its name, so the walk elides it now.
            ("Tool 0", lambda root: setattr(root.children[2], "name", "")),
        ],
        ids=["container-listed", "container-elided"],
    )
    def test_a_path_whose_listed_containers_changed_is_empty(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch, title: str, change: Any
    ) -> None:
        """Its indices would name other controls, so the scroll refuses as for a gone element."""
        root = _mixed()
        _window(com, root, monkeypatch)
        rec = next(
            r for r in S.build_snapshot(_APP, SnapshotRequest()).elements if r.title == title
        )
        change(root)
        assert self._chain_of(rec) == []
        with S.addressed(_APP, rec, WindowsBackend._action_budget()) as element:
            assert com.node_of(element).name == title
        assert com.leaked() == [] and com.faults == []


def _wrapped(levels: int, *, named: bool = False) -> _Node:
    """A window whose buttons "Go 1" and "Go 2" sit under *levels* nested groups.

    The groups are unnamed, so the tree leaves them out, unless *named*.
    """
    node = _Node(
        "Group", "g0" if named else "", children=[_Node("Button", f"Go {n}") for n in (1, 2)]
    )
    for level in range(1, levels):
        node = _Node("Group", f"g{level}" if named else "", children=[node])
    return _Node("Window", "root", children=[_Node("Button", "Top"), node])


class TestEmptyWrappersSpendNoDepth:
    """An unnamed wrapper costs no level of ``max_depth``, in both walks.

    The tree lists a wrapper's children in its place, so a page that nested its
    buttons under dozens of plain containers lost them past the default depth of 64
    while showing no wrapper the model could see.
    """

    def test_buttons_under_80_empty_groups_are_listed_at_the_default_depth(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _wrapped(80), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        assert _listing(snapshot) == [("Top", 1), ("Go 1", 1), ("Go 2", 1)]
        assert snapshot.depth_truncated is False and snapshot.truncated is False
        assert com.leaked() == [] and com.faults == []

    def test_named_groups_still_spend_a_level(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _wrapped(80, named=True), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        titles = [rec.title for rec in snapshot.elements]
        assert snapshot.depth_truncated is True
        assert snapshot.walk_stop == walk_stop.DEPTH
        assert "Go 1" not in titles and titles[:2] == ["Top", "g79"]
        assert len(titles) == 1 + 64
        assert com.leaked() == [] and com.faults == []

    def test_a_click_by_index_finds_the_button_under_the_wrappers(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _wrapped(80), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        go_2 = snapshot.elements[2]
        assert go_2.title == "Go 2"
        budget = WindowsBackend._action_budget(snapshot.walk_budget)
        with S.addressed(_APP, go_2, budget) as element:
            assert com.node_of(element).name == "Go 2"
        assert com.leaked() == [] and com.faults == []

    def test_the_lookup_walks_at_the_models_depth(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A deeper cap reads children the model's walk left out mid-round.

        "Deep" is cut at the model's depth of 3, while the wrappers beside it keep the
        walk going round after round. A walk at the ceiling reads "Deep"'s child in the
        same round as the next wrapper, so every later position moves by one and the
        button's position holds a wrapper: the press is refused as drift.
        """
        deep = _Node(
            "Group",
            "d1",
            children=[
                _Node(
                    "Group",
                    "d2",
                    children=[_Node("Group", "Deep", children=[_Node("Text", "under")])],
                )
            ],
        )
        root = _wrapped(6)
        root.children.insert(0, deep)
        _window(com, root, monkeypatch)
        model = SnapshotRequest(max_depth=3)
        snapshot = S.build_snapshot(_APP, model)
        go_1 = next(rec for rec in snapshot.elements if rec.title == "Go 1")
        assert "under" not in [rec.title for rec in snapshot.elements]
        assert WindowsBackend._action_budget(model).max_depth == 3
        with S.addressed(_APP, go_1, WindowsBackend._action_budget(model)) as element:
            assert com.node_of(element).name == "Go 1"
        with S.addressed(_APP, go_1, SnapshotRequest(max_nodes=5000, max_depth=128)) as element:
            assert lookup_drift.fact_of(element) is not None
        assert com.leaked() == [] and com.faults == []

    def test_a_cut_branch_with_nothing_below_it_reports_no_depth_cut(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only an element the cap stops at that has children makes the cut.

        At ``max_depth`` 2 the walk stops below "leaf", which has no children, while
        the wrappers beside it go on to "deep": nothing was left out.
        """
        root = _Node(
            "Window",
            "root",
            children=[
                _Node("Group", "a", children=[_Node("Text", "leaf")]),
                _Node(
                    "Group", "", children=[_Node("Group", "", children=[_Node("Button", "deep")])]
                ),
            ],
        )
        _window(com, root, monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest(max_depth=2))
        assert [rec.title for rec in snapshot.elements] == ["a", "leaf", "deep"]
        assert snapshot.depth_truncated is False and snapshot.truncated is False
        assert com.leaked() == [] and com.faults == []

    def test_a_wrapper_that_cannot_be_read_spends_a_level(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def raises(element: Any, prop_id: int) -> Any:
            raise OSError("provider gone")

        monkeypatch.setattr(ffi, "cached_prop", raises)
        reads, element = S._WalkReads(_APP.window_id), object()
        assert reads.spends_depth(element) is True
        # Nothing was read, so its record reads the element again.
        assert reads.named(element) is None


#: The fixture window's own handle, and the handles the fake windows below stand for.
_OWN = _APP.window_id
_DIALOG = 0x200
_INNER = 0x300


def _with_dialog(*, first: bool = True, dialog_children: int = 2) -> _Node:
    """A window whose own controls are "Text Editor" and "Status", with a dialog listed.

    UIA lists a top-level window the target owns (here "Save As") among its children, as
    it does for Notepad's Save As dialog and a message box.
    """
    dialog = _Node(
        "Window",
        "Save As",
        children=[_Node("Edit", "File name:")]
        + [_Node("Button", f"Dialog button {n}") for n in range(dialog_children - 1)],
    )
    own = [_Node("Edit", "Text Editor"), _Node("Text", "Status")]
    return _Node("Window", "Notepad", children=[dialog, *own] if first else [*own, dialog])


def _handles(
    com: _FakeCom,
    monkeypatch: pytest.MonkeyPatch,
    handles: "dict[str, Any]",
    roots: "dict[int, int] | None" = None,
) -> "list[str]":
    """Give each named ``Window`` node a window handle, and each handle a root window.

    A handle maps to itself unless *roots* says otherwise, as ``GetAncestor(GA_ROOT)``
    answers for a top-level window; a root of 0 is the call failing, as it does for a
    window destroyed during the walk. A handle value that is an exception is raised by
    the read. Returns the names whose handle was read, in order.
    """
    reads: list[str] = []

    def prop_value_ex(element: Any, prop_id: int):
        if prop_id == ffi.UIA_IsPasswordPropertyId:
            return ffi.S_OK, ffi.VT_BOOL, com.secure_read(element)
        assert prop_id == ffi.UIA_NativeWindowHandlePropertyId
        name = com.node_of(element).name
        reads.append(name)
        handle = handles.get(name, 0)
        if isinstance(handle, Exception):
            raise handle
        return ffi.S_OK, ffi.VT_I4, handle

    def get_ancestor(hwnd: Any, flags: int) -> int:
        assert flags == ffi.GA_ROOT
        root = (roots or {}).get(hwnd.value, hwnd.value)
        if isinstance(root, Exception):
            raise root
        return root

    monkeypatch.setattr(ffi, "prop_value_ex", prop_value_ex)
    monkeypatch.setattr(ffi, "_libraries", lambda: {"user32": _User32(get_ancestor)})
    return reads


class _User32:
    """``user32`` with only ``GetAncestor``, the one call the walk's window test makes."""

    def __init__(self, get_ancestor: "Any") -> None:
        self.GetAncestor = get_ancestor


class TestAWindowsWalkReadsOnlyTheWindowItNames:
    """A top-level window UIA lists under the target is left out of the target's tree.

    Measured on Windows Server 2025: with Notepad's Save As dialog open, Notepad's own
    window listed 104 records against its 25, the dialog first, so every control of
    Notepad's own moved to a new index; and a message box the target policy refuses was
    read in full through the form that owns it.
    """

    def test_an_owned_dialog_is_left_out_with_its_whole_subtree(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _with_dialog(), monkeypatch)
        _handles(com, monkeypatch, {"Save As": _DIALOG})
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        assert _listing(snapshot) == [("Text Editor", 1), ("Status", 1)]
        assert [rec.index for rec in snapshot.elements] == [0, 1]
        assert snapshot.truncated is False and snapshot.walk_stop == ""
        # The dialog's controls were never read: no secure read reached them either.
        assert "File name:" not in com.secure_reads
        assert com.leaked() == [] and com.faults == []

    def test_the_windows_own_indices_are_the_ones_it_has_with_no_dialog_open(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _with_dialog(first=False), monkeypatch)
        _handles(com, monkeypatch, {"Save As": _DIALOG})
        closed = _listing(S.build_snapshot(_APP, SnapshotRequest()))
        _window(com, _with_dialog(), monkeypatch)
        assert _listing(S.build_snapshot(_APP, SnapshotRequest())) == closed

    def test_a_click_by_index_finds_the_control_behind_the_dialog(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The lookup leaves the same windows out, so the positions agree."""
        _window(com, _with_dialog(dialog_children=30), monkeypatch)
        _handles(com, monkeypatch, {"Save As": _DIALOG})
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        status = snapshot.elements[1]
        assert status.title == "Status"
        with S.addressed(_APP, status, WindowsBackend._action_budget(snapshot.walk_budget)) as el:
            assert com.node_of(el).name == "Status"
        assert com.leaked() == [] and com.faults == []

    def test_a_dialog_left_out_spends_none_of_the_node_budget(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _window(com, _with_dialog(dialog_children=40), monkeypatch)
        _handles(com, monkeypatch, {"Save As": _DIALOG})
        # A budget the window's two controls fit inside, with a level left to read.
        snapshot = S.build_snapshot(_APP, SnapshotRequest(max_nodes=3))
        assert _listing(snapshot) == [("Text Editor", 1), ("Status", 1)]
        assert snapshot.truncated is False
        assert com.leaked() == [] and com.faults == []

    @pytest.mark.parametrize(
        ("handle", "roots", "why"),
        [
            (_INNER, {_INNER: _OWN}, "a window inside this one, as an MDI child is"),
            (0, {}, "a Window element with no window of its own"),
            (_OWN, {}, "this window itself"),
            (_OWN - 0x1_0000_0000, {}, "this window, reported as a negative VT_I4"),
        ],
    )
    def test_a_window_that_is_part_of_this_one_is_kept(
        self,
        com: _FakeCom,
        monkeypatch: pytest.MonkeyPatch,
        handle: int,
        roots: "dict[int, int]",
        why: str,
    ) -> None:
        inner = _Node("Window", "Inner", children=[_Node("Button", "Inside")])
        _window(com, _Node("Window", "Notepad", children=[inner]), monkeypatch)
        _handles(com, monkeypatch, {"Inner": handle}, roots)
        assert _listing(S.build_snapshot(_APP, SnapshotRequest())) == [
            ("Inner", 1),
            ("Inside", 2),
        ], why

    @pytest.mark.parametrize(
        ("handles", "roots"),
        [
            ({"Save As": OSError("provider gone")}, {}),
            ({"Save As": _DIALOG}, {_DIALOG: OSError("user32 gone")}),
            ({"Save As": _DIALOG}, {_DIALOG: 0}),
        ],
        ids=["the handle read raises", "the root read raises", "the root read fails"],
    )
    def test_a_window_element_it_cannot_read_is_kept(
        self,
        com: _FakeCom,
        monkeypatch: pytest.MonkeyPatch,
        handles: "dict[str, Any]",
        roots: "dict[int, Any]",
    ) -> None:
        """Leaving it out would hide what it holds from the secure-field scan."""
        _window(com, _with_dialog(), monkeypatch)
        _handles(com, monkeypatch, handles, roots)
        titles = [rec.title for rec in S.build_snapshot(_APP, SnapshotRequest()).elements]
        assert titles[:2] == ["Save As", "File name:"]
        assert com.leaked() == [] and com.faults == []

    def test_a_handle_past_31_bits_is_compared_by_its_32_bits(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A handle with its top bit set reads negative as a ``VT_I4`` and sign-extended
        from ``GetAncestor``, and both name the same window."""
        app = replace(_APP, window_id=0xFFFF_FFFF_8000_0077)
        dialog = _Node("Window", "Save As", children=[_Node("Button", "Save")])
        own = _Node("Window", "Self", children=[_Node("Button", "Inside")])
        _window(com, _Node("Window", "Notepad", children=[dialog, own]), monkeypatch)
        _handles(
            com,
            monkeypatch,
            {"Save As": 0x8000_0200 - 0x1_0000_0000, "Self": 0x8000_0077 - 0x1_0000_0000},
            {0x8000_0200: 0xFFFF_FFFF_8000_0200},
        )
        assert _listing(S.build_snapshot(app, SnapshotRequest())) == [("Self", 1), ("Inside", 2)]

    def test_only_a_window_element_costs_a_live_read(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _mixed()
        root.children.append(_Node("Window", "Save As", children=[_Node("Button", "Save")]))
        _window(com, root, monkeypatch)
        reads = _handles(com, monkeypatch, {"Save As": _DIALOG})
        S.build_snapshot(_APP, SnapshotRequest())
        assert reads == ["Save As"]


def _nodes(root: _Node) -> "list[_Node]":
    """Every node under *root*, *root* left out."""
    out: "list[_Node]" = []
    pending = list(root.children)
    while pending:
        node = pending.pop()
        out.append(node)
        pending.extend(node.children)
    return out


class TestEachPropertyIsReadOncePerElement:
    """The walk, the lookup and the records read each cached property of an element once.

    The walk's ``keeps`` needs an element's role, its ``spends_depth`` the role and the
    name, and the record both again. Read three times and twice, a plain read of a browser
    window took longer than one that reads each once.
    """

    @pytest.fixture(name="reads")
    def reads_fixture(
        self, com: _FakeCom, monkeypatch: pytest.MonkeyPatch
    ) -> "Counter[tuple[_Node, int]]":
        reads: "Counter[tuple[_Node, int]]" = Counter()
        read = com.cached_prop

        def counted(element: Any, prop_id: int) -> Any:
            reads[com.node_of(element), prop_id] += 1
            return read(element, prop_id)

        monkeypatch.setattr(ffi, "cached_prop", counted)
        return reads

    def test_a_snapshot_reads_each_property_of_each_element_once(
        self, com: _FakeCom, reads: "Counter[tuple[_Node, int]]", monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _mixed()
        _window(com, root, monkeypatch)
        S.build_snapshot(_APP, SnapshotRequest())
        assert {node for node, _prop in reads} == set(_nodes(root))
        for node in _nodes(root):
            assert reads[node, ffi.UIA_ControlTypePropertyId] == 1, node.name or node.role
            assert reads[node, ffi.UIA_NamePropertyId] == 1, node.name or node.role
        assert [key for key, count in reads.items() if count > 1] == []

    def test_a_lookup_reads_the_role_and_name_of_each_element_it_walks_once(
        self, com: _FakeCom, reads: "Counter[tuple[_Node, int]]", monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Up to the addressed element, then the containers above it, read for the scroll."""
        _window(com, _mixed(), monkeypatch)
        snapshot = S.build_snapshot(_APP, SnapshotRequest())
        note = next(rec for rec in snapshot.elements if rec.title == "Note 1")
        reads.clear()
        budget = WindowsBackend._action_budget(snapshot.walk_budget)
        with S.addressed_chain(_APP, note, budget) as links:
            assert [com.node_of(link.element).name for link in links] == [
                "Note 1",
                "",
                "Toolbar",
            ]
        assert [key for key, count in reads.items() if count > 1] == []
        assert com.leaked() == [] and com.faults == []

    def test_the_role_keeps_read_is_used_for_that_element_only(self, com: _FakeCom) -> None:
        save = com.mint("element", _Node("Button", "Save"))
        wrapper = com.mint("element", _Node("Pane"))
        reads = S._WalkReads(_APP.window_id)
        assert reads.keeps(save) is True
        assert reads.spends_depth(wrapper) is False
        assert reads.named(wrapper) == ("Pane", "")
        ffi.release_all([save, wrapper])
        assert com.leaked() == [] and com.faults == []


class TestTheWindowHandleRead:
    """``windows_ffi.element_window_handle``: 0 for none, ``None`` unread, 32 bits."""

    @pytest.mark.parametrize(
        ("answer", "handle"),
        [
            ((ffi.S_OK, ffi.VT_I4, 0x2A0B2E), 0x2A0B2E),
            ((ffi.S_OK, ffi.VT_I4, -2), 0xFFFFFFFE),
            ((ffi.S_OK, ffi.VT_I4, 0), 0),
            ((ffi.S_OK, ffi.VT_UNKNOWN, 0x7FFD00000000), 0),
            ((0x80131509, ffi.VT_EMPTY, None), None),
            ((0x80131509, ffi.VT_UNKNOWN, None), None),
            ((ffi.S_OK, ffi.VT_BSTR, "0x2A"), None),
            ((ffi.S_OK, ffi.VT_BOOL, True), None),
        ],
        ids=[
            "a handle",
            "a negative VT_I4",
            "none",
            "unsupported",
            "failed",
            "failed with the sentinel type",
            "text",
            "a bool",
        ],
    )
    def test_each_answer(
        self, monkeypatch: pytest.MonkeyPatch, answer: "tuple[int, int, Any]", handle: Any
    ) -> None:
        seen: list[int] = []

        def read(element: Any, prop_id: int) -> "tuple[int, int, Any]":
            seen.append(prop_id)
            return answer

        monkeypatch.setattr(ffi, "prop_value_ex", read)
        assert ffi.element_window_handle(object()) == handle
        assert seen == [30020] == [ffi.UIA_NativeWindowHandlePropertyId]

    def test_a_raising_read_is_unread(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(element: Any, prop_id: int) -> "tuple[int, int, Any]":
            raise OSError("COM call failed")

        monkeypatch.setattr(ffi, "prop_value_ex", boom)
        assert ffi.element_window_handle(object()) is None

    def test_it_is_not_a_cached_walk_property(self) -> None:
        """Read live on a ``Window`` element only, so the walk pays nothing for it."""
        assert ffi.UIA_NativeWindowHandlePropertyId not in ffi.CACHED_WALK_PROPERTIES
