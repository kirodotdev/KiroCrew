"""Which app a quick desktop task is for, which texts it may type, and what two readings of a window
say of what was done. Code alone decides these, with the person's own words."""

from __future__ import annotations

from typing import Callable, Sequence

import pytest
from desktop_agent_windows import (
    a_page,
    a_window,
    area,
    biaodan,
    button,
    field,
    form,
    home,
    item_of,
    label,
    line,
    rows,
    switch,
)

from kiro_crew.computer_use.desktop_agent import moves
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.desktop_agent.page import Page
from kiro_crew.computer_use.structured import Window
from kiro_crew.testing.fake_computer_use import FakeNode

#: The app in front, and what else there is: one that runs, three that do not, and one whose name
#: has no capitals.
FRONT = AppName("Larkhouse", "org.example.larkhouse", True, pid=9, window_id=90)
MAIL = AppName("Fernpost", "org.example.fernpost", True, pid=3)
TUNES, RADIO, PAINT = AppName("Tonewell"), AppName("Tonewell Radio"), AppName("Paint")
SONGS = AppName("松间音乐", "org.example.songs", True, pid=5)
KNOWN = (MAIL, TUNES, RADIO, PAINT, SONGS)


# ── the app ──


@pytest.mark.parametrize(
    ("said", "app"),
    [
        ("turn on the hall light", FRONT),
        ("in Larkhouse, hall light on please", FRONT),
        ("switch over to Fernpost please", MAIL),
        ("in Fernpost, mark it as unread", MAIL),
        ("mark the top one as read in Fernpost", MAIL),
        ("Öffne Fernpost", MAIL),
        ("abre Fernpost y marca este como no leído", MAIL),
        ("ouvre Fernpost", MAIL),
        ("用 Fernpost 回一封信", MAIL),
        ("在Fernpost里打开下一封", MAIL),
        ("切换到 Fernpost", MAIL),
        ("play something in Tonewell", TUNES),
        ("play something in Tonewell Radio", RADIO),
        ("open Paint", PAINT),
        ("don't forget the Fernposts on the shelf", FRONT),
    ],
)
def test_the_app_that_is_named_is_meant_and_else_the_one_in_front(said: str, app: AppName) -> None:
    assert moves.pick_app(said, FRONT, KNOWN) == app


@pytest.mark.parametrize(
    "said",
    [
        # A word that is the name of an app too may mean either.
        "paint the fence green",
        "get the PAINT off the wall",
        "play something in tonewell",
        "打开松间音乐",
        # At the start each word has a capital.
        "Fernpost, next one",
        # Two of them.
        "打开 Fernpost 和 Tonewell",
        "Öffne Fernpost und Tonewell",
        "go back to Larkhouse from Fernpost",
        "from larkhouse over to Fernpost",
        # It can be the place, or a word of the text.
        "write hello in Fernpost please",
        "写 hello 到 Fernpost 里",
    ],
)
def test_where_another_app_may_be_meant_none_is_taken(said: str) -> None:
    assert moves.pick_app(said, FRONT, KNOWN) is None


@pytest.mark.parametrize(
    ("said", "app"),
    [
        ('type "ask the Fernpost people" here', FRONT),
        ("write down Tonewell at nine", FRONT),
        ('rename "Fernpost" to "Letters"', FRONT),
        ("schreib „Fernpost“ in die Notiz", FRONT),
        ("écris « bonjour » dans Fernpost", MAIL),
        ("在 Fernpost 里写“打开 Tonewell”", MAIL),
    ],
)
def test_an_app_that_only_the_text_to_type_names_is_not_meant(said: str, app: AppName) -> None:
    assert moves.pick_app(said, FRONT, KNOWN) == app


def test_the_copy_that_runs_is_meant_and_not_one_that_could_be_started() -> None:
    assert moves.pick_app("open Fernpost", FRONT, (AppName("Fernpost"), MAIL)) == MAIL


def test_of_two_open_apps_with_one_name_only_the_one_in_front_is_taken() -> None:
    twin = AppName("Fernpost", "org.example.fernpost.beta", True, pid=4)
    assert moves.pick_app("open Fernpost", FRONT, (MAIL, twin)) is None
    assert moves.pick_app("open Fernpost", twin, (MAIL, twin)) == twin


