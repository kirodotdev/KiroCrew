"""Where a step of the live voice goes when the screen changes under it: which app a wish is for,
an entry and no row beside it, what a pause still tells, and what a key would open."""

from __future__ import annotations

import time
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from desktop_fast_run_fakes import CALC, MAIL, NOTES, button
from test_live_voice_hands import (  # noqa: F401 -- the fixtures are requested by name
    _acts,
    _Mac,
    _Voice,
    held,
    home_fixture,
    mac,
    voice,
)

from kiro_crew.computer_use import atspi_actions, card_control, line_breaks, structured, tools
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import items
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.computer_use.types import TOOL_CLICK, TOOL_GET_STATE, AppRef, ComputerUseError
from kiro_crew.dashboard import live_voice_hands as mod
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.testing.fake_computer_use import FakeNode

pytestmark = pytest.mark.asyncio

GIT = AppRef("GitHub Desktop", 701, "com.github.GitHubClient", window_id=8)


def _row(title: str, **more: Any) -> FakeNode:
    return FakeNode(role="AXCell", title=title, actions=("AXPress",), **more)


@pytest.mark.parametrize("goes", [False, True])
async def test_a_wish_is_for_the_app_in_front_at_the_end_of_the_sentence(
    voice: _Voice, mac: _Mac, goes: bool  # noqa: F811
) -> None:
    voice.hands.person_speaks()
    await voice.hands.in_front()
    mac.front = MAIL if goes else NOTES
    looked = await voice.hands.call("look", {}, "")
    assert looked["app"] == ("Mail" if goes else "Notes")
    mac.front = NOTES
    again = await voice.hands.call("look", {}, "")
    assert again["app"] == looked["app"], "from its first call on it stays there"


