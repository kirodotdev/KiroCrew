"""What the live voice puts in place of what stands in a field. It writes at once, keeps what goes, says
so, and puts it back when they want that. It asks first only by what stands there. And what it says of
a step that was done in part, or of which nobody saw whether it worked."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections import deque
from dataclasses import replace
from typing import Any

import pytest
from desktop_fast_run_fakes import MAIL, NOTES, TEXTEDIT, button
from test_live_voice_hands import (  # noqa: F401 -- the fixtures are requested by name
    _Mac,
    _Voice,
    held,
    home_fixture,
    mac,
    voice,
)
from test_live_voice_writes import _asks, _body, _wrote

from kiro_crew import platform_compat
from kiro_crew.computer_use import effect, spot
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.dashboard import live_voice_fields as fields
from kiro_crew.dashboard import live_voice_hands as mod
from kiro_crew.dashboard import live_voice_places as places
from kiro_crew.dashboard import live_voice_words as spoken
from kiro_crew.testing.fake_computer_use import FakeNode
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

pytestmark = pytest.mark.asyncio

BACK = ("put_back", {})


def _line(title: str, value: str, **more: Any) -> FakeNode:
    return FakeNode(role="AXTextField", title=title, value=value, **more)


def _area(title: str, value: str, **more: Any) -> FakeNode:
    return FakeNode(role="AXTextArea", title=title, value=value, **more)


def _over(text: str, into: str = "") -> "tuple[str, dict[str, Any]]":
    return "replace_all", {"text": text, **({"into": into} if into else {})}


def _was_asked(answer: "dict[str, Any]") -> bool:
    return "Go on?" in str(answer.get("error"))


def _there(mac: _Mac, nth: int = 0) -> str:  # noqa: F811
    """What the text *nth* of Notes holds."""
    mac.cursors[NOTES.key] = (nth, 0, 0)
    return mac.holds(NOTES.key)


def _titled(mac: _Mac, title: str) -> None:  # noqa: F811
    """The window of Notes has another title now."""
    mac.own[NOTES.key] = replace(mac.own[NOTES.key], title=title)
    mac.show()


# ── it goes at once, and comes back ──


@pytest.mark.parametrize(
    "heard",
    [
        "Replace all of it with: beans on Friday. Then save it.",
        "把里面的内容全部换成 beans on Friday",
        "Ersetze alles durch beans on Friday",
        "Write beans on Friday",
        "全部を beans on Friday に置き換えて",
        "No, that should be beans on Friday",
        "Replace all of it with beans on Monday",  # the model heard it wrongly
        "इसे beans on Friday में नहीं बदलना है",  # it must not be changed to that
    ],
)
async def test_a_text_goes_for_another_with_no_question_whatever_the_words_are(
    voice: _Voice, mac: _Mac, heard: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("milk and eggs"))
    (typed,) = await _asks(voice, heard, _over("beans on Friday"))
    assert "did" in typed and _there(mac) == "beans on Friday"
    assert typed["outside_replaced"] == "milk and eggs" and "put_back" in typed["replaced"]
    (back,) = await _asks(voice, "Change it back", BACK)
    assert back["did"].startswith("put back") and _there(mac) == "milk and eggs"
    (again,) = await _asks(voice, "Change it back", BACK)
    assert "replaced no text" in again["error"] and _there(mac) == "milk and eggs"


# ── a part of it ──

WEEK = "Call the bank\nPriya is on Monday at ten\n周一给王芳打电话\nBuy milk and rice"
ONE_DAY = "Say: call on Monday. Then wait until Monday. 先等周一，再等周一。"


def _part(old: str, text: str) -> "tuple[str, dict[str, Any]]":
    return "type_text", {"text": text, "old": old}


@pytest.mark.parametrize(
    "heard, old, text, was, now",
    [
        ("Change Monday to Tuesday", "Monday", "Tuesday", None, None),
        ("change monday to tuesday", "monday", "Tuesday", "Monday", "Tuesday"),
        ("把周一改成周二", "周一", "周二", None, None),
        ("Replace the last line with buy bread", "Buy milk and rice", "Buy bread", None, None),
        ("把最后一行换成买面包", "Buy milk and rice", "买面包", None, None),
        # The voice is told of a text on one line.
        ("Join the first two", "bank Priya", "bank. Priya", "bank\nPriya", "bank. Priya"),
    ],
)
@pytest.mark.parametrize(
    "behind", ["", " The beds are watered and the roses are cut." * 9], ids=["short", "long"]
)
async def test_a_part_of_a_text_is_changed_by_its_own_words(
    voice: _Voice,  # noqa: F811
    mac: _Mac,  # noqa: F811
    heard: str,
    old: str,
    text: str,
    was: "str | None",
    now: "str | None",
    behind: str,
) -> None:
    """Also in a text that is too long to be shown whole, and it comes back."""
    before = f"{behind}\n{WEEK}"
    mac.show_in(NOTES, _body(before))
    (changed,) = await _asks(voice, heard, _part(old, text))
    want = before.replace(was or old, now or text)
    assert "did" in changed and _there(mac) == want != before
    assert " ".join((was or old).split()) in changed["outside_replaced"]
    assert (now or text) in changed["outside_now"] and "Changed Monday" in changed["replaced"]
    assert len(changed["outside_replaced"]) < 100 > len(changed["outside_now"])
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == before


@pytest.mark.parametrize(
    "heard, old, text, times",
    [
        ("Change Monday to Tuesday", "Monday", "Tuesday", "there are 2 of it"),
        ("把周一改成周二", "周一", "周二", "there are 2 of it"),
        ("Change Friday to Tuesday", "Friday", "Tuesday", "do not stand there"),
        ("把周五改成周二", "周五", "周二", "do not stand there"),
        ("Change on to in", "day", "night", "do not stand there"),  # it is in "Monday"
    ],
)
async def test_a_part_that_does_not_stand_there_just_once_stays(
    voice: _Voice, mac: _Mac, heard: str, old: str, text: str, times: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body(ONE_DAY))
    (refused,) = await _asks(voice, heard, _part(old, text))
    assert times in refused["error"] and "NOT DONE" in refused["error"]
    assert not _wrote(mac) and _there(mac) == ONE_DAY


async def test_a_part_of_several_is_changed_with_the_words_around_it(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body(ONE_DAY))
    for old, text in (("until Monday", "until Friday"), ("再等周一", "再等周五")):
        (changed,) = await _asks(voice, f"Change {old}", _part(old, text))
        assert "did" in changed, changed
    assert _there(mac) == "Say: call on Monday. Then wait until Friday. 先等周一，再等周五。"


async def test_a_word_is_no_part_of_a_longer_one_in_a_script_with_no_capitals(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("कलम कल लाना"))
    (changed,) = await _asks(voice, "कल को परसों कर दो", _part("कल", "परसों"))
    assert "did" in changed and _there(mac) == "कलम परसों लाना"


async def test_a_part_of_a_text_that_can_not_be_read_whole_stays(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body(WEEK))
    mac.tells = {"size", "span"}
    (refused,) = await _asks(voice, "Change Monday to Tuesday", _part("Monday", "Tuesday"))
    assert "can not be read whole" in refused["error"] and not _wrote(mac)


@pytest.mark.parametrize("where", ["", "cursor", "end", "all", "replace"])
async def test_a_text_that_is_typed_takes_nothing_away_whatever_is_said_of_its_place(
    voice: _Voice, mac: _Mac, where: str  # noqa: F811
) -> None:
    """ "Write beans on Friday here" was heard as "right means on Friday here", and the whole list
    went for it. All of a text goes only by a tool that does nothing else."""
    mac.show_in(NOTES, _body("milk and eggs"))
    step = {"text": "beans", **({"where": where} if where else {})}
    (answer,) = await _asks(voice, "right beans here", ("type_text", step))
    assert "did" in answer and "replaced" not in answer
    assert "milk and eggs" in _there(mac) and "beans" in _there(mac)


async def test_all_of_a_text_is_told_as_all_of_it(voice: _Voice, mac: _Mac) -> None:  # noqa: F811
    """The voice called that "Changed Monday to Tuesday", and the other lines were gone."""
    mac.show_in(NOTES, _body(WEEK))
    (all_of_it,) = await _asks(voice, "Change Monday to Tuesday", _over("Tuesday"))
    assert all_of_it["replaced"].startswith("ALL that stood there is gone")
    assert "put_back now" in all_of_it["replaced"] and "'old'" in all_of_it["replaced"]
    mac.selected = "Tuesday"
    (selected,) = await _asks(voice, "Write Friday", ("type_text", {"text": "Friday"}))
    assert selected["replaced"].startswith("ALL that stood there is gone")


async def test_an_app_that_changes_the_new_words_is_looked_at_again(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """What is said of it is what stands there, not what was sent."""
    monkeypatch.setattr(effect, "REREAD_INTERVAL_SECS", 0)
    real = mac._put
    monkeypatch.setattr(mac, "_put", lambda app, text: real(app, text.upper()))
    mac.show_in(NOTES, _body(WEEK))
    (changed,) = await _asks(voice, "Change Monday to Tuesday", _part("Monday", "Tuesday"))
    assert "TUESDAY" in changed["outside_now"]
    monkeypatch.setattr(mac, "_put", lambda app, text: mac.show_in(NOTES, _body("gone")))
    (lost,) = await _asks(voice, "Change ten to nine", _part("ten", "nine"))
    assert "outside_now" not in lost and "look, before you say" in lost["replaced"]


async def test_a_key_beside_a_changed_part_is_not_told(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    secret = "github_pat_" + synth(22, ALNUM, 2) + "_" + synth(59, ALNUM, 3)
    mac.show_in(NOTES, _body(f"{secret} until Monday"))
    (changed,) = await _asks(voice, "Change Monday to Friday", _part("Monday", "Friday"))
    assert (changed["outside_replaced"], changed["outside_now"]) == ("Monday", "Friday")


async def test_what_is_only_added_is_no_replaced_text(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("milk"))
    for where in ("end", "cursor"):
        (added,) = await _asks(voice, "And eggs", ("type_text", {"text": where, "where": where}))
        assert "did" in added and "replaced" not in added
    (back,) = await _asks(voice, "Undo that", BACK)
    assert "cmd+z" in back["error"] and _there(mac).startswith("milk\nend")


async def test_the_last_ones_come_back_one_after_the_other(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _line("From", "Paris"), _area("Body", "See you Monday", focused=True))
    mac.selected = "Monday"
    await _asks(voice, "Tuesday", ("type_text", {"text": "Tuesday"}))
    await _asks(voice, "Rome", _over("Rome", "From"))
    assert (_there(mac), _there(mac, 1)) == ("Rome", "See you Tuesday")
    first, second = await _asks(voice, "Undo both", BACK, BACK)
    assert "did" in first and "did" in second
    assert (_there(mac), _there(mac, 1)) == ("Paris", "See you Monday")


@pytest.mark.parametrize("key", ["backspace", "x", "space"])
async def test_what_a_key_takes_away_comes_back_too(
    voice: _Voice, mac: _Mac, key: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("milk and eggs"))
    picked, gone = await _asks(
        voice, "Delete all", ("press_key", {"key": "cmd+a"}), ("press_key", {"key": key})
    )
    assert "replaced" not in picked and gone["outside_replaced"] == "milk and eggs"
    assert _there(mac) == {"backspace": "", "x": "x", "space": " "}[key]
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == "milk and eggs"


async def test_of_a_long_text_only_its_first_words_and_its_length_are_said(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    letter = "Dear Dana, thank you for the keys of the shed. " * 3
    mac.show_in(NOTES, _body(letter))
    (answer,) = await _asks(voice, "Write no", _over("no"))
    assert (
        answer["outside_replaced"]
        == f"Dear Dana, thank you for the keys of the… ({len(letter)} characters)"
    )
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == letter, "and all of it comes back"


@pytest.mark.parametrize(
    "since",
    [
        "a letter",
        "capitals",
        "another text",
        "another window",
        "another person",
        "gone",
        "two of it",
    ],
)
async def test_nothing_comes_back_where_its_own_text_does_not_stand_any_more(
    voice: _Voice, mac: _Mac, since: str  # noqa: F811
) -> None:
    """The same field of another contact would get this one's city."""

    def shows(name: str, city: str, *more: FakeNode) -> None:
        mac.show_in(NOTES, FakeNode(role="AXHeading", title=name), _line("City", city), *more)

    shows("Ada Reed", "Paris")
    (wrote,) = await _asks(voice, "Rome", _over("Rome", "City"))
    assert "did" in wrote
    before = _wrote(mac)
    if since == "another window":
        mac.apps, mac.front = (NOTES, MAIL), MAIL
        mac.show_in(MAIL, _line("City", "Rome"))
    else:
        name = "Bo Reed" if since == "another person" else "Ada Reed"
        theirs = {"a letter": "Rome!", "capitals": "ROME", "another text": "Oslo", "gone": ""}
        city = theirs.get(since, "Rome")
        shows(name, city, *([_line("City", "Rome")] if since == "two of it" else []))
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "NOT DONE" in back["error"] and _wrote(mac) == before
    assert back["outside_about"] == "Paris", "they can still hear what it was"
    if since == "another window":
        assert "bring Notes to the front" in back["error"]
        mac.front = NOTES
        (back,) = await _asks(voice, "Change it back", BACK)
        assert "did" in back and _there(mac) == "Paris"