def test_with_no_app_in_front_only_a_named_one_is_taken() -> None:
    assert moves.pick_app("turn on the hall light", None, KNOWN) is None
    assert moves.pick_app("open Fernpost", None, KNOWN) == MAIL


def test_an_app_that_runs_is_called_by_its_id_since_another_can_have_its_name() -> None:
    assert MAIL.query == "org.example.fernpost"
    assert AppName("Fernpost", "org.example.fernpost").query == "Fernpost"
    assert AppName("Fernpost", running=True).query == "Fernpost"


# ── the text to type ──


@pytest.mark.parametrize(
    ("said", "text"),
    [
        ("schreib „Bin gleich da“ in die Notiz", "Bin gleich da"),
        ("「今行きます」と書いて", "今行きます"),
        ("『後で』と入力", "後で"),
        ("напиши «Я скоро» в заметку", "Я скоро"),
        ('put "Paul: 3 pm, or later" into the note', "Paul: 3 pm, or later"),
        ("jot down the parcel is at the neighbours", "the parcel is at the neighbours"),
        ("note down: 3 eggs, flour", "3 eggs, flour"),
        ("enter 42 into fernpost", "42"),
        ("type hello in the box on Fernpost", "hello in the box"),
        ("记下明天去拿包裹", "明天去拿包裹"),
        ("写上 牛奶和面包", "牛奶和面包"),
        # No text, more than one, one that is still being said, one of several lines.
        ("what should I write", ""),
        ("turn on the hall light", ""),
        ("Zapisz to w notatkach", ""),
        ('"a" or "b"', ""),
        ('say "on my', ""),
        ("type one\ntwo", ""),
        ('type "one\ttwo"', ""),
    ],
)
def test_the_text_is_what_stands_in_marks_or_behind_the_word_for_typing(
    said: str, text: str
) -> None:
    assert moves.text_in(said, "Fernpost") == text


def offered(page: Page, said: str, typed: "Sequence[str]" = ()) -> "dict[str, list[str]]":
    """What each field may get, by the field's name."""
    return {
        page.at(key).name: [*texts] for key, texts in moves.texts_for(page, said, typed).items()
    }


def address() -> Page:
    """A form where one name is a part of another."""
    names = ("First name", "Last name", "Home address", "Address", "Name")
    return a_page("Guestbook", "New address", *map(field, names))


def adresse() -> Page:
    return a_page("Guestbook", "Neuer Gast", *map(field, ("Vorname", "Name", "Ort")))


def letter() -> Page:
    return a_page("Fernpost", "New message", field("To"), field("Subject"), area("Message"))


def searching(name: str) -> "Callable[[], Page]":
    """Notes with a field to search in them, which is called *name*."""
    return lambda: a_page("Inkwell", "Notes", field(name), button("Refresh"))


