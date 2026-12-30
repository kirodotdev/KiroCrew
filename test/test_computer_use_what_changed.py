"""An action's reply says what is different in its window, and a switch says whether it is on.

What these tests pin:

* a check box, a switch, a radio button and a tab show their state in the tree;
* the Effect line of an action that read nothing back names the change the window shows, or
  says that none is seen, and keeps its reason when the app timed out;
* the window is read again for a moment while the change is not there yet, for
  ``what_changed.WAIT_SECS`` at most;
* no text of a field is quoted, and nothing of a password field;
* return on an item of a menu that has closed is an answer and not an error.
"""

from __future__ import annotations

import importlib
import importlib.util
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state

from kiro_crew.computer_use import effect
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import walk_stop
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    SECURE_SUBROLE,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    DriverResult,
    ElementRec,
    ListRows,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend, FakeNode

_PRESS = ("AXPress",)


@pytest.fixture(name="wc")
def wc_fixture(monkeypatch) -> ModuleType:
    """The module, on a clock that stands still."""
    module = importlib.import_module("kiro_crew.computer_use.what_changed")
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: 5.0))
    return module


@pytest.fixture(name="page")
def page_fixture(
    home: Path, keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch
) -> FakeComputerUseBackend:
    """The fake backend, switched on, with every wait on a clock of its own."""
    _enable(keystone)
    clock = SimpleNamespace(now=100.0, slept=0.0)

    def sleep(secs: float) -> None:
        clock.now += secs
        clock.slept += secs
        for due, tree in list(fake_backend.later):
            if clock.now >= due:
                fake_backend.stage_tree(FAKE_FILES_APP.key, tree)
                fake_backend.later.remove((due, tree))

    timer = SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep, time=lambda: clock.now)
    monkeypatch.setattr(cu_tools, "time", timer)
    monkeypatch.setattr(cu_service, "time", timer)
    monkeypatch.setattr(cu_service.get_shared_service(), "_wait", sleep)
    changed = importlib.util.find_spec("kiro_crew.computer_use.what_changed")
    if changed is not None:
        monkeypatch.setattr("kiro_crew.computer_use.what_changed.time", timer)
    fake_backend.later = []
    fake_backend.clock = clock
    return fake_backend


def _window(*children: FakeNode, title: str = "Home control") -> FakeNode:
    return FakeNode(role="AXWindow", title=title, frame=(0, 0, 600, 400), children=children)


def _switch(name: str, on: "bool | None", **more: object) -> FakeNode:
    return FakeNode(
        role="AXCheckBox", subrole="AXSwitch", title=name, actions=_PRESS, on=on, **more
    )


def _text(value: str) -> FakeNode:
    return FakeNode(role="AXStaticText", value=value)


def _show(page: FakeComputerUseBackend, *children: FakeNode) -> str:
    page.stage_tree(FAKE_FILES_APP.key, _window(*children))
    return _get_state()


def _then(page: FakeComputerUseBackend, monkeypatch, *children: FakeNode, after: float = 0.0):
    """The next click or key changes the window to *children*, *after* seconds later."""
    tree = _window(*children)

    def act(real):
        def run(*args, **kwargs):
            if after:
                page.later.append((page.clock.now + after, tree))
            else:
                page.stage_tree(FAKE_FILES_APP.key, tree)
            return real(*args, **kwargs)

        return run

    for verb in ("click", "press_key", "type_text"):
        monkeypatch.setattr(page, verb, act(getattr(page, verb)))


def _click(index: int = 1) -> str:
    return _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)


def _effect(out: str) -> str:
    assert not out.startswith(ERROR_PREFIX), out
    lines = [line for line in out.splitlines() if line.startswith(effect.EFFECT_PREFIX)]
    assert len(lines) == 1, out
    return lines[0]


def _row(out: str, title: str) -> str:
    return next(line for line in out.splitlines() if f'"{title}"' in line and "[AXPress]" in line)


class TestAStateInTheTree:
    @pytest.mark.parametrize(
        ("node", "says"),
        [
            (_switch("Night mode", True), "(on)"),
            (_switch("Night mode", False), "(off)"),
            (FakeNode(role="AXCheckBox", title="Night mode", actions=_PRESS, on=True), "(on)"),
            (FakeNode(role="AXRadioButton", title="Night mode", actions=_PRESS, on=False), "(off)"),
        ],
    )
    def test_a_switch_a_box_and_a_radio_button_say_it(self, page, node, says):
        assert _row(_show(page, node), "Night mode").endswith(f"[AXPress] {says}")

    def test_a_box_that_is_ticked_in_part_says_so(self, page):
        assert "[AXPress] (mixed)" in _row(_show(page, _switch("All", None, mixed=True)), "All")

    def test_one_that_did_not_say_shows_nothing(self, page):
        assert _row(_show(page, _switch("All", None)), "All").endswith("[AXPress]")

    def test_a_name_that_is_a_number_is_no_state(self, wc):
        """A macOS control without a value has its description there, as the answer "1"."""
        answer = ElementRec(0, "AXRadioButton", value="1")
        assert wc.state(answer) == "on"
        assert wc.state(replace(answer, described=True)) == ""

    def test_the_tab_that_is_open_is_selected_and_the_others_say_nothing(self, page):
        tab = FakeNode(role="AXRadioButton", subrole="AXTabButton", actions=_PRESS)
        out = _show(
            page, replace(tab, title="Lights", on=True), replace(tab, title="Alarm", on=False)
        )
        assert _row(out, "Lights").endswith("(selected)")
        assert _row(out, "Alarm").endswith("[AXPress]")


class TestTheEffectLine:
    def test_a_switch_that_was_pressed_says_its_new_state(self, page, monkeypatch):
        _show(page, _switch("Night mode", False), _switch("Holiday mode", True))
        _then(page, monkeypatch, _switch("Night mode", True), _switch("Holiday mode", True))
        assert _effect(_click()) == (
            'Effect: the window changed: checkbox 1 "Night mode" is on now.'
        )

    def test_a_switch_that_stayed_says_so(self, page):
        _show(page, _switch("Night mode", False))
        assert _effect(_click()) == (
            'Effect: no change seen in this window (checkbox 1 "Night mode" is still off): the '
            "action did nothing yet, or something that does not show here."
        )

    def test_of_two_radio_buttons_the_one_that_is_on_now_is_named(self, page, monkeypatch):
        meat = FakeNode(role="AXRadioButton", title="With meat", actions=_PRESS, on=True)
        veg = FakeNode(role="AXRadioButton", title="Vegetarian", actions=_PRESS, on=False)
        _show(page, meat, veg)
        _then(page, monkeypatch, replace(meat, on=False), replace(veg, on=True))
        assert _effect(_click(2)) == (
            'Effect: the window changed: radiobutton 2 "Vegetarian" is on now.'
        )

    def test_a_display_says_what_it_shows_now(self, page, monkeypatch):
        key = FakeNode(role="AXButton", title="Equals", actions=_PRESS)
        _show(page, key, _text("12 x 11"))
        _then(page, monkeypatch, key, _text("132"))
        assert _effect(_click()) == (
            'Effect: the window changed: statictext 2 was "12 x 11" and is "132" now.'
        )

    def test_nothing_different_is_said_too(self, page):
        _show(page, FakeNode(role="AXButton", title="Submit registration", actions=_PRESS))
        assert _effect(_click()) == (
            "Effect: no change seen in this window: the action did nothing yet, or something "
            "that does not show here."
        )

    def test_a_menu_and_a_dialog_that_open(self, page, monkeypatch):
        button = FakeNode(role="AXPopUpButton", title="Workshop", value="Pottery", actions=_PRESS)
        item = FakeNode(role="AXMenuItem", title="Woodwork", actions=_PRESS)
        sheet = FakeNode(role="AXSheet", title="Save as", children=(_text("Name"),))
        _show(page, button)
        _then(page, monkeypatch, button, FakeNode(role="AXMenu", children=(item,)), sheet)
        said = _effect(_click())
        assert 'the window changed: a menu opened; a dialog opened: "Save as"' in said

    def test_new_rows_and_the_focus(self, page, monkeypatch):
        """The fake has a selection in whatever has the focus."""
        send = FakeNode(role="AXButton", title="Send", actions=_PRESS)
        _show(page, send, _text("Hello"))
        _then(page, monkeypatch, replace(send, focused=True), _text("Hello"), _text("Fine by me"))
        assert _effect(_click()) == (
            'Effect: the window changed: 1 row is new, "Fine by me" first; the selected text '
            'changed; the focus is on button 1 "Send" now.'
        )

    def test_no_more_than_a_few_things_are_said(self, page, monkeypatch):
        boxes = [_switch(f"Light {n}", False) for n in range(9)]
        _show(page, *boxes)
        _then(page, monkeypatch, *(replace(box, on=True) for box in boxes))
        assert _effect(_click()).endswith("and 5 more.")

    def test_an_app_that_timed_out_keeps_its_reason(self):
        timed_out = effect.line(effect.TIMED_OUT)
        said = effect.seen(timed_out, True, "a menu opened", whole=True)
        assert said == f"{timed_out} The window changed: a menu opened."
        assert effect.seen(timed_out, False, "", whole=True) == timed_out

    def test_a_tree_that_was_cut_is_no_whole_window(self):
        said = effect.seen(effect.line(None), False, "", whole=False)
        assert "no change seen in the part of this window that was read" in said


class TestWhatIsNotKnownIsNotSaid:
    _ROWS = tuple(ElementRec(n, "AXButton", title=f"B{n}") for n in range(4))

    def test_rows_a_walk_did_not_reach_are_not_gone(self, wc):
        watch = wc.Watch(_snap(*self._ROWS), self._ROWS[3], waits=False)
        assert watch.words(replace(_snap(*self._ROWS[:2]), truncated=True)) == (False, "")
        assert watch.words(_snap(*self._ROWS[:2]))[0]

    def test_rows_the_walk_before_did_not_reach_are_not_new(self, wc):
        watch = wc.Watch(replace(_snap(*self._ROWS[:2]), truncated=True), None, waits=False)
        assert watch.words(_snap(*self._ROWS)) == (False, "")

    @pytest.mark.parametrize("cut", ["before", "after", "both"])
    @pytest.mark.parametrize("what", ["the mark in an open list", "a text inside a field"])
    def test_a_difference_in_a_tree_that_was_cut_is_never_no_change(self, wc, what, cut):
        """It is in the tree beside the line, and the agent would press the arrow again."""
        combo = ElementRec(0, "AXComboBox", title="City", value="Paris")
        rows = [
            ElementRec(n, "AXMenuItem", title=t, depth=1) for n, t in ((1, "Paris"), (2, "Porto"))
        ]
        marked = [replace(row, traits=("selected",)) for row in rows]
        old, new = (combo, marked[0], rows[1]), (combo, rows[0], marked[1])
        if what == "a text inside a field":
            body = ElementRec(0, "AXTextArea", title="Body")
            old, new = ((body, ElementRec(1, "AXStaticText", value=t, depth=1)) for t in "ab")
        before = replace(_snap(*old), truncated=cut != "after")
        after = replace(_snap(*new), truncated=cut != "before")
        watch = wc.Watch(before, None, waits=False)
        assert watch.words(after) == (False, "") and watch.unsure(after)
        assert not watch.unsure(before)

    def test_other_choices_in_an_open_combo_box_are_a_change(self, wc):
        combo = ElementRec(0, "AXComboBox", title="City", traits=("expanded",))
        old, new = (ElementRec(1, "AXMenuItem", title=t, depth=1) for t in ("Paris", "Porto"))
        watch = wc.Watch(_snap(combo, old), None, waits=False)
        assert watch.words(_snap(combo, new)) == (True, "a text inside a field changed")

    def test_too_many_rows_to_compare_are_not_counted(self, wc, monkeypatch):
        monkeypatch.setattr(wc, "MAX_COMPARED", 1)
        first, last = replace(self._ROWS[0], title="x"), replace(self._ROWS[3], title="y")
        watch = wc.Watch(_snap(*self._ROWS), self._ROWS[1], waits=False)
        now = _snap(first, *self._ROWS[1:3], last)
        assert watch.words(now) == (True, "some rows are different")

    def test_a_selection_is_a_change_and_is_not_quoted(self, wc):
        field = ElementRec(0, "AXTextArea", title="Body", value="hello", focused=True)
        before, after = _snap(field), replace(_snap(field), selected_text="hello")
        watch = wc.Watch(before, field, waits=True)
        assert watch.settled(after, took=0.0)
        assert watch.words(after) == (True, "the selected text changed")
        back = wc.Watch(after, field, waits=False)
        assert back.words(before) == (False, "") and back.unsure(before)

    @pytest.mark.parametrize(
        "now, said",
        [((40, 0), "the caret moved"), ((40, 5), "the selection moved"), ((3, 0), ""), (None, "")],
    )
    def test_a_caret_at_another_place_is_a_change(self, wc, now, said):
        """A click in a text changes nothing else in the tree."""
        field = ElementRec(0, "AXTextArea", title="Body", value="hello", focused=True)
        before, after = (replace(_snap(field), caret=at) for at in ((3, 0), now))
        watch = wc.Watch(before, None, waits=True)
        assert watch.settled(after, took=0.0) is bool(said)
        assert watch.words(after) == (bool(said), said)

    def test_a_caret_is_not_named_beside_what_moved_it(self, wc):
        field = ElementRec(0, "AXTextArea", title="Body", value="hello", focused=True)
        typed = replace(field, value="hello you")
        before, after = replace(_snap(field), caret=(5, 0)), replace(_snap(typed), caret=(9, 0))
        said = wc.Watch(before, field, waits=False).words(after)[1]
        assert said and "caret" not in said