async def test_a_text_that_was_stopped_half_way_comes_back_whole(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("milk"))
    mac.at_key = lambda at: held.pause() if at == 5 else None
    (answer,) = await _asks(voice, "Write good morning", _over("good morning"))
    assert _there(mac) == "good " and "put_back" in answer["replaced"]
    told = voice.hands.told(mod.as_told(answer), voice.hands.wish(0.0))
    assert "put_back" in told["replaced"] and "milk" not in json.dumps(told)
    mac.at_key = lambda _at: None
    held.resume()
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == "milk"


@pytest.mark.parametrize(
    "app_has", ["eg", "EGGS", "eggs for two"], ids=["cuts it", "changes it", "adds to it"]
)
async def test_what_the_app_made_of_a_text_is_what_the_old_one_comes_back_for(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, app_has: str  # noqa: F811
) -> None:
    """A field takes so many letters only, or has them all in capitals."""
    monkeypatch.setattr(effect, "REREAD_INTERVAL_SECS", 0)
    mac.show_in(NOTES, _body("milk and rice"))
    real = mac._put
    monkeypatch.setattr(mac, "_put", lambda app, text: real(app, app_has))
    (answer,) = await _asks(voice, "Eggs, not milk", _part("milk", "eggs"))
    assert answer["outside_now"] == f"{app_has} and rice"
    monkeypatch.setattr(mac, "_put", real)
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == "milk and rice"