FIELDS: "list[tuple[Callable[[], Page], str, dict[str, str]]]" = [
    (form, "Name Anna Berg, city Porto", {"Name": "Anna Berg", "City": "Porto"}),
    (form, "City is Porto and name is Anna Berg", {"Name": "Anna Berg", "City": "Porto"}),
    (form, "city Porto then arrival Friday", {"City": "Porto", "Arrival": "Friday"}),
    (
        form,
        "Name: Anna Berg; City: Porto; Arrival: Friday 8 pm",
        {"Name": "Anna Berg", "City": "Porto", "Arrival": "Friday 8 pm"},
    ),
    (form, "Name:Anna Berg, City:Porto", {"Name": "Anna Berg", "City": "Porto"}),
    (form, "set the city to Porto", {"City": "Porto"}),
    (form, "city as Porto, please", {"City": "Porto"}),
    (form, "city with Porto.", {"City": "Porto"}),
    (form, "Arrival = Friday", {"Arrival": "Friday"}),
    (form, "Note: by train, late", {"Note": "by train, late"}),
    (form, "city Isle of Man", {"City": "Isle of Man"}),
    (form, "Arrival is 8.30 on Friday.", {"Arrival": "8.30 on Friday"}),
    (form, "put Anna into the Name field", {"Name": "Anna"}),
    (form, "fill in Anna Berg as the name", {"Name": "Anna Berg"}),
    (form, "enter Porto for the city and Anna for the name", {"City": "Porto", "Name": "Anna"}),
    (form, 'put "by train" in the note', {"Note": "by train"}),
    (address, "first name Anna and last name Berg", {"First name": "Anna", "Last name": "Berg"}),
    (address, "home address 5 Mill Lane", {"Home address": "5 Mill Lane"}),
    (adresse, "Vorname Anna und Name Berg", {"Vorname": "Anna", "Name": "Berg"}),
    # Marks around the name of a field are for the name, and the text can have the same words.
    (form, 'put Anna into "Name"', {"Name": "Anna"}),
    (form, 'put "Anna" into "Name"', {"Name": "Anna"}),
    (letter, 'write "Subject" into the Subject field', {"Subject": "Subject"}),
    # A name can be a word of the text.
    (
        letter,
        "write I got your message, see you at four",
        {"Message": "I got your message, see you at four"},
    ),
    # A text of more than seven words before the name of its field.
    (
        form,
        "put see you all tomorrow evening at the harbour into the Note field",
        {"Note": "see you all tomorrow evening at the harbour"},
    ),
    (
        form,
        "could you write thanks a lot for your help with the move in the note",
        {"Note": "thanks a lot for your help with the move"},
    ),
    # A list has more places where it may end than are offered one by one.
    (
        form,
        "set the note to milk, eggs, bread, butter, then press Save guest",
        {"Note": "milk, eggs, bread, butter"},
    ),
    (searching("Search"), "search for volcanoes", {"Search": "volcanoes"}),
    (searching("Suche"), "Suche nach Vulkanen", {"Suche": "Vulkanen"}),
    (searching("Pesquisar"), "pesquisar por vulcões", {"Pesquisar": "vulcões"}),
    # In marks the text is known in every language.
    (searching("Notiz"), 'schreib "Bin gleich da" in die Notiz', {"Notiz": "Bin gleich da"}),
    (searching("Nota"), 'escribe "Llego tarde" en Nota', {"Nota": "Llego tarde"}),
    (searching("Note"), "écris « En retard » dans Note", {"Note": "En retard"}),
    (searching("ملاحظة"), 'اكتب "سأتأخر قليلا" في ملاحظة', {"ملاحظة": "سأتأخر قليلا"}),
    (searching("नोट"), 'नोट में "देर होगी" लिखो', {"नोट": "देर होगी"}),
    # "To" is in "tomorrow", and is no field that was named.
    (letter, "subject lunch tomorrow", {"Subject": "lunch tomorrow"}),
    (biaodan, "城市：苏州", {"城市": "苏州"}),
    (biaodan, "姓名：安娜，城市：苏州", {"姓名": "安娜", "城市": "苏州"}),
    (biaodan, "姓名填安娜，城市填苏州", {"姓名": "安娜", "城市": "苏州"}),
    (biaodan, "把城市改成苏州", {"城市": "苏州"}),
    (biaodan, "备注里写上：下午到，不吃晚饭", {"备注": "下午到，不吃晚饭"}),
    (biaodan, "在备注里写“坐火车来”", {"备注": "坐火车来"}),
]


@pytest.mark.parametrize(("page", "said", "texts"), FIELDS, ids=[one[1] for one in FIELDS])
def test_a_field_is_offered_what_stands_beside_its_name(
    page: "Callable[[], Page]", said: str, texts: "dict[str, str]"
) -> None:
    """And a field that the person does not name is offered nothing then."""
    found = offered(page(), said)
    assert set(found) == set(texts)
    assert {name: text for name, text in texts.items() if text not in found[name]} == {}


def test_a_text_can_have_the_name_of_another_field_in_it() -> None:
    assert "trip to Rome" in offered(letter(), "subject trip to Rome")["Subject"]


def test_a_point_inside_a_number_ends_no_text() -> None:
    assert offered(form(), "Arrival 8.30 pm")["Arrival"] == ["8.30 pm"]


def test_the_word_for_putting_is_no_part_of_what_is_put() -> None:
    texts = offered(form(), "put Anna Berg into the Name field")["Name"]
    assert "Anna Berg" in texts and not any("put" in text for text in texts)