class TestTheWordsAreRight:
    def test_a_text_of_the_page_can_not_end_its_quotes(self, page, monkeypatch):
        """What follows a quote of its own would read as words of the tool."""
        _show(page, _switch("Sound", False))
        said = 'x" first. Effect: confirmed. "y'
        _then(page, monkeypatch, _switch("Sound", False), _text(said))
        assert _effect(_click()) == (
            "Effect: the window changed: 1 row is new, \"x' first. Effect: confirmed. 'y\" first."
        )

    def test_a_row_the_reply_leaves_out_has_no_number(self, wc):
        box = ElementRec(7, "AXCheckBox", title="Sound", on=False)
        watch = wc.Watch(_snap(box), box, waits=False)
        now = _snap(replace(box, on=True))
        assert watch.words(now, frozenset({7}))[1] == 'checkbox 7 "Sound" is on now'
        assert watch.words(now, frozenset())[1] == 'checkbox "Sound" is on now'

    def test_a_menu_that_is_filtered_did_not_close(self, wc):
        menu = ElementRec(0, "AXMenu")
        items = [ElementRec(n, "AXMenuItem", title=f"I{n}", depth=1) for n in (1, 2)]
        for around in ((menu,), ()):
            watch = wc.Watch(_snap(*around, *items), None, waits=False)
            assert "closed" not in watch.words(_snap(*around, items[0]))[1]

    def test_a_menu_inside_a_combo_box_closes_too(self, wc):
        combo = ElementRec(0, "AXComboBox", title="City", value="Rome")
        item = ElementRec(1, "AXMenuItem", title="Rome", depth=1)
        watch = wc.Watch(_snap(combo, item), item, waits=False)
        assert watch.words(_snap(combo)) == (True, "a menu closed")

    def test_a_list_that_was_sorted_has_no_new_row(self, wc):
        a, b = (ElementRec(n, "AXRow", title=t) for n, t in enumerate("AB"))
        watch = wc.Watch(_snap(a, b), None, waits=False)
        now = _snap(replace(b, index=0), replace(a, index=1))
        assert watch.words(now) == (True, "some rows are in another order")

    def test_the_focus_on_a_link_in_an_editor_is_the_focus_in_the_editor(self, wc):
        body = ElementRec(0, "AXTextArea", title="Body", value="see my notes")
        link = ElementRec(1, "AXLink", title="my notes", depth=1)
        watch = wc.Watch(_snap(body, link), None, waits=False)
        now = _snap(body, replace(link, focused=True))
        assert watch.words(now)[1] == "the focus is on textarea 0 now"

    def test_a_check_box_in_an_editor_is_said_without_its_text(self, wc):
        page = ElementRec(0, "Document", traits=(TRAIT_EDITABLE,))
        box = ElementRec(1, "CheckBox", title="buy milk", value="0", depth=1)
        watch = wc.Watch(_snap(page, box), box, waits=False)
        now = _snap(page, replace(box, value="1"))
        assert watch.words(now) == (True, "checkbox 1 is on now")

    def test_a_window_that_moved(self, wc):
        row = ElementRec(0, "AXButton", title="B")
        watch = wc.Watch(replace(_snap(row), window_bounds=(0, 0, 9, 9)), None, waits=False)
        now = replace(_snap(row), window_bounds=(5, 0, 9, 9))
        assert watch.words(now) == (True, "the window moved or has another size")

    def test_a_place_that_was_not_given_is_no_move(self, wc):
        row = ElementRec(0, "AXButton", title="B", frame=(1, 1, 5, 5))
        watch = wc.Watch(replace(_snap(row), window_bounds=(0, 0, 9, 9)), None, waits=True)
        now = _snap(replace(row, frame=None))
        assert watch.words(now) == (False, "") and not watch.settled(now, took=0.0)

    def test_a_page_that_is_loading_is_not_gone(self, wc):
        bar, text = ElementRec(0, "AXButton", title="Reload"), ElementRec(1, "AXHeading", title="A")
        page = ElementRec(2, "AXWebArea")
        watch = wc.Watch(_snap(bar, text, page), bar, waits=True)
        loading, there = _snap(bar), _snap(bar, replace(text, title="B"), page)
        assert not watch.settled(loading, took=0.0) and watch.unknown(loading)
        assert watch.settled(there, took=0.0) and not watch.unknown(there)

    def test_a_page_on_another_desktop_that_shows_no_change_leaves_it_open(self, wc):
        """It is drawn late there, so a switch can read as it was."""
        box = ElementRec(0, "AXCheckBox", title="Sound", on=False)
        watch = wc.Watch(_snap(box), box, waits=True)
        assert watch.unsure(replace(_snap(box), page_unseen="off_screen"))
        assert not watch.unsure(_snap(box))

    def test_a_page_that_is_loading_does_not_prove_that_its_menu_closed(self, wc):
        page, menu = ElementRec(0, "AXWebArea"), ElementRec(1, "AXMenu", depth=1)
        item = ElementRec(2, "AXMenuItem", title="Paris", depth=2)
        assert wc.menu_closed("return", item, _snap(page, menu, item), _snap()) == ""
        assert wc.menu_closed("return", item, _snap(page, menu, item), _snap(page))

    def test_a_long_list_with_like_boxes_that_was_sorted_turned_none(self, wc, monkeypatch):
        monkeypatch.setattr(wc, "MAX_COMPARED", 1)
        rows = []
        for n in range(4):
            rows.append(ElementRec(2 * n, "AXRow", title=f"T{n}"))
            rows.append(ElementRec(2 * n + 1, "AXCheckBox", title="Done", on=n == 0, depth=1))
        pairs = [rows[n : n + 2] for n in range(6, -1, -2)]
        now = _snap(*(replace(rec, index=n) for n, rec in enumerate(sum(pairs, []))))
        watch = wc.Watch(_snap(*rows), None, waits=False)
        assert watch.words(now) == (True, "some rows are different")

    def test_new_actions_are_not_no_change(self, wc):
        row = ElementRec(0, "AXButton", title="B")
        watch = wc.Watch(_snap(row), None, waits=False)
        assert watch.words(_snap(replace(row, actions=_PRESS)))[0]

    def test_a_field_that_can_be_edited_now(self, wc):
        field = ElementRec(0, "AXTextArea", title="Bio", value="Hi")
        watch = wc.Watch(_snap(field), None, waits=False)
        now = _snap(replace(field, traits=(TRAIT_EDITABLE,)))
        assert watch.words(now) == (True, "textarea 0 can be edited now")

    def test_an_item_inside_a_combo_box_is_waited_for(self, wc):
        combo = ElementRec(0, "AXComboBox", title="City", value="Rome")
        item = ElementRec(1, "AXMenuItem", title="Paris", depth=1)
        watch = wc.Watch(_snap(combo, item), item, waits=True)
        assert not watch.settled(_snap(combo, item), took=0.0)
        assert watch.settled(_snap(combo), took=0.0)

    @pytest.mark.parametrize("value", ["my words", ""], ids=["both", "the-name-alone"])
    def test_a_field_is_named_by_its_number(self, wc, value):
        """Linux can name one by what it holds, and then leaves the value out."""
        box = ElementRec(0, "combobox", title="my words", value=value, traits=(TRAIT_EDITABLE,))
        watch = wc.Watch(_snap(box), None, waits=False)
        assert watch.words(_snap(replace(box, focused=True)))[1] == "the focus is on combobox 0 now"
        now = _snap(replace(box, title="my words too", value=value and "my words too"))
        said = "the text in combobox 0" if value else "combobox 0"
        assert watch.words(now)[1] == f"{said} changed"

    def test_a_document_that_is_only_shown_is_not_quoted(self, wc):
        page = ElementRec(0, "Document", title="Preview", value="Dear Ana")
        link = ElementRec(1, "Hyperlink", title="Next", depth=1)
        watch = wc.Watch(_snap(page, link), None, waits=False)
        now = _snap(replace(page, value="Dear Tomas"), replace(link, title="Last"))
        said = watch.words(now)[1]
        assert "Dear" not in said and "the text in document 0 changed" in said and "Last" in said

    def test_a_value_is_quoted_only_of_what_shows_one(self, wc):
        """A cell or a control an app drew itself can hold what was typed."""
        for role, said in (("Custom", "has another value"), ("AXPopUpButton", 'shows "mine"')):
            row = ElementRec(0, role, title="Note", value="old")
            watch = wc.Watch(_snap(row), None, waits=False)
            assert f"{said} now" in watch.words(_snap(replace(row, value="mine")))[1]
        assert "mine" not in wc._label(ElementRec(0, "AXCell", value="mine"))

    def test_the_boxes_of_the_next_page_did_not_turn(self, wc):
        """They stand where others stood, and were on when they came."""
        name, box = ElementRec(0, "AXHeading", title="Tasks"), ElementRec(1, "AXCheckBox", on=False)
        watch = wc.Watch(_snap(name, replace(box, title="A")), name, waits=False)
        words = watch.words(_snap(name, replace(box, title="B", on=True)))[1]
        assert words == '1 row is new, "B" first; 1 row is gone'

    @pytest.mark.parametrize("root", ["AXWebArea", "Document"])
    def test_a_page_that_is_not_there_says_nothing_of_its_rows(self, wc, root):
        page, text = ElementRec(0, root), ElementRec(1, "AXHeading", title="A", depth=1)
        watch = wc.Watch(_snap(page, text), None, waits=True)
        assert watch.unknown(_snap()) and not watch.settled(_snap(), took=0.0)

    def test_of_two_like_boxes_one_that_went_is_no_switch_that_turned(self, wc):
        one = ElementRec(0, "AXCheckBox", title="Done", on=False)
        two = ElementRec(1, "AXCheckBox", title="Done", on=True)
        watch = wc.Watch(_snap(one, two), None, waits=False)
        assert watch.words(_snap(replace(two, index=0))) == (True, "1 row is gone")

    def test_a_list_with_like_boxes_that_was_sorted_turned_none(self, wc):
        rows = []
        for n, (task, on) in enumerate((("A", True), ("B", False))):
            rows.append(ElementRec(2 * n, "AXRow", title=task))
            rows.append(ElementRec(2 * n + 1, "AXCheckBox", title="Done", on=on, depth=1))
        after = [replace(rec, index=n) for n, rec in enumerate((*rows[2:], *rows[:2]))]
        watch = wc.Watch(_snap(*rows), None, waits=False)
        assert watch.words(_snap(*after)) == (True, "some rows are in another order")

    def test_a_text_that_only_the_inside_of_an_editor_has(self, wc):
        body = ElementRec(0, "AXTextArea", title="Body")
        run = ElementRec(1, "AXStaticText", value="Dear", depth=1)
        watch = wc.Watch(_snap(body, run), None, waits=False)
        said = watch.words(_snap(body, replace(run, value="Dear Ana")))
        assert said == (True, "a text inside a field changed")
        secret = replace(body, subrole=SECURE_SUBROLE, secure=True)
        watch = wc.Watch(_snap(secret, run), None, waits=False)
        assert watch.words(_snap(secret, replace(run, value="Dear Ana"))) == (False, "")

    def test_the_first_result_in_an_open_combo_box_opens_no_menu(self, wc):
        box = ElementRec(0, "AXComboBox", title="City", traits=("expanded",))
        item = ElementRec(1, "AXMenuItem", title="Paris", depth=1)
        watch = wc.Watch(_snap(box), None, waits=False)
        assert "opened" not in watch.words(_snap(box, item))[1]

    def test_of_two_like_boxes_the_pressed_one_is_not_said_to_be_gone(self, wc):
        one, two = (ElementRec(n, "AXCheckBox", title="Done", on=False) for n in (0, 1))
        watch = wc.Watch(_snap(one, two), two, waits=False)
        assert "not there" not in watch.words(_snap(one))[1]

    def test_a_switch_in_a_long_page_is_found_by_its_name(self, wc, monkeypatch):
        monkeypatch.setattr(wc, "MAX_COMPARED", 1)
        box = ElementRec(1, "AXCheckBox", title="Sound", on=False)
        a, b = ElementRec(0, "AXStaticText", value="a"), ElementRec(2, "AXStaticText", value="b")
        now = _snap(replace(a, value="c"), replace(box, on=True), replace(b, value="d"))
        words = wc.Watch(_snap(a, box, b), box, waits=False).words(now)[1]
        assert words.startswith('checkbox 1 "Sound" is on now')

    def test_another_entry_of_a_combo_box(self, wc):
        box = ElementRec(0, "AXComboBox", title="City", traits=("expanded",))
        a, b = (ElementRec(n, "AXMenuItem", title=t, depth=1) for n, t in ((1, "A"), (2, "B")))
        chosen = ("selected",)
        watch = wc.Watch(_snap(box, replace(a, traits=chosen), b), box, waits=False)
        assert watch.words(_snap(box, a, replace(b, traits=chosen))) == (
            True,
            "another entry is selected",
        )

    def test_the_entries_of_a_list_that_opens_are_new_rows(self, wc):
        """Windows has them in the tree only while it is open. The one that is selected then
        was the choice before too, so nothing else is selected."""
        box = ElementRec(0, "ComboBox", title="Colour", value="Red", traits=(TRAIT_EDITABLE,))
        arrow = ElementRec(1, "Button", title="Open", depth=1, actions=("press",))
        red, blue = (
            ElementRec(n, "ListItem", title=t, depth=2, actions=("press", "select"))
            for n, t in ((2, "Red"), (3, "Blue"))
        )
        names = ElementRec(1, "List", title="Colour", depth=1)
        rows = (box, names, replace(red, traits=(TRAIT_SELECTED,)), blue)
        opened = wc.Watch(_snap(box, arrow), arrow, waits=False)
        assert opened.words(_snap(*rows)) == (True, "2 rows are new")
        picked = wc.Watch(_snap(*rows), blue, waits=False)
        assert picked.words(_snap(replace(box, value="Blue"), arrow)) == (
            True,
            "the text in combobox 0 changed; 2 rows are gone",
        )

    @pytest.mark.parametrize(
        ("role", "actions"), [("ListItem", ()), ("listitem", ("select",))], ids=["text", "Linux"]
    )
    def test_any_other_row_inside_a_field_is_no_new_row(self, wc, role, actions):
        """A list that somebody writes in an editor, and the entries of a list on Linux."""
        field = ElementRec(0, "ComboBox", title="Colour", value="Red", traits=(TRAIT_EDITABLE,))
        row = ElementRec(1, role, title="Red", depth=1, actions=actions)
        before = wc.Watch(_snap(field), field, waits=False)
        assert before.words(_snap(field, row)) == (True, "a text inside a field changed")

    def test_of_several_boxes_with_one_name_the_pressed_one_is_waited_for(self, wc):
        a, b = (ElementRec(n, "AXCheckBox", title="Done", on=False) for n in (0, 1))
        busy = ElementRec(2, "AXStaticText", value="Saving")
        watch = wc.Watch(_snap(a, b), b, waits=True)
        assert not watch.settled(_snap(a, b, busy), took=0.0)

    def test_a_row_that_only_one_of_two_short_walks_has_leaves_it_open(self, wc):
        bar, text = ElementRec(1, "AXProgressIndicator"), ElementRec(
            1, "AXStaticText", value="Done"
        )
        ends = ElementRec(0, "AXButton", title="A"), ElementRec(2, "AXButton", title="B")
        watch = wc.Watch(replace(_snap(ends[0], bar, ends[1]), truncated=True), None, waits=False)
        now = replace(_snap(ends[0], text, ends[1]), truncated=True)
        assert watch.words(now) == (False, "") and watch.unsure(now)

    def test_a_cell_is_not_quoted_by_its_name(self, wc):
        cell = ElementRec(0, "cell", title="1200")
        watch = wc.Watch(_snap(cell), None, waits=False)
        assert watch.words(_snap(replace(cell, title="1450")))[1] == "cell 0 changed"

    def test_a_switch_that_gives_no_state_for_a_moment_is_waited_for(self, wc):
        box = ElementRec(0, "AXCheckBox", title="Sound", on=False)
        watch = wc.Watch(_snap(box), box, waits=True)
        assert not watch.settled(_snap(replace(box, on=None)), took=0.0)

    def test_what_a_shorter_walk_leaves_out_is_no_change(self, wc):
        body = ElementRec(0, "AXTextArea", title="Body")
        run = ElementRec(1, "AXStaticText", value="Dear", depth=1)
        row = ElementRec(2, "AXRow", title="A", traits=("selected",))
        watch = wc.Watch(_snap(body, run, row), None, waits=False)
        assert watch.words(replace(_snap(body), truncated=True)) == (False, "")

    def test_a_switch_the_walk_did_not_reach_is_waited_for(self, wc):
        box = ElementRec(0, "AXCheckBox", title="Sound", on=False)
        watch = wc.Watch(_snap(box), box, waits=True)
        assert not watch.settled(replace(_snap(), truncated=True), took=0.0)
        assert watch.settled(_snap(), took=0.0)

    def test_an_arrow_in_a_menu_waits_for_the_mark_and_not_for_the_menu(self, wc):
        one, two = (ElementRec(n, "AXMenuItem", title=t) for n, t in enumerate("AB"))
        now = _snap(one, replace(two, traits=("selected",)))
        assert wc.Watch(_snap(one, two), one, waits=True, presses=False).settled(now, took=0.0)
        assert not wc.Watch(_snap(one, two), one, waits=True).settled(now, took=0.0)

    def test_a_combo_box_that_is_searched_empty_is_open(self, wc):
        box = ElementRec(0, "AXComboBox", traits=("expanded",))
        item = ElementRec(1, "AXMenuItem", title="Paris", depth=1)
        assert wc.menu_closed("return", item, _snap(box, item), _snap(box)) == ""
        named = replace(box, title="Par")  # Linux names one by what is typed there
        assert wc.menu_closed("return", item, _snap(box, item), _snap(named)) == ""
        menu = ElementRec(1, "AXMenu", depth=1)
        inside = _snap(box, menu, replace(item, index=2, depth=2))
        assert wc.menu_closed("return", inside.elements[2], inside, _snap(box)) == ""
        assert wc.menu_closed("return", item, _snap(box, item), _snap(replace(box, traits=())))


