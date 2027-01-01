"""Linux typing that removed a selection before it failed says what it removed.

Typing over a selection removes it with ``DeleteText`` before the text goes in, so a
field that then filters out, refuses or cuts short the text has already lost what
was selected. Each test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`) and checks the field the
fake ends up holding and the refusal text.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from test_computer_use_linux_driver import ENTRY, Desk

from kiro_crew.computer_use import launch_linux, structured
from kiro_crew.computer_use.spot import CURSOR, Spot


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    yield world
    world.close()


def select_all(desk: Desk, text: str = "1234") -> None:
    node = desk.node(ENTRY)
    node.text, node.caret, node.selection = text, len(text), (0, len(text))


def test_typing_over_a_selection_the_field_filters_out_reports_the_removal(desk: Desk) -> None:
    select_all(desk)
    desk.node(ENTRY).insert_takes = lambda text: ""
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert not result.ok
    assert desk.node(ENTRY).text == ""
    assert result.text.startswith(
        f"gnome-calculator removed the 4 selected character(s) of element {rec.index} to "
        "type over them, and then took none of the 2 typed character(s)"
    )
    assert "did not change" not in result.text
    assert result.text.endswith("read the field with computer_get_state before retrying")
    assert len(desk.bus.members("InsertText")) == 1


def test_a_partial_insert_over_a_selection_names_both(desk: Desk) -> None:
    select_all(desk)
    desk.node(ENTRY).insert_takes = lambda text: text[:1]
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert not result.ok
    assert desk.node(ENTRY).text == "a"
    assert "removed the 4 selected character(s)" in result.text
    assert "took only 1 of the 2 typed character(s)" in result.text


def test_a_refused_insert_after_the_selection_went_says_it_went(desk: Desk) -> None:
    select_all(desk)
    desk.node(ENTRY).overrides["InsertText"] = ("b", (False,))
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert not result.ok
    assert desk.node(ENTRY).text == ""
    assert "removed the 4 selected character(s)" in result.text
    assert "refused the text" in result.text


def test_what_went_for_a_refused_insert_can_find_its_place_again(desk: Desk) -> None:
    """The place was looked for by the text that never went in, so the old one could not come back."""
    select_all(desk)
    desk.node(ENTRY).overrides["InsertText"] = ("b", (False,))
    rec = desk.rec("Display")
    only = structured.Only("", 5, 2, spot=Spot(CURSOR))
    leave = structured.Leave(lambda: True, strict=False)
    with structured._collecting(only, leave) as call:
        desk.backend.type_text(desk.app, rec, "ab")
    assert call.took is not None and (call.took.text, call.took.new) == ("1234", "")


def test_a_field_that_grew_past_the_text_is_not_called_short(desk: Desk) -> None:
    desk.node(ENTRY).insert_takes = lambda text: text + "00"
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "12")
    assert not result.ok
    assert not result.text.startswith("only")
    assert result.text.startswith(
        f"element {rec.index} in gnome-calculator changed by +4 character(s) where 2 were typed"
    )
    assert result.text.endswith("Read it with computer_get_state before retrying")


def test_typing_over_a_selection_into_a_field_that_adds_more_names_both_lengths(
    desk: Desk,
) -> None:
    select_all(desk)
    desk.node(ENTRY).insert_takes = lambda text: text + "c"
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert not result.ok
    assert desk.node(ENTRY).text == "abc"
    assert "removed the 4 selected character(s)" in result.text
    assert (
        "changed its length by -1 character(s) where typing 2 over the selection would "
        "change it by -2"
    ) in result.text