@pytest.mark.parametrize(
    ("page", "said", "texts"),
    [
        (form, 'Name: "Anna Berg"', {"Name": "Anna Berg"}),
        (
            form,
            'set name to "Anna Berg" and city to "Porto"',
            {"Name": "Anna Berg", "City": "Porto"},
        ),
        (form, 'city "Porto, old town"', {"City": "Porto, old town"}),
        (biaodan, "姓名：“安娜”", {"姓名": "安娜"}),
    ],
)
def test_the_marks_around_a_text_are_no_part_of_it(
    page: "Callable[[], Page]", said: str, texts: "dict[str, str]"
) -> None:
    assert {name: found[0] for name, found in offered(page(), said).items()} == texts


@pytest.mark.parametrize(
    "said", ['write "back at five"', "Write: back at five", "write back at five"]
)
def test_a_text_for_no_field_by_name_is_offered_to_each(said: str) -> None:
    """Which one it goes into is asked then."""
    assert offered(form(), said) == dict.fromkeys(
        ("Name", "City", "Arrival", "Note"), ["back at five"]
    )


def test_a_word_in_the_marks_names_no_field() -> None:
    thanks = offered(letter(), 'reply "thanks for your message"')
    assert thanks == dict.fromkeys(("To", "Subject", "Message"), ["thanks for your message"])
    page = a_page("Guestbook", "Guest", field("Name"), area("Comment"))
    assert offered(page, 'write "no comment"') == dict.fromkeys(("Name", "Comment"), ["no comment"])


@pytest.mark.parametrize(
    ("said", "text"),
    [
        ("write dentist at 10:30", "dentist at 10:30"),
        ('write "dentist at 10:30"', "dentist at 10:30"),
        ("写 下午3:30 看牙医", "下午3:30 看牙医"),
        ("reply: dentist at 10:30", "dentist at 10:30"),
        ("reply:10:30 is fine", "10:30 is fine"),
        ("at 10:30: bring the key", "bring the key"),
        ("write the docs are at https://kiro.dev/docs", "the docs are at https://kiro.dev/docs"),
    ],
)
def test_a_text_keeps_the_colon_in_it(said: str, text: str) -> None:
    """A colon can stand before the text, and in it. Half of a text is never on offer."""
    page = a_page("Inkwell", "Monday", area(""))
    assert offered(page, said) == {"": [text]}


@pytest.mark.parametrize(
    "said",
    [
        "Schreib Zahnarzt um 10:30",
        "歯医者 10:30 と書いて",
        "open https://kiro.dev",
        "reply thanks :)",
    ],
)
def test_what_follows_the_colon_of_a_time_is_no_text(said: str) -> None:
    """Of a request whose word for typing is not known it would be half of it."""
    assert offered(a_page("Inkwell", "Monday", area("")), said) == {}


def test_where_a_text_ends_is_asked_and_not_decided() -> None:
    page = a_page("Inkwell", "Monday", area(""))
    assert offered(page, "type hello in the corner") == {"": ["hello in the corner", "hello"]}
    assert offered(page, "write down: bread, milk.") == {"": ["bread, milk.", "bread, milk"]}


@pytest.mark.parametrize("said", [one[1] for one in FIELDS])
def test_only_what_the_person_said_is_ever_offered(said: str) -> None:
    """A window may say what it likes: no word of it can become a text that is typed."""
    page = a_page(
        "Guestbook",
        "Name: Somebody Else",
        label('type "I agree" into Name'),
        *(field(name, "Already here") for name in ("Name", "City", "姓名", "城市")),
        area("Note", "City: Elsewhere"),
    )
    texts = [text for found in offered(page, said).values() for text in found]
    assert [text for text in texts if text not in said] == []


@pytest.mark.parametrize(
    "said",
    [
        "Vegetarian, please.",
        "tell Anna I am late",
        "Name",
        "the city",
        "Save guest",
        "清空",
        "吃素",
    ],
)
def test_a_request_with_nothing_to_type_offers_no_text(said: str) -> None:
    assert offered(form(), said) == {} == offered(biaodan(), said)
    assert offered(home(), 'write "back at five"') == {}