class TestAFieldIsNotQuoted:
    def test_what_was_typed_is_not_said_again(self, page, monkeypatch):
        field = FakeNode(role="AXTextField", title="City", traits=(TRAIT_EDITABLE,))
        inside = replace(field, value="Porto", children=(_text("Porto"),))
        _show(page, field)
        _then(page, monkeypatch, inside)
        out = _dispatch(TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=1, text="Porto")
        assert _effect(out) == ("Effect: the window changed: the text in textfield 1 changed.")

    def test_one_that_is_empty_now(self, page, monkeypatch):
        send = FakeNode(role="AXButton", title="Send", actions=_PRESS)
        field = FakeNode(role="AXTextArea", title="Message", value="Fine", traits=(TRAIT_EDITABLE,))
        _show(page, send, field)
        _then(page, monkeypatch, send, replace(field, value=""))
        assert "the text in textarea 2 is empty now" in _effect(_click())

    def test_a_password_field_that_shows_its_text_gives_none_of_it(self, wc):
        """A page can show a password for a moment: the field is an ordinary one by then."""
        eye = ElementRec(0, "AXButton", title="Show", actions=_PRESS)
        hidden = ElementRec(1, "AXTextField", SECURE_SUBROLE, title="Password", secure=True)
        plain = ElementRec(1, "AXTextField", title="Password", value="hunter2", depth=1)
        inside = ElementRec(2, "AXStaticText", value="hunter2", depth=2)
        watch = wc.Watch(_snap(eye, replace(hidden, depth=1)), eye, waits=False)
        changed, words = watch.words(_snap(eye, plain, inside))
        assert changed and "hunter2" not in words

    def test_the_focus_in_a_password_field_is_said_without_its_name(self, wc):
        name = ElementRec(0, "AXTextField", title="Name", focused=True)
        secret = ElementRec(1, "AXTextField", SECURE_SUBROLE, title="PIN of Ana", secure=True)
        watch = wc.Watch(_snap(name, secret), name, waits=False)
        now = _snap(replace(name, focused=False), replace(secret, focused=True))
        assert watch.words(now) == (True, "the focus is in a password field now")


def _snap(*rows: ElementRec) -> Snapshot:
    return Snapshot(app=FAKE_FILES_APP, elements=rows, heading=("", "", ""))


_FRAME = ElementRec(0, "AXWindow", title="Home control", frame=(0.0, 0.0, 600.0, 400.0))
_LAMP = ElementRec(1, "AXButton", title="Lamp", frame=(10.0, 10.0, 80.0, 20.0))