async def test_the_first_step_of_a_wish_is_for_the_app_they_went_to(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(MAIL, button("Bold"))
    mac.show_in(NOTES, button("Bold"))
    voice.hands.person_speaks()
    await voice.hands.in_front()
    mac.front = MAIL
    answer = await voice.hands.call("press", {"target": "Bold"}, "")
    assert answer["did"] == 'pressed button "Bold"' and mac.acts()[0][1]["app"] == MAIL.bundle_id


async def test_after_a_pause_a_step_tells_nothing_of_the_screen(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    mac.show_in(NOTES, button("Next"))

    def acted() -> None:
        mac.show_in(NOTES, button("Next"), button("A private name"))
        held.pause()

    mac.acted = acted
    (answer,) = await voice.says(("press", {"target": "Next"}))
    assert answer["did"] == "press Next" and "private" not in str(answer)


async def test_a_row_that_comes_as_a_menu_opens_is_no_entry_of_it(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    menu = FakeNode(role="AXPopUpButton", title="Size", actions=("AXPress",))
    entry = FakeNode(role="AXMenuItem", title="Small", actions=("AXPress",))
    mac.show_in(NOTES, menu)
    mac.acted = lambda: mac.show_in(NOTES, menu, entry, button("Bold"), _row("Large"))
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": "Large"}))
    assert "press it" in answer["error"] and _acts(mac) == ["click"]
    assert 'item "Large"' in str(answer["outside_text"]), "it can be meant, and then it is named"


async def test_a_switch_that_went_off_by_itself_is_turned_on_after_a_look(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    def shows(value: str) -> None:
        box = FakeNode(role="AXCheckBox", title="Heat", value=value, actions=("AXPress",))
        mac.show_in(NOTES, box)

    shows("1")
    on = ("set_switch", {"target": "Heat", "on": True})
    await voice.says(("look", {}), on)
    shows("0")
    await voice.hands.call("look", {}, "")
    mac.acted = lambda: shows("1")
    answer = await voice.hands.call(*on, "")
    assert answer["did"] == 'turned switch "Heat" on' and _acts(mac) == ["click"]


@pytest.mark.parametrize("name", ["Driver.pkg", "Plan.txt"])
async def test_a_file_that_is_picked_by_its_row_is_judged_as_picked(
    voice: _Voice, mac: _Mac, name: str  # noqa: F811
) -> None:
    rows = [
        FakeNode(role="AXRow", traits=("selected",) * (one == name), children=(_row(one),))
        for one in ("Driver.pkg", "Plan.txt")
    ]
    mac.show_in(NOTES, *rows)
    (answer,) = await voice.says(("press_key", {"key": "cmd+o"}))
    assert ("needs_click" in answer) is (name == "Driver.pkg") is not bool(mac.keys)


async def test_a_scroll_goes_to_no_other_pane_once_the_window_changed(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    panes = [FakeNode(role="AXScrollArea", title=name) for name in ("Folders", "Letter")]
    mac.show_in(NOTES, *panes)
    await voice.says(("look", {}))
    mac.show_in(NOTES, button("New"), *panes)
    answer = await voice.hands.call("scroll", {"direction": "bottom"}, "")
    assert "changed meanwhile" in answer["error"]
    assert not [call for call in mac.calls if call[0] == "scroll"]
    answer = await voice.hands.call("scroll", {"direction": "bottom"}, "")
    assert answer["did"] == "scrolled down, at most 20 pages"


async def test_a_voice_that_ends_late_stops_nothing_of_the_next(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    before = _Voice(held)
    await voice.says(("press", {"target": "New Note"}))
    before.hands.close()
    assert held.snapshot().state == hold_mod.RUN_RUNNING


@pytest.mark.parametrize("same", [True, False])
async def test_the_first_step_is_for_the_window_that_was_in_front(
    voice: _Voice, mac: _Mac, same: bool  # noqa: F811
) -> None:
    """It closed as the step was looked for, and another one of the app has a button of the name."""
    mac.front = NOTES if same else replace(NOTES, window_id=99)
    (answer,) = await voice.says(("press", {"target": "New Note"}))
    assert ("did" in answer) is same is bool(_acts(mac))
    assert same or "another window" in answer["error"]
    assert "did" in await voice.hands.call("press", {"target": "New Note"}, ""), "it was shown"


async def test_the_note_that_comes_late_moves_no_wish_to_another_app(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(MAIL, button("Bold"))
    mac.show_in(NOTES, button("Bold"))
    await voice.says(("look", {}))
    mac.front = MAIL
    assert "in_front" not in await voice.hands.in_front()
    answer = await voice.hands.call("press", {"target": "Bold"}, "")
    assert "did" in answer and mac.acts()[0][1]["app"] == NOTES.bundle_id


async def test_a_run_that_began_while_an_app_was_looked_up_keeps_its_own(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    known = mod.apps.known

    def slow() -> Any:
        held.stop()
        held.start_run("dashboard-chat-1")
        return known()

    monkeypatch.setattr(mod.apps, "known", slow)
    (answer,) = await voice.says(("open_app", {"name": "Mail"}))
    assert "stopped" in answer["error"] and held.snapshot().target_app == ""


async def test_an_app_that_opens_as_they_pause_is_not_told(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(MAIL, button("A private name"))
    forward = mac.bring_forward

    def comes(app: Any) -> Any:
        result = forward(app)
        held.pause()
        return result

    monkeypatch.setattr(mac, "bring_forward", comes)
    (answer,) = await voice.says(("open_app", {"name": "Mail"}))
    assert "private" not in str(answer)


async def test_a_hand_at_the_last_moment_takes_the_app_back(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The poll has not seen it yet as the driver is about to press."""
    voice.hands.person_speaks()
    wish = voice.hands.wish(time.monotonic() - 1)

    def they_type() -> None:
        at = time.monotonic()
        monkeypatch.setattr(held, "_idle_reader", lambda _type: time.monotonic() - at)
        monkeypatch.setattr(held, "_frontmost", lambda _pid: True)

    mac.at_gate = they_type
    answer = await voice.hands.call("press", {"target": "New Note"}, "", wish)
    assert "error" in answer and _acts(mac) == []


@pytest.mark.parametrize("name", ["Size", "Increase Size"])
async def test_a_button_is_not_pressed_for_a_menu(
    voice: _Voice, mac: _Mac, name: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, button("Increase Size"))
    (answer,) = await voice.says(("choose", {"menu": name, "option": "Large"}))
    assert "error" in answer and _acts(mac) == []


@pytest.mark.parametrize("inside", [True, False])
async def test_a_choice_beside_a_menu_is_no_entry_of_it(
    voice: _Voice, mac: _Mac, inside: bool  # noqa: F811
) -> None:
    large = FakeNode(role="AXRadioButton", title="Large", actions=("AXPress",))
    listed, beside = ((large,), ()) if inside else ((), (large,))
    size = FakeNode(role="AXPopUpButton", title="Size", actions=("AXPress",), children=listed)
    mac.show_in(NOTES, size, *beside)
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": "Large"}))
    assert ("did" in answer) is inside and len(_acts(mac)) == 1 + inside


async def test_a_menu_that_opens_as_they_pause_is_not_told(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    menu = FakeNode(role="AXPopUpButton", title="Who", actions=("AXPress",))
    private = FakeNode(role="AXMenuItem", title="A private name", actions=("AXPress",))
    mac.show_in(NOTES, menu)

    def acted() -> None:
        mac.show_in(NOTES, menu, private)
        held.pause()

    mac.acted = acted
    (answer,) = await voice.says(("choose", {"menu": "Who", "option": "Dana"}))
    assert answer["for_no_task"] is True and "private" not in str(answer)


@pytest.mark.parametrize("step", ["press", "open_item"])
async def test_a_step_that_led_to_another_window_says_so(
    voice: _Voice, mac: _Mac, step: str  # noqa: F811
) -> None:
    """What the model asked for beside it was for the one before: a window can close over another
    document. What it opened is what it meant."""
    mac.show_in(NOTES, _row("Letter"))

    def closed() -> None:
        mac.apps = (replace(NOTES, window_id=99),)

    mac.acted = closed
    (answer,) = await voice.says((step, {"target": "Letter"}))
    assert (mod.OTHER_WINDOW in answer) is (step == "press") and "did" in answer


@pytest.mark.parametrize("app, focused", [("Finder", False), ("Notes", False), ("Finder", True)])
async def test_the_key_for_back_is_pressed_where_it_goes_back(
    voice: _Voice, mac: _Mac, app: str, focused: bool  # noqa: F811
) -> None:
    """In an editor it moves the line that has the cursor."""
    finder = replace(NOTES, name="Finder", bundle_id="com.apple.finder")
    mac.front = finder if app == "Finder" else NOTES
    mac.apps = (mac.front,)
    mac.show_in(mac.front, FakeNode(role="AXTextArea", title="Note", focused=focused), _row("Plan"))
    (answer,) = await voice.says(("go_back", {}))
    goes = app == "Finder" and not focused
    assert ("did" in answer) is goes is bool(mac.keys)


@pytest.mark.parametrize("name", ["Driver.pkg", "Plan.txt"])
async def test_a_press_that_can_open_an_installer_waits(
    voice: _Voice, mac: _Mac, name: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row(name))
    (answer,) = await voice.says(("press", {"target": name}))
    assert ("needs_click" in answer) is (name == "Driver.pkg") is not bool(_acts(mac))


def _switch(title: str, on: bool) -> FakeNode:
    return FakeNode(role="AXCheckBox", title=title, value=str(int(on)), actions=("AXPress",))


@pytest.mark.parametrize(
    "name, was, more, waits",
    [
        ("Make public", False, {}, True),
        ("公开我的主页", False, {}, True),
        ("Make public", True, {}, False),
        ("Heat", False, {"final": True}, True),
        ("Heat", True, {"final": True}, True),
        ("Heat", True, {"final": False}, False),
        ("Allow notifications", False, {}, False),
    ],
)
async def test_a_switch_that_gives_others_access_waits(
    voice: _Voice, mac: _Mac, name: str, was: bool, more: Any, waits: bool  # noqa: F811
) -> None:
    mac.show_in(NOTES, _switch(name, was))
    mac.acted = lambda: mac.show_in(NOTES, _switch(name, not was))
    (answer,) = await voice.says(("set_switch", {"target": name, "on": not was, **more}))
    assert ("needs_click" in answer) is waits is not bool(_acts(mac))


async def test_return_does_not_wait_beside_a_switch_that_is_off(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Title"), _switch("Make public", False))
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Title", "enter": True}))
    assert answer["did"].endswith("and Return") and "return" in mac.keys[0]


async def test_a_pause_between_a_text_and_its_return_tells_nothing_of_the_screen(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Title"))
    mac.acted = lambda: mac.show_in(NOTES, *_titles("Title", "rain"), button("A private name"))
    found = voice.hands._field_again

    def paused(*args: Any) -> Any:
        held.pause()
        return found(*args)

    monkeypatch.setattr(voice.hands, "_field_again", paused)
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Title", "enter": True}))
    assert answer["for_no_task"] is True and "did" in answer and mac.keys == []
    assert "private" not in str(answer)


def _titles(name: str, holds: str) -> "list[FakeNode]":
    return [FakeNode(role="AXTextField", title=name, value=holds, focused=True)]


@pytest.mark.parametrize("name, holds", [("City", "rain"), ("City", "sun"), ("City", "")])
async def test_return_goes_to_a_field_of_another_name_only_when_it_holds_the_text(
    voice: _Voice, mac: _Mac, name: str, holds: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, *_titles("Title", ""))
    mac.acted = lambda: mac.show_in(NOTES, *_titles(name, holds))
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Title", "enter": True}))
    assert bool(mac.keys) is (holds == "rain") is ("not_pressed" not in answer)


async def test_no_return_in_a_window_that_came_after_the_text(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, *_titles("Title", ""))
    read, closing = mac.snapshot, [False]

    def reads(*args: Any, **more: Any) -> Any:
        if closing[0]:  # right after the text it can not be read, and then it is the next one
            closing[0] = False
            raise ComputerUseError("that window is gone")
        return read(*args, **more)

    monkeypatch.setattr(mac, "snapshot", reads)

    def another() -> None:
        closing[0] = True
        mac.front = replace(NOTES, window_id=99)
        mac.apps = (mac.front,)
        mac.show_in(mac.front, *_titles("Title", "rain"))

    mac.acted = another
    (answer,) = await voice.says(("type_text", {"text": "rain", "into": "Title", "enter": True}))
    assert "did" in answer and answer["not_pressed"] == "Return" and mac.keys == []


@pytest.mark.parametrize(
    "said, opens",
    [
        ("Gmail", ""),
        ("the Mail app", "Mail"),
        ("chrome", "Google Chrome"),
        ("Code", ""),
        ("calc", "Calculator"),
        ("网易云", "网易云音乐"),
    ],
)
async def test_an_app_is_named_by_whole_words(said: str, opens: str) -> None:
    names = ("Mail", "Google Chrome", "Xcode", "Calculator", "网易云音乐")
    app = mod.best_app(said, [mod.AppName(name) for name in names])
    assert (app.name if app else "") == opens


async def test_two_names_that_differ_in_a_sign_are_two_steps() -> None:
    def key(target: str) -> int:
        return mod.step_key("set_switch", {"target": target, "on": True})

    assert key("Light-1") != key("Light_1")
    assert key("Light-1") == key('switch "Light-1"') and key("Cooler") == key("the Cooler button")


async def test_a_look_says_that_a_part_could_not_be_read(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    whole = await voice.hands.call("look", {}, "")
    assert "not_shown" not in whole
    real = structured.export
    monkeypatch.setattr(structured, "export", lambda *a, **k: replace(real(*a, **k), cut=True))
    assert "too large" in (await voice.hands.call("look", {}, ""))["not_shown"]


async def test_a_native_switch_of_macos_is_one(voice: _Voice, mac: _Mac) -> None:  # noqa: F811
    public = _switch("Public", False)
    mac.show_in(NOTES, replace(public, role="AXButton", subrole="AXSwitch"))
    (answer,) = await voice.says(("set_switch", {"target": "Public", "on": True}))
    assert answer["needs_click"].startswith('switch "Public"') and _acts(mac) == []


@pytest.mark.parametrize("name", ["type_text", "replace_all"])
async def test_a_text_goes_into_no_window_that_came_meanwhile(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, name: str  # noqa: F811
) -> None:
    body = FakeNode(role="AXTextArea", title="Body", value="a letter", focused=True)
    mac.show_in(NOTES, body)
    real = voice.hands._structured

    async def comes(tool: str, *args: Any, **more: Any) -> Any:
        if tool == mod.TOOL_TYPE_TEXT:
            mac.front = replace(NOTES, window_id=99)
            mac.apps = (mac.front,)
            mac.show_in(mac.front, body)
        return await real(tool, *args, **more)

    monkeypatch.setattr(voice.hands, "_structured", comes)
    (answer,) = await voice.says((name, {"text": "x", "into": "Body"}))
    assert "another window" in answer["error"] and mac.keys == [] and _acts(mac) == []


async def test_the_same_controls_for_another_entry_are_another_view(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    views = []
    for picked in ("Bath", "Kitchen"):
        rooms = [
            _row(name, traits=("selected",) * (name == picked)) for name in ("Bath", "Kitchen")
        ]
        mac.show_in(NOTES, *rooms, _switch("Heat", True))
        await voice.says(("look", {}))
        views.append(voice.hands.where())
    assert views[0] != views[1]


@pytest.mark.parametrize(
    "name, subrole, looks",
    [
        ("Message #search", "", False),
        ("Search messages", "", True),
        ("Search chat", "", True),
        ("Message", "AXSearchField", True),
        ("Search", "", True),
    ],
)
async def test_a_field_for_a_message_to_a_channel_called_search_is_no_search_field(
    voice: _Voice, mac: _Mac, name: str, subrole: str, looks: bool  # noqa: F811
) -> None:
    field = FakeNode(role="AXTextField", subrole=subrole, title=name, focused=True)
    mac.show_in(NOTES, field)
    (answer,) = await voice.says(("press_key", {"key": "return"}))
    assert ("did" in answer) is looks is bool(mac.keys)


async def test_each_part_of_a_long_list_is_sent_only_while_they_want_it() -> None:
    asked: "list[Any]" = []

    async def ask(_state: Any, questions: Any, *, still: Any, **_more: Any) -> Any:
        asked.append(still)
        first = SimpleNamespace(value=questions[0].options[0], p=0.9)
        return {"target": first, "there": SimpleNamespace(value=0.9)}

    def still() -> bool:
        return True

    entries = {f"e{n}": f'button "{n}"' for n in range(150)}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mod.decide, "_ask", ask)
        named: Any = {"session_key": "", "wait_s": 1, "still": still}
        await mod.decide.find_control("x", "x", ("a", "b"), entries, **named)
    assert asked == [still] * 3, "two parts, and their picks once more"


async def test_an_entry_that_opens_nothing_tells_no_window_after_a_pause(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("Letter"))
    mac.acted = lambda: mac.show_in(NOTES, _row("Letter"), button("A private name"))

    async def pauses(*_args: Any) -> None:
        held.pause()

    monkeypatch.setattr(voice.hands, "_came_forward", pauses)
    (answer,) = await voice.says(("open_item", {"target": "Letter"}))
    assert "did" in answer and "private" not in str(answer)


async def test_an_app_whose_name_has_a_sign_more_is_another_one() -> None:
    known = [mod.AppName("Notes"), mod.AppName("Notes+")]
    for said, opens in (("Notes+", "Notes+"), ("notes", "Notes"), ("Notes!", None)):
        app = mod.best_app(said, known)
        assert (app.name if app else None) == opens


async def test_the_model_hears_that_a_file_was_only_picked(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("budget.txt"))
    final, plain = await voice.says(
        ("press", {"target": "budget.txt", "final": True}), ("press", {"target": "budget.txt"})
    )
    assert "Nothing was deleted" in final["note"] and "note" not in plain


async def test_with_the_cursor_not_seen_a_text_goes_into_no_other_field(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Search", value=""))
    real = structured.export
    monkeypatch.setattr(structured, "export", lambda *a, **k: replace(real(*a, **k), cut=True))
    at_cursor, named = await voice.says(
        ("type_text", {"text": "rain"}), ("type_text", {"text": "rain", "into": "Search"})
    )
    assert "say which" in at_cursor["error"] and "did" in named
    assert _acts(mac) == ["type_text"]


async def test_the_press_of_an_app_in_a_list_is_left_to_open_app(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """A press opens some rows, and which app that is was asked of nobody."""
    mac.show_in(NOTES, _row("Sheets.app"), _row("Plan"))
    app, plan = await voice.says(("press", {"target": "Sheets.app"}), ("press", {"target": "Plan"}))
    assert "use open_app" in app["error"] and "did" in plan and _acts(mac) == ["click"]


@pytest.mark.parametrize("names", [("Mug", "Bowl"), ("Room 101", "Room 102")])
async def test_a_list_that_changes_its_order_during_the_press_is_not_pressed(
    voice: _Voice,  # noqa: F811
    mac: _Mac,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, str],
) -> None:
    """To the driver "Add" beside another product is the same button."""

    def shop(*products: str) -> None:
        rows = [(FakeNode(role="AXStaticText", value=one), button("Add")) for one in products]
        mac.show_in(NOTES, *(one for row in rows for one in row))

    real = structured.call

    async def call(tool: str, args: Any, **more: Any) -> Any:
        if tool == mod.TOOL_CLICK and turns:
            shop(*reversed(names))
        return await real(tool, args, **more)

    monkeypatch.setattr(structured, "call", call)
    target = {"target": f'button "Add" (1 of 2, at "{names[0]}")'}
    for turns in (True, False):
        shop(*names)
        (answer,) = await voice.says(("press", target))
        assert ("did" in answer) is not turns
    assert _acts(mac) == ["click"]


async def test_a_text_goes_to_no_other_row_of_a_list_that_changed_its_order(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """To the driver "Quantity" beside another product is the same field."""

    def order(*products: str) -> None:
        rows = [
            (
                FakeNode(role="AXStaticText", value=one),
                FakeNode(role="AXTextField", title="Quantity", value="1"),
            )
            for one in products
        ]
        mac.show_in(NOTES, *(one for row in rows for one in row))

    real = structured.call

    async def call(tool: str, args: Any, **more: Any) -> Any:
        if tool in (mod.TOOL_TYPE_TEXT, mod.TOOL_SET_VALUE) and turns:
            order("Bowl", "Mug")
        return await real(tool, args, **more)

    monkeypatch.setattr(structured, "call", call)
    into = {"into": 'field "Quantity" (1 of 2, at "Mug")', "text": "3"}
    for turns in (True, False):
        for name in ("type_text", "replace_all"):
            order("Mug", "Bowl")
            (answer,) = await voice.says((name, into))
            assert ("did" in answer) is not turns
    done = [name for name, _args in mac.calls if name in ("type_text", "set_value")]
    assert done == ["set_value", "set_value"]


async def test_a_command_of_the_name_is_not_what_is_opened(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """It would archive the letter that is picked."""
    mac.show_in(NOTES, button("Archive"), _row("Letter"))
    (alone,) = await voice.says(("open_item", {"target": "Archive"}))
    assert "nothing here is called" in alone["error"] and _acts(mac) == []
    mac.show_in(NOTES, button("Archive"), _row("Archive"))
    (both,) = await voice.says(("open_item", {"target": "Archive"}))
    assert both["did"] == 'double-clicked item "Archive"' and _acts(mac) == ["click"]


@pytest.mark.parametrize(
    "title, own",
    [
        ("Report.pdf", True),
        ("report", True),
        ("~/papers/Report.pdf - Mail", True),
        ("*Report.pdf", True),
        ("Mail - Report.pdf (page 1 of 3)", True),
        ("Report (1).pdf", False),
        ("Report - Copy.pdf", False),
        ("Draft - Report.pdf", False),
        ("Report.pdf - Copy.pdf", False),
        ("Report notes", False),
        ("Report-2.pdf", False),
        ("Report.docx", False),
        ("My Report", False),
        ("draft_Report.pdf", False),
    ],
)
async def test_only_the_window_of_the_document_is_taken_for_it(
    voice: _Voice, mac: _Mac, title: str, own: bool  # noqa: F811
) -> None:
    """They can have gone to a window with a like name themselves."""
    mac.show_in(NOTES, _row("Report.pdf"))
    mac.acted = lambda: setattr(mac, "front", replace(MAIL, window_title=title))
    (answer,) = await voice.says(("open_item", {"target": "Report.pdf"}))
    assert (answer["did"] == 'opened item "Report.pdf" in Mail') is own
    assert (mod.NOT_OPEN in answer) is not own


@pytest.mark.parametrize(
    "title, own",
    [
        ("Report.pdf", True),
        ("Report.pdf - Mail", True),
        ("Report.pdf (page 1 of 3)", True),
        ("Report (1)", False),
        ("Report.final.pdf", False),
        ("Report.final version.pdf", False),
        ("Report. Notes", False),
    ],
)
async def test_a_name_that_hides_its_ending_is_no_other_document(
    voice: _Voice, mac: _Mac, title: str, own: bool  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("Report"))
    mac.acted = lambda: setattr(mac, "front", replace(MAIL, window_title=title))
    (answer,) = await voice.says(("open_item", {"target": "Report"}))
    assert (answer["did"] == 'opened item "Report" in Mail') is own


async def test_another_window_that_comes_over_the_document_gets_nothing(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("Report.pdf"))
    mac.acted = lambda: setattr(mac, "front", replace(MAIL, window_title="Report.pdf"))
    real = voice.hands._in_front

    async def in_front() -> Any:
        seen = await real()
        if mac.front.key == MAIL.key:
            mac.apps = (NOTES, replace(MAIL, window_id=99, window_title="Diary"))
        return seen

    monkeypatch.setattr(voice.hands, "_in_front", in_front)
    (answer,) = await voice.says(("open_item", {"target": "Report.pdf"}))
    assert answer[mod.NOT_OPEN] is True, "what came with it ends there"
    assert "outside_text" not in answer and "Diary" not in str(answer)
    await voice.hands.call("type_text", {"text": "x"}, "")
    assert not [name for name, *_ in mac.calls if name in ("type_text", "set_value")]


async def test_two_icons_of_one_name_side_by_side_are_two_files(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """The list does not show their endings."""
    mac.show_in(
        NOTES, *(FakeNode(role="AXCell", title="Report", actions=("AXPress",)) for _ in "ab")
    )
    (answer,) = await voice.says(("open_item", {"target": "Report"}))
    assert "more than one" in answer["error"] and _acts(mac) == []


@pytest.mark.parametrize("key", ["error", "not_done", "not_all_typed"])
async def test_after_a_stop_an_error_names_nothing_that_is_shown(
    voice: _Voice, held: Hold, key: str  # noqa: F811
) -> None:
    """The driver can say what stands there now."""
    voice.hands.person_speaks()
    wish, answer = voice.hands.wish(0.0), {key: 'element 4 is now "A private name"'}
    assert voice.hands.told(answer, wish) == answer
    held.stop()
    assert "private" not in str(voice.hands.told(answer, wish))


async def test_a_preview_is_no_open_document(voice: _Voice, mac: _Mac) -> None:  # noqa: F811
    row = _row("Report.pdf")
    mac.show_in(NOTES, row)
    small = FakeNode(role="AXStaticText", value="12 pages")
    mac.acted = lambda: mac.show_in(NOTES, row, small)
    (answer,) = await voice.says(("open_item", {"target": "Report.pdf"}))
    assert answer[mod.NOT_OPEN] is True and answer["did"] == 'double-clicked item "Report.pdf"'
    assert "12 pages" in str(answer["outside_text"])


async def test_an_app_with_a_like_name_is_not_opened_for_its_file(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("Notes+.app"))
    (answer,) = await voice.says(("open_item", {"target": "Notes+.app"}))
    assert "error" in answer and _acts(mac) == []


async def test_another_document_of_a_like_long_name_is_not_opened_instead(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    begins = "The minutes of the meeting of the people who live in the house at the river bank "
    real = structured.call

    async def call(tool: str, args: Any, **more: Any) -> Any:
        if tool == mod.TOOL_CLICK:
            mac.show_in(NOTES, _row(f"{begins} in May"))
        return await real(tool, args, **more)

    monkeypatch.setattr(structured, "call", call)
    mac.show_in(NOTES, _row(f"{begins} in April"))
    (answer,) = await voice.says(("open_item", {"target": "minutes of the meeting"}))
    assert "changed meanwhile" in answer["error"] and _acts(mac) == []


async def test_what_they_typed_while_they_spoke_is_replaced_in_a_search(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    def search(value: str) -> FakeNode:
        return FakeNode(role="AXTextField", subrole="AXSearchField", title="Search", value=value)

    mac.show_in(NOTES, search(""))
    voice.hands.person_speaks()
    await voice.hands.in_front()
    mac.show_in(NOTES, search("rain"))
    answer = await voice.hands.call("type_text", {"text": "snow", "into": "Search"}, "")
    assert "did" in answer and "set_value" in [name for name, _args in mac.calls]


async def test_an_option_is_not_looked_for_in_a_window_that_came_over_the_menu(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXPopUpButton", title="Size", actions=("AXPress",)))
    sheet = replace(NOTES, window_id=99)
    choice = FakeNode(role="AXRadioButton", title="Large", actions=("AXPress",))

    def comes() -> None:
        mac.apps, mac.looks = (sheet,), lambda: mac.show_in(sheet, choice)

    mac.acted = comes
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": "Large"}))
    assert "another window" in answer["error"] and _acts(mac) == ["click"]


@pytest.mark.parametrize("end", ["stop", "pause"])
async def test_what_was_read_before_a_stop_is_told_to_nobody_after_it(
    voice: _Voice, mac: _Mac, held: Hold, end: str  # noqa: F811
) -> None:
    """The answer of a look waits for the step beside it."""
    looked, pressed = await voice.says(("look", {}), ("press", {"target": "New Note"}))
    answers = [mod.as_told(looked), mod.as_told(pressed)]
    wish = voice.hands.wish(0.0)
    assert [voice.hands.told(one, wish) for one in answers] == answers
    getattr(held, end)()
    look, press = [voice.hands.told(one, wish) for one in answers]
    assert "New Note" not in f"{look} {press}", "a field or a row would be named with its text"
    assert press["done"] is True and "That step is done" in press["note"]


@pytest.mark.parametrize("front", [NOTES, MAIL])
async def test_a_document_that_did_not_open_is_told_apart(
    voice: _Voice, mac: _Mac, front: AppRef  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("Letter"))

    def goes() -> None:
        mac.front = front  # to an app whose window says nothing of the letter

    mac.acted = goes
    (answer,) = await voice.says(("open_item", {"target": "Letter"}))
    assert answer[mod.NOT_OPEN] is True and answer["did"] == 'double-clicked item "Letter"'


async def test_with_the_cursor_in_a_list_no_search_field_is_overwritten(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    search = FakeNode(role="AXTextField", title="Search", value="invoices")
    mac.show_in(NOTES, search, FakeNode(role="AXTable", focused=True))
    (answer,) = await voice.says(("type_text", {"text": "rain"}))
    assert "say which one" in answer["error"] and _acts(mac) == []


async def test_an_entry_of_a_menu_in_a_menu_is_none_of_the_outer_one(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    def entry(name: str, *inside: FakeNode, **more: Any) -> FakeNode:
        return FakeNode(
            role="AXMenuItem", title=name, actions=("AXPress",), children=inside, **more
        )

    share = entry("Share", entry("Copy Link"), traits=("expanded",))
    mac.show_in(NOTES, share, entry("Duplicate"))
    outer, inner = await voice.says(
        ("choose", {"menu": "Share", "option": "Duplicate"}),
        ("choose", {"menu": "Share", "option": "Copy Link"}),
    )
    assert "no one entry" in outer["error"] and "did" in inner and _acts(mac) == ["click"]


async def test_an_ok_that_answers_another_question_by_then_is_not_pressed(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def asks(what: str) -> None:
        about = [FakeNode(role="AXStaticText", value=f"Line {n}") for n in range(9)]
        mac.show_in(NOTES, FakeNode(role="AXStaticText", value=what), *about, button("OK"))

    real = structured.call

    async def call(tool: str, args: Any, **more: Any) -> Any:
        if tool == TOOL_CLICK:
            asks("Delete 3 files?")
        return await real(tool, args, **more)

    monkeypatch.setattr(structured, "call", call)
    asks("Saved.")
    done: "list[str]" = []
    mac.acted = lambda: done.append("OK")
    (first,) = await voice.says(("press", {"target": "OK"}))
    (again,) = await voice.says(("press", {"target": "OK"}))
    assert "another one now" in first["error"] and again["needs_click"] and done == []


async def test_an_ok_in_a_window_that_moves_on_is_pressed(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def shows(secs: int) -> None:
        mac.show_in(NOTES, FakeNode(role="AXStaticText", value=f"{secs} s left"), button("OK"))

    real = structured.call

    async def call(tool: str, args: Any, **more: Any) -> Any:
        if tool == TOOL_CLICK:
            shows(8)
        return await real(tool, args, **more)

    monkeypatch.setattr(structured, "call", call)
    shows(9)
    (answer,) = await voice.says(("press", {"target": "OK"}))
    assert answer["did"] == 'pressed button "OK"' and _acts(mac) == ["click"]


async def test_what_follows_an_opening_that_nobody_saw_is_not_done(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row("Letter"))
    mac.acted = lambda: setattr(mac, "blind", True)
    (answer,) = await voice.says(("open_item", {"target": "Letter"}))
    assert answer[mod.NOT_OPEN] is True and answer["did"] == 'double-clicked item "Letter"'


async def test_a_choice_outside_a_menu_that_lists_its_own_is_not_taken(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    def item(role: str, name: str) -> FakeNode:
        return FakeNode(role=role, title=name, actions=("AXPress",))

    def shows(inside: "tuple[FakeNode, ...]", *beside: FakeNode) -> None:
        menu = FakeNode(role="AXPopUpButton", title="Size", actions=("AXPress",), children=inside)
        mac.show_in(NOTES, menu, *beside)

    shows(())
    small, late = item("AXMenuItem", "Small"), item("AXRadioButton", "Large")
    mac.acted = lambda: shows((small,), late)
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": "Large"}))
    assert "no one entry" in answer["error"] and _acts(mac) == ["click"]


async def test_behind_a_window_of_kiro_crew_nothing_is_done_or_told(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """They look at Kiro Crew, and never said which app they mean."""
    mac.show_in(NOTES, FakeNode(role="AXTextArea", title="Letter", focused=True))
    front = panel.FrontApp(NOTES.name, NOTES.bundle_id, "", NOTES.pid, NOTES.window_id, behind=True)
    monkeypatch.setattr(panel, "read_front_app", lambda: front)
    typed, looked = await voice.says(("type_text", {"text": "x"}), ("look", {}))
    assert "Kiro Crew itself" in typed["error"] and "Letter" not in str(looked)
    voice.heard = "Open my notes"
    (opened,) = await voice.says(("open_app", {"name": "Notes"}))
    assert opened["did"] == "opened Notes"


@pytest.mark.parametrize("more", [{}, {"into": "text area with no name"}])
async def test_a_text_is_not_typed_behind_itself(
    voice: _Voice, mac: _Mac, more: "dict[str, str]"  # noqa: F811
) -> None:
    """ "42" became "4242" when the model asked for it three times."""
    mac.body = "the sum:"
    mac.show()
    one, _app, two = await voice.says(
        ("type_text", {"text": "42"}),
        ("open_app", {"name": "Notes"}),
        ("type_text", {"text": "42", **more}),
    )
    assert "did" in one and "not typed again" in two["note"] and "did" not in two
    assert mac.body == "the sum: 42"
    apart = await voice.hands.call("type_text", {"text": " 42"}, "")
    assert "did" in apart and mac.body == "the sum: 42 42", "they can want it twice"
    (anew,) = await voice.says(("type_text", {"text": "42"}))
    assert "did" in anew, "they asked for it once more"


@pytest.mark.parametrize(
    "where, text, holds",
    [
        ("cursor", "The gate is open now", "The gate is openThe gate is open now"),
        ("end", "The gate is open now", "The gate is open\nThe gate is open now"),
        ("end", "The gate is open", "The gate is open\nThe gate is open"),
    ],
)
async def test_a_text_for_a_place_they_said_goes_there_whatever_it_wrote_before(
    voice: _Voice, mac: _Mac, where: str, text: str, holds: str  # noqa: F811
) -> None:
    """The first one was taken for a part of it, and went."""
    mac.body = ""
    mac.show()
    _one, two = await voice.says(
        ("type_text", {"text": "The gate is open"}), ("type_text", {"text": text, "where": where})
    )
    assert "did" in two and mac.body == holds


async def test_a_part_of_a_dictation_does_not_stand_there_twice(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """After a dictation with pauses the last piece went in first, and then all of it behind that."""
    piece, whole = "The shed is painted.", "The gate is open. The path is wet. The shed is painted."
    mac.body = ""
    mac.show()
    first, second = await voice.says(("type_text", {"text": piece}), ("type_text", {"text": whole}))
    assert "did" in first and "did" in second and mac.body == whole, "nothing else stood there"
    for there in ("my list:", "a list of theirs " * 20):
        mac.body = there
        mac.show()
        first, second, once_more = await voice.says(
            ("type_text", {"text": piece}),
            ("type_text", {"text": whole}),
            ("type_text", {"text": whole}),
        )
        assert "did" in first and "type only what is missing" in second["error"]
        assert "did" in once_more, "they can want it twice"
        assert mac.body.count("shed") == 2
    # What it wrote besides that is in no part of the new text, so it stays.
    mac.body = ""
    mac.show()
    *_first, longer = await voice.says(
        ("type_text", {"text": "Shopping list:"}),
        ("type_text", {"text": "Buy orange juice", "where": "end"}),
        ("type_text", {"text": "Buy orange juice and apples"}),
    )
    assert "type only what is missing" in longer["error"]
    assert mac.body == "Shopping list:\nBuy orange juice"
    mac.body = ""
    mac.show()
    voice.hands.person_speaks()
    for text in ("one", "one two"):
        (answer,) = await voice.says(("type_text", {"text": text}))
        assert "did" in answer, "so short a part can be there by chance"


@pytest.mark.parametrize("there", ["", "my list:", "a list of theirs " * 20])
@pytest.mark.parametrize("sent", ["The gate is open. The p", "The gate is open. The path is wet."])
async def test_to_go_on_writes_no_part_of_a_text_twice(
    voice: _Voice, mac: _Mac, held: Hold, there: str, sent: str  # noqa: F811
) -> None:
    """They paused it with a part of the text there, or all, and "go on" is a wish of its own."""
    whole = "The gate is open. The path is wet."
    mac.body = there
    mac.show()
    mac.at_key = lambda at: held.pause() if at == len(sent) + bool(there) else None
    mac.acted = lambda: held.pause() if sent == whole else None
    await voice.says(("type_text", {"text": whole}))
    mac.at_key, mac.acted = (lambda _at: None), (lambda: None)
    held.resume()
    assert mac.body.endswith(sent) and mac.body.count("gate") == 1
    (again,) = await voice.says(("type_text", {"text": whole}))
    assert mac.body.count("gate") == 1 and "replaced" not in again
    if not there and sent != whole:  # nothing else stood there, so all of it went over the part
        assert "did" in again and mac.body == whole
    else:
        assert "did" not in again
    if there and sent != whole:
        (rest,) = await voice.says(("type_text", {"text": "ath is wet."}))
        assert "did" in rest and mac.body.endswith(whole)


async def test_a_text_that_is_told_in_part_is_told_as_that(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """It said that a word is not in a note, of which it had only seen the beginning."""
    for body, in_part in (("word " * 60, True), ("a few words", False)):
        mac.body = body
        mac.show()
        (seen,) = await voice.says(("look", {}))
        assert ("and more that is not told here" in str(seen)) is in_part


async def test_a_text_that_became_one_line_is_told_as_that(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Message", value=""), button("Send"))
    one, two = await voice.says(
        ("type_text", {"text": "Hello", "into": "Message"}),
        ("type_text", {"text": "Hello\nAnna", "into": "Message"}),
    )
    assert "note" not in one and "one line" in two["note"]


@pytest.mark.parametrize("menu", ["Paste", 'menu item "Paste"'])
async def test_a_command_is_not_pressed_as_if_it_were_a_menu(
    voice: _Voice, mac: _Mac, menu: str  # noqa: F811
) -> None:
    paste = FakeNode(role="AXMenuItem", title="Paste", actions=("AXPress",))
    mac.show_in(NOTES, paste, FakeNode(role="AXMenuItem", title="Copy", actions=("AXPress",)))
    (answer,) = await voice.says(("choose", {"menu": menu, "option": "As text"}))
    assert "may be a command" in answer["error"] and _acts(mac) == []


async def test_an_entry_behind_a_menu_in_the_menu_is_found(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    def entry(name: str) -> FakeNode:
        return FakeNode(role="AXMenuItem", title=name, actions=("AXPress",))

    recent = FakeNode(role="AXMenuButton", title="Open Recent", actions=("AXPress",))
    inside = (entry("Open..."), recent, entry("Save As..."))
    file = FakeNode(role="AXMenuButton", title="File", children=inside, traits=("expanded",))
    mac.show_in(NOTES, file, button("Bold"))
    found, none = await voice.says(
        ("choose", {"menu": "File", "option": "Save As..."}),
        ("choose", {"menu": "File", "option": "Bold"}),
    )
    assert "Save As" in found["did"] and "error" in none and _acts(mac) == ["click"]


@pytest.mark.parametrize("key, waits", [("=", False), ("7", False), ("−", True), ("Heat", True)])
async def test_a_key_of_a_calculator_commits_nothing(
    voice: _Voice, mac: _Mac, key: str, waits: bool  # noqa: F811
) -> None:
    mac.show_in(NOTES, button(key))
    (answer,) = await voice.says(("press", {"target": key, "final": True}))
    assert ("needs_click" in answer) is waits and _acts(mac) == ([] if waits else ["click"])


async def test_a_menu_called_go_opens_beside_a_trash(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    go = FakeNode(role="AXMenuButton", title="Go", actions=("AXPress",))
    mac.show_in(NOTES, go, button("Go"), button("Delete"))
    menu, plain = await voice.says(
        ("press", {"target": 'menu button "Go"'}), ("press", {"target": 'button "Go"'})
    )
    assert "did" in menu and "needs_click" in plain and _acts(mac) == ["click"]


@pytest.mark.parametrize("name, waits", [("Delete repository", True), ("Invoices", False)])
async def test_an_entry_that_acts_waits_when_its_name_and_the_model_say_so(
    voice: _Voice, mac: _Mac, name: str, waits: bool  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row(name))
    (answer,) = await voice.says(("press", {"target": name, "final": True}))
    assert ("needs_click" in answer) is waits and _acts(mac) == ([] if waits else ["click"])


async def test_a_kind_that_is_said_tells_two_of_one_name_apart(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Search", value=""), button("Search"))
    both, one = await voice.says(
        ("press", {"target": "Search"}), ("press", {"target": 'button "Search"'})
    )
    assert "more than one" in both["error"] and one["did"] == 'pressed button "Search"'


@pytest.mark.parametrize(
    "why",
    [
        atspi_actions.ERR_PARTIAL,
        atspi_actions.ERR_COUNT_MISMATCH,
        line_breaks.ERR_RICH_PAGE_BEGUN,
        line_breaks.ERR_PAGE_BEGUN,
        line_breaks.ERR_PAGE_KEYS_UNCONFIRMED,
        line_breaks.ERR_PAGE_LINE_CUT,
        line_breaks.ERR_PAGE_BEGUN_ENDED,
        line_breaks.ERR_PAGE_REFUSED,
        line_breaks.ERR_PAGE_READS_DIFFERENTLY,
    ],
)
async def test_a_text_of_which_a_part_went_in_is_not_told_as_failed(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, why: str  # noqa: F811
) -> None:
    """The model typed all of it again behind that part."""
    mac.show_in(NOTES, FakeNode(role="AXTextField", title="Sum", value=""))
    known = {"line": "15", "sent": 6, "note": "", "refusal": "It is over."}
    known["begun"] = ", with the line '15' typed"
    said = why.format(inserted=6, expected=7, delta=6, index=1, app="Notes", **known)

    def fails(*_args: Any, **_more: Any) -> Any:
        raise ComputerUseError(said)

    monkeypatch.setattr(_Mac, "type_text", fails)
    (answer,) = await voice.says(("type_text", {"text": "15 + 27", "into": "Sum"}))
    assert "error" not in answer and TOOL_GET_STATE not in answer["not_all_typed"]


@pytest.mark.parametrize("tool", ["press", "open_item"])
@pytest.mark.parametrize("ending", [".pkg", ".txt"])
async def test_a_file_whose_name_is_too_long_to_read_is_judged_by_its_end(
    voice: _Voice, mac: _Mac, tool: str, ending: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row(f"{'Minutes of the meeting ' * 10}{ending}"))
    (answer,) = await voice.says((tool, {"target": "Minutes of the meeting"}))
    assert ("needs_click" in answer) is (ending == ".pkg") is (_acts(mac) == [])


async def test_a_switch_that_opens_things_up_by_going_off_waits(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _switch("Private account", True))
    step = {"target": "Private account", "on": False, "final": True}
    (answer,) = await voice.says(("set_switch", step))
    assert answer["needs_click"].startswith('switch "Private account"') and _acts(mac) == []


@pytest.mark.parametrize("role", ["AXCell", "AXTabButton", "AXButton"])
async def test_only_a_control_leads_back_and_no_entry_of_that_name(
    voice: _Voice, mac: _Mac, role: str  # noqa: F811
) -> None:
    subrole = role if role == "AXTabButton" else ""
    kind = "AXRadioButton" if subrole else role
    mac.show_in(
        NOTES, FakeNode(role=kind, subrole=subrole, title="Back", actions=("AXPress",)), _row("Up")
    )
    (answer,) = await voice.says(("go_back", {}))
    assert ("did" in answer) is (role == "AXButton") is bool(_acts(mac))


async def test_a_message_with_line_ends_of_windows_is_one_line(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    chat = replace(NOTES, name="Slack", bundle_id="com.tinyspeck.slackmacgap")
    mac.front, mac.apps = chat, (chat,)
    mac.show_in(chat, FakeNode(role="AXTextArea", title="Message", value="", focused=True))
    (answer,) = await voice.says(("type_text", {"text": "one\r\ntwo\rthree"}))
    assert "did" in answer and mac.acts()[-1][1]["text"] == "one two three"


@pytest.mark.parametrize("said", ["{}", "{} is empty"])
async def test_a_field_with_no_name_is_found_by_what_was_told_of_it(
    voice: _Voice, mac: _Mac, said: str  # noqa: F811
) -> None:
    fields = [FakeNode(role="AXTextField", title="") for _n in range(2)]
    mac.show_in(NOTES, fields[0], button("Add"), fields[1])
    (looked,) = await voice.says(("look", {}))
    second = next(one for one in looked["outside_text"] if "(2 of 2" in one)
    into = said.format(second.partition(" is empty")[0])
    (answer,) = await voice.says(("type_text", {"text": "x", "into": into}))
    assert "did" in answer and mac.acts()[-1][1]["index"] == 3


async def test_a_pause_keeps_a_look_up_from_the_decision_model_to_the_last_moment(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.decisions import gate

    asks: "list[bool]" = []

    async def decides(*_args: Any, still: Any, **_more: Any) -> None:
        asks.append(still())
        held.pause()  # its own checks before it sends something take a moment
        asks.append(still())

    monkeypatch.setattr(gate, "capabilities", lambda: SimpleNamespace(latency_ms=100))
    monkeypatch.setattr(mod.decide, "qualifies", lambda _caps: True)
    monkeypatch.setattr(gate, "decide", decides)
    mac.show_in(NOTES, button("Warmer"), button("Cooler"))
    (answer,) = await voice.says(("press", {"target": "the blue one"}))
    assert answer["for_no_task"] is True and asks == [True, False]


async def test_a_hand_in_an_app_that_had_to_start_first_takes_it_back(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """They typed as its window came, before the launcher said that it is there."""
    touched: "list[float]" = []
    monkeypatch.setattr(held, "_idle_reader", lambda _t: time.monotonic() - (touched or [0.0])[0])
    monkeypatch.setattr(held, "_frontmost", lambda _pid: bool(touched))
    sheets = AppRef("Sheets", 88, "org.sheets.app", window_id=8, window_title="Untitled")
    mac.launchable, starts = (sheets,), mac.launch_app
    mac.show_in(sheets, _row("Total"))

    def launch(*args: Any, **more: Any) -> Any:
        result = starts(*args, **more)
        touched.append(time.monotonic())
        return result

    monkeypatch.setattr(mac, "launch_app", launch)
    (answer,) = await voice.says(("open_app", {"name": "Sheets"}))
    assert "did" in answer, answer
    answer = await voice.hands.call("press_key", {"key": "down"}, "")
    assert answer["for_no_task"] is True and mac.keys == []


@pytest.mark.parametrize("title, there", [("Plan", True), ("Letter", False)])
async def test_what_follows_an_open_goes_into_no_document_that_was_open_before(
    voice: _Voice, mac: _Mac, title: str, there: bool  # noqa: F811
) -> None:
    """A picker closes over the document behind it before the new one is there."""
    mac.show_in(NOTES, _row("Plan.txt"))
    body = FakeNode(role="AXTextArea", title="Body", value="Dear Ann")

    def opens() -> None:
        mac.front = replace(NOTES, window_id=99, window_title=title)
        mac.apps = (mac.front,)
        mac.show_in(mac.front, body)

    mac.acted = opens
    (answer,) = await voice.says(("open_item", {"target": "Plan.txt"}))
    assert "did" in answer and (mod.NOT_OPEN not in answer) is there


@pytest.mark.parametrize("role", ["AXCell", "AXComboBox"])
async def test_a_name_with_the_word_selected_is_no_state(
    voice: _Voice, mac: _Mac, role: str  # noqa: F811
) -> None:
    mac.show_in(
        NOTES, FakeNode(role=role, title="Report (selected, editable)", actions=("AXPress",))
    )
    (looked,) = await voice.says(("look", {}))
    (said,) = looked["outside_text"]
    assert "[selected]" not in said and not said.startswith("field")


@pytest.mark.parametrize("name", ["report-1.pdf", "report_1.pdf"])
async def test_two_files_side_by_side_that_differ_in_a_sign_are_two(
    voice: _Voice, mac: _Mac, name: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, *(FakeNode(role="AXCell", title=f"report{c}1.pdf") for c in "-_"))
    (looked,) = await voice.says(("look", {}))
    assert len(looked["outside_text"]) == 2
    await voice.says(("open_item", {"target": name}))
    assert mac.acts()[-1][1]["index"] == (1 if "-" in name else 2)


@pytest.mark.parametrize("name, waits", [(f"{'driver ' * 6}…", True), ("More…", False)])
async def test_a_press_of_an_entry_whose_name_was_cut_short_waits(
    voice: _Voice, mac: _Mac, name: str, waits: bool  # noqa: F811
) -> None:
    """Some lists open an entry with one press, and its end would say what that runs."""
    mac.show_in(NOTES, _row(name))
    (answer,) = await voice.says(("press", {"target": name}))
    assert ("needs_click" in answer) is waits is (_acts(mac) == [])


@pytest.mark.parametrize("stops", [True, False])
async def test_a_step_waits_until_their_hands_are_off_the_app(
    voice: _Voice, mac: _Mac, held: Hold, monkeypatch: pytest.MonkeyPatch, stops: bool  # noqa: F811
) -> None:
    """Two hands in one window: it goes on by itself, and after a while it says why it did not."""
    now = [1000.0]
    off = now[0] + (1.0 if stops else 3600.0)  # when they let go
    monkeypatch.setattr(held, "_clock", lambda: now[0])
    monkeypatch.setattr(held, "_wait", lambda secs: now.__setitem__(0, now[0] + secs))
    monkeypatch.setattr(held, "_idle_reader", lambda _type: max(0.0, now[0] - off))
    monkeypatch.setattr(held, "_frontmost", lambda _pid: True)
    (answer,) = await voice.says(("press", {"target": "New Note"}))
    assert ("did" in answer) is stops is (_acts(mac) == ["click"])
    assert held.snapshot().state != hold_mod.RUN_PAUSED
    if not stops:
        assert "using that app themselves" in answer["error"] and answer["for_no_task"] is True
    else:
        assert now[0] >= off + hold_mod.HANDS_QUIET_SECS, "until their hands were still"


@pytest.mark.parametrize("role", ["AXTextField", "AXTextArea"])
async def test_text_for_the_cursor_in_a_list_goes_into_a_document_only(
    voice: _Voice, mac: _Mac, role: str  # noqa: F811
) -> None:
    row = FakeNode(role="AXCell", title="Plan", actions=("AXPress",), focused=True)
    mac.show_in(NOTES, row, FakeNode(role=role, title="Find", value=""))
    (answer,) = await voice.says(("type_text", {"text": "x"}))
    assert ("did" in answer) is (role == "AXTextArea")
    assert "did" in answer or "say which one" in answer["error"]


async def test_a_document_of_blank_lines_is_replaced_whole(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:  # noqa: F811
    mac.show_in(NOTES, FakeNode(role="AXTextArea", title="Body", value=" \n\n", focused=True))
    await voice.says(("replace_all", {"text": "new", "into": "Body"}))
    assert mac.holds(NOTES.key) == "new"


@pytest.mark.parametrize("option", ["Size", "Large"])
async def test_an_option_is_an_entry_and_no_other_new_control(
    voice: _Voice, mac: _Mac, option: str  # noqa: F811
) -> None:
    menu = partial(FakeNode, role="AXPopUpButton", title="Size", actions=("AXPress",))
    entry = FakeNode(role="AXMenuItem", title="Small", actions=("AXPress",))
    mac.show_in(NOTES, menu())
    opened = (menu(traits=("expanded",)), entry, button("Large"))
    mac.acted = lambda: mac.show_in(NOTES, *opened)
    (answer,) = await voice.says(("choose", {"menu": "Size", "option": option}))
    assert "error" in answer and _acts(mac) == ["click"]


async def test_two_files_of_one_name_side_by_side_are_two(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:  # noqa: F811
    cells = [FakeNode(role="AXCell", title="Report", actions=()) for _ in "ab"]
    mac.show_in(NOTES, *[FakeNode(role="AXRow", children=(cell,)) for cell in cells])
    looked, opened = await voice.says(("look", {}), ("open_item", {"target": "Report"}))
    assert [text[:22] for text in looked["outside_text"]] == [
        'item "Report" (1 of 2)',
        'item "Report" (2 of 2)',
    ]
    assert "more than one" in opened["error"] and _acts(mac) == []


@pytest.mark.parametrize("open_", [False, True])
async def test_a_list_beside_a_menu_is_not_taken_for_its_entries(
    voice: _Voice, mac: _Mac, open_: bool  # noqa: F811
) -> None:
    traits = ("expanded",) if open_ else ()
    menu = FakeNode(role="AXPopUpButton", title="Sort", actions=("AXPress",), traits=traits)
    mac.show_in(NOTES, menu, FakeNode(role="AXCell", title="Name", actions=("AXPress",)))
    (answer,) = await voice.says(("choose", {"menu": "Sort", "option": "Name"}))
    assert "error" in answer and _acts(mac) == ([] if open_ else ["click"])


async def test_what_follows_a_window_that_closed_is_not_for_the_one_behind_it(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, button("Save"), button("Next"))
    mac.show_in(MAIL, button("Next"))

    def closes() -> None:
        mac.apps, mac.front = (CALC, MAIL), MAIL

    mac.acted = closes
    saved, following, again = await voice.says(
        ("press", {"target": "Save"}), ("press", {"target": "Next"}), ("press", {"target": "Next"})
    )
    assert "that is done" in saved["note"]
    assert "another window" in following["error"] and len(_acts(mac)) == 2
    assert "did" in again, "by then it knows where it is"


async def test_more_goes_to_the_end_also_behind_blank_lines(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:  # noqa: F811
    mac.show_in(NOTES, FakeNode(role="AXTextArea", title="Body", value="\n\n", focused=True))
    await voice.says(("type_text", {"text": "more", "into": "Body", "where": "end"}))
    assert mac.holds(NOTES.key) == "\n\nmore"


@pytest.mark.parametrize("role, text", [("AXTextField", " more"), ("AXTextArea", "\nmore")])
async def test_more_at_the_end_is_a_new_line_only_where_there_are_lines(
    voice: _Voice, mac: _Mac, role: str, text: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, FakeNode(role=role, title="Title", value="A plan", focused=True))
    await voice.says(("type_text", {"text": "more", "into": "Title", "where": "end"}))
    assert mac.acts()[-1][1]["text"] == text


async def test_a_password_goes_into_no_field_beside_one_that_came_meanwhile(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mail = FakeNode(role="AXTextField", title="Email")
    hint = FakeNode(role="AXTextField", title="Password hint")
    secret = FakeNode(role="AXTextField", subrole="AXSecureTextField", title="Password")
    reads = []

    def grows() -> None:
        reads.append(1)
        if len(reads) > 1:
            mac.show_in(NOTES, mail, secret, hint)

    mac.show_in(NOTES, mail)
    mac.looks = grows
    (answer,) = await voice.says(("type_text", {"text": "x", "into": "Password"}))
    assert "error" in answer and _acts(mac) == []


@pytest.mark.parametrize("role", ["AXTextField", "AXTextArea"])
@pytest.mark.parametrize("cut", [True, False])
@pytest.mark.parametrize("by_key", [True, False])
async def test_return_waits_in_a_form_that_could_not_be_read_whole(
    voice: _Voice,  # noqa: F811
    mac: _Mac,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    cut: bool,
    by_key: bool,
) -> None:
    """The button that sends it can be in the rest, in a page with a chat too."""
    mac.show_in(NOTES, FakeNode(role=role, title="Email", value="", focused=True))
    real = structured.export
    monkeypatch.setattr(structured, "export", lambda *a, **k: replace(real(*a, **k), cut=cut))
    typed = ("type_text", {"text": "x", "into": "Email", "enter": True})
    (answer,) = await voice.says(("press_key", {"key": "return"}) if by_key else typed)
    assert ("needs_click" in answer) is cut is (mac.keys == [])


@pytest.mark.parametrize("name", ["Report (2 of 3).pdf", f"{'Minutes of ' * 7}the meeting.pdf"])
async def test_a_file_is_found_by_its_very_name(
    voice: _Voice, mac: _Mac, name: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _row(name), _row("Report"))
    (answer,) = await voice.says(("press", {"target": name}))
    assert "did" in answer and mac.acts()[-1][1]["index"] == 1


async def test_no_card_is_about_a_step_of_the_voice(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A yes to a card is kept until the call it was about comes, and holds up one just like it. A
    step of the voice has no card: such a yes neither stops it nor is used up by it."""
    mac.show_in(NOTES, button("Bold"))
    clicks: "list[tuple[dict[str, Any], dict[str, Any]]]" = []
    dispatch = tools.dispatch_tool

    def seen(tool: str, args: "dict[str, Any]", **more: Any) -> str:
        if tool == TOOL_CLICK:
            clicks.append((dict(args), more))
        return dispatch(tool, args, **more)

    monkeypatch.setattr(tools, "dispatch_tool", seen)
    press = ("press", {"target": "Bold"})
    await voice.says(press)
    ((args, _more),) = clicks
    another = frozenset({("another window", 1)})
    kept = card_control.hold(voice.hands.key, TOOL_CLICK, args, another)
    assert kept is not None
    (answer,) = await voice.says(press)
    assert "did" in answer and [one for one, _more in clicks] == [args, args]
    assert all(not another & more["allowed"] for _args, more in clicks), "its own reading only"
    assert card_control.release(voice.hands.key, TOOL_CLICK, args, kept.turn) == another


async def test_code_is_pushed_by_the_person(voice: _Voice, mac: _Mac) -> None:  # noqa: F811
    """The owner left pushing code to a click. GitHub Desktop pushes with Command-P, which prints
    elsewhere, so the button alone was held."""
    mac.apps = (*mac.apps, GIT)
    mac.show_in(GIT, button("Push origin Last fetched 3 minutes ago"), button("Fetch origin"))
    mac.front = GIT
    button_, *keys = await voice.says(
        ("press", {"target": "Push origin"}),
        *(("press_key", {"key": key}) for key in ("cmd+p", "cmd+shift+p", "cmd+option+up")),
    )
    assert button_["needs_click"] and [one.get("needs_click") for one in keys] == [
        "cmd+p",
        "cmd+shift+p",
        "cmd+option+up",
    ]
    assert mac.keys == [] and _acts(mac) == []
    for key in ("cmd+f", "cmd+c", "down", "tab", "escape", "x"):
        assert not items.pushes(key, "GitHub Desktop"), key
    assert not items.pushes("cmd+p", "Notes"), "it prints"


@pytest.mark.parametrize("name", ["press", "type_text", "press_key", "set_switch", "put_back"])
async def test_a_step_goes_to_the_control_of_the_very_reading_it_was_judged_by(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, name: str  # noqa: F811
) -> None:
    """A press that was stopped reads the window once more behind the next step's back. The number
    of Preview was the one of Delete then, and Delete was pressed."""

    def shows(*names: str) -> None:
        if name in ("press", "set_switch"):
            each = [button(one) if name == "press" else _switch(one, False) for one in names]
        else:
            each = [
                FakeNode(role="AXTextField", title=one, value="Rome", focused=one == "Preview")
                for one in names
            ]
        mac.show_in(NOTES, *each)

    shows("Preview", "Delete")
    if name == "put_back":
        over = {"text": "Rome", "into": "Preview"}
        mac.own[NOTES.key] = replace(
            mac.own[NOTES.key],
            children=(
                FakeNode(role="AXTextField", title="Preview", value="Oslo", focused=True),
                FakeNode(role="AXTextField", title="Delete", value="Rome"),
            ),
        )
        mac.show()
        (wrote,) = await voice.says(("replace_all", over))
        assert "did" in wrote
    mac.calls.clear()
    real, left = voice.hands._structured, [True]

    async def late(tool: str, *args: Any, **more: Any) -> Any:
        if tool != mod.TOOL_GET_STATE and left:
            left.pop()
            shows("Delete", "Preview")
            again = {"app": "Notes"}
            structured.dispatch_structured(mod.TOOL_GET_STATE, again, session_key=voice.hands.key)
        return await real(tool, *args, **more)

    monkeypatch.setattr(voice.hands, "_structured", late)
    how = {
        "press": {"target": "Preview"},
        "type_text": {"text": "x", "into": "Preview", "where": "end"},
        "press_key": {"key": "x"},
        "set_switch": {"target": "Preview", "on": True},
        "put_back": {},
    }[name]
    (answer,) = await voice.says((name, how))
    numbers = {args["index"] for tool, args in mac.calls if "index" in args}
    keys = {title for title, _key in mac.keys}
    assert numbers <= {2} and keys <= {"Preview"}, "never the other one"
    assert not left and (numbers or keys or "error" in answer)