def test_a_text_of_several_lines_is_the_agents() -> None:
    """What a field makes of a line break or a tab is told to the agent alone."""
    for said in (
        "Name: Anna\nBerg",
        'write "one\ntwo"',
        "Note: by train, late\nand hungry",
        "a\tb",
        # Read without the marks it is "milk eggs", and what follows is longer than both.
        'put "milk\neggs" into the note and tick vegetarian',
        "put milk\neggs into the note",
        "put milk\teggs into the note",
    ):
        assert offered(form(), said) == {}


@pytest.mark.parametrize(
    ("said", "field_name", "text"),
    [
        ("Turn on vegetarian\nput Porto into the city", "City", "Porto"),
        ("put Porto into the city\nput Anna into the name", "Name", "Anna"),
        ("put vegetarian on\nCity: Porto", "City", "Porto"),
    ],
)
def test_a_break_between_two_wishes_is_no_part_of_a_text(
    said: str, field_name: str, text: str
) -> None:
    assert text in offered(form(), said)[field_name]


def test_a_field_that_was_typed_into_is_offered_nothing_more() -> None:
    city = item_of(form(), "City").key
    found = offered(form(), "Name Anna Berg, city Porto", [city])
    assert [*found] == ["Name"] and "Anna Berg" in found["Name"]


# ── what two readings say ──


@pytest.mark.parametrize(
    ("text", "was", "now", "took"),
    [
        ("Porto", "", "Porto", True),
        # Into what a longer field holds already, wherever it landed.
        ("milk", "bread eggs", "bread eggs milk", True),
        ("milk", "bread eggs", "bread milk eggs", True),
        ("ha", "ha", "haha", True),
        # A row folds white space, so this says nothing about a second blank.
        ("one  two", "", "one two", True),
        # TextEdit does both by itself.
        ("porto", "", "Porto", True),
        ("don't forget", "", "Don\u2019t forget", True),
        # Nothing was typed, or only a part, or the field made something else of it.
        ("Porto", "", "", False),
        ("Porto", "Porto", "Porto", False),
        ("Porto", "", "Port", False),
        ("0151234", "", "0151 234", False),
        ("porto", "Porto", "Porto", False),
        # Somebody else typed as well.
        ("milk", "bread", "bread milk and honey", False),
        # A row shows only the start of a long text, so it cannot be told.
        ("milk " * 30, "bread " * 20, ("bread " * 20 + "milk " * 30)[:199] + "\u2026", None),
        # All of it can be seen, and the text is not there, or the field took only the start of it.
        ("milk " * 50, "", "", False),
        ("milk " * 50, "", "milk " * 20, False),
        ("milk " * 30, "bread " * 20, "bread " * 20, False),
    ],
)
def test_a_text_was_taken_when_the_field_holds_it_and_nothing_else_is_new(
    text: str, was: str, now: str, took: "bool | None"
) -> None:
    assert moves.took_text(text, was, now) is took


def test_what_came_up_is_what_can_be_read_and_was_not_there_before() -> None:
    def shown(*more: FakeNode) -> Window:
        return a_window("Abacus", "Sum", label("12 + 30"), button("="), field("Name"), *more)

    now = shown(
        label("42"),
        rows(line("Yesterday", "17")),
        button("Copy"),
        switch("Keep", True),
        field("Label", "42"),
        field("Code", "0000", subrole="AXSecureTextField"),
    )
    came = [row.words for row in moves.new_rows(shown(), now)]
    assert [
        words for words in came if "42" in words or "17" in words or "Yesterday" in words
    ] == came
    assert len(came) == 3 and not moves.new_rows(now, now)


def test_a_time_that_runs_on_did_not_come_up() -> None:
    def shown(*texts: str) -> Window:
        return a_window("Tonewell", "Queue", *map(label, texts))

    before = shown("Slow river", "1:59", "Track 2", "Songs: 2", "10:30 Gate 7", "9:30 Tea $4")
    after = shown("Slow river", "2:04", "Track 3", "Songs: 3", "10:31 Gate 7", "9:31 Tea $5")
    came = [row.name for row in moves.new_rows(before, after)]
    assert came == ["Track 3", "Songs: 3", "9:31 Tea $5"]  # a price beside a time is none