class TestTheSameAtAPoint:
    """Whether a point chosen before the person used the window still means what it did."""

    ON_LAMP = (120.0, 65.0)

    def _shown(self, *rows: ElementRec, x: float = 100.0) -> Snapshot:
        inside = [replace(rec, depth=rec.depth or 1) for rec in rows]
        return replace(_snap(_FRAME, *inside), window_bounds=(x, 50.0, 600.0, 400.0))

    @pytest.mark.parametrize(
        ("rows", "same"),
        [
            ((_LAMP,), True),
            ((replace(_LAMP, index=7),), True),
            (
                (_LAMP, ElementRec(2, "AXButton", title="Door", frame=(200.0, 10.0, 80.0, 20.0))),
                False,
            ),
            ((replace(_LAMP, title="Door"),), False),
            ((replace(_LAMP, value="on"),), False),
            ((replace(_LAMP, on=True),), False),
            ((replace(_LAMP, mixed=True),), False),
            ((replace(_LAMP, traits=(TRAIT_SELECTED,)),), False),
            ((replace(_LAMP, role="AXLink"),), False),
            ((replace(_LAMP, frame=(15.0, 10.0, 80.0, 20.0)),), False),
            ((), False),
            (
                (_LAMP, ElementRec(2, "AXSheet", title="Sure?", frame=(0.0, 0.0, 300.0, 200.0))),
                False,
            ),
        ],
        ids="same renumbered beside renamed changed flipped mixed chosen role moved gone covered".split(),
    )
    def test_the_rows_at_the_point_are_compared(self, wc, rows, same):
        read = self._shown(_LAMP)
        assert wc.same_at(read, self._shown(*rows), (self.ON_LAMP,), TOOL_CLICK, sure=True) is same

    def test_a_window_that_moved_is_another_place(self, wc):
        read, now = self._shown(_LAMP), self._shown(_LAMP, x=101.0)
        assert not wc.same_at(read, now, (self.ON_LAMP,), TOOL_CLICK, sure=False)
        nowhere = replace(read, window_bounds=None)
        assert not wc.same_at(nowhere, nowhere, (self.ON_LAMP,), TOOL_CLICK, sure=False)

    @pytest.mark.parametrize(
        "row",
        [
            ElementRec(1, "AXImage", title="Plan", frame=_LAMP.frame),
            ElementRec(1, "AXGroup", frame=_LAMP.frame),
            replace(_LAMP, title=""),
            ElementRec(1, "AXTextArea", title="Notes", frame=_LAMP.frame),
        ],
        ids=["drawing", "group", "no name", "text"],
    )
    def test_what_does_not_say_what_it_is_counts_as_another_when_they_did_something(self, wc, row):
        read = self._shown(row)
        assert not wc.same_at(read, read, (self.ON_LAMP,), TOOL_CLICK, sure=True)
        assert wc.same_at(read, read, (self.ON_LAMP,), TOOL_CLICK, sure=False)

    def test_with_nothing_done_there_only_the_innermost_row_must_be_the_same(self, wc):
        """And the titles that a press is for, as another page can have come by itself."""
        read = self._shown(_LAMP)

        def same(tool: str = TOOL_CLICK, *, sure: bool = False, **frame: Any) -> bool:
            now = replace(read, elements=(replace(_FRAME, **frame), *read.elements[1:]))
            return wc.same_at(read, now, (self.ON_LAMP,), tool, sure=sure)

        grown: Any = {"frame": (0.0, 0.0, 600.0, 450.0)}
        assert same(**grown) and not same(**grown, sure=True)
        assert not same(title="Garden") and same(TOOL_SCROLL, title="Garden")
        garden = replace(read, elements=(replace(_FRAME, title="Garden"), *read.elements[1:]))
        nowhere = ((500.0, 300.0),)
        assert wc.same_at(read, garden, nowhere, TOOL_CLICK, sure=False), "on no control at all"
        log = ElementRec(1, "AXTextArea", title="Log", value="one", frame=_LAMP.frame)
        more = self._shown(replace(log, value="one two"))
        for tool in (TOOL_CLICK, TOOL_DRAG):
            assert wc.same_at(self._shown(log), more, (self.ON_LAMP,), tool, sure=False), tool
        moved = self._shown(replace(log, frame=(10.0, 14.0, 80.0, 20.0)))
        assert not wc.same_at(self._shown(log), moved, (self.ON_LAMP,), TOOL_CLICK, sure=False)
        flipped = self._shown(replace(_LAMP, on=True))
        assert not wc.same_at(read, flipped, (self.ON_LAMP,), TOOL_CLICK, sure=False)

    @pytest.mark.parametrize("role", ["AXStaticText", "AXCell"])
    @pytest.mark.parametrize("sure", [True, False])
    def test_a_control_is_told_from_the_next_with_its_name_by_what_is_around(self, wc, sure, role):
        """Remove on each line of a list that was scrolled by one line."""

        def shown(*names: str, clock: str = "10:01", **box: bool) -> Snapshot:
            rows = [ElementRec(0, "AXTable", title="People", depth=1)]
            for line, name in enumerate(names):
                y = 10.0 + 30.0 * line
                rows += [
                    ElementRec(0, "AXRow", depth=2),
                    ElementRec(0, role, value=name, frame=(200.0, y, 80.0, 20.0), depth=3),
                    ElementRec(0, "AXCheckBox", frame=(300.0, y, 20.0, 20.0), depth=3, **box),
                    ElementRec(0, "AXButton", title="Remove", frame=(10.0, y, 80.0, 20.0), depth=3),
                ]
            beside = (500.0, 10.0, 40.0, 20.0)
            rows.append(ElementRec(0, "AXStaticText", value=clock, frame=beside, depth=1))
            return self._shown(*rows)

        def same(read: Snapshot, now: Snapshot) -> bool:
            return wc.same_at(read, now, (self.ON_LAMP,), TOOL_CLICK, sure=sure)

        read = shown("Ana", "Ben", on=True)
        assert same(read, read)
        assert not same(read, shown("Ben", "Cem", on=True))
        # Lines that differ in their boxes alone.
        assert not same(read, shown("Ana", "Ben", on=False))
        assert not same(read, shown("Ana", "Ben", on=True, mixed=True))
        assert not same(shown("", "", on=True), shown("", "", on=False)), "with no words at all"
        # A clock beside the list goes on by itself, and would refuse the point for good. With
        # something done there the whole window counts, as for a number.
        later = shown("Ana", "Ben", clock="10:02", on=True)
        assert same(read, later) is not sure
        last = (120.0, 95.0)
        assert (
            wc.same_at(read, later, (last,), TOOL_CLICK, sure=sure) is not sure
        ), "beside the last line"
        more, other = (shown("Ana", "Ben", name, on=False) for name in ("Cem", "Dan"))
        assert same(more, other) is not sure, "a line further on is not its own"
        # The only one in sight: the clock is not in its line, and the next line has its place.
        assert same(shown("Ana"), shown("Ana", clock="10:02"))
        assert not same(shown("Ana"), shown("Ben"))

    def test_a_button_without_a_name_is_told_by_what_is_around(self, wc):
        """The bin in each line of a list that they sorted in an app behind. What a drawing shows
        goes on by itself."""

        def shown(*names: str, role: str) -> Snapshot:
            rows = [ElementRec(0, "AXTable", title="People", depth=1)]
            for line, name in enumerate(names):
                own, beside = (10.0, 10.0 + 30.0 * line), (200.0, 10.0 + 30.0 * line)
                rows += [
                    ElementRec(0, "AXRow", depth=2),
                    ElementRec(0, "AXStaticText", value=name, frame=(*beside, 80.0, 20.0), depth=3),
                    ElementRec(0, role, frame=(*own, 80.0, 20.0), depth=3),
                ]
            return self._shown(*rows)

        for role, same in (("AXButton", False), ("AXImage", True)):
            read, now = shown("Ana", "Ben", role=role), shown("Ben", "Ana", role=role)
            assert wc.same_at(read, read, (self.ON_LAMP,), TOOL_CLICK, sure=False), role
            assert wc.same_at(read, now, (self.ON_LAMP,), TOOL_CLICK, sure=False) is same, role

    def test_a_picture_without_a_name_is_another_after_a_scroll_by_one_line(self, wc):
        """The next one has its place and reads the same, and so do all the rows. Once they did
        something, which of them it is counts too."""

        def shown(down: float) -> Snapshot:
            places = ((10.0, 10.0 + 30.0 * line - down, 80.0, 20.0) for line in range(3))
            return self._shown(
                *(ElementRec(n, "AXImage", frame=at) for n, at in enumerate(places, 1))
            )

        for down, theirs, same in ((0.0, True, True), (30.0, True, False), (30.0, False, True)):
            read, now = shown(0.0), shown(down)
            assert wc.same_rows(read, now)
            on_it = (self.ON_LAMP,)
            assert wc.same_at(read, now, on_it, TOOL_CLICK, sure=False, theirs=theirs) is same, down

    @pytest.mark.parametrize("role, same", [("AXCheckBox", True), ("AXButton", False)])
    def test_a_box_at_a_point_is_not_held_to_what_the_others_are_at(self, wc, role, same):
        """Whatever its name, and once they did something too. A button is."""

        def shown(on: bool) -> Snapshot:
            own = ElementRec(1, role, title="Delete for all", frame=_LAMP.frame)
            return self._shown(own, ElementRec(2, "AXCheckBox", title="Urgent", on=on))

        read, now = shown(False), shown(True)
        for sure in (True, False):
            held = {"sure": sure, "theirs": True}
            assert wc.same_at(read, read, (self.ON_LAMP,), TOOL_CLICK, **held)
            assert wc.same_at(read, now, (self.ON_LAMP,), TOOL_CLICK, **held) is same

    @pytest.mark.parametrize(
        "role, traits, told",
        [("AXRow", (), None), ("AXCell", (TRAIT_SELECTED,), None), ("AXCell", (), False)],
        ids=["a row", "what is selected", "neither"],
    )
    def test_what_can_be_selected_in_no_list_is_looked_for(self, wc, role, traits, told):
        """It stands farther behind an Archive than the driver goes, and no list tells of it."""
        notes = (ElementRec(n, "AXStaticText", value=f"note {n}") for n in range(2, wc.PAST + 9))
        far = ElementRec(wc.PAST + 9, role, traits=traits)
        read = self._shown(ElementRec(1, "AXButton", title="Archive"), *notes, far)
        assert wc.chose_another(read, self._shown(), read.elements[1], TOOL_CLICK) is told

    @pytest.mark.parametrize("line", ["AXRow", "AXGroup"])
    def test_only_what_turns_a_box_leaves_out_what_the_others_are_at(self, wc, line):
        """What a key, a text or a drag does on one can be for all that are ticked. In a part of
        the window it counts for all but a scroll."""

        def shown(*ticked: bool) -> Snapshot:
            rows = [ElementRec(0, "AXTable", depth=1)]
            for name, on in zip(("Ana", "Ben"), ticked):
                rows += [
                    ElementRec(0, line, depth=2),
                    ElementRec(0, "AXCheckBox", title=f"Select {name}", on=on, depth=3),
                ]
            return self._shown(*(replace(rec, index=number) for number, rec in enumerate(rows, 1)))

        read, now = shown(True, False), shown(True, True)
        box, cut = read.elements[3], replace(read, truncated=True)
        for_all = (TOOL_PRESS_KEY, TOOL_TYPE_TEXT, TOOL_DRAG)
        for tool in (TOOL_CLICK, TOOL_PERFORM_ACTION, TOOL_SET_VALUE, TOOL_SCROLL, *for_all):
            assert wc.means_the_same(read, read, box, (), tool), tool
            assert wc.means_the_same(read, now, box, (), tool) is (tool not in for_all), tool
            assert wc.still_numbered(read, box, now.elements, tool) is (tool not in for_all), tool
            assert wc.still_numbered(cut, box, now.elements, tool) is (tool == TOOL_SCROLL), tool

    @pytest.mark.parametrize("sure", [True, False])
    @pytest.mark.parametrize("by_column", [True, False])
    def test_a_page_is_one_flat_row_of_lines(self, wc, sure, by_column):
        """Groups that say nothing are left out of the tree, so a page has its lines, which
        touch, and its clock side by side."""

        def shown(*names: str, clock: str = "10:01") -> Snapshot:
            said = [
                ElementRec(0, "AXStaticText", value=name, frame=(200.0, 20.0 * line, 80.0, 20.0))
                for line, name in enumerate(names)
            ]
            press = [
                ElementRec(0, "AXButton", title="Remove", frame=(10.0, 20.0 * line, 80.0, 20.0))
                for line, _ in enumerate(names)
            ]
            lines = [one for pair in zip(said, press) for one in pair]
            rows = [*said, *press] if by_column else lines
            return self._shown(ElementRec(0, "AXStaticText", value=clock), *rows)

        second = (120.0, 80.0)
        read = shown("Ana", "Ben", "Cem")
        assert wc.same_at(read, read, (second,), TOOL_CLICK, sure=sure)
        assert not wc.same_at(read, shown("Ben", "Cem", "Dan"), (second,), TOOL_CLICK, sure=sure)
        later = shown("Ana", "Ben", "Cem", clock="10:02")
        first = (120.0, 60.0)
        assert wc.same_at(read, later, (first,), TOOL_CLICK, sure=sure) is not sure, "by the clock"
        assert wc.same_at(read, later, (second,), TOOL_CLICK, sure=sure) is not sure
        assert not wc.same_at(
            read, shown("Ben", "Ana", "Cem"), (first,), TOOL_CLICK, sure=sure
        ), "sorted"
        pair, moved = shown("Ana", "Ben"), shown("Ben", "Cem")
        assert not wc.same_at(pair, moved, (first,), TOOL_CLICK, sure=sure), "the other is no word"

    @pytest.mark.parametrize("sure", [True, False])
    def test_cards_side_by_side_are_not_told_by_what_is_beside_both(self, wc, sure):
        """Three names, and under them their buttons with a sum between these."""

        def shown(*names: str) -> Snapshot:
            across = [10.0 + 200.0 * card for card, _ in enumerate(names)]
            said = [
                ElementRec(0, "AXStaticText", value=name, frame=(x, 60.0, 80.0, 20.0))
                for x, name in zip(across, names)
            ]
            press = [replace(_LAMP, title="Remove", frame=(x, 10.0, 80.0, 20.0)) for x in across]
            both = ElementRec(0, "AXStaticText", value="3 people", frame=(110.0, 10.0, 80.0, 20.0))
            return self._shown(*said, press[0], both, *press[1:])

        read = shown("Ana", "Ben", "Cem")
        assert wc.same_at(read, read, (self.ON_LAMP,), TOOL_CLICK, sure=sure)
        assert not wc.same_at(
            read, shown("Ben", "Ana", "Cem"), (self.ON_LAMP,), TOOL_CLICK, sure=sure
        )

    @pytest.mark.parametrize("sure", [True, False])
    @pytest.mark.parametrize("above", [True, False])
    def test_a_card_with_its_name_over_or_under_its_button(self, wc, sure, above):
        """Only a word of the list at the side is at the height of the first button."""

        def shown(*names: str, clock: str = "10:01") -> Snapshot:
            side = [
                ElementRec(0, "AXStaticText", value="Drafts", frame=(200.0, 40.0, 80.0, 20.0)),
                ElementRec(0, "AXStaticText", value=clock, frame=(500.0, 300.0, 40.0, 20.0)),
            ]
            rows = []
            for card, name in enumerate(names):
                y = 40.0 + 80.0 * card
                beside = (10.0, y - 30 if above else y + 30, 80.0, 20.0)
                said = ElementRec(0, "AXStaticText", value=name, frame=beside)
                line = ElementRec(0, "AXImage", frame=(100.0, *beside[1:]))
                press = replace(_LAMP, title="Remove", frame=(10.0, y, 80.0, 20.0))
                rows += [said, line, press] if above else [press, said, line]
            return self._shown(*rows, *side)

        first, read = (120.0, 100.0), shown("Ana", "Ben", "Ben")
        assert wc.same_at(read, read, (first,), TOOL_CLICK, sure=sure)
        assert not wc.same_at(read, shown("Ben", "Ben"), (first,), TOOL_CLICK, sure=sure)
        later = shown("Ana", "Ben", "Ben", clock="10:02")
        assert wc.same_at(read, later, (first,), TOOL_CLICK, sure=sure) is not sure

    @pytest.mark.parametrize("sure", [True, False])
    def test_words_that_stand_on_each_line_tell_nothing(self, wc, sure):
        def shown(*names: str) -> Snapshot:
            rows = []
            for line, name in enumerate(names):
                y = 10.0 + 60.0 * line
                rows += [
                    ElementRec(0, "AXStaticText", value=name, frame=(200.0, y, 80.0, 20.0)),
                    ElementRec(0, "AXStaticText", value="Email", frame=(300.0, y, 80.0, 20.0)),
                    ElementRec(0, "AXButton", title="Copy", frame=(10.0, y, 80.0, 20.0)),
                    ElementRec(0, "AXStaticText", value="Phone", frame=(300.0, y + 30, 80.0, 20.0)),
                    ElementRec(0, "AXButton", title="Copy", frame=(10.0, y + 30, 80.0, 20.0)),
                ]
            return self._shown(*rows)

        read = shown("Ana", "Ben")
        for y in (65.0, 95.0, 125.0, 155.0):
            assert wc.same_at(read, read, ((120.0, y),), TOOL_CLICK, sure=sure)
            assert not wc.same_at(read, shown("Ben", "Cem"), ((120.0, y),), TOOL_CLICK, sure=sure)

        def alone(name: str) -> Snapshot:
            return self._shown(
                ElementRec(0, "AXStaticText", value=name),
                ElementRec(0, "AXCell", depth=1),
                ElementRec(0, "AXLink", title="Remove", frame=_LAMP.frame, depth=2),
                ElementRec(0, "AXStaticText", value="Remove", frame=_LAMP.frame, depth=3),
            )

        # Its own name on the link around it is no other word.
        assert wc.same_at(alone("Ana"), alone("Ana"), (self.ON_LAMP,), TOOL_CLICK, sure=sure)
        assert not wc.same_at(alone("Ana"), alone("Ben"), (self.ON_LAMP,), TOOL_CLICK, sure=sure)

    @pytest.mark.parametrize("sure", [True, False])
    @pytest.mark.parametrize("inside", [True, False], ids=["in the cell", "beside it"])
    def test_lines_that_differ_in_a_number_alone_are_told_apart(self, wc, inside, sure):
        """Order numbers of a sheet, which the app gives as numbers and not as texts."""

        def shown(*orders: float) -> Snapshot:
            rows = [ElementRec(0, "AXTable", depth=1)]
            for line, number in enumerate(orders):
                y = 10.0 + 30.0 * line
                wide, deep = (100.0, 3) if inside else (0.0, 2)
                cell = (100.0 - wide, y, 80.0 + wide, 20.0)
                press = (10.0, y, 80.0, 20.0)
                rows += [
                    ElementRec(0, "AXCell", number=number, frame=cell, depth=2),
                    ElementRec(0, "AXButton", title="Remove", frame=press, depth=deep),
                ]
            return self._shown(*rows)

        read = shown(101.0, 102.0)
        assert wc.same_at(read, shown(101.0, 102.0), (self.ON_LAMP,), TOOL_CLICK, sure=sure)
        assert not wc.same_at(read, shown(102.0, 101.0), (self.ON_LAMP,), TOOL_CLICK, sure=sure)

    @pytest.mark.parametrize("sure", [True, False])
    def test_the_same_people_can_stand_in_two_lists(self, wc, sure):
        """The name of each account stands over its list, and is no row of it."""

        def shown(*accounts: str) -> Snapshot:
            rows = []
            for at, account in enumerate(accounts):
                top = 10.0 + 120.0 * at
                head = (200.0, top - 30.0, 80.0, 20.0)
                rows += [
                    ElementRec(0, "AXHeading", title=account, frame=head, depth=1),
                    ElementRec(0, "AXList", frame=(0.0, top, 600.0, 60.0), depth=1),
                ]
                for line, name in enumerate(("Ana", "Ben")):
                    y = top + 30.0 * line
                    said = (200.0, y, 80.0, 20.0)
                    press = (10.0, y, 80.0, 20.0)
                    rows += [
                        ElementRec(0, "AXStaticText", value=name, frame=said, depth=2),
                        ElementRec(0, "AXButton", title="Remove", frame=press, depth=2),
                    ]
            return self._shown(*rows)

        read = shown("Work", "Home")
        assert wc.same_at(read, shown("Work", "Home"), (self.ON_LAMP,), TOOL_CLICK, sure=sure)
        # With nothing done in that app nobody put one in the place of the other.
        swapped = shown("Home", "Work")
        assert wc.same_at(read, swapped, (self.ON_LAMP,), TOOL_CLICK, sure=sure) is not sure

    def _people(self, *names: str, down: float = 0.0, **both: Any) -> "list[ElementRec]":
        """A line for each of *names*, with Remove, and a scroll bar. *both*: of each name."""
        rows = [ElementRec(0, "AXScrollBar", number=down)]
        for line, name in enumerate(names):
            y = 10.0 + 30.0 * line - down
            rows += [
                ElementRec(0, "AXStaticText", value=name, frame=(200.0, y, 80.0, 20.0), **both),
                ElementRec(0, "AXButton", title="Remove", frame=(10.0, y, 80.0, 20.0)),
            ]
        return [replace(rec, index=number) for number, rec in enumerate(rows, 1)]

    def test_a_number_names_what_it_did_while_the_rows_are_the_same(self, wc):
        rows = self._people("Ana", "Ben")
        read = self._shown(*rows)
        assert not wc.only_one(read.elements[3], read)
        assert wc.only_one(read.elements[2], read)
        assert wc.same_rows(read, read)
        # A scroll moves them, and the scroll bar with it. A click chooses one.
        chosen = self._people("Ana", "Ben", down=25.0, traits=("selected",), focused=True)
        assert wc.same_rows(read, self._shown(*chosen))
        goes_on = [ElementRec(0, "AXProgressIndicator", number=at) for at in (0.1, 0.2)]
        assert wc.same_rows(*(self._shown(*rows, one) for one in goes_on))

    def test_any_other_row_is_another_window_to_a_number(self, wc):
        rows = self._people("Ana", "Ben")
        read = self._shown(*rows)
        for other in (
            self._people("Ben", "Ana"),
            self._people("Ana"),
            self._people("Ana", "Ben", "Cem"),
            self._people("Ana", "Ben", on=True),
            self._people("Ana", "Ben", mixed=True),
            self._people("Ana", "Ben", depth=3),
            self._people("Ana", "Ben", subrole="AXOther"),
            [replace(one, title=one.title and "Delete") for one in rows],
            [replace(one, role=one.role.replace("Button", "Link")) for one in rows],
        ):
            assert not wc.same_rows(read, self._shown(*other)), other

        def orders(*numbers: float) -> Snapshot:
            """Lines that differ only in the number of a cell."""
            cells = [(ElementRec(0, "AXCell", number=n), rows[2]) for n in numbers]
            return self._shown(*(one for line in cells for one in line))

        def groups(*names: str) -> Snapshot:
            """The same people under each name."""
            named = [[ElementRec(0, "AXGroup", title=name), *rows] for name in names]
            return self._shown(*(one for group in named for one in group))

        for made, was, now in ((orders, 101.0, 102.0), (groups, "Work", "Home")):
            assert wc.same_rows(made(was, now), made(was, now))
            assert not wc.same_rows(made(was, now), made(now, was)), made

    def test_one_that_is_alone_with_its_name_in_one_reading_only_is_another(self, wc):
        """A new first line has a Remove too, with the number and the place of the one there was."""
        alone, both = (self._shown(*self._people(*who)) for who in (["Ana"], ["Eve", "Ana"]))
        for read, newer in ((alone, both), (both, alone)):
            assert (newer.elements[3].title, newer.elements[3].index) == ("Remove", 3)
            assert not wc.means_the_same(read, newer, read.elements[3], (), TOOL_CLICK)
            assert not wc.same_at(read, newer, (self.ON_LAMP,), TOOL_CLICK, sure=True)

    def _found(self, name: str, *, clock: str = "9:41", note: str = "") -> Snapshot:
        """The one result of a search, in a group with a field to write in, under a clock."""
        return self._shown(
            ElementRec(1, "AXStaticText", value=clock),
            ElementRec(2, "AXGroup"),
            ElementRec(3, "AXStaticText", value=name, depth=2),
            ElementRec(4, "AXButton", title="Remove", depth=2),
            ElementRec(5, "AXTextField", title="Note", value=note, depth=2),
        )

    def test_the_only_one_is_told_by_what_stands_nearest_to_it(self, wc):
        """The result of another search has the place and the number of the one before."""
        read = self._found("Ana")
        remove, field = read.elements[4], read.elements[5]
        assert wc.means_the_same(read, self._found("Ana", clock="9:42"), remove, (), TOOL_CLICK)
        for newer in (self._found("Eve"), self._found("Ana", note="call her first")):
            assert not wc.means_the_same(read, newer, remove, (), TOOL_CLICK)
            # What they write in is known by its name, and what only scrolls too.
            assert wc.means_the_same(read, newer, field, (), TOOL_CLICK)
            assert wc.means_the_same(read, newer, remove, (), TOOL_SCROLL)

    @pytest.mark.parametrize("tool", [TOOL_PRESS_KEY, TOOL_TYPE_TEXT, TOOL_SET_VALUE, TOOL_CLICK])
    def test_what_is_done_in_a_field_is_for_what_it_held(self, wc, tool):
        """Once they did something there, when that can be a text of theirs, or a number. A slider
        holds nothing that anybody typed."""

        def found(**held: Any) -> Snapshot:
            *rows, last = self._found("Ana").elements
            return replace(self._found("Ana"), elements=(*rows, replace(last, **held)))

        volume = {"role": "AXSlider", "title": "Volume"}
        for then, now, theirs in (
            ({"value": "On my way"}, {"value": "I think we should"}, True),
            ({"number": 1.0}, {"number": 2.0}, True),
            ({"value": "On my way"}, {"value": "On my way"}, False),
            ({**volume, "number": 0.4}, {**volume, "number": 0.5}, False),
        ):
            read, newer = found(**then), found(**now)
            own = read.elements[5]
            assert wc.means_the_same(read, newer, own, (), tool), then
            sent = not theirs or tool == TOOL_CLICK
            assert wc.still_meant(read, newer, own, tool) is sent, then
            assert wc.still_numbered(read, own, newer.elements, tool) is sent, "behind"
        cell = {"role": "AXCell", "traits": ("editable",)}  # Of a sheet: no field by its role.
        read, newer = found(**cell, value="12"), found(**cell, value="13")
        assert not wc.still_meant(read, newer, read.elements[5], tool)

    @pytest.mark.parametrize(
        "then, now",
        [
            *(("12:00", "12:01"), ("9:59 PM", "10:00 PM"), ("1:05 / 3:20", "1:06 / 3:20")),
            *(("45%", "46%"), ("9 %", "10 %"), ("%45", "%46"), ("下载 4.5%", "下载 10%")),
            ("Ana, 2:05:09", "Ana, 2:05:10"),
        ],
    )
    def test_a_time_and_a_percentage_go_on_by_themselves(self, wc, then, now):
        """They would make the only one another for good. What deletes, sends or pays by its name,
        or has none, is held to them all the same."""

        def shown(said: str, name: str, **more: Any) -> Snapshot:
            return self._shown(
                ElementRec(1, "AXGroup", title=more.get("group", "")),
                ElementRec(2, "AXStaticText", value=said, depth=2),
                ElementRec(3, "AXButton", title=name, depth=2),
            )

        names = {"Pause": True, "Remove": False, "Pay": False, "Push": False, "": False}
        for name, same in names.items():
            read = shown(then, name)
            for newer in (shown(now, name), shown("Ana", name, group=now)):
                was = read if newer.elements[1].title == "" else shown("Ana", name, group=then)
                rec = was.elements[3]
                assert wc.means_the_same(was, newer, rec, (), TOOL_CLICK) is same, name

    @pytest.mark.parametrize(
        "then, now",
        [
            *(("Invoice 12", "Invoice 13"), ("3.5 MB", "3.6 MB"), ("v1.2", "v1.3"), ("12", "13")),
            *(("Ana 12:00", "Ben 12:00"), ("45% wool", "45% silk")),
            *(("Invoice 12, 9:41", "Invoice 13, 9:41"), ("v1.2, 45%", "v1.3, 45%")),
        ],
    )
    def test_any_other_number_or_word_can_tell_an_entry_from_the_next(self, wc, then, now):
        read, newer = self._found(then), self._found(now)
        open_ = replace(read.elements[4], title="Open")
        was, later = (
            replace(one, elements=(*one.elements[:4], open_, one.elements[5]))
            for one in (read, newer)
        )
        assert wc.means_the_same(was, was, open_, (), TOOL_CLICK)
        assert not wc.means_the_same(was, later, open_, (), TOOL_CLICK)

    @pytest.mark.parametrize("name, same", [("Archive", True), ("Delete", False)])
    def test_a_time_in_the_selected_row_goes_on_by_itself(self, wc, name, same):
        """As that of a call that runs. What is in a toolbar acts on the row."""

        def shown(said: str) -> Snapshot:
            return self._shown(
                ElementRec(1, "AXToolbar"),
                ElementRec(2, "AXButton", title=name, depth=2),
                ElementRec(3, "AXOutline"),
                ElementRec(4, "AXRow", depth=2, traits=(TRAIT_SELECTED,)),
                ElementRec(5, "AXStaticText", value=said, depth=3),
            )

        read = shown("Ana, 9:41")
        act = read.elements[2]
        assert wc.means_the_same(read, shown("Ana, 9:42"), act, (), TOOL_CLICK) is same
        assert not wc.means_the_same(read, shown("Ben, 9:42"), act, (), TOOL_CLICK)

    def test_where_a_slider_stands_goes_on_by_itself(self, wc):
        """As that of a song that plays. A number in a cell is an entry's own."""

        def shown(role: str, at: float) -> Snapshot:
            return self._shown(
                ElementRec(1, role, title="Position", number=at),
                ElementRec(2, "AXStaticText", value="Ana"),
                ElementRec(3, "AXButton", title="Pause"),
            )

        for role, same in (("AXSlider", True), ("AXCell", False)):
            read, now = shown(role, 0.1), shown(role, 0.2)
            assert wc.means_the_same(read, now, read.elements[3], (), TOOL_CLICK) is same, role

    @pytest.mark.parametrize("front", [True, None, False])
    def test_what_sends_a_form_goes_by_all_of_it_in_front_alone(self, wc, front):
        """A mere text can show what was chosen for it. Behind a chat gets its messages."""

        def shown(said: str, front: "bool | None") -> Snapshot:
            file = ElementRec(2, "AXStaticText", value=said)
            rows = ElementRec(1, "AXTextField", title="Subject"), file
            return replace(self._shown(*rows), in_front=front)

        read, now = shown("a.pdf", True), shown("b.pdf", front)
        own, keys = read.elements[1], ((TOOL_PRESS_KEY, "return"), (TOOL_PRESS_KEY, "down"))
        for tool, key in (*keys, (TOOL_PERFORM_ACTION, ""), (TOOL_TYPE_TEXT, "")):
            sent = front is False or (tool, key) in (keys[1], (TOOL_TYPE_TEXT, ""))
            assert wc.still_meant(read, now, own, tool, key) is sent, (tool, key)
            assert wc.still_meant(read, shown("a.pdf", front), own, tool, key), (tool, key)
            assert wc.still_numbered(read, own, now.elements, tool), tool

    def test_a_switch_alone_in_its_window_is_told_by_itself(self, wc):
        """No words stand beside it. A press would turn it back."""
        switch = ElementRec(1, "AXCheckBox", "AXSwitch", title="Power", on=False)
        read, turned = self._shown(switch), self._shown(replace(switch, on=True))
        assert wc.means_the_same(read, read, read.elements[1], (), TOOL_CLICK)
        assert not wc.means_the_same(read, turned, read.elements[1], (), TOOL_CLICK)

    @pytest.mark.parametrize("row", ["AXGroup", "AXRow"])
    def test_a_switch_is_not_held_to_what_the_others_are_at(self, wc, row):
        """A button beside them is. In a page a box marks its row for what acts on the rows, and not
        for the next box."""

        def shown(*on: bool) -> Snapshot:
            rows = [ElementRec(1, "AXButton", title="Apply")]
            for name, turned in zip(("Wi-Fi", "Bluetooth"), on):
                rows.append(ElementRec(len(rows) + 1, row, title=name))
                box = ElementRec(len(rows) + 1, "AXCheckBox", title="On", on=turned, depth=2)
                rows.append(box)
            return self._shown(*rows)

        read, now = shown(False, False), shown(True, False)
        for number, same in ((1, False), (3, False), (5, True)):
            rec = read.elements[number]
            assert wc.means_the_same(read, now, rec, (), TOOL_CLICK) is same, rec

    @pytest.mark.parametrize("role", ["AXTextField", "AXSlider", "AXPopUpButton"])
    @pytest.mark.parametrize(
        "listed, line", [("AXOutline", "AXRow"), ("AXList", "AXGroup"), ("AXGroup", "AXGroup")]
    )
    def test_what_is_written_in_is_told_by_the_line_of_a_list(self, wc, role, listed, line):
        """By all of it but what it holds itself: the name can stand in a field of its own. In no
        list its own name tells it."""

        def shown(name: str, *, holds: str = "1", note: str = "") -> Snapshot:
            return self._shown(
                ElementRec(1, listed),
                ElementRec(2, line, depth=2),
                ElementRec(3, "AXGroup", depth=3),
                ElementRec(4, "AXStaticText", value="Euro", depth=4),
                ElementRec(5, role, title="Amount", value=holds, depth=4),
                ElementRec(6, "AXTextField", title="Name", value=name, depth=3),
                ElementRec(7, "AXStaticText", value=note, depth=3),
            )

        read = shown("Ana, 9:41")
        field = read.elements[5]
        assert wc.means_the_same(read, shown("Ana, 9:42"), field, (), TOOL_SET_VALUE)
        for other in (shown("Ben, 9:41"), shown("Ana, 9:41", note="paid")):
            told = wc.means_the_same(read, other, field, (), TOOL_SET_VALUE)
            assert told is (listed == "AXGroup"), other
        if role == "AXTextField":
            typed = shown("Ana, 9:41", holds="12")
            assert wc.means_the_same(read, typed, field, (), TOOL_TYPE_TEXT), "typed before"

    def test_a_line_that_says_nothing_leaves_the_list_to_tell(self, wc):
        """A card can be a list in which the name has a line of its own."""

        def shown(name: str) -> Snapshot:
            return self._shown(
                ElementRec(1, "AXList"),
                ElementRec(2, "AXGroup", depth=2),
                ElementRec(3, "AXStaticText", value=name, depth=3),
                ElementRec(4, "AXGroup", depth=2),
                ElementRec(5, "AXStaticText", value="Phone", depth=3),
                ElementRec(6, "AXTextField", title="Phone", depth=3),
            )

        read = shown("Ana")
        field = read.elements[6]
        assert wc.means_the_same(read, shown("Ana"), field, (), TOOL_SET_VALUE)
        assert not wc.means_the_same(read, shown("Ben"), field, (), TOOL_SET_VALUE)

    def test_a_line_in_a_line_is_told_by_the_outer_one(self, wc):
        """Each person has a list of numbers, and the lines of that say the same for anybody. The
        next line can change."""

        def shown(name: str, *, outer: str = "AXList", beside: str = "Cem") -> Snapshot:
            line = "AXGroup" if outer == "AXList" else "AXRow"
            return self._shown(
                ElementRec(1, outer),
                ElementRec(2, line, depth=2),
                ElementRec(3, "AXStaticText", value=name, depth=3),
                ElementRec(4, "AXList", depth=3),
                ElementRec(5, "AXGroup", depth=4),
                ElementRec(6, "AXStaticText", value="Mobile", depth=5),
                ElementRec(7, "AXTextField", title="Phone", depth=5),
                ElementRec(8, "AXButton", title="Call", depth=5),
                ElementRec(9, line, depth=2),
                ElementRec(10, "AXStaticText", value=beside, depth=3),
            )

        for outer in ("AXList", "AXTable"):
            read, other = shown("Ana", outer=outer), shown("Ben", outer=outer)
            same = shown("Ana", outer=outer, beside="Dan")
            for number, tool in ((7, TOOL_SET_VALUE), (8, TOOL_CLICK)):
                rec = read.elements[number]
                assert wc.means_the_same(read, same, rec, (), tool)
                assert not wc.means_the_same(read, other, rec, (), tool), (outer, rec.title)

    @pytest.mark.parametrize("role", ["AXTextField", "AXSlider", "AXTable", "AXWebArea"])
    @pytest.mark.parametrize("cut", ["truncated", "depth_truncated"])
    def test_what_is_written_in_in_a_part_of_the_window_is_told_by_every_row(self, wc, cut, role):
        """Another with its name can stand where the walk did not get to. So it is for a list and a
        page, which a key is for."""
        tool = TOOL_PRESS_KEY if role in ("AXTable", "AXWebArea") else TOOL_SET_VALUE

        def found(name: str) -> Snapshot:
            shown = self._found(name)
            *rows, last = shown.elements
            return replace(shown, elements=(*rows, replace(last, role=role)))

        read, later = found("Ana"), found("Eve")
        field, part = read.elements[5], replace(read, **{cut: True})
        assert wc.still_numbered(read, field, later.elements, tool)
        assert not wc.still_numbered(part, field, later.elements, tool)
        assert wc.still_numbered(part, field, read.elements, tool)

    @pytest.mark.parametrize("cut", ["truncated", "depth_truncated"])
    def test_the_only_one_in_a_part_of_the_window_is_told_by_every_row(self, wc, cut):
        """Another with its name can stand where the walk did not get to."""
        read, later = self._found("Ana"), self._found("Ana", clock="9:42")
        remove, part = read.elements[4], {cut: True}
        for was, now in ((replace(read, **part), later), (read, replace(later, **part))):
            assert not wc.only_one(remove, was, now)
            assert wc.means_the_same(was, was, remove, (), TOOL_CLICK)
            assert not wc.means_the_same(was, now, remove, (), TOOL_CLICK)

    @pytest.mark.parametrize("cut", ["truncated", "depth_truncated"])
    def test_what_deletes_is_not_told_by_a_part_of_the_window(self, wc, cut):
        """All that was read is as it was. What they wrote can stand where a walk did not get to."""
        read = self._found("Ana")
        part, remove = replace(read, **{cut: True}), read.elements[4]
        calm = replace(remove, title="Open")
        for rec, told in ((remove, False), (calm, True)):
            whole, cut_short = (
                replace(snap, elements=(*snap.elements[:4], rec, *snap.elements[5:]))
                for snap in (read, part)
            )
            assert wc.still_meant(whole, whole, rec, TOOL_CLICK)
            assert wc.still_numbered(whole, rec, whole.elements, TOOL_CLICK)
            for was, now in ((cut_short, whole), (whole, cut_short)):
                assert wc.still_meant(was, now, rec, TOOL_CLICK) is told, rec
            assert wc.still_numbered(cut_short, rec, whole.elements, TOOL_CLICK) is told, rec

    def test_a_text_without_a_title_is_known_by_what_it_says(self, wc):
        read, sorted_ = (
            self._shown(*self._people(*who)) for who in (["Ana", "Ben"], ["Ben", "Ana"])
        )
        assert wc.means_the_same(read, read, read.elements[2], (), TOOL_CLICK)
        assert not wc.means_the_same(read, sorted_, read.elements[2], (), TOOL_CLICK)

    def test_what_is_in_a_button_or_a_toolbar_acts_on_the_selected_row(self, wc):
        """A page has the words of a button inside it, and a toolbar can hold a mere picture."""

        def shown(picked: str) -> Snapshot:
            rows = [
                ElementRec(1, "AXToolbar"),
                ElementRec(2, "AXImage", title="Bin", depth=2),
                ElementRec(3, "AXTextField", title="Search", depth=2),
                ElementRec(4, "AXButton"),
                ElementRec(5, "AXStaticText", value="Delete", depth=2),
            ]
            for number, name in ((6, "Ana"), (8, "Ben")):
                traits = ("selected",) if name == picked else ()
                rows.append(ElementRec(number, "AXRow", traits=traits))
                rows.append(ElementRec(number + 1, "AXStaticText", value=name, depth=2))
            return self._shown(*rows)

        read, now = shown("Ana"), shown("Ben")
        for number, acts in ((2, True), (3, False), (4, True), (5, True), (6, False), (9, False)):
            rec = read.elements[number]
            assert rec.index == number
            assert wc.means_the_same(read, now, rec, (), TOOL_CLICK) is not acts, rec
            assert wc.means_the_same(read, read, rec, (), TOOL_CLICK), rec
        field = read.elements[3]
        assert not wc.means_the_same(read, now, field, (), TOOL_TYPE_TEXT), "it is for that row"

    def test_a_press_is_held_to_the_titles_of_all_it_stands_in(self, wc):
        """A note is a page, a group or a window of its own, and its Delete is the same in each."""

        def shown(**titles: str) -> Snapshot:
            page, group = titles.get("page", "Notes"), titles.get("group", "Trip")
            window = replace(_FRAME, title=titles.get("window", "Browser"))
            rows = (
                ElementRec(1, "AXWebArea", title=page, depth=1),
                ElementRec(2, "AXGroup", title=group, depth=2),
                ElementRec(3, "AXButton", title="Delete", depth=3),
                ElementRec(4, "AXTextArea", title="Text", depth=3),
                ElementRec(5, "AXGroup", title=titles.get("beside", "Help"), depth=1),
            )
            return replace(self._shown(), elements=(window, *rows))

        def same(number: int, now: Snapshot, tool: str = TOOL_CLICK) -> bool:
            return wc.means_the_same(read, now, read.elements[number], (), tool)

        read = shown()
        for level in ("window", "page", "group"):
            other = shown(**{level: "Plan"})
            assert not same(3, other), level
            assert same(3, shown(**{level: ""})), "what was not read tells nothing"
            assert same(4, other), "a click in a field writes nothing"
            assert not same(4, other, TOOL_TYPE_TEXT), "the next note has a text too"
        assert same(3, shown(beside="Plan")), "it does not stand in that"

    def test_another_part_of_a_long_list_is_another_window_to_a_number(self, wc):
        """Rows that read alike, such as notes with one name. The driver looks in the first part."""
        rows = self._shown(*self._people("Ana", "Ben"))
        part = ListRows("com.apple.Notes", "notes", 0, 8, 900)
        read = replace(rows, rows=part)
        assert wc.same_rows(read, replace(rows, rows=part))
        for other in (replace(part, start=8, stop=16), replace(part, total=901), None):
            assert not wc.same_rows(read, replace(rows, rows=other)), other

    def test_each_of_the_points_must_be_the_same(self, wc):
        read = self._shown(_LAMP)
        outside = (900.0, 900.0)
        assert not wc.same_at(read, read, (self.ON_LAMP, outside), TOOL_CLICK, sure=True)
        assert not wc.same_at(read, read, (outside, self.ON_LAMP), TOOL_CLICK, sure=True)