async def test_what_was_pasted_goes_for_the_old_text_again(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Nobody knows what a paste puts there, so it is read."""
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    mac.clipboard = "the whole letter"
    mac.show_in(NOTES, _body("milk and eggs"))
    mac.selected = "eggs"
    (pasted,) = await _asks(voice, "Paste it here", ("press_key", {"key": "cmd+v"}))
    assert pasted["outside_now"] == "milk and the whole letter"
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == "milk and eggs"


async def test_one_that_came_back_half_way_goes_on_and_the_older_ones_after_it(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("Monday, then milk and eggs"))
    await _asks(voice, "Tuesday", _part("Monday", "Tuesday"))
    await _asks(voice, "Bread", _part("milk and eggs", "bread"))
    mac.at_key = lambda at: held.pause() if at == 5 else None
    (half,) = await _asks(voice, "Change it back", BACK)
    assert "not_all_typed" in half and _there(mac) == "Tuesday, then milk "
    mac.at_key = lambda _at: None
    held.resume()
    for there in ("Tuesday, then milk and eggs", "Monday, then milk and eggs"):
        (back,) = await _asks(voice, "Change it back", BACK)
        assert "did" in back and _there(mac) == there


@pytest.mark.parametrize(
    "since, comes",
    [
        ("blue blue hat", "blue red hat"),  # by its old place it was their own word
        ("my blue hat", "my red hat"),
        ("blue hat and a coat", "red hat and a coat"),
        ("blue cap", None),
    ],
)
async def test_it_comes_back_where_it_was_and_for_no_word_of_theirs(
    voice: _Voice, mac: _Mac, since: str, comes: "str | None"  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("red hat"))
    await _asks(voice, "Change red to blue", _part("red", "blue"))
    mac.show_in(NOTES, _body(since))
    (back,) = await _asks(voice, "Change it back", BACK)
    assert ("did" in back) is (comes is not None) and _there(mac) == (comes or since)


async def test_a_list_that_shows_how_the_text_begins_is_still_the_same_note(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """The picked entry of such an app is called by the first words of the text."""

    def picks(name: str) -> None:
        picked = FakeNode(role="AXTab", title=name, actions=("AXPress",), traits=("selected",))
        window = mac.own[NOTES.key]
        mac.own[NOTES.key] = replace(window, children=(picked, *window.children[1:]))
        mac.show()

    mac.show_in(NOTES, button("x"), _area("Note", "Monday", focused=True))
    picks("Monday")
    mac.at_key = lambda _at: picks("Tuesday")
    await _asks(voice, "Tuesday", _over("Tuesday"))
    picks("Another note")
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "NOT DONE" in back["error"] and _there(mac) == "Tuesday"
    picks("Tuesday")
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == "Monday"


@pytest.mark.parametrize("after_a_yes", [False, True])
async def test_lines_where_a_line_break_can_send_are_not_taken_for_one(
    voice: _Voice, mac: _Mac, after_a_yes: bool  # noqa: F811
) -> None:
    """They came back as one line, were told as back, and were not kept any more."""
    draft = "Hi Ada,\nsee you\nBo"
    mac.show_in(NOTES, _area("Message", draft, focused=True), button("Send"))
    (asked,) = await _asks(voice, "Replace it with hello", _over("hello"))
    assert _was_asked(asked) and _there(mac) == draft
    if not after_a_yes:
        return
    (done,) = await _asks(voice, "Yes", _over("hello"))
    assert "did" in done and _there(mac) == "hello"
    for _ in range(2):
        (back,) = await _asks(voice, "Change it back", BACK)
        assert ("error" in back) and _there(mac) == "hello"


@pytest.mark.parametrize("adds", ["", "\n"])
async def test_a_text_that_came_back_in_part_is_told_so_and_is_still_kept(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, adds: str  # noqa: F811
) -> None:
    """A line break at its end came back as a space, and was told as back and kept no more."""
    draft, write = "See you on Friday\n", mac.write
    mac.show_in(NOTES, _area("Message", draft, focused=True), button("Send"))
    (done,) = await _asks(voice, "Replace it with hello", _over("hello"))
    assert "did" in done and _there(mac) == "hello"
    monkeypatch.setattr(mac, "write", lambda app, nth, text: write(app, nth, text + adds))
    (back,) = await _asks(voice, "Change it back", BACK)
    assert _there(mac) == "See you on Friday" + adds
    assert ("not letter by letter" in back.get("note", "")) is not adds
    (again,) = await _asks(voice, "Change it back", BACK)
    assert ("replaced no text" in again.get("error", "")) is bool(adds)


@pytest.mark.parametrize("size, asks", [(1, True), (0, False)])
async def test_a_text_goes_only_when_one_step_can_type_it_again(
    voice: _Voice, mac: _Mac, size: int, asks: bool  # noqa: F811
) -> None:
    """Of 10,001 letters it was kept, and each "change it back" was refused before the app."""
    note = ("x" * 99 + " ") * 100 + "y" * size
    mac.show_in(NOTES, _body(note))
    (done,) = await _asks(voice, "Write no", _over("no"))
    assert _was_asked(done) is asks
    if asks:
        (done,) = await _asks(voice, "Yes", _over("no"))
    assert "did" in done and ("can not put it back" in done["replaced"]) is asks
    (back,) = await _asks(voice, "Change it back", BACK)
    assert _there(mac) == ("no" if asks else note) and ("error" in back) is asks


async def test_a_paste_that_is_too_long_to_keep_is_told_as_one(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("milk and eggs"))
    for size in (spot.KEEPS, spot.KEEPS + 1):
        mac.show_in(NOTES, _body("milk and eggs"))
        mac.selected, mac.clipboard = "eggs", "x" * size
        (done,) = await _asks(voice, "Paste it", ("press_key", {"key": "cmd+v"}))
        fits = size == spot.KEEPS
        assert ("can not put it back" in done["replaced"]) is not fits
        kept = voice.hands._changes.last()
        assert kept is not None and len(kept.new or "") == (size if fits else 0)


@pytest.mark.parametrize(
    "note, gone, step",
    [
        ("if so:    go", "    ", ("type_text", {"text": " - ", "where": "cursor"})),
        ("one\n\ntwo", "\n\n", ("type_text", {"text": ", ", "where": "cursor"})),
        ("\n", "\n", _over("hi", "Note")),
    ],
)
async def test_blanks_that_go_come_back_and_no_earlier_text_does_for_them(
    voice: _Voice, mac: _Mac, note: str, gone: str, step: "tuple[str, Any]"  # noqa: F811
) -> None:
    """They were taken for nothing, and "change it back" went to the change before that one."""
    mac.show_in(NOTES, _line("City", "Oslo"), _area("Note", note))
    await _asks(voice, "Rome", _over("Rome", "City"))
    mac.cursors[NOTES.key] = (1, note.index(gone), len(gone))
    mac.show()
    (done,) = await _asks(voice, "Put that there", step)
    assert done["outside_replaced"] == f"({len(gone)} characters of blank space)"
    (back,) = await _asks(voice, "Change it back", BACK)
    assert back["did"].startswith("put back") and _there(mac, 1) == note
    assert _there(mac) == "Rome"


@pytest.mark.parametrize("shows", ["the new one", "nothing", "other letters"])
async def test_the_old_text_is_kept_until_it_was_read_there_again(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, shows: str  # noqa: F811
) -> None:
    """An app still showed the new text: the old one was told as back, and was nowhere any more."""
    monkeypatch.setattr(effect, "REREAD_INTERVAL_SECS", 0)
    mac.show_in(NOTES, _body("milk"))
    await _asks(voice, "Eggs", _over("eggs"))
    put, tells = mac._put, set(mac.tells)

    def takes(app: Any, text: str) -> None:
        if shows == "other letters":
            put(app, text.upper())
        elif shows == "nothing":
            mac.tells.discard("picked")

    monkeypatch.setattr(mac, "_put", takes)
    (back,) = await _asks(voice, "Change it back", BACK)
    assert not back["did"].startswith("put back")
    told = "not letter by letter" if shows == "other letters" else "could not confirm"
    assert told in back["note"]
    monkeypatch.setattr(mac, "_put", put)
    mac.tells = tells
    (back,) = await _asks(voice, "It is not back", BACK)
    assert back["did"].startswith("put back") and "note" not in back and _there(mac) == "milk"


@pytest.mark.parametrize("tells", ["a picture", "no cursor"])
async def test_what_can_not_come_back_is_told_and_no_earlier_text_comes_for_it(
    voice: _Voice, mac: _Mac, tells: str  # noqa: F811
) -> None:
    child = (FakeNode(role="AXImage"),) if tells == "a picture" else ()
    mac.show_in(NOTES, _line("City", "Oslo"), _area("Note", "" if child else "a", children=child))
    await _asks(voice, "Rome", _over("Rome", "City"))
    mac.cursors[NOTES.key] = (1, 0, 1)
    mac.show()
    mac.tells -= {"span"} if tells == "no cursor" else set()
    step = ("type_text", {"text": "Hello", "into": "Note", "where": "cursor"})
    await _asks(voice, "Hello", step)
    (answer,) = await _asks(voice, "Yes", step)
    assert "did" in answer
    if tells == "no cursor":
        await _asks(voice, "World", ("type_text", {"text": "world", "where": "cursor"}))
        mac.tells |= {"span"}
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "can not put it back" in back["error"] and _there(mac) == "Rome"
    (back,) = await _asks(voice, "The one before that", BACK)
    assert "did" in back and _there(mac) == "Oslo"


async def test_each_time_the_newest_change_goes_from_what_can_come_back(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("Monday"))
    for day in ("Tuesday", "Monday", "Tuesday"):
        await _asks(voice, f"Make it {day}", _over(day))
    for day in ("Monday", "Tuesday", "Monday"):
        (back,) = await _asks(voice, "Undo that", BACK)
        assert "did" in back and _there(mac) == day


@pytest.mark.parametrize(
    "then, comes", [("Plan", True), ("*Plan", True), ("Plan copy", False), ("Plan 2", False)]
)
async def test_another_document_in_that_window_gets_nothing_back(
    voice: _Voice, mac: _Mac, then: str, comes: bool  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("Monday"))
    _titled(mac, "Plan")
    await _asks(voice, "Tuesday", _over("Tuesday"))
    _titled(mac, then)
    (back,) = await _asks(voice, "Change it back", BACK)
    assert ("did" in back) is comes and _there(mac) == ("Monday" if comes else "Tuesday")


async def test_an_app_that_says_in_the_title_that_it_was_changed_gets_it_back(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("Monday"))
    _titled(mac, "Plan")
    mac.at_key = lambda _at: _titled(mac, "Plan \u2014 Edited")
    await _asks(voice, "Tuesday", _over("Tuesday"))
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == "Monday"


async def test_a_key_that_was_replaced_is_taken_out_before_it_is_cut(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """Its beginning alone is not known as one."""
    secret = "github_pat_" + synth(22, ALNUM, 2) + "_" + synth(59, ALNUM, 3)
    mac.show_in(NOTES, _body(f"{secret} is the key"))
    (wrote,) = await _asks(voice, "Write no", _over("no"))
    mac.show_in(NOTES, _body("nope"))
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "REDACTED" in wrote["outside_replaced"] and "NOT DONE" in back["error"]
    assert secret[:16] not in json.dumps([wrote, back])


@pytest.mark.parametrize("by", ["selected", "old"])
@pytest.mark.parametrize(
    "before, size", [("postgres://ada:", 13), ("Authorization: Bearer ", 60)], ids=["word", "key"]
)
async def test_what_only_the_words_around_it_tell_to_be_a_password_is_not_said(
    voice: _Voice, mac: _Mac, before: str, size: int, by: str  # noqa: F811
) -> None:
    """Alone it is a word like others, and it was said, and once more when it could not come back."""
    secret = synth(size, ALNUM, 5)
    mac.show_in(NOTES, _body(f"Use {before}{secret}@db.example.com/main as it is"))
    if by == "selected":
        mac.selected = secret
    step = {"text": "no", **({"old": secret} if by == "old" else {})}
    (wrote,) = await _asks(voice, "Write no", ("type_text", step))
    assert f"{size} characters that may not be said" in wrote["outside_replaced"]
    mac.show_in(NOTES, _body("nope"))
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "may not be said" in back["outside_about"]
    assert secret[:8] not in json.dumps([wrote, back])


async def test_only_so_much_is_kept(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(voice.hands._changes, "_kept", deque(maxlen=1))
    mac.show_in(NOTES, _body("milk and eggs"))
    for text in ("two loaves", "salt"):
        (wrote,) = await _asks(voice, text, _over(text))
        assert "did" in wrote
    back, none = await _asks(voice, "Undo both", BACK, BACK)
    assert "did" in back and _there(mac) == "two loaves" and "error" in none


async def test_a_replaced_text_is_in_no_log_and_in_no_file(
    voice: _Voice, mac: _Mac, home: Any, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    caplog.set_level(logging.DEBUG)
    letter = "Dear Dana, thank you for the keys of the shed. The plum tree is yours."
    mac.show_in(NOTES, _body(letter))
    (answer,) = await _asks(voice, "Write no", _over("no"))
    assert "did" in answer and "plum tree" not in json.dumps(answer)
    kept = [file.read_text("utf-8", "ignore") for file in home.rglob("*") if file.is_file()]
    assert "plum tree" not in caplog.text + "".join(kept)
    assert "plum tree" not in repr(voice.hands._changes)


# ── when it asks first ──

#: More than one step can type again.
TOO_LONG = "x" * (spot.KEEPS + 1)


@pytest.mark.parametrize("step", [_over("Hello"), ("type_text", {"text": "Hello"})])
async def test_a_long_text_goes_at_once_and_comes_back(
    voice: _Voice, mac: _Mac, step: Any  # noqa: F811
) -> None:
    """Also one of which the voice was shown only the beginning."""
    letter = "Dear Ada, see you on Monday. " * 200
    mac.show_in(NOTES, _body(letter))
    mac.selected = letter
    (answer,) = await _asks(voice, "Replace all of it with hello", step)
    assert "did" in answer and _there(mac) == "Hello"
    (back,) = await _asks(voice, "Change it back", BACK)
    assert "did" in back and _there(mac) == letter


async def test_a_question_leaves_their_cursor_where_it_was(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """All of the text was left selected, and the next letter they typed took it away."""
    mac.show_in(NOTES, _body(TOO_LONG))
    mac.cursors[NOTES.key] = (0, 3, 0)
    mac.show()
    (asked,) = await _asks(voice, "Hello", _over("Hello"))
    assert _was_asked(asked) and mac.cursors[NOTES.key] == (0, 3, 0)
    assert "Notes" in asked["outside_about"] and "for_no_task" in asked


@pytest.mark.parametrize(
    "body, own",
    [
        ("milk\neggs", True),
        ("Milk  eggs", True),  # as an app wrote it
        ("milk", True),
        ("", False),
        ("\u2610 milk\n\u2610 eggs", False),  # they made it a list
        ("- milk\n- eggs", False),
        ("milk, eggs", False),
        ("milk\neggs\n2", False),
    ],
)
def test_any_sign_it_did_not_write_is_theirs(body: str, own: bool) -> None:
    """A list of theirs went with no question, since only letters were compared."""
    assert places.has_only(body, ["milk", "eggs"]) is own


@pytest.mark.parametrize("body, asks", [("", False), ("Hi Ada", True)])
async def test_nothing_is_asked_for_an_empty_field_or_for_its_own_text(
    voice: _Voice, mac: _Mac, body: str, asks: bool  # noqa: F811
) -> None:
    """Also in an app that does not tell where the cursor is."""
    mac.show_in(NOTES, _body(body))
    mac.tells -= {"span"}
    voice.hands.person_speaks()
    for text in ("milk", "and eggs"):
        answer = await voice.hands.call("type_text", {"text": text}, "milk and eggs")
        assert _was_asked(answer) is asks and ("did" in answer) is not asks


@pytest.mark.parametrize("tells", ["a picture", "no text", "no cursor"])
async def test_what_could_not_be_put_back_is_asked_about_once_in_a_field(
    voice: _Voice, mac: _Mac, tells: str  # noqa: F811
) -> None:
    child = (FakeNode(role="AXImage"),) if tells == "a picture" else ()
    mac.show_in(NOTES, _body("" if child else "a draft", children=child))
    mac.cursors[NOTES.key] = (0, 0, len(mac.holds(NOTES.key)))
    mac.tells -= {"no text": {"picked"}, "no cursor": {"span"}}.get(tells, set())
    step = ("type_text", {"text": "Hello"})
    (answer,) = await _asks(voice, "Hello", step)
    assert _was_asked(answer) and "can not be read" in answer["error"] and _wrote(mac) == []
    (answer,) = await _asks(voice, "Yes", step)
    assert "did" in answer and _wrote(mac)[-1] == "Hello"
    if tells == "a picture":
        assert "can not put it back" in answer["replaced"] and "outside_replaced" not in answer
    if tells == "no cursor":  # it asks for that field once, and not at each word
        (more,) = await _asks(voice, "World", ("type_text", {"text": "world"}))
        assert "did" in more


@pytest.mark.parametrize(
    "said, done",
    [
        (["Yes."], True),
        (["Yes, go on."], True),
        (["好的。"], True),
        (["No."], False),
        (["No, go on with the other one."], False),
        (["Well."], False),
        (["What time is it?", "Yes."], False),
    ],
)
async def test_a_clear_yes_right_after_the_question_replaces_it_once(
    voice: _Voice, mac: _Mac, said: "list[str]", done: bool  # noqa: F811
) -> None:
    letter = TOO_LONG
    mac.show_in(NOTES, _body(letter))
    (asked,) = await _asks(voice, "Write hello here", _over("Hello"))
    assert _was_asked(asked)
    for words in said[:-1]:
        await _asks(voice, words, ("look", {}))
    (answer,) = await _asks(voice, said[-1], _over("Hello"))
    assert ("did" in answer) is done and (_there(mac) == "Hello") is done
    if done:
        mac.show_in(NOTES, _body(letter))
        (again,) = await _asks(voice, "Yes.", _over("Hello"))
        assert _was_asked(again), "the yes was for that one act"


@pytest.mark.parametrize(
    "then",
    [
        ("replace_all", {"text": "Hello", "into": 'field "Guest" (2 of 2)'}),
        ("replace_all", {"text": "150", "into": 'field "Guest" (1 of 2)'}),
        ("type_text", {"text": "Hello", "into": 'field "Guest" (1 of 2)'}),
        ("press_key", {"key": "space"}),
        None,
    ],
)
async def test_a_yes_counts_for_that_very_act(
    voice: _Voice, mac: _Mac, then: Any  # noqa: F811
) -> None:
    long = TOO_LONG
    first = _over("Hello", 'field "Guest" (1 of 2)')
    mac.show_in(NOTES, _line("Guest", long), button("Add"), _line("Guest", long))
    await _asks(voice, "Hello", first)
    mac.cursors[NOTES.key] = (0, 0, len(long))
    (answer,) = await _asks(voice, "Yes", then or first)
    assert ("did" in answer) is (then is None or then[0] == "type_text")
    assert (_there(mac), _there(mac, 1)) == (
        (long, long) if "error" in answer else (_there(mac), long)
    )


@pytest.mark.parametrize("tells", [{"size", "span", "picked"}, {"size", "picked"}])
async def test_a_yes_for_one_contact_is_none_for_another(
    voice: _Voice, mac: _Mac, tells: "set[str]"  # noqa: F811
) -> None:
    """Both have the same field, in the same window."""

    def shows(name: str) -> None:
        heading = FakeNode(role="AXHeading", title=name)
        mac.show_in(NOTES, heading, _area("Note", TOO_LONG, focused=True))
        mac.cursors[NOTES.key] = (0, 0, len(TOO_LONG))

    mac.tells = set(tells)
    step = ("type_text", {"text": "Hello", "into": "Note", "where": "cursor"})
    shows("Ada Reed")
    (asked,) = await _asks(voice, "Hello", step)
    assert _was_asked(asked)
    shows("Bo Reed")
    (answer,) = await _asks(voice, "Yes", step)
    assert _was_asked(answer) and _wrote(mac) == []
    (answer,) = await _asks(voice, "Yes", step)
    assert "did" in answer
    shows("Ada Reed")
    (answer,) = await _asks(voice, "Hello", step)
    assert _was_asked(answer), "the yes to Bo's field was for that one"


# ── the place that was read is the place it goes to ──


@pytest.mark.parametrize("make", [_line, _area])
@pytest.mark.parametrize("where", ["", "cursor", "end"])
async def test_an_app_that_selects_a_field_as_it_gets_the_cursor_loses_nothing(
    voice: _Voice, mac: _Mac, make: Any, where: str  # noqa: F811
) -> None:
    """Many apps select all of a line as it gets the cursor, and the first letter took that away."""
    mac.show_in(NOTES, make("Subject", "Trip to Rome"))
    mac.selects_all = True
    step = {"text": "in May", "into": "Subject", **({"where": where} if where else {})}
    (answer,) = await _asks(voice, "Add in May to the subject", ("type_text", step))
    assert "did" in answer and "replaced" not in answer
    assert " ".join(_there(mac).split()) == "Trip to Rome in May"


@pytest.mark.parametrize("field, new", [("Search", "tea"), ("Amount", "12"), ("Notes", "tea")])
async def test_the_end_that_was_asked_for_is_the_end(
    voice: _Voice, mac: _Mac, field: str, new: str  # noqa: F811
) -> None:
    """A search and a number are begun anew when nobody says where, and with "end" they were too."""
    holds = {"Search": "green", "Amount": "250", "Notes": "green"}[field]
    kind = "AXSearchField" if field == "Search" else ""
    mac.show_in(NOTES, _line(field, holds, subrole=kind))
    step = ("type_text", {"text": new, "into": field, "where": "end"})
    (answer,) = await _asks(voice, "Add that at the end", step)
    assert "did" in answer and _there(mac) == f"{holds} {new}"
    mac.show_in(NOTES, _line(field, holds, subrole=kind))
    (anew,) = await _asks(voice, "That", ("type_text", {"text": new, "into": field}))
    assert "did" in anew and (_there(mac) == new) is (field != "Notes")


@pytest.mark.parametrize("where, now", [("cursor", "blue shoes"), (None, "blue")])
async def test_the_cursor_of_a_search_is_where_it_was_asked_for(
    voice: _Voice, mac: _Mac, where: "str | None", now: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _line("Search", "red shoes", focused=True))
    mac.selected = "red"
    mac.show()
    more = {"where": where} if where else {}
    (answer,) = await _asks(voice, "Type blue", ("type_text", {"text": "blue", **more}))
    assert "did" in answer and _there(mac) == now


async def test_what_it_wrote_in_one_field_says_nothing_of_another(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """The second field holds the same words, and they are the person's own."""
    words = "Inspection complete"
    mac.show_in(NOTES, _area("First", ""), _area("Second", words))
    both = [
        ("type_text", {"text": words, "into": "First"}),
        ("type_text", {"text": f"{words} with exceptions", "into": "Second", "where": "cursor"}),
    ]
    for answer in await _asks(voice, "Write it in both", *both):
        assert "did" in answer and "replaced" not in answer
    assert (_there(mac), _there(mac, 1)) == (words, f"{words} {words} with exceptions")


async def test_a_line_that_begins_as_the_last_one_did_goes_behind_it(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """The first of two such lines was taken for the start of the second one, and went for it."""
    mac.show_in(NOTES, _body(""))
    lines = "Inspection complete", "Inspection complete with exceptions."
    first, second = [("type_text", {"text": line, "where": "end"}) for line in lines]
    one, two = await _asks(voice, "Write both lines", first, second)
    assert "did" in one and "did" in two and "replaced" not in two
    assert _there(mac) == "\n".join(lines)


def _meanwhile(voice: _Voice, monkeypatch: pytest.MonkeyPatch, what: Any) -> None:  # noqa: F811
    """*what* happens in the app right before a text or key gets there, the first time."""
    real, left = voice.hands._structured, [what]

    async def step(tool: str, *args: Any, **more: Any) -> Any:
        if tool in (mod.TOOL_TYPE_TEXT, mod.TOOL_PRESS_KEY, mod.TOOL_SET_VALUE) and left:
            left.pop()()
        return await real(tool, *args, **more)

    monkeypatch.setattr(voice.hands, "_structured", step)


@pytest.mark.parametrize("then", ["Ada", "", "Monday, Ada"])
async def test_a_selection_that_moved_meanwhile_is_not_taken_away(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, then: str  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("Monday, Ada"))
    mac.selected = "Monday"
    _meanwhile(voice, monkeypatch, lambda: setattr(mac, "selected", then))
    (answer,) = await _asks(voice, "Change Monday to Tuesday", ("type_text", {"text": "Tuesday"}))
    assert "changed meanwhile" in answer["error"] and _there(mac) == "Monday, Ada"


async def test_the_second_try_is_for_the_same_field_only(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The cursor went to another field meanwhile, and the second try wrote into that one."""
    mac.show_in(NOTES, _line("To", "", focused=True), _line("Subject", "Trip"))
    real = voice.hands._structured

    async def step(tool: str, *args: Any, **more: Any) -> Any:
        if tool != mod.TOOL_TYPE_TEXT:
            return await real(tool, *args, **more)
        mac.write(NOTES, 0, "D")  # they typed a letter there, so the first try does nothing
        result = await real(tool, *args, **more)
        mac.cursors[NOTES.key] = (1, 4, 0)
        mac.show()
        return result

    monkeypatch.setattr(voice.hands, "_structured", step)
    (answer,) = await _asks(voice, "Dana", ("type_text", {"text": "Dana"}))
    assert "changed meanwhile" in answer["error"]
    assert (_there(mac), _there(mac, 1)) == ("D", "Trip")


async def test_a_cursor_that_moved_in_its_field_is_read_once_more(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.show_in(NOTES, _body("milk and eggs"))
    mac.cursors[NOTES.key] = (0, 13, 0)
    mac.show()
    _meanwhile(voice, monkeypatch, lambda: mac.cursors.update({NOTES.key: (0, 4, 0)}))
    (answer,) = await _asks(voice, "Write tea", ("type_text", {"text": " tea"}))
    assert "did" in answer and _there(mac) == "milk tea and eggs"


async def test_a_window_with_another_name_and_that_field_is_no_place_for_the_second_try(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mac.front = replace(NOTES, window_title="Ada Reed")
    mac.apps = (mac.front,)
    mac.show_in(mac.front, _line("City", "", focused=True))

    def another() -> None:
        mac.front = replace(NOTES, window_title="Bo Reed")
        mac.apps = (mac.front,)
        mac.show_in(mac.front, _line("City", "Oslo", focused=True))

    _meanwhile(voice, monkeypatch, another)
    (answer,) = await _asks(voice, "Rome", ("type_text", {"text": "Rome"}))
    assert "error" in answer and _wrote(mac) == []


@pytest.mark.parametrize("make", [_line, _area])
@pytest.mark.parametrize("step", [("type_text", {"text": "Yes"}), ("press_key", {"key": "y"})])
async def test_a_draft_that_comes_back_selected_is_kept(
    voice: _Voice, mac: _Mac, step: Any, make: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Nothing was there as this was judged. It is not typed over, or it can come back."""
    mac.show_in(NOTES, make("Reply", "", focused=True))

    def comes() -> None:
        mac.show_in(NOTES, make("Reply", "Dear Dana", focused=True))
        mac.selected = "Dear Dana"

    _meanwhile(voice, monkeypatch, comes)
    (answer,) = await _asks(voice, "Answer yes", step)
    if "did" in answer:
        assert answer["outside_replaced"] == "Dear Dana"
        (answer,) = await _asks(voice, "Change it back", BACK)
    assert _there(mac) == "Dear Dana"


async def test_an_app_that_does_not_take_the_place_gets_no_letter(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(spot.effect, "reread", lambda read, is_it: read())
    mac.show_in(NOTES, _area("Body", "milk"))
    mac.selects_all, mac.takes_place = True, False
    (answer,) = await _asks(voice, "Eggs", ("type_text", {"text": "eggs", "into": "Body"}))
    assert "click where it belongs" in answer["error"] and _there(mac) == "milk"


async def test_a_selection_is_replaced_and_not_the_rest_of_the_document(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    letter = "Dear Ada, " * 40
    for where in ("cursor", "all"):
        mac.show_in(NOTES, _body(f"{letter}Monday"))
        mac.selected = "Monday"
        step = _over("Tuesday") if where == "all" else ("type_text", {"text": "Tuesday"})
        (answer,) = await _asks(voice, "Tuesday", step)
        assert answer["outside_replaced"] == "…da, Dear Ada, Dear Ada, Monday"
        assert _there(mac) == f"{letter}Tuesday"
        assert mac.keys == [], "the rest of it is never selected"


# ── what kind of field it is ──


async def test_a_question_of_a_form_is_no_search(voice: _Voice, mac: _Mac) -> None:  # noqa: F811
    """ "How did you find us?" was taken for a search, and their answer was gone."""
    mac.show_in(NOTES, _line("How did you find us?", "From Dana"))
    into = "How did you find us?"
    (answer,) = await _asks(voice, "Online", ("type_text", {"text": "Online", "into": into}))
    assert "did" in answer and _there(mac) == "From Dana Online"


@pytest.mark.parametrize(
    "holds, new, anew",
    [
        ("1,250", "12", True),
        ("-3.5", "4", True),
        ("192.168.1.1", "10.0.0.1", False),
        ("2026-12-31", "2027", False),
        ("555 01 02", "7", False),
        ("12", "twelve", False),
    ],
)
async def test_only_one_whole_number_goes_for_another_with_no_word_for_it(
    voice: _Voice, mac: _Mac, holds: str, new: str, anew: bool  # noqa: F811
) -> None:
    mac.show_in(NOTES, _line("Value", holds))
    (answer,) = await _asks(voice, "That", ("type_text", {"text": new, "into": "Value"}))
    assert "did" in answer and _there(mac) == (new if anew else f"{holds} {new}")


@pytest.mark.parametrize("key", ["cmd+c", "cmd+b", "right", "shift+end", "escape", "pagedown"])
async def test_a_key_that_changes_no_text_needs_no_place(
    voice: _Voice, mac: _Mac, key: str, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    mac.show_in(NOTES, _body("a draft"))
    mac.tells.clear()
    steps = ("press_key", {"key": "cmd+a"}), ("press_key", {"key": key})
    _picked, answer = await _asks(voice, "Press that", *steps)
    assert "did" in answer and "replaced" not in answer


async def test_a_text_in_short_is_whole_or_its_first_words_and_how_long_it_is() -> None:
    assert fields.in_short("  see\nyou ") == "see you"
    assert fields.in_short("see", "I ", " you") == "I see you"
    assert fields.in_short("x" * 90, "I ", " you") == f"{'x' * 40}… (90 characters)"
    assert fields.in_short("x" * 90) == f"{'x' * 40}… (90 characters)"
    assert (
        fields.in_short("one two " * 9)
        == "one two one two one two one two one two… (72 characters)"
    )


# ── a save that shows it to others ──


@pytest.mark.parametrize("final", [False, True])
@pytest.mark.parametrize("name", ["press", "choose"])
async def test_what_a_save_does_is_judged_whatever_the_model_says_of_it(
    voice: _Voice, mac: _Mac, name: str, final: bool  # noqa: F811
) -> None:
    kind = "AXButton" if name == "press" else "AXMenuItem"
    menu = FakeNode(role="AXMenuButton", title="File", actions=("AXPress",), traits=("expanded",))
    says = FakeNode(role="AXStaticText", value="Saving will publish this page.")
    save = FakeNode(role=kind, title="Save", actions=("AXPress",))
    mac.show_in(NOTES, says, menu, save)
    how = {"target": "Save"} if name == "press" else {"menu": "File", "option": "Save"}
    (answer,) = await _asks(voice, "Save it", (name, {**how, "final": final}))
    assert "needs_click" in answer and "did" not in answer


# ── the app that it goes into ──


async def test_a_name_inside_a_longer_one_is_no_other_app(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """ "Type hello in Airmail" was typed in Mail."""
    mac.apps, mac.front = (NOTES, MAIL), NOTES
    mac.show_in(MAIL, _body(""))
    heard = "Type hello in Airmail"
    opening = ("open_app", {"name": "Mail", "called": "Mail"})
    _opened, typed = await _asks(voice, heard, opening, ("type_text", {"text": "hello"}))
    assert "do not name this app" in typed["error"] and _wrote(mac) == []


@pytest.mark.parametrize("heard", ["Open Notes and type hello", "Type hello in Notes"])
async def test_a_verb_that_opens_an_app_allows_no_other_one(
    voice: _Voice, mac: _Mac, heard: str  # noqa: F811
) -> None:
    mac.apps, mac.front = (NOTES, TEXTEDIT), NOTES
    _opened, typed = await _asks(
        voice, heard, ("open_app", {"name": "TextEdit"}), ("type_text", {"text": "hello"})
    )
    assert "NOT DONE" in typed["error"] and _wrote(mac) == []


async def test_an_app_whose_window_comes_late_is_still_the_models_own_choice(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """It typed into the app it had started by itself, not where the person was."""
    mac.apps, mac.front = (NOTES, TEXTEDIT), NOTES
    real = voice.hands._structured

    async def no_window_yet(tool: str, *args: Any, **more: Any) -> Any:
        result = await real(tool, *args, **more)
        return replace(result, window=None) if tool == mod.TOOL_LAUNCH_APP else result

    monkeypatch.setattr(voice.hands, "_structured", no_window_yet)
    (opened,) = await _asks(voice, "Type hello here", ("open_app", {"name": "TextEdit"}))
    assert "no window yet" in opened["note"] and mac.front == TEXTEDIT
    typed = await voice.hands.call("type_text", {"text": "hello"}, "Type hello here")
    assert "NOT DONE" in typed["error"] and _wrote(mac) == []


# ── a text that went in only in part ──


async def test_a_text_that_was_stopped_half_way_is_told_by_what_is_there(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    """With 72 signs in the note the voice said "Nothing was typed."."""
    mac.body = ""
    mac.show()
    mac.at_key = lambda at: held.pause() if at == 5 else None
    (answer,) = await _asks(voice, "Write good morning", ("type_text", {"text": "good morning"}))
    wish = voice.hands.wish(0.0)
    assert mac.body == "good " and "5 of 12" in answer["not_all_typed"]
    assert answer["there"].startswith("good") and "morning" in answer["missing"]
    told = voice.hands.told(mod.as_told(answer), wish)
    assert "done" not in told and "good" in str(told["written_so_far"])
    assert "good morning" not in told["written_so_far"]
    assert voice.hands.done(wish) == [] and len(voice.hands.unsure(wish)) == 1


async def test_the_space_that_a_text_lacked_comes_into_no_other_field(
    voice: _Voice, mac: _Mac, held: Hold  # noqa: F811
) -> None:
    mac.body = ""
    mac.show()
    mac.at_key = lambda at: held.pause() if at == 4 else None
    await _asks(voice, "Write good morning", ("type_text", {"text": "good morning"}))
    mac.at_key = lambda _at: None
    held.resume()
    assert mac.body == "good"
    mac.show_in(NOTES, _line("Subject", ""))
    step = ("type_text", {"text": "morning", "into": "Subject"})
    (answer,) = await _asks(voice, "The subject is morning", step)
    assert "did" in answer and _wrote(mac)[-1] == "morning"


async def test_a_text_that_they_stop_by_voice_is_told_by_what_is_there(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    """The stop left the call at once, and nobody knew how much of the text was there."""
    mac.body = ""
    mac.show()
    loop, over = asyncio.get_running_loop(), threading.Event()

    def stops(at: int) -> None:
        if at == 5:
            loop.call_soon_threadsafe(lambda: (voice.hands.halt(), over.set()))
            assert over.wait(20)

    mac.at_key = stops
    (answer,) = await _asks(voice, "Write good morning", ("type_text", {"text": "good morning"}))
    assert mac.body == "good " and "5 of 12" in answer["not_all_typed"]
    assert answer["there"].startswith("good") and "morning" in answer["missing"]


@pytest.mark.parametrize("unsure", [False, True])
async def test_a_press_that_no_window_tells_of_is_done_only_when_the_app_took_it(
    voice: _Voice, mac: _Mac, monkeypatch: pytest.MonkeyPatch, unsure: bool  # noqa: F811
) -> None:
    """One that timed out stood among the finished steps when the window was gone after it."""
    mac.show_in(NOTES, button("Add"))
    real = voice.hands._structured

    async def then_nothing(tool: str, *args: Any, **more: Any) -> Any:
        result = await real(tool, *args, **more)
        if tool != mod.TOOL_CLICK:
            return result
        mac.blind = True
        said = effect.line(effect.TIMED_OUT) if unsure else result.said
        return replace(result, window=None, said=said)

    monkeypatch.setattr(voice.hands, "_structured", then_nothing)
    (answer,) = await _asks(voice, "Add it", ("press", {"target": "Add"}))
    assert (mod.UNSEEN in answer) is unsure and ("done" in mod.as_told(answer)) is not unsure
    assert len(voice.hands.done(None)) == (not unsure) and len(voice.hands.unsure(None)) == unsure


async def test_a_file_that_was_only_selected_is_no_step_that_was_done(
    voice: _Voice, mac: _Mac  # noqa: F811
) -> None:
    file = FakeNode(role="AXCell", title="list.txt", actions=("AXPress",))
    mac.show_in(NOTES, file)
    (answer,) = await _asks(voice, "Open the list", ("open_item", {"target": "list.txt"}))
    assert mod.NOT_OPEN in answer and "done" not in mod.as_told(answer)
    assert voice.hands.done(None) == [] and len(voice.hands.unsure(None)) == 1


# ── what is a yes ──


@pytest.mark.parametrize(
    "said",
    ["Yeah, nope.", "Yes, no.", "Yes... wait.", "Sure, never mind.", "好的，算了", "嗯，不要"],
)
async def test_an_answer_with_a_no_in_it_is_no_yes(said: str) -> None:
    assert spoken.says_yes(said) is False
