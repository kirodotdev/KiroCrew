"""Whether a macOS switch is on, as the walk reads it into ``ElementRec.on``.

``AXValue`` of a check box is a number, which no text of the tree carries. All of it runs through
the fake frameworks on every host.
"""

from __future__ import annotations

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