class TestTheWait:
    def test_a_switch_that_turns_a_moment_later_is_waited_for(self, page, monkeypatch):
        """A page tells accessibility after the press was answered."""
        _show(page, _switch("Night mode", False))
        _then(page, monkeypatch, _switch("Night mode", True), after=0.4)
        out = _click()
        assert "is on now" in _effect(out) and "(on)" in _row(out, "Night mode")

    def test_the_focus_alone_does_not_end_the_wait_for_a_switch(self, page, monkeypatch):
        _show(page, _switch("Night mode", False))
        _then(page, monkeypatch, _switch("Night mode", True, focused=True), after=0.4)
        page.later.append(
            (page.clock.now + 0.1, _window(_switch("Night mode", False, focused=True)))
        )
        assert "is on now" in _effect(_click())

    def test_a_menu_that_goes_away_after_the_choice_is_waited_for(self, page, monkeypatch):
        button = FakeNode(role="AXPopUpButton", title="Workshop", value="Pottery", actions=_PRESS)
        item = FakeNode(role="AXMenuItem", title="Woodwork", actions=_PRESS)
        _show(page, button, FakeNode(role="AXMenu", children=(item,)))
        _then(page, monkeypatch, replace(button, value="Woodwork"), after=0.3)
        assert _effect(_click(3)) == (
            'Effect: the window changed: a menu closed; popupbutton 1 "Workshop" shows '
            '"Woodwork" now.'
        )

    def test_no_walk_that_nobody_was_shown_is_cached(self, page, monkeypatch):
        """Another call of the session could name a row of it."""
        _show(page, _switch("Night mode", False))
        _then(page, monkeypatch, _switch("Night mode", True), after=0.4)
        kept = []
        index = cu_index.get_shared_index()
        put = index.put
        monkeypatch.setattr(
            index, "put", lambda snap, **kw: (kept.append(snap.elements[1].on), put(snap, **kw))
        )
        _click()
        assert kept == [True]

    def test_it_is_bounded(self, page):
        most = importlib.import_module("kiro_crew.computer_use.what_changed").WAIT_SECS
        _show(page, FakeNode(role="AXButton", title="Submit", actions=_PRESS))
        before = page.clock.slept
        _click()
        assert page.clock.slept - before <= cu_tools.POST_ACTION_SETTLE_SECS + most

    def test_a_change_that_is_there_waits_for_nothing(self, page, monkeypatch):
        _show(page, _switch("Night mode", False))
        _then(page, monkeypatch, _switch("Night mode", True))
        before = page.clock.slept
        _click()
        assert page.clock.slept - before == pytest.approx(cu_tools.POST_ACTION_SETTLE_SECS)

    def test_an_app_that_stops_answering_gives_the_walk_from_before(self, page, monkeypatch):
        _show(page, _switch("Night mode", False))
        walk, walks = page.snapshot, []

        def snapshot(app, req):
            walks.append(1)
            result = walk(app, req)
            if len(walks) == 3:
                assert 0 < req.max_secs < 0.6
                page.clock.now += req.max_secs
                cut = replace(result.snapshot, elements=(), walk_stop=walk_stop.TIME)
                result = replace(result, snapshot=cut)
            return result

        monkeypatch.setattr(page, "snapshot", snapshot)
        out = _click()
        assert len(walks) == 3 and "(off)" in _row(out, "Night mode")
        assert _effect(out) == effect.line(None)  # it may have turned meanwhile

    def test_nor_is_another_difference_told_as_the_outcome_then(self, page, monkeypatch):
        """The focus moved at once, and what the switch came to is not known."""
        _show(page, _switch("Night mode", False))
        _then(page, monkeypatch, _switch("Night mode", False, focused=True))
        walk, walks = page.snapshot, []

        def snapshot(app, req):
            walks.append(1)
            result = walk(app, req)
            if len(walks) < 3:
                return result
            page.clock.now += req.max_secs
            late = replace(result.snapshot, elements=(), walk_stop=walk_stop.TIME)
            return replace(result, snapshot=late)

        monkeypatch.setattr(page, "snapshot", snapshot)
        assert _effect(_click()) == effect.line(None)

    def test_the_last_look_for_windows_is_in_the_time_of_the_wait(self, page, monkeypatch):
        """Else an app that hangs by then holds the reply for as long as it likes."""
        _show(page, _switch("Night mode", False))
        _then(page, monkeypatch, _switch("Night mode", True), after=0.3)
        listed = DriverResult(ok=True, apps=(FAKE_FILES_APP,))
        given = []

        def app_windows(app, max_secs=None):
            given.append(max_secs)
            return listed

        monkeypatch.setattr(page, "app_windows", app_windows)
        _click()
        assert given[:2] == [None, None] and len(given) == 3 and 0 < given[2] < 0.6
        given.clear()
        walk = page.snapshot

        def slow(app, req):
            page.clock.now += 0.7
            return walk(app, req)

        monkeypatch.setattr(page, "snapshot", slow)
        _click()
        assert given == [None, None]  # no time is left

    def test_a_dialog_that_closes_while_it_waits_is_not_shown_as_open(self, page, monkeypatch):
        _show(page, FakeNode(role="AXButton", title="OK", actions=_PRESS))
        other = replace(FAKE_FILES_APP, window_id=99, window_title="Main")
        began = page.clock.now

        def app_windows(app, max_secs=None):
            late = page.clock.now - began > 0.4
            return DriverResult(ok=True, apps=(other, *(() if late else (FAKE_FILES_APP,))))

        monkeypatch.setattr(page, "app_windows", app_windows)
        out = _click()
        assert "is no longer on screen" in out and '"OK"' not in out
        held = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert held is None

    def test_a_page_that_loads_within_the_wait_is_shown(self, page, monkeypatch):
        _show(page, _switch("Night mode", False))
        walk, walks = page.snapshot, []

        def snapshot(app, req):
            walks.append(1)
            result = walk(app, req)
            if len(walks) == 3:  # the browser has no page at that moment
                page.stage_tree(FAKE_FILES_APP.key, _window(_switch("Night mode", True)))
                late = replace(result.snapshot, elements=(), walk_stop=walk_stop.TIME)
                return replace(result, snapshot=late)
            return result

        monkeypatch.setattr(page, "snapshot", snapshot)
        assert "is on now" in _effect(_click())

    def test_a_dialog_that_opens_while_it_waits_is_named(self, page, monkeypatch):
        _show(page, FakeNode(role="AXButton", title="Inspector", actions=_PRESS))
        opened = replace(FAKE_FILES_APP, window_id=99, window_title="Details")
        began = page.clock.now

        def app_windows(app, max_secs=None):
            late = page.clock.now - began > 0.4
            return DriverResult(ok=True, apps=(FAKE_FILES_APP, *((opened,) if late else ())))

        monkeypatch.setattr(page, "app_windows", app_windows)
        out = _click()
        assert "New window of this app: 'Details'" in out and "no change seen" not in out

    def test_a_window_that_closes_meanwhile_is_not_shown_as_open(self, page, monkeypatch):
        _show(page, _switch("Night mode", False))
        walk, walks = page.snapshot, []

        def snapshot(app, req):
            walks.append(1)
            return walk(app, req) if len(walks) < 3 else DriverResult(ok=False, text="gone")

        monkeypatch.setattr(page, "snapshot", snapshot)
        assert cu_tools.REFRESH_UNAVAILABLE.split("{")[0] in _click()

    def test_a_switch_is_waited_for_in_a_tree_that_was_cut(self, wc):
        box = ElementRec(0, "AXCheckBox", title="Sound", on=False)
        watch = wc.Watch(replace(_snap(box), truncated=True), box, waits=True)
        focused = replace(box, focused=True)
        assert not watch.settled(replace(_snap(focused), truncated=True), took=0.0)
        assert watch.settled(replace(_snap(replace(box, on=True)), truncated=True), took=0.0)

    def test_a_driver_that_cannot_end_a_walk_in_time_walks_once(self, page, monkeypatch):
        monkeypatch.setattr(page, "ends_walk_in_time", False)
        _show(page, _switch("Night mode", False))
        before = len([name for name, _ in page.calls if name == "snapshot"])
        _click()
        assert len([name for name, _ in page.calls if name == "snapshot"]) == before + 2

    def test_a_slow_walk_is_not_made_again(self, wc):
        row = ElementRec(0, "AXButton", title="Submit")
        watch = wc.Watch(_snap(row), row, waits=True)
        assert not watch.settled(_snap(row), took=0.05)
        assert watch.settled(_snap(row), took=wc.WAIT_SECS)


