"""Where the live voice writes: into an app the person is in or named. What is said of a wish that
they paused or stopped half-way, and of a save."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from desktop_fast_run_fakes import NOTES, TEXTEDIT
from test_live_voice_hands import (  # noqa: F401 -- the fixtures are requested by name
    _Mac,
    _Voice,
    held,
    home_fixture,
    mac,
    voice,
)

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import items
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.computer_use.types import AppRef
from kiro_crew.dashboard import live_voice_hands as mod
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.testing.fake_computer_use import FakeNode

pytestmark = pytest.mark.asyncio

_WRITES = ("type_text", "set_value")


def _wrote(mac: _Mac) -> "list[str]":  # noqa: F811
    """What went into a field, and the keys."""
    texts = [
        str(args.get("text", args.get("value"))) for name, args in mac.calls if name in _WRITES
    ]
    return texts + [key for _to, key in mac.keys]


async def _asks(voice: _Voice, heard: str, *steps: Any) -> "list[Any]":  # noqa: F811
    """The answers to *steps*, for a new sentence of the person."""
    voice.hands.person_speaks()
    return [await voice.hands.call(name, arguments, heard) for name, arguments in steps]


def _body(value: str, **more: Any) -> FakeNode:
    return FakeNode(role="AXTextArea", title="Body", value=value, focused=True, **more)


# ── what is said of a wish that they ended half-way ──


@pytest.mark.parametrize(
    "end, why",
    [
        ("pause", "the person paused it"),
        ("stop", "the person stopped it"),
    ],
)
async def test_a_wish_that_was_ended_half_way_is_told_with_what_is_there_and_what_is_not(
    voice: _Voice, mac: _Mac, held: Hold, end: str, why: str  # noqa: F811
) -> None:
    """The voice said "Done." of a text of which the second half was never written."""
    mac.body = ""
    mac.show()
    (first,) = await _asks(voice, "Write one, then two", ("type_text", {"text": "One"}))
    assert "did" in first
    wish = voice.hands.wish(0.0)
    getattr(held, end)()
    second = await voice.hands.call("type_text", {"text": "Two", "where": "end"}, "", wish)
    # A moment later the run is over, and with it the pause and whose it was.
    voice.hands._over(held.snapshot().run_id)
    assert held.snapshot().state != hold_mod.RUN_PAUSED
    told = voice.hands.told(mod.as_told(second), wish)
    assert told["error"].startswith('NOT DONE: type text "Two", since ') and why in told["error"]
    assert told["written_so_far"] == ["One"] and "done" not in told
    assert "what is missing" in told["note"] and mac.body == "One"
    assert voice.hands.paused(wish) == ("" if end == "stop" else "Notes")
    wish.wrote.clear()
    assert voice.hands.told(mod.as_told(second), wish)["written_so_far"] == "nothing"


@pytest.mark.parametrize("part", [False, True])
async def test_a_step_that_was_done_before_the_pause_is_not_the_whole_wish(
    voice: _Voice, held: Hold, part: bool  # noqa: F811
) -> None:
    voice.hands.person_speaks()
    wish = voice.hands.wish(0.0)
    done: "dict[str, Any]" = {"done": True, "outside_did": "typed into it"}
    held.pause()
    told = voice.hands.told({**done, **({"not_all_typed": "x"} if part else {})}, wish)
    assert ("done" in told) is not part and "typed into it" not in json.dumps(told)
    assert ("ONLY A PART" if part else "That step is done, and then") in told["note"]


# ── the app that it goes into ──


@pytest.fixture
def own_window(mac: _Mac, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """A window of Kiro Crew is in front, until an app is brought there."""

    def front() -> panel.FrontApp:
        app = mac.front if mac.front is not start else start
        ours = mac.front is start
        return panel.FrontApp(app.name, app.bundle_id, "", app.pid, app.window_id, behind=ours)

    mac.apps = (NOTES, TEXTEDIT)
    start: AppRef = replace(NOTES)
    mac.front = start
    monkeypatch.setattr(panel, "read_front_app", front)


@pytest.mark.parametrize(
    "heard", ["Type hello Anna here.", "在这里写 hello Anna", "Write Hello Anna"]
)
@pytest.mark.parametrize("called", [None, "here", "TextEdit", "in this document"])
async def test_with_no_app_in_front_and_none_named_nothing_is_opened_and_nothing_written(
    voice: _Voice, mac: _Mac, own_window: None, heard: str, called: "str | None"  # noqa: F811
) -> None:
    """It opened TextEdit by itself, and wrote into the document that was open there."""
    opening = {"name": "TextEdit", **({"called": called} if called else {})}
    typed, opened = await _asks(
        voice, heard, ("type_text", {"text": "hello Anna"}), ("open_app", opening)
    )
    assert "ask which app" in typed["error"] and "open" not in typed["error"]
    assert "ask which app" in opened["error"]
    assert not {"launch_app", "bring_forward"} & {name for name, _ in mac.calls}
    assert _wrote(mac) == []


@pytest.mark.parametrize(
    "heard, called",
    [
        ("Open TextEdit and write hello Anna", None),
        ("Write hello Anna in text edit", None),
        ("Write hello Anna in the editor", "the editor"),
        ("在文本编辑里写 hello Anna", "文本编辑"),
        ("打开那个写字的，写上 hello Anna", "那个写字的"),
        ("Öffne den Editor und schreib hello Anna", "den Editor"),
    ],
)
async def test_an_app_that_their_words_name_or_ask_to_open_is_written_into_at_once(
    voice: _Voice, mac: _Mac, own_window: None, heard: str, called: "str | None"  # noqa: F811
) -> None:
    opening = {"name": "TextEdit", **({"called": called} if called else {})}
    opened, typed = await _asks(
        voice, heard, ("open_app", opening), ("type_text", {"text": "hello Anna"})
    )
    assert "did" in opened and "did" in typed and mac.text == "hello Anna"


@pytest.mark.parametrize("heard", ["Write down: buy milk", "Write down: I love text edit"])
async def test_an_app_it_went_to_by_its_own_choice_is_not_written_into(
    voice: _Voice, mac: _Mac, heard: str  # noqa: F811
) -> None:
    mac.apps, mac.front = (NOTES, TEXTEDIT), NOTES
    opened, typed, key = await _asks(
        voice,
        heard,
        ("open_app", {"name": "TextEdit"}),
        ("type_text", {"text": heard.partition(": ")[2]}),
        ("press_key", {"key": "a"}),
    )
    assert "did" in opened, "to look there does no harm"
    assert "ask which app" in typed["error"] and _wrote(mac)[:1] != [heard.partition(": ")[2]]
    named = "edit" in heard
    assert mac.text == "a" * named and ("ask which app" in str(key.get("error"))) is not named


async def test_the_app_they_are_in_is_written_into_also_when_it_is_opened_once_more(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.apps, mac.front = (NOTES, TEXTEDIT), TEXTEDIT
    opened, typed = await _asks(
        voice, "Write hello", ("open_app", {"name": "TextEdit"}), ("type_text", {"text": "hello"})
    )
    assert "did" in opened and "did" in typed and mac.text == "hello"


# ── a name that comes back in other words ──


def _shop() -> "list[items.Item]":
    """Three goods, each with the same two controls."""
    rows = []
    for name in ("Blue mug", "Green bowl", "Red cup"):
        texts = [("statictext", name, ()), ("button", "Add to cart", ("AXPress",))]
        for role, label, acts in (*texts, ("link", "Details", ("AXPress",))):
            at = len(rows)
            rows.append(
                structured.Row(at, role, words=label, label=label, name=label, actions=acts)
            )
    return items.of_window(structured.Window("Shop", "", 1, 1, "Shop", tuple(rows)))


@pytest.mark.parametrize(
    "words, found",
    [
        ('Add to cart (1 of 3, at "Blue mug")', 1),
        ('button "Add to cart" (2 of 3, at "Green bowl")', 4),
        ('Add to cart at "Green bowl"', 4),
        ('Details at "Red cup"', 8),
        ('link "Details" at "Blue mug"', 2),
        ("Details (3 of 3)", 8),
        ('the button at "Blue mug"', 0),
        ('"Blue mug"', 0),
    ],
)
async def test_what_a_thing_stands_beside_is_not_its_name(words: str, found: int) -> None:
    """The model leaves out the kind and the quotes, and "Blue mug" was looked for: 127 of 129
    such calls found nothing."""
    assert [one.key for one in items.find(_shop(), words)] == [str(found)]


async def test_two_things_of_a_name_are_two_steps_also_with_no_number() -> None:
    def key(target: str) -> int:
        return mod.step_key("press", {"target": target})

    assert key('Details at "Blue mug"') != key('Details at "Red cup"')
    assert key('button "Details" (1 of 3)') == key('Details (1 of 3, at "Blue mug")')


# ── a save ──


def _editor(mac: _Mac, *more: FakeNode, title: str = "*list.txt") -> None:  # noqa: F811
    """An editor whose window has *title*, a text, and an entry "Save" in its menu."""
    entry = FakeNode(role="AXMenuItem", title="Save", actions=("AXPress",))
    menu = FakeNode(role="AXMenuButton", title="File", actions=("AXPress",), traits=("expanded",))
    mac.show_in(replace(NOTES, window_title=title), _body("milk"), menu, entry, *more)


@pytest.mark.parametrize("name", ["press", "choose"])
@pytest.mark.parametrize(
    "heard, done",
    [
        ("Replace all of it with milk and save it", True),
        ("把里面的内容全部换成 milk，然后保存", True),
        ("Write milk in it", False),
        ("Write milk in it, and do not save it", False),
    ],
)
async def test_a_plain_save_that_they_asked_for_is_done_also_when_it_is_called_final(
    voice: _Voice, mac: _Mac, name: str, heard: str, done: bool  # noqa: F811
) -> None:
    """In 12 of 12 runs the model said that the save is a final act, and it was left to a click."""
    _editor(mac)
    how = {"target": "Save"} if name == "press" else {"menu": "File", "option": "Save"}
    (answer,) = await _asks(voice, heard, (name, {**how, "final": True}))
    assert ("did" in answer) is done and ("needs_click" in answer) is not done


@pytest.mark.parametrize(
    "button, says, title",
    [
        ("Replace", "A file of this name is there already.", "Save"),
        ("Don't Save", "Do you want to keep the changes?", "list.txt"),
        ("Discard", "", "list.txt"),
        ("Save and Send", "", "list.txt"),
        ("Save", "Saving will publish this page.", "Page"),
        ("Save", "This sends it to all guests.", "Party"),
        ("Save", "", "Publish: my page"),
    ],
)
async def test_a_save_that_does_more_waits_for_their_click(
    voice: _Voice, mac: _Mac, button: str, says: str, title: str  # noqa: F811
) -> None:
    press = FakeNode(role="AXButton", title=button, actions=("AXPress",))
    text = [FakeNode(role="AXStaticText", value=says)] if says else []
    mac.show_in(replace(NOTES, window_title=title), press, *text)
    mac.front = replace(NOTES, window_title=title)
    (answer,) = await _asks(voice, "Save it", ("press", {"target": button, "final": True}))
    assert "needs_click" in answer and "did" not in answer


@pytest.mark.parametrize("shows", [True, False])
async def test_a_save_says_whether_the_window_shows_that_it_was_done(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, shows: bool  # noqa: F811
) -> None:
    _editor(mac)
    press = mac.press_key

    def press_key(*args: Any, **more: Any) -> Any:
        result = press(*args, **more)
        if shows:
            _editor(mac, title="list.txt")
        return result

    monkeypatch.setattr(mac, "press_key", press_key)
    (answer,) = await _asks(voice, "Save it", ("press_key", {"key": "cmd+s"}))
    assert answer["did"] == "pressed cmd+s"
    assert (answer.get("saved") is True) is shows and (mod.NOT_SHOWN in answer) is not shows
