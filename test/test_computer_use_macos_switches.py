"""Whether a macOS switch is on, as the walk reads it into ``ElementRec.on``.

``AXValue`` of a check box is a number, which no text of the tree carries. In an app built on the
iOS frameworks that of a switch is the text "1" or "0". All of it runs through the fake frameworks
on every host.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import render, snapshot_macos

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _read(fakes: _Fakes, value: Any, **spec: Any) -> Any:
    handle = fakes.new_element()
    _stage_window(fakes, children=[{"handle": handle, "title": "Bold", **spec}])
    if value is not None:
        fakes.ax.attrs[(handle, "AXValue")] = value
    [rec] = [r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.title == "Bold"]
    return rec


@pytest.mark.parametrize(("number", "on"), [(1, True), (0, False), (2, None)])
def test_a_check_box_says_whether_it_is_on(fakes: _Fakes, number: int, on: "bool | None") -> None:
    """2 is a box that is ticked in part."""
    rec = _read(fakes, fakes.new_number(number), role="AXCheckBox")
    assert (rec.toggles, rec.on) == (True, on)


def test_a_boolean_counts_and_nothing_at_all_does_not(fakes: _Fakes) -> None:
    assert _read(fakes, fakes.new_bool(True), role="AXRadioButton").on is True
    assert _read(fakes, None, role="AXCheckBox").on is None


def test_a_button_shown_as_a_switch_is_one_and_a_plain_one_is_not(fakes: _Fakes) -> None:
    switch = _read(fakes, fakes.new_number(1), role="AXButton", subrole="AXSwitch")
    assert (switch.toggles, switch.on) == (True, True)
    plain = _read(fakes, fakes.new_number(1), role="AXButton")
    assert (plain.toggles, plain.on) == (False, None)


def test_the_words_of_a_row_are_as_before(fakes: _Fakes) -> None:
    rec = _read(fakes, fakes.new_number(1), role="AXCheckBox")
    assert render.record_words(rec, text_limit=100) == 'checkbox "Bold"'


# ── a state that is a text ──


def _switch(fakes: _Fakes, value: int, description: str = "", **spec: Any) -> "tuple[int, Any]":
    """A switch without a title, as Clock has one for each alarm, and how it is read."""
    handle = fakes.new_element()
    spec = {"role": "AXCheckBox", "subrole": "AXSwitch", **spec}
    _stage_window(fakes, children=[{"handle": handle, **spec}])
    fakes.ax.attrs[(handle, "AXValue")] = value
    if description:
        fakes.ax.attrs[(handle, "AXDescription")] = fakes.new_string(description)
    return handle, snapshot_macos.build_snapshot(_APP, _req()).elements[-1]


@pytest.mark.parametrize("name", ["Garden club", ""])
@pytest.mark.parametrize(("text", "on"), [("1", True), ("0", False)])
def test_a_text_can_be_the_state_and_is_no_name_then(
    fakes: _Fakes, text: str, on: bool, name: str
) -> None:
    """The name is in the description, where there is one."""
    _, rec = _switch(fakes, fakes.new_string(text), name)
    assert (rec.on, rec.value, rec.described) == (on, name, bool(name))


@pytest.mark.parametrize("text", ["On", "2", "01", "1 of 3"])
def test_any_other_text_is_no_state_and_stays(fakes: _Fakes, text: str) -> None:
    _, rec = _switch(fakes, fakes.new_string(text), "Garden club")
    assert (rec.on, rec.mixed, rec.value, rec.described) == (None, False, text, False)


def test_what_is_no_switch_keeps_its_1(fakes: _Fakes) -> None:
    handle = fakes.new_element()
    _stage_window(fakes, children=[{"handle": handle, "role": "AXStaticText", "value": "1"}])
    rec = snapshot_macos.build_snapshot(_APP, _req()).elements[-1]
    assert (rec.on, rec.value) == (None, "1")


def test_its_line_says_the_state_once(fakes: _Fakes) -> None:
    _, rec = _switch(fakes, fakes.new_string("1"), title="Wi-Fi")
    assert render._render_record(rec, text_limit=100).split(" [")[0].strip() == (
        f'{rec.index} checkbox "Wi-Fi" (on)'
    )


def test_it_is_the_same_switch_after_its_press(fakes: _Fakes) -> None:
    """The look before an act and after it: the state is another one, the name is not."""
    handle, rec = _switch(fakes, fakes.new_string("1"), "Garden club")
    assert snapshot_macos.read_again(handle, rec) == rec
    fakes.ax.attrs[(handle, "AXValue")] = fakes.new_string("0")
    assert snapshot_macos.read_again(handle, rec) == replace(rec, on=False)


@pytest.mark.parametrize("state", [0, 1])
@pytest.mark.parametrize("description", ["", "Dark mode", "X"])
@pytest.mark.parametrize("title", ["", "Bold", "\u27a4"])
@pytest.mark.parametrize("role", ["AXCheckBox", "AXButton"])
def test_the_text_reads_as_the_number_does(
    fakes: _Fakes, role: str, title: str, description: str, state: int
) -> None:
    """On a button, too, whose "1" would be a sign that it shows, with its name beside it: a click
    at the point of such a button is judged as one of a button that does not say what it does."""
    spec = {"role": role, "title": title}
    by_number, number = _switch(fakes, fakes.new_number(state), description, **spec)
    again = snapshot_macos.read_again(by_number, number)
    by_text, text = _switch(fakes, fakes.new_string(str(state)), description, **spec)
    assert text == replace(number, number=None)
    assert text.beside_sign is (role == "AXButton" and title == "\u27a4")
    assert snapshot_macos.read_again(by_text, text) == replace(again, number=None)