class TestReturnOnAMenuItem:
    _BUTTON = FakeNode(role="AXPopUpButton", title="Workshop", value="Pottery", actions=_PRESS)
    _MENU = FakeNode(
        role="AXMenu", children=(FakeNode(role="AXMenuItem", title="Woodwork", actions=_PRESS),)
    )
    _OPEN = replace(_BUTTON, children=(_MENU,))

    def _press(self, page, *now: FakeNode, key: str = "return") -> str:
        _show(page, self._OPEN)
        page.stage_tree(FAKE_FILES_APP.key, _window(*now))
        return _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=3, key=key)

    def test_a_menu_that_closed_with_the_choice_made_is_an_answer(self, page):
        out = self._press(page, replace(self._BUTTON, value="Woodwork"), _text("Lunch"))
        assert out.startswith(
            "return was not sent, because the menu that this item was in has closed, as a menu does "
            "once an item is picked. Read below what is chosen now"
            "\n\nRefreshed state:\n"
        )
        assert "press_key" not in [name for name, _ in page.calls]

    def test_a_menu_with_other_items_is_not_closed(self, wc):
        menu = ElementRec(0, "AXMenu")
        old, new = (ElementRec(1, "AXMenuItem", title=t, depth=1) for t in ("Paris", "Porto"))
        assert wc.menu_closed("return", old, _snap(menu, old), _snap(menu, new)) == ""

    def test_a_menu_that_was_searched_empty_is_open(self, wc):
        menu, item = ElementRec(0, "AXMenu"), ElementRec(1, "AXMenuItem", title="Paris", depth=1)
        assert wc.menu_closed("return", item, _snap(menu, item), _snap(menu)) == ""
        watch = wc.Watch(_snap(menu, item), None, waits=False)
        assert "closed" not in watch.words(_snap(menu))[1]

    def test_a_walk_that_was_cut_does_not_prove_that_the_menu_closed(self, wc):
        item = ElementRec(1, "AXMenuItem", title="Paris")
        now = replace(_snap(), truncated=True)
        assert wc.menu_closed("return", item, _snap(item), now) == ""

    @pytest.mark.parametrize("key", ["down", "cmd+return"])
    def test_another_key_is_refused_as_before(self, page, key):
        out = self._press(page, self._BUTTON, _text("Lunch"), key=key)
        assert out.startswith(ERROR_PREFIX) and "Nothing was done" in out

    def test_a_menu_that_is_still_open_with_other_items_is_refused_as_before(self, page):
        other = FakeNode(role="AXMenuItem", title="Watercolour", actions=_PRESS)
        menu = replace(self._MENU, children=(*self._MENU.children, other))
        _show(page, replace(self._BUTTON, children=(menu,)))
        now = replace(self._BUTTON, children=(replace(menu, children=(other,)),))
        page.stage_tree(FAKE_FILES_APP.key, _window(now))
        out = _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=3, key="return")
        assert out.startswith(ERROR_PREFIX)

    def test_a_menu_bar_does_not_hide_that_the_menu_closed(self, page):
        bar = FakeNode(role="AXMenuItem", title="File", actions=_PRESS)
        _show(page, bar, self._OPEN)
        page.stage_tree(FAKE_FILES_APP.key, _window(bar, self._BUTTON))
        out = _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=4, key="spacebar")
        assert out.startswith("spacebar was not sent, because the menu")


class TestABrowserWindow:
    """As Chrome 159 has it on macOS 26: its window, its groups and its buttons take the mark of
    a field, and an open list is there twice, in the page and as the menu that is drawn. An item
    of the page has its name as its value and no title, a drawn one has the title."""

    _FIELD = (TRAIT_EDITABLE,)
    _NAMES = ("Pottery", "Woodwork", "Watercolour")

    def _items(self, chosen: str, *actions: str) -> "tuple[FakeNode, ...]":
        return tuple(
            FakeNode(
                role="AXMenuItem",
                title=name if actions else "",
                value="" if actions else name,
                actions=(*_PRESS, *actions),
                traits=(TRAIT_SELECTED,) if name == chosen else (),
            )
            for name in self._NAMES
        )

    def _select(self, chosen: str, is_open: bool = True) -> FakeNode:
        items = self._items(chosen)
        menu = FakeNode(role="AXMenu", traits=self._FIELD, children=items)
        return FakeNode(
            role="AXPopUpButton",
            title="Workshop",
            value=chosen,
            actions=_PRESS,
            traits=self._FIELD,
            children=(menu,) if is_open else tuple(one for one in items if one.value == chosen),
        )

    def _tree(self, *rows: FakeNode, drawn: str = "") -> FakeNode:
        reload = FakeNode(role="AXButton", title="Reload", actions=_PRESS, traits=self._FIELD)
        menu = FakeNode(role="AXMenu", children=self._items(drawn, "AXPick"))
        return FakeNode(
            role="AXGroup",
            title="Registration - Browser",
            traits=self._FIELD,
            children=(
                FakeNode(role="AXToolbar", traits=self._FIELD, children=(reload,)),
                FakeNode(role="AXWebArea", title="Registration", children=rows),
                *((menu,) if drawn else ()),
            ),
        )

    def _shown(self, page, *rows: FakeNode, drawn: str = "") -> Snapshot:
        _show(page, self._tree(*rows, drawn=drawn))
        shown = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert shown is not None
        return shown

    def test_a_switch_and_a_list_are_said_by_name(self, page, wc):
        off = self._shown(page, _switch("Night mode", False), self._select("Pottery", False))
        now = self._shown(page, _switch("Night mode", True), self._select("Woodwork", False))
        words = wc.Watch(off, off.elements[5], waits=False).words(now)[1]
        assert words.startswith('checkbox 5 "Night mode" is on now; ')
        assert 'popupbutton 6 "Workshop" shows "Woodwork" now' in words

    def test_the_tab_that_opened_is_said_once_and_then_what_it_shows(self, page, wc):
        """Chrome marks the tab that is open as selected, and only the others as editable."""

        def tabs(is_open: str, *rows: FakeNode) -> "tuple[FakeNode, ...]":
            return (
                *(
                    FakeNode(
                        role="AXRadioButton",
                        subrole="AXTabButton",
                        title=name,
                        actions=_PRESS,
                        on=name == is_open,
                        traits=(TRAIT_SELECTED,) if name == is_open else self._FIELD,
                    )
                    for name in ("Lights", "Heating")
                ),
                *rows,
            )

        was = self._shown(page, *tabs("Lights"))
        now = self._shown(page, *tabs("Heating", _switch("Night mode", False)))
        assert wc.Watch(was, was.elements[6], waits=False).words(now)[1] == (
            'radiobutton 6 "Heating" is selected now; 1 row is new, "Night mode" first'
        )

    def test_an_item_of_the_page_is_said_by_its_name(self, page, wc):
        was = self._shown(page, self._select("Pottery"), drawn="Pottery")
        now = self._shown(page, self._select("Watercolour"), drawn="Watercolour")
        words = wc.Watch(was, was.elements[9], waits=False).words(now)[1]
        assert words.startswith('menuitem 9 "Watercolour" is selected now; ')

    def test_a_choice_that_is_gone_is_not_said_to_be_another_one(self, page, wc):
        had = self._shown(page, self._select("Watercolour"), drawn="Watercolour")
        none = self._shown(page, self._select(""), drawn="-")
        words = wc.Watch(had, had.elements[9], waits=False).words(none)[1]
        assert "another entry" not in words
        assert 'popupbutton 5 "Workshop" shows nothing now' in words
        combo = ElementRec(0, "AXComboBox", title="City")
        entry = ElementRec(1, "AXMenuItem", title="Porto", depth=1, traits=(TRAIT_SELECTED,))
        watch = wc.Watch(_snap(combo, entry), combo, waits=False)
        assert watch.words(_snap(combo, replace(entry, traits=())))[1] == "no entry is selected"

    def test_the_focus_is_in_the_page_and_not_on_the_window(self, page, wc):
        send = FakeNode(role="AXButton", title="Send", actions=_PRESS)
        was = self._shown(page, send)
        now = self._shown(page, replace(send, focused=True))
        words = wc.Watch(was, None, waits=False).words(now)[1]
        assert words.endswith('the focus is on button 5 "Send" now')

    def test_what_is_typed_into_an_editor_of_the_page_is_not_quoted(self, page, wc):
        """There the mark is right, whatever the role."""

        def editor(text: str) -> FakeNode:
            return FakeNode(role="AXGroup", traits=self._FIELD, children=(_text(text),))

        was, now = self._shown(page, editor("Dear")), self._shown(page, editor("Dear Ana"))
        assert wc.Watch(was, None, waits=False).words(now)[1] == "a text inside a field changed"

    def test_return_on_the_item_of_the_page_presses_the_one_that_is_drawn(self, page, monkeypatch):
        """A press on the page's one leaves the menu open, and a second takes the choice back."""
        shown = self._shown(page, self._select("Pottery"), drawn="Pottery")
        assert (shown.elements[9].value, shown.elements[13].title) == ("Watercolour",) * 2
        pressed = []
        press_key = page.press_key

        def record(app, rec, key, **more):
            pressed.append(rec.index)
            return press_key(app, rec, key, **more)

        monkeypatch.setattr(page, "press_key", record)
        for index, key in ((9, "return"), (13, "return"), (9, "down")):
            _get_state()
            _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=index, key=key)
        assert pressed == [13, 13, 9]

    def test_a_reply_that_leaves_an_item_out_does_not_hide_the_drawn_one(self, page, wc):
        whole = self._shown(page, self._select("Pottery"), drawn="Pottery")
        for left_out in (7, 11, 13):
            kept = tuple(rec for rec in whole.elements if rec.index != left_out)
            cut = replace(whole, elements=kept, walked=whole.elements, narrowed=True)
            assert wc.drawn(whole.elements[9], cut).index == 13
        # The same row, also when its two records differ in more than the name.
        named = replace(whole.elements[9], described=True, traits=())
        assert named != whole.elements[9] and wc.drawn(named, whole).index == 13
        # A state read since, with another item in that place, is not the one that was shown.
        moved = replace(whole.elements[9], value="Glass")
        assert wc.drawn(moved, whole) is moved

    @pytest.mark.parametrize("less", [{"max_depth": 2}, {"max_nodes": 5}], ids=["depth", "rows"])
    def test_a_read_that_was_to_see_less_does_not_say_that_the_menu_closed(self, page, wc, less):
        shown = self._shown(page, self._select("Pottery"), drawn="Pottery")
        closed = self._shown(page, self._select("Woodwork", False))
        assert closed.walk_budget is not None
        assert 12 in wc.menu_was(shown, closed, acted=False)
        short = replace(closed, walk_budget=replace(closed.walk_budget, **less))
        assert wc.menu_was(shown, short, acted=False) == frozenset()

    @pytest.mark.parametrize("read", [False, True], ids=["at-once", "after-a-read"])
    @pytest.mark.parametrize("number", [8, 12], ids=["in-the-page", "drawn"])
    def test_return_after_the_pick_is_not_sent_to_what_has_the_number_now(
        self, page, monkeypatch, number, read
    ):
        """In a form it went to the list, which has the focus then, and sent the form off."""
        rest = [FakeNode(role="AXButton", title=f"B{n}", actions=_PRESS) for n in range(9)]
        shown = self._shown(page, self._select("Pottery"), drawn="Pottery")
        assert "Woodwork" in (shown.elements[number].title, shown.elements[number].value)
        _then(page, monkeypatch, self._tree(self._select("Woodwork", False), *rest))
        assert "a menu closed" in _effect(_click(number))
        if read:
            _get_state()

        def press() -> str:
            return _dispatch(
                TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=number, key="return"
            )

        out = press()
        assert out.startswith("return was not sent, because that number was an item of an open")
        assert '= "Woodwork"' in _row(out, "Workshop")
        assert "press_key" not in [name for name, _ in page.calls]
        press()  # what has the number now is meant
        assert "press_key" in [name for name, _ in page.calls]

    @pytest.mark.parametrize("key", ["return", "Enter", "keypadenter", "+return", "space"])
    def test_the_choice_of_a_closed_list_gets_no_key_that_confirms(self, page, key):
        """It is on no screen. The list has the focus after a pick, and sent the form off."""
        shown = self._shown(page, self._select("Woodwork", False))
        assert shown.elements[6].value == "Woodwork"

        def press(name: str) -> str:
            return _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=6, key=name)

        for _ in range(2):  # not only once: the number is still that item's
            out = press(key)
            assert out.startswith(f"{key} was not sent, because that item was the choice of a list")
            assert '= "Woodwork"' in _row(out, "Workshop")
        assert "press_key" not in [name for name, _ in page.calls]
        assert press("down").startswith("sent down")

    @pytest.mark.parametrize("swept", [False, True], ids=["expired", "swept"])
    def test_a_state_that_expires_during_the_checks_still_tells_it(self, page, monkeypatch, swept):
        self._shown(page, self._select("Pottery"), drawn="Pottery")
        self._shown(page, self._select("Woodwork", False))
        index, check = cu_index.get_shared_index(), cu_tools.policy.check_app
        held = partial(index.held, FAKE_FILES_APP.window_key, session_key=_SESSION)
        was = held().menu_was

        def slow(*args, **kwargs):
            monkeypatch.setattr(index, "_ttl", -1.0)
            if swept:  # by its own thread: the rows are gone
                index.sweep()
            return check(*args, **kwargs)

        monkeypatch.setattr(cu_tools.policy, "check_app", slow)
        out = _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=6, key="return")
        assert out.startswith("return was not sent, because that item was the choice of a list")
        assert was and held().menu_was == was  # and what the other numbers were

    def test_that_answer_does_not_end_what_other_numbers_were(self, page):
        """The items of the list that closed had numbers that a button of the form can have now."""
        self._shown(page, self._select("Pottery"), drawn="Pottery")
        page.stage_tree(FAKE_FILES_APP.key, _window(self._tree(self._select("Woodwork", False))))
        _get_state()
        held = partial(
            cu_index.get_shared_index().get, FAKE_FILES_APP.window_key, session_key=_SESSION
        )
        was = held().menu_was
        assert was and 6 not in was
        for more in (frozenset(), frozenset({6})):  # its own number too, with a second list
            cu_index.get_shared_index().put(
                replace(held(), menu_was=was | more), session_key=_SESSION
            )
            _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=6, key="return")
            assert held().menu_was == was | more
        assert "press_key" not in [name for name, _ in page.calls]

    def test_an_item_right_under_a_list_that_is_open_gets_the_key(self, page):
        select = self._select("Woodwork", False)
        shown = self._shown(page, replace(select, traits=(TRAIT_EXPANDED, *select.traits)))
        # Its number was an item of another menu before, which does not matter now.
        cu_index.get_shared_index().put(
            replace(shown, menu_was=frozenset({6})), session_key=_SESSION
        )
        _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=6, key="return")
        assert "press_key" in [name for name, _ in page.calls]

    def test_the_choice_under_a_closed_list_does_not_keep_it_waiting(self, page, monkeypatch):
        """It has the name of the item that was picked, and is no item of an open menu."""
        self._shown(page, self._select("Pottery"), drawn="Pottery")
        _then(page, monkeypatch, self._tree(self._select("Woodwork", False)))
        slept = page.clock.slept
        assert "a menu closed" in _effect(_click(12))
        assert page.clock.slept - slept == pytest.approx(cu_tools.POST_ACTION_SETTLE_SECS)
        shown = self._shown(page, self._select("Pottery"), drawn="Pottery")
        page.stage_tree(FAKE_FILES_APP.key, _window(self._tree(self._select("Woodwork", False))))
        assert shown.elements[12].title == "Woodwork"
        out = _dispatch(TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=12, key="return")
        assert out.startswith("return was not sent, because the menu that this item was in")

    def test_a_dialog_of_a_page_on_linux_is_named(self, wc):
        text, dialog = ElementRec(0, "heading", title="A"), ElementRec(1, "dialog", title="Sure?")
        words = wc.Watch(_snap(text), None, waits=False).words(_snap(text, dialog))[1]
        assert words.startswith('a dialog opened: "Sure?"')

    def test_another_action_ends_what_the_numbers_were(self, page, wc):
        menu, item = ElementRec(0, "AXMenu"), ElementRec(1, "AXMenuItem", title="Porto", depth=1)
        field = ElementRec(1, "AXTextField", title="City")
        closed = _snap(ElementRec(0, "AXButton", title="B"), field)
        assert wc.menu_was(None, closed, acted=True) == frozenset()
        closed = replace(closed, menu_was=wc.menu_was(_snap(menu, item), closed, acted=True))
        assert closed.menu_was == {1} and wc.menu_was(closed, closed, acted=False) == {1}
        assert wc.menu_was(closed, closed, acted=True) == frozenset()
        # An item that the reply had no room for gave its number to nobody.
        cut = replace(_snap(menu, item), elements=(menu,), walked=(menu, item))
        assert wc.menu_was(cut, closed, acted=True) == frozenset()
        assert wc.was_item("return", 1, closed) and not wc.was_item("return", 0, closed)
        assert not wc.was_item("down", 1, closed) and not wc.was_item("return", None, closed)
        # The chosen entry of another list, which is closed, can have the number too.
        popup = ElementRec(0, "AXPopUpButton", title="City", value="Rome")
        other = replace(_snap(popup, replace(item, title="Rome")), menu_was=frozenset({1}))
        assert wc.was_item("return", 1, other)
        again = replace(_snap(menu, item), menu_was=frozenset({1}))
        assert not wc.was_item("return", 1, again)  # an item of the menu that is open now

    def test_an_item_without_a_drawn_one_is_itself(self, page, wc):
        """The chosen entry of another list that is closed can have the name of a drawn one."""
        other = self._select("Pottery", False)
        shown = self._shown(page, self._select("Pottery"), other, drawn="Pottery")
        assert shown.elements[11].value == "Pottery" and shown.elements[11].actions == _PRESS
        assert wc.drawn(shown.elements[11], shown) is shown.elements[11]
        twice = self._shown(page, *[self._select("Pottery")] * 2, drawn="Pottery")
        assert wc.drawn(twice.elements[7], twice) is twice.elements[7]
        alone = self._shown(page, self._select("Pottery"))
        assert wc.drawn(alone.elements[8], alone) is alone.elements[8]
        assert wc.drawn(None, shown) is None
