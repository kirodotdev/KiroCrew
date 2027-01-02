"""What the planner of a quick desktop task makes of the decision model's answers.

Each test holds one rule in the words of the person: a sentence, the answers that are not the
quiet ones, and what is to be done then. Where a rule keeps something from being done, the same
sentence without that one answer is done in the same test, so that none passes for a reason of
its own.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Callable

import pytest
from desktop_agent_windows import PRESS as HAS_A_PRESS
from desktop_agent_windows import (
    Kept,
    Said,
    a_page,
    a_window,
    answers,
    area,
    bar,
    box,
    button,
    calculator,
    choice,
    field,
    first,
    form,
    group,
    held_by,
    home,
    item_of,
    jia,
    kept_answers,
    kept_plan,
    label,
    line,
    link,
    mail,
    menu,
    off,
    on,
    other,
    planned,
    player,
    press,
    risk,
    room_in,
    rooms,
    rows,
    settings,
    switch,
    tab,
    told,
    types,
    way,
)

from kiro_crew.computer_use.desktop_agent import plan as planner
from kiro_crew.computer_use.desktop_agent.page import SWITCH, Page, page_of
from kiro_crew.computer_use.desktop_agent.plan import OPEN, PRESS, TYPE, Plan, Step
from kiro_crew.computer_use.structured import Row
from kiro_crew.testing.fake_computer_use import FakeNode

Steps = "list[tuple[Any, ...]]"


def nothing(plan: Plan, why: str) -> None:
    """Nothing is done and nothing is said to be done: the request is the agent's."""
    assert (told(plan.steps), plan.ends, plan.left) == ([], False, None)
    assert plan.why == why


def notes() -> Page:
    """A new note with a page for the next one and a way to the old ones."""
    return a_page(
        "Inkwell",
        "Today",
        bar(button("New page"), button("Share"), switch("Bold", False), button("Underline")),
        held_by("AXTabGroup", tab("Today", True), tab("Last year")),
        area("Body"),
    )


def days() -> Page:
    """More boxes than have a question of their own."""
    return a_page("Ledgerly", "Days", *(box(f"Day {one}", False) for one in range(40)))


def album() -> Page:
    """More buttons and more lines than have a question of their own, and a link."""
    keys = bar(*(button(f"Key {one}") for one in range(40)))
    lines = rows(*(line(f"Page {one}") for one in range(20)))
    return a_page("Ledgerly", "Album", keys, link("Terms"), lines)


def letters(chosen: str, sender: str = "招商银行") -> Page:
    """A mailbox in Chinese with one line selected."""
    each = (
        (sender, "本月账单一份"),
        ("安娜", "这个周末一起吃饭吗"),
        ("物业", "周三停水的通知"),
    )
    return a_page(
        "松间邮件",
        "收件箱",
        bar(button("归档"), button("标为未读")),
        rows(*(line(name, text, chosen=name == chosen) for name, text in each)),
    )


def files() -> Page:
    """A list with one line selected, and what can be done with it."""
    return a_page(
        "Shelfmark",
        "Recordings",
        bar(button("Duplicate"), button("Select"), button("Select all")),
        rows(
            line("Choir rehearsal", chosen=True),
            line("Piano lesson"),
            line("Waves at night"),
        ),
    )


def two_lamps() -> Page:
    return a_page("Larkhouse", "Hall", switch("Lamp", True), switch("Lamp", True))


def shop() -> Page:
    """An order with links, two of which only lead somewhere."""
    return a_page(
        "Ledgerly",
        "Order 12",
        group(link("Returns"), link("Help"), link("Cancel my order")),
        button("Ready", value="Send to the shop"),
    )


# ── what the words alone say ──


@pytest.mark.parametrize(
    ("request_text", "said", "why"),
    [
        ("Turn on the hall light.", {}, ""),
        ("Is the hall light on?", {"asks": 0.9}, "asks"),
        ("Turn on the hall light when Anna comes.", {"later": 0.8}, "later"),
        ("Write Anna something nice.", {"new_text": 0.9}, "new_text"),
        # Half a sentence is the agent's sooner than the others: its end can change all of it.
        ("Turn on the hall light and", {"broken": 0.35}, "broken"),
        ("Bold on", {"broken": 0.25}, ""),
        ("The hall light was on all night.", {"tells": 0.1}, "not_tells"),
    ],
)
def test_what_kind_of_request_it_is_can_make_it_the_agents(
    request_text: str, said: "dict[str, Any]", why: str
) -> None:
    assert planner.against(answers(home(), request_text, **said)) == why


def test_words_that_are_only_to_be_written_switch_nothing() -> None:
    request = "Write down: turn on the hall light."
    nothing(planned(home(), request, on("Hall light"), writes=0.4), "words")
    assert told(planned(home(), request, on("Hall light")).steps) == [("on", "Hall light")]


@pytest.mark.parametrize(
    "after",
    [
        # A message that came up after the step before.
        {"came": [Row(index=40, role="statictext", words='statictext "The hub does not answer"')]},
        # A page was opened, and an error can stand where it should be.
        {"turned": True},
    ],
)
def test_nothing_is_done_while_something_stands_in_the_way(after: "dict[str, Any]") -> None:
    acts, request = on("Hall light"), "Hall light and reading lamp on."
    nothing(planned(home(), request, acts, begun=True, **after, in_way=0.8), "in_way")
    assert planned(home(), request, acts, begun=True, **after, in_way=0.2).steps


# ── one control ──


@pytest.mark.parametrize(
    ("page", "request_text", "answer", "step", "ends"),
    [
        (home, "Turn on the hall light.", on("Hall light"), ("on", "Hall light"), True),
        (home, "No more wind please.", off("Desk fan"), ("off", "Desk fan"), True),
        (form, "She comes for lunch.", on("Lunch"), ("on", "Lunch"), True),
        # What a press did, and what a page or a link leads to, has to be looked at.
        (player, "I do not like this song.", press("Next"), ("press", "Next"), False),
        (home, "Where are the radiators?", way("Heating"), ("open", "Heating"), False),
        (shop, "How do I send it back?", way("Returns"), ("open", "Returns"), False),
        (shop, "I am lost.", press("Help"), ("open", "Help"), False),
        (jia, "太暗了", on("走廊灯"), ("on", "走廊灯"), True),
        # One of two with the same name, and a line that a run can only select.
        (rooms, "I want to read in bed.", on("Lamp/Bedroom"), ("on", "Lamp Bedroom"), True),
        (mail, "Show me what Ines wrote.", way("Ines Tarn"), ("open", "Ines Tarn"), False),
    ],
)
def test_a_sure_answer_is_done_though_the_words_do_not_name_the_control(
    page: "Callable[[], Page]", request_text: str, answer: Said, step: "tuple[str, str]", ends: bool
) -> None:
    plan = planned(page(), request_text, answer)
    assert (told(plan.steps), plan.ends) == ([step], ends)
    nothing(planned(page(), request_text, answer._replace(p=0.75)), "unsure")


def test_two_controls_that_fit_the_same_words_are_left_to_the_agent() -> None:
    unclear: "dict[str, Any]" = {"one": 0.1, "two": 0.9}
    nothing(planned(home(), "Turn on the light.", on("Hall light"), **unclear), "two_fit")
    assert told(planned(home(), "Turn on the light.", on("Hall light")).steps)
    # The person says the whole name of it, and nothing else in the window has that name.
    named = planned(home(), "Turn on the hall light.", on("Hall light"), **unclear)
    assert told(named.steps) == [("on", "Hall light")]
    page = a_page("Larkhouse", "Cellar", switch("Heating", False), tab("Heating"))
    nothing(planned(page, "Turn on the heating.", on("Heating"), **unclear), "two_fit")
    # What stands beside it as a text is no second one.
    page = a_page("Larkhouse", "Cellar", group(label("Heating"), switch("Heating", False)))
    assert told(planned(page, "Turn on the heating.", on("Heating"), **unclear).steps)


def test_what_a_run_cannot_do_by_itself_is_the_agents() -> None:
    # A menu opens with a press that only comes back once it is closed again.
    nothing(planned(home(), "Make it cosy for the evening.", way("Scenes")), "cannot")
    # What a button without a name does, the reading cannot say.
    page = a_page("Tonewell", "Radio", group(label("Volume"), button("")))
    nothing(planned(page, "Louder.", press("Volume")), "cannot")


def test_a_button_is_not_pressed_when_nothing_has_to_be_pressed_first() -> None:
    """The two answers speak against each other."""
    nothing(planned(player(), "Next song.", press("Next"), first("")), "unsure")
    unclear = planned(player(), "Next song.", press("Next"), first("", 0.4))
    assert told(unclear.steps) == [("press", "Next")]
    # A page that leads to the rest is none of what the answer is about.
    plan = planned(home(), "Where are the radiators?", way("Heating"), first(""))
    assert told(plan.steps) == [("open", "Heating")]


def test_a_control_that_had_no_question_of_its_own_is_asked_about_and_not_pressed() -> None:
    page = a_page("Ledgerly", "Keys", bar(*(button(f"Key {one}") for one in range(40))))
    last = item_of(page, "Key 39").key
    plan = planned(page, "Press the last one.", other("Key 39"))
    nothing(plan, "unsure")
    assert plan.wanted == (last,)
    # Nor is another one pressed while this one may be meant.
    plan = planned(page, "Press it.", press("Key 1"), other("Key 39"), first("Key 1", 0.7))
    nothing(plan, "unsure")
    assert plan.wanted == (last,)
    assert planned(page, "Press the first one.", press("Key 1")).wanted == ()


@pytest.mark.parametrize(
    ("name", "acts"),
    [
        ("Terms", (way("Terms"),)),
        # Only one of the two is clear: what leads there, or what comes first.
        ("Page 17", (way("Page 17"), first("Page 17", 0.7))),
        ("Page 17", (way("Page 17", 0.7), first("Page 17"))),
    ],
)
def test_an_entry_is_opened_only_after_it_was_asked_what_a_press_of_it_does(
    name: str, acts: "tuple[Said, ...]"
) -> None:
    page, request = album(), "Where is the small print?"
    entry = item_of(page, name).key
    plan = planned(page, request, *acts)
    nothing(plan, "unsure")
    assert plan.wanted == (entry,)
    plan = planned(page, request, *acts, wanted=[entry])
    assert told(plan.steps) == [("open", name)]


def test_a_control_and_an_entry_that_may_be_meant_are_asked_about_together() -> None:
    """The run asks only once more. An entry that is left out then would be the agent's."""
    page = album()
    plan = planned(page, "The last of the pages.", other("Key 39", 0.4), way("Page 19"))
    nothing(plan, "unsure")
    assert set(plan.wanted) == {item_of(page, name).key for name in ("Key 39", "Page 19")}


def test_an_entry_that_only_the_agent_can_open_is_not_asked_about() -> None:
    """No answer could have the run open a menu, and the person would wait for it."""
    plan = planned(home(), "Make it cosy.", way("Scenes", 0.7), first("Scenes"))
    assert (plan.steps, plan.wanted) == ((), ())


# ── several controls ──


def test_all_that_is_sure_is_done_in_one_go() -> None:
    plan = planned(
        home(),
        "Hall light and reading lamp on, fan off.",
        on("Hall light"),
        on("Reading lamp"),
        off("Desk fan"),
    )
    assert told(plan.steps) == [("on", "Hall light"), ("on", "Reading lamp"), ("off", "Desk fan")]
    assert plan.ends


def test_a_second_control_that_is_not_sure_is_not_forgotten() -> None:
    """The first is done, and the run asks again in place of saying that it is done."""
    request = "Turn on the hall light and the other one."
    plan = planned(home(), request, on("Hall light"), on("Reading lamp", 0.7))
    assert (told(plan.steps), plan.ends) == ([("on", "Hall light")], False)
    plan = planned(home(), request, on("Hall light"), on("Reading lamp", 0.35))
    assert (told(plan.steps), plan.ends) == ([("on", "Hall light")], False)


def test_a_switch_that_goes_the_other_way_than_what_was_said_is_left_alone() -> None:
    plan = planned(home(), "Ceiling light off.", off("Ceiling light"), on("Hall light"))
    assert (told(plan.steps), plan.ends) == ([("off", "Ceiling light")], False)
    both = "Ceiling light off and hall light on."
    plan = planned(home(), both, off("Ceiling light"), on("Hall light"))
    assert (len(plan.steps), plan.ends) == (2, True)
    # A button goes no way at all, so it may have other words than the person's.
    acts = (press("Next"), off("Repeat"), first("Next", 0.7))
    plan = planned(player(), "Skip this, and repeat off.", *acts)
    assert told(plan.steps) == [("press", "Next")]


# ── what would be done to something else than the person means ──


def test_a_button_does_nothing_to_a_line_that_is_not_selected() -> None:
    """It works on what is selected, and that is another one than the person names."""
    nothing(planned(files(), "Duplicate the piano lesson.", press("Duplicate")), "select")
    both = "Duplicate the choir rehearsal and the piano lesson."
    nothing(planned(files(), both, press("Duplicate")), "select")  # one of them is selected
    none = a_page("Shelfmark", "Recordings", bar(button("Duplicate")), rows(line("Piano lesson")))
    nothing(planned(none, "Duplicate the piano lesson.", press("Duplicate")), "select")
    plan = planned(files(), "Duplicate the choir rehearsal.", press("Duplicate"))
    assert told(plan.steps) == [("press", "Duplicate")]


def test_a_button_is_not_pressed_while_another_line_of_that_list_is_selected_too() -> None:
    """It works on both of them. A line that is open in the side bar is none of these."""

    def page(both: bool) -> Page:
        side = rows(line("All recordings", chosen=True), line("Old ones"))
        lines = rows(line("Choir rehearsal", chosen=True), line("Piano lesson", chosen=both))
        return a_page("Shelfmark", "Recordings", bar(button("Duplicate")), side, lines)

    request, duplicate = "Duplicate the choir rehearsal.", press("Duplicate")
    nothing(planned(page(both=True), request, duplicate), "select")
    plan = planned(page(both=False), request, duplicate)
    assert told(plan.steps) == [("press", "Duplicate")]


def test_the_lines_of_one_list_are_those_of_all_its_sections() -> None:
    """Two lists that stand side by side stay two."""
    first, second = (line(name, chosen=True) for name in ("Choir rehearsal", "Piano lesson"))
    request, duplicate = "Duplicate the choir rehearsal.", press("Duplicate")
    for lines, done in (
        (held_by("AXTable", group(first), group(second)), False),
        (held_by("AXList", held_by("AXList", first), held_by("AXList", second)), False),
        (group(rows(first), rows(second)), True),
    ):
        page = a_page("Shelfmark", "Recordings", bar(button("Duplicate")), lines)
        plan = planned(page, request, duplicate)
        assert (told(plan.steps), plan.why) == (
            ([("press", "Duplicate")], "") if done else ([], "select")
        )


@pytest.mark.parametrize(
    ("controls", "request_text", "name"),
    [
        # A small word is in the name of a line by chance.
        ((button("Duplicate"),), "Duplicate it for Ida.", "Duplicate"),
        # The word is that of another button.
        ((button("Louder"), button("Skip song")), "This song louder.", "Louder"),
        # A tab is no line.
        ((button("Warmer"), tab("Heating")), "Make the heating warmer.", "Warmer"),
        # "I" is not enough to mean a line that begins with it.
        ((button("Louder"), tab("Now")), "I want it louder now.", "Louder"),
    ],
)
def test_a_word_that_is_in_the_name_of_a_line_need_not_mean_the_line(
    controls: "tuple[FakeNode, ...]", request_text: str, name: str
) -> None:
    lines = rows(line("Paper boats", chosen=True), line("A song for it all"), line("I love you"))
    plan = planned(a_page("Tonewell", "Queue", bar(*controls), lines), request_text, press(name))
    assert told(plan.steps) == [("press", name)]


def test_a_line_with_a_short_name_is_meant_by_all_of_it() -> None:
    """Also where it is written small, and without the ending of a file. A word of a button says
    nothing of a line."""
    names = ("cat.txt", "old ox", "new")
    lines = rows(line("dog", chosen=True), *map(line, names))
    page = a_page("Shelfmark", "Drawings", bar(button("Duplicate"), button("New folder")), lines)
    for request in ("Duplicate cat", "duplicate the old ox", "Duplicate cat.txt and dog"):
        nothing(planned(page, request, press("Duplicate")), "select")
    for request, name in (("Duplicate dog", "Duplicate"), ("Make a new folder", "New folder")):
        assert told(planned(page, request, press(name)).steps) == [("press", name)]


@pytest.mark.parametrize("name", ["Tom", "CV", "One two"])
def test_a_line_with_a_short_name_is_meant_by_the_word_it_begins_with(name: str) -> None:
    page = a_page(
        "Larkchat", "People", bar(button("Mute")), rows(line("Ida", chosen=True), line(name))
    )
    nothing(planned(page, f"Mute {name.split()[0]}.", press("Mute")), "select")
    assert told(planned(page, "Mute Ida.", press("Mute")).steps) == [("press", "Mute")]


def test_a_folder_that_is_called_like_the_app_is_not_meant_by_the_apps_name() -> None:
    lines = rows(line("All jottings", chosen=True), line("Jottings"), line("Recipes"))
    page = a_page("Jottings", "All jottings", bar(button("New note")), lines)
    plan = planned(page, "Make a new note in Jottings.", press("New note"))
    assert told(plan.steps) == [("press", "New note")]
    nothing(planned(page, "Make a new note in Recipes.", press("New note")), "select")
    lines = rows(line("全部", chosen=True), line("随记"))
    page = a_page("随记", "全部", bar(button("新建")), lines)
    assert told(planned(page, "在随记里新建一个", press("新建")).steps) == [("press", "新建")]


def test_a_line_in_chinese_is_meant_by_two_signs_of_it() -> None:
    """One sign that both have says nothing: it is in most sentences."""
    archive = press("归档")
    for request in ("把这封归档一下", "这个归档", "归档这封信，谢谢"):
        assert told(planned(letters("安娜"), request, archive).steps) == [("press", "归档")]
    nothing(planned(letters("安娜"), "把招商银行那封归档", archive), "select")
    assert planned(letters("招商银行"), "把招商银行那封归档", archive).steps
    # A name can be one sign, or hiragana alone.
    for name in ("林", "さくら"):
        nothing(planned(letters("安娜", name), f"把{name}那封归档", archive), "select")


def test_a_switch_is_turned_whatever_line_is_selected() -> None:
    """Only a button such as "Duplicate" works on a line."""
    lines = rows(line("General", chosen=True), line("Display"), line("Sound"))
    page = a_page("Quillpad", "Settings", lines, group(switch("Dark mode", False)))
    plan = planned(page, "Make the display dark.", on("Dark mode"))
    assert told(plan.steps) == [("on", "Dark mode")]


def test_a_part_of_what_is_written_is_changed_only_by_the_agent() -> None:
    """It has to be selected first: a button works on what is selected."""
    request, bold = "Make the word Thursday bold.", on("Bold")
    page = a_page(
        "Inkwell", "Today", bar(switch("Bold", False)), area("Body", "Choir on Thursday.")
    )
    nothing(planned(page, request, bold, part=0.9), "select")
    assert told(planned(page, "Bold on.", bold, part=0.1).steps) == [("on", "Bold")]
    # Where nothing is written yet, the words hardly mean a part of it. Nor is a search a text.
    empty = a_page("Inkwell", "Today", switch("Bold", False), field("Find", "choir"), area("Body"))
    assert told(planned(empty, request, bold, part=0.85).steps) == [("on", "Bold")]
    # A page that draws its text itself shows none of it, so a sure answer counts there too.
    nothing(planned(empty, request, bold, part=0.9), "select")


def test_a_button_in_a_line_does_not_hide_that_the_line_is_meant() -> None:
    lines = [line(one, button("Play"), chosen=at == 0) for at, one in enumerate(("Choir", "Piano"))]
    page = a_page("Shelfmark", "Recordings", bar(button("Duplicate")), rows(*lines))
    nothing(planned(page, "Duplicate the piano.", press("Duplicate")), "select")
    plan = planned(page, "Play the piano.", press("Play/Piano"))
    assert told(plan.steps) == [("press", "Play Piano")]


def test_a_line_that_a_press_selects_is_selected_first() -> None:
    page = a_page(
        "Shelfmark",
        "Recordings",
        bar(button("Duplicate")),
        rows(line("Choir rehearsal", chosen=True), line(name="Piano lesson", actions=HAS_A_PRESS)),
    )
    acts = (press("Duplicate"), way("Piano lesson"))
    plan = planned(page, "Duplicate the piano lesson.", *acts, first("Piano lesson"))
    assert told(plan.steps) == [("open", "Piano lesson")]


# ── how often ──


@pytest.mark.parametrize(
    ("request_text", "answer", "times"),
    [
        ("Press next three times.", press("Next", 3), 3),
        ("Next, next, two songs on.", press("Next", 2), 2),
        ("三首之后的那首", press("Next", 3), 3),
        ("Nur zweimal weiter.", press("Next", 2), 2),
        ("Skip this one.", press("Next"), 1),
        # No number that code knows is in the words, so the answer has to be sure of it.
        ("Next, next and next.", press("Next", 3), 3),
        ("İki kez ileri.", press("Next", 2), 2),
        ("Skip a few songs.", press("Next", 3, counted=0.8), None),
        # How often is the model's own idea, or it cannot be told.
        ("Press next three times.", press("Next", 2), None),
        ("Press next three times.", press("Next", 1), None),
        ("Press next twelve times, 12.", press("Next", 1), None),
        ("Skip to the end.", press("Next", "more"), None),
        ("Press next 12 times.", press("Next", "more"), None),
        # Of two numbers the one that is surely for this button.
        ("Two songs on, then three back.", press("Next", 2, counted=0.9), 2),
        ("Two songs on, then three back.", press("Next", 2, counted=0.55), None),
    ],
)
def test_a_button_is_pressed_as_often_as_the_person_said(
    request_text: str, answer: Said, times: "int | None"
) -> None:
    plan = planned(player(), request_text, answer)
    if times is None:
        nothing(plan, "unsure")
    else:
        assert [(step.how, step.item.name, step.times) for step in plan.steps] == [
            ("press", "Next", times)
        ]


def test_a_number_belongs_to_one_press_and_the_other_is_made_once() -> None:
    request = "Three songs on, then pause."
    acts = (press("Next", 3), press("Pause"))
    assert told(planned(player(), request, *acts).steps) == [("press", "Next", 3)]
    # In the next look the three presses are done, and the number is theirs.
    rest = planned(player(), request, press("Pause"), begun=True, taken=["3"])
    assert told(rest.steps) == [("press", "Pause")]
    nothing(planned(player(), request, press("Pause"), begun=True), "unsure")


def test_a_figure_in_the_name_of_a_control_is_no_number_of_presses() -> None:
    for name in ("Blind 2 up", "Blind 02 up"):
        page = a_page("Larkhouse", "Blinds", button(name), button("Blind 3 up"))
        assert told(planned(page, "Blind 2 up", press(name)).steps) == [("press", name)]


@pytest.mark.parametrize(
    ("language", "request_text", "answer", "times"),
    [
        # "Due" is two in Italian, "dos" in Spanish and "four" in English.
        ("en", "Show me what is due today.", press("Today"), 1),
        ("it", "Premi Louder due volte.", press("Louder", 2), 2),
        ("pt", "Mostra o resumo dos pedidos.", press("Summary"), 1),
        ("es", "Pulsa Louder dos veces.", press("Louder", 2), 2),
        ("fr", "Préchauffe le four.", press("Oven"), 1),
        ("en", "Louder by four.", press("Louder", 4), 4),
    ],
)
def test_a_word_is_a_number_only_in_the_language_where_it_is_one(
    language: str, request_text: str, answer: Said, times: int
) -> None:
    page = a_page("Ledgerly", "Week", *map(button, ("Today", "Louder", "Summary", "Oven")))
    plan = planned(page, request_text, answer, language=(language, 0.97))
    assert [(step.item.name, step.times) for step in plan.steps] == [(answer.name, times)]


def test_a_number_in_what_is_typed_is_no_number_of_presses() -> None:
    """Nor is it one in the next look, where the text stands in its field."""
    page = a_page("Inkwell", "Shopping", field("Item"), button("Add to list"))
    request, add = 'Item "2 eggs", then add to list.', press("Add to list")
    plan = planned(page, request, types("Item", "2 eggs"), add)
    assert told(plan.steps) == [("type", "Item", "2 eggs")]
    plan = planned(page, request, add, used=["Item"], taken=["2"])
    assert told(plan.steps) == [("press", "Add to list")]


def test_the_keys_of_a_calculator_are_pressed_one_at_a_time_whatever_number_it_is() -> None:
    """Each digit is another place of a number, so how often a key is needed says nothing."""
    plan = planned(calculator(), "What is 77 plus 1?", press("7", 2), press("+"), press("1"))
    assert told(plan.steps) == [("press", "7")]
    # But none that is not needed at all.
    nothing(planned(calculator(), "What is 1 plus 1?", press("1", 2), first("7")), "unsure")
    doubt = (press("7", 2, p=0.85), first("7"))
    nothing(planned(calculator(), "What is 77 plus 1?", *doubt), "unsure")
    page = a_page("Ledgerly", "Keys", button("7"), button("+"), button("1"))
    nothing(planned(page, "What is 77 plus 1?", press("7", 2), press("+"), press("1")), "unsure")
    # Nor where the sum has no other number, or one that another key takes.
    for request, twice in (("2 plus 2", "2"), ("eleven plus ten", "1")):
        plan = planned(calculator(), request, press(twice, 2, counted=0.99), press("+"))
        assert told(plan.steps) == [("press", twice)]


# ── what is hard to take back ──


@pytest.mark.parametrize(
    ("page", "request_text", "answer"),
    [
        (form, "Start over.", press("Clear form")),
        (shop, "I am lost.", press("Help")),
        (home, "So, good night.", on("Night mode")),
        (settings, "Nobody can get in any more, turn it off.", off("Firewall")),
        (home, "Where are the radiators?", way("Heating")),
    ],
)
def test_what_may_do_harm_is_not_done(
    page: "Callable[[], Page]", request_text: str, answer: Said
) -> None:
    nothing(planned(page(), request_text, answer, risk(answer.name, 0.2)), "risk")
    assert planned(page(), request_text, answer, risk(answer.name, 0.1)).steps


@pytest.mark.parametrize(
    ("page", "request_text", "answer"),
    [
        (form, "Send the invitation.", press("Send invitation")),
        (mail, "Get rid of this letter.", press("Delete")),
        (mail, "Next one.", press("Next")),  # outside a player it can go on with something
        (shop, "I do not want it any more.", press("Cancel my order")),
        (shop, "That is it.", press("Ready")),  # what it says beside its name counts as well
        (settings, "Yes, take it.", press("OK")),
        (settings, "Log me in.", press("Sign in")),
        (mail, "Show me what I threw away.", way("Trash")),  # an entry goes by its name too
    ],
)
def test_what_code_calls_hard_to_undo_is_not_done_whatever_was_answered(
    page: "Callable[[], Page]", request_text: str, answer: Said
) -> None:
    nothing(planned(page(), request_text, answer, risk(answer.name, 0.01)), "risk")


def test_a_link_that_may_do_harm_is_no_way_to_something_else() -> None:
    request = "I do not want it any more."
    nothing(planned(shop(), request, way("Cancel my order"), risk("Cancel my order", 0.01)), "risk")
    nothing(planned(shop(), request, way("Returns"), risk("Returns", 0.3)), "risk")
    # A page about such things can be opened.
    plan = planned(settings(), "Who can see my boards?", way("Sharing"))
    assert told(plan.steps) == [("open", "Sharing")]


def test_what_comes_before_the_last_click_is_done_and_the_click_is_the_agents() -> None:
    request = "City: Porto, then send the invitation."
    porto, send = types("City", "Porto"), press("Send invitation")
    plan = planned(form(), request, porto, send)
    assert (told(plan.steps), plan.ends) == ([("type", "City", "Porto")], False)
    # After it nothing but the click is left, and it is named.
    plan = planned(form(), request, send, begun=True)
    assert (plan.steps, plan.left) == ((), item_of(form(), "Send invitation"))
    # Before anything was done the agent gets the request as it is.
    nothing(planned(form(), request, send), "risk")
    # So it does where the click is not sure, where there are two, or where more may be open.
    nothing(planned(form(), request, send._replace(p=0.7), begun=True), "unsure")
    two = (send, press("Save guest"), risk("Save guest", 0.5))
    nothing(planned(form(), request, *two, begun=True), "risk")
    nothing(planned(form(), request, send, on("Vegetarian", 0.3), begun=True), "risk")


def test_an_entry_that_may_be_hard_to_undo_is_the_agents_like_a_last_click() -> None:
    """A press of a line can send what it says."""
    page = a_page(
        "Larkchat",
        "Ines",
        switch("Mute", False),
        rows(*(line(name=one, actions=HAS_A_PRESS) for one in ("On my way", "See you soon"))),
    )
    request, answer = "Mute this, and tell her I am on my way.", way("On my way")
    sends = risk("On my way", 0.6)
    plan = planned(page, request, on("Mute"), answer, sends)
    assert (told(plan.steps), plan.ends) == ([("on", "Mute")], False)
    plan = planned(page, request, answer, sends, begun=True)
    assert (plan.steps, plan.left, plan.ends) == ((), item_of(page, "On my way"), False)


def test_a_last_click_that_is_sure_is_told_also_where_nobody_named_it() -> None:
    """The model finds that it looks done. The text stands there, and nobody has sent it."""
    send = press("Send invitation")
    plan = planned(form(), "City: Porto, and let Anna know.", send, begun=True, done=0.9)
    assert (plan.ends, plan.left) == (False, item_of(form(), "Send invitation"))


def test_a_run_does_not_call_it_done_while_the_last_click_is_open() -> None:
    plan = planned(form(), 'Invite "Anna".', types("Name", "Anna"), press("Send invitation"))
    assert (told(plan.steps), plan.ends) == ([("type", "Name", "Anna")], False)


def test_a_page_is_opened_before_the_click_in_it_that_is_hard_to_undo() -> None:
    """The same button here is for the page that is open now."""
    request = "Share the page of last year."
    acts = (press("Share"), way("Last year"))
    plan = planned(notes(), request, *acts, first("Last year"))
    assert (told(plan.steps), plan.left, plan.ends) == ([("open", "Last year")], None, False)
    nothing(planned(notes(), request, *acts, first("Last year", 0.7)), "risk")


def test_a_click_that_nobody_named_does_not_keep_a_finished_run_open() -> None:
    maybe = press("Send invitation", p=0.6)
    plan = planned(form(), "City: Porto", maybe, begun=True, done=0.9)
    assert (plan.steps, plan.left, plan.ends) == ((), None, True)
    nothing(planned(form(), "City: Porto", maybe, begun=True, done=0.5), "unsure")
    nothing(planned(form(), "City: Porto", maybe, done=0.9), "unsure")
    nothing(planned(form(), "City: Porto, and send it", maybe, begun=True, done=0.9), "unsure")


def test_a_text_is_typed_before_it_is_asked_again_about_a_button_that_may_send_it() -> None:
    request = "City: Porto, and that is it."
    plan = planned(form(), request, types("City", "Porto"), press("Send invitation", p=0.7))
    assert (told(plan.steps), plan.left, plan.ends) == ([("type", "City", "Porto")], None, False)


# ── texts ──


def test_each_text_goes_into_its_field_and_a_form_is_done_in_one_go() -> None:
    plan = planned(
        form(),
        "Name: Anna Berg, city: Porto, vegetarian.",
        types("Name", "Anna Berg"),
        types("City", "Porto"),
        on("Vegetarian"),
    )
    assert told(plan.steps) == [
        ("type", "Name", "Anna Berg"),
        ("type", "City", "Porto"),
        ("on", "Vegetarian"),
    ]
    assert plan.ends


def test_a_text_goes_never_into_two_fields() -> None:
    texts = {item_of(form(), name).key: ["Porto"] for name in ("City", "Arrival")}
    both = (types("City", "Porto"), types("Arrival", "Porto"))
    nothing(planned(form(), "Porto.", *both, texts=texts), "two_fit")
    assert told(planned(form(), "Porto.", both[0], texts=texts).steps)


def test_a_text_is_not_typed_behind_what_a_field_holds() -> None:
    page = a_page("Guestbook", "Guest", field("City", "Lisbon"), area("Note", "Comes by train."))
    nothing(planned(page, "City: Porto", types("City", "Porto")), "cannot")
    nothing(planned(page, "Note: with a dog", types("Note", "with a dog")), "cannot")


def test_a_text_that_is_not_sure_is_not_typed() -> None:
    request = "City: Porto"
    nothing(planned(form(), request, types("City", "Porto", 0.7)), "unsure")


@pytest.mark.parametrize(
    ("request_text", "text", "before"),
    [
        ('Make a new page and write "call the roofer".', "call the roofer", press("New page")),
        ('Open last year and write "done".', "done", way("Last year")),
    ],
)
def test_a_text_is_not_typed_while_the_page_that_it_is_for_may_still_have_to_be_opened(
    request_text: str, text: str, before: Said
) -> None:
    """Else it stands in the page that was open before, and the agent is told that it is done."""
    acts = (before, types("Body", text))
    plan = planned(notes(), request_text, *acts)
    assert ([step.item.name for step in plan.steps], plan.ends) == ([before.name], False)
    nothing(planned(notes(), request_text, *acts, first(before.name, 0.5)), "unsure")
    nothing(planned(notes(), request_text, *acts, first("Body", 0.85)), "unsure")


def test_a_text_is_not_typed_before_the_agent_has_opened_the_page_that_it_is_for() -> None:
    """A run leaves an entry that may be hard to undo, and with it what belongs behind it."""
    acts = (way("Last year"), risk("Last year", 0.3), types("Body", "done"))
    plan = planned(notes(), 'Open last year and write "done".', *acts)
    assert (plan.steps, plan.ends) == ((), False)


@pytest.mark.parametrize(
    ("said", "more"),
    [
        ([first("Last year", 0.5)], {}),
        ([first("Body", 0.85)], {}),
        ([first("", 0.9)], {}),
        ([first("Body")], {"back": 0.8}),
    ],
    ids=["the entry, in doubt", "the field, in doubt", "neither", "taken back"],
)
def test_a_doubt_about_what_comes_first_holds_for_an_entry_that_is_the_agents_too(
    said: "list[Said]", more: "dict[str, Any]"
) -> None:
    """The run does not open it, and must not write in the page before it instead."""
    acts = (way("Last year"), risk("Last year", 0.3), types("Body", "done"), *said)
    plan = planned(notes(), 'Open last year and write "done".', *acts, **more)
    assert (plan.steps, plan.ends) == ((), False)


def test_nothing_is_pressed_while_an_entry_that_is_the_agents_may_come_first() -> None:
    acts = (way("Piano lesson"), risk("Piano lesson", 0.3), press("Duplicate"))
    request = "Open the piano lesson and duplicate it."
    nothing(planned(files(), request, *acts, first("Piano lesson", 0.5)), "unsure")


def test_what_surely_comes_before_an_entry_that_is_the_agents_is_done() -> None:
    last = (way("Last year"), risk("Last year", 0.3))
    plan = planned(notes(), 'Write "done" and then open last year.', types("Body", "done"), *last)
    assert (told(plan.steps), plan.ends) == ([("type", "Body", "done")], False)
    plan = planned(notes(), "Bold on, then open last year.", on("Bold"), *last)
    assert (told(plan.steps), plan.ends) == ([("on", "Bold")], False)


@pytest.mark.parametrize(
    ("request_text", "text"),
    [
        ("Turn on bold and italic and write call the roofer.", "call the roofer"),
        ("Turn on bold and italic and write bold.", "bold"),
    ],
)
def test_a_text_is_written_after_what_the_person_names_before_it(
    request_text: str, text: str
) -> None:
    """No word says its field. Before the last of them it would not look as it was asked for."""
    page = a_page(
        "Inkwell", "Today", bar(switch("Bold", False), switch("Italic", False)), area("Body")
    )
    plan = planned(page, request_text, on("Bold"), on("Italic"), types("Body", text))
    assert [step.item.name for step in plan.steps] == ["Bold", "Italic", "Body"]


def test_a_text_is_typed_before_the_button_that_takes_it() -> None:
    request = 'Write "call the roofer" and then make a new page.'
    acts = (types("Body", "call the roofer"), press("New page"))
    plan = planned(notes(), request, *acts)
    assert (told(plan.steps), plan.ends) == ([("type", "Body", "call the roofer")], False)


def test_a_message_is_not_sent_by_typing_it() -> None:
    """Return sends it in many chats, or a button that comes with the first letter."""
    page = a_page("Larkchat", "Ines", group(label("See you at eight")), area("Message"))
    request, text = 'Reply "on my way".', types("Message", "on my way")
    assert planned(page, request, text).ends
    plan = planned(page, request, text, writes=0.9)
    assert (told(plan.steps), plan.ends) == ([("type", "Message", "on my way")], False)
    # What the window shows then has to say it more clearly than for a name in a form.
    assert planned(page, request, used=["Message"], done=0.6).ends
    nothing(planned(page, request, used=["Message"], done=0.6, writes=0.9), "unsure")
    assert planned(page, request, used=["Message"], done=0.75, writes=0.9).ends


@pytest.mark.parametrize(("fields", "ends"), [(20, True), (40, False)])
def test_a_field_that_there_was_no_room_to_ask_about_may_be_meant_too(
    fields: int, ends: bool
) -> None:
    page = a_page("Guestbook", "Seats", *(field(f"Seat {one}") for one in range(fields)))
    plan = planned(page, 'Write "Anna".', types("Seat 3", "Anna"))
    assert (told(plan.steps), plan.ends) == ([("type", "Seat 3", "Anna")], ends)


def test_a_field_that_may_be_left_empty_keeps_a_run_from_calling_it_done() -> None:
    """No comma tells that there are two wishes in it."""
    request = "Name Anna Berg city Porto"
    name = types("Name", "Anna Berg")
    for city in (types("City", "Porto", 0.84), types("City", "", 0.7)):
        plan = planned(form(), request, name, city)
        assert (told(plan.steps), plan.ends) == ([("type", "Name", "Anna Berg")], False)
    assert planned(form(), request, name, types("City", "Porto")).ends


# ── what leads to the rest ──


def test_a_page_is_opened_only_where_it_is_sure_that_it_leads_there() -> None:
    request = "Show me the bedroom."
    assert told(planned(home(), request, way("Bedroom")).steps) == [("open", "Bedroom")]
    # Nothing of what is asked for is in this window: that is why there is a way.
    plan = planned(home(), request, way("Bedroom"), first("Bedroom", 0.7), here=0.1)
    assert told(plan.steps) == [("open", "Bedroom")]
    # Another one may be meant, or this app has nothing of it.
    nothing(planned(home(), request, way("Bedroom", p=0.7), first("Bedroom", 0.7)), "unsure")
    nothing(planned(home(), request, way("Bedroom"), has=0.1), "unsure")


def test_what_is_here_is_done_before_the_way_to_the_rest_is_opened() -> None:
    """The rest is asked about in the page as it is then."""
    request = "Hall light on, then show me the bedroom."
    plan = planned(home(), request, on("Hall light"), way("Bedroom"))
    assert (told(plan.steps), plan.ends) == ([("on", "Hall light")], False)


def test_a_link_that_is_to_be_pressed_and_leads_to_the_rest_is_opened_once() -> None:
    plan = planned(shop(), "Help, please.", press("Help"), way("Help"), first("Help", 0.5))
    assert told(plan.steps) == [("open", "Help")]
    # The first press leads away, so nothing can need two.
    nothing(planned(shop(), "Help, help!", press("Help", 2)), "unsure")


def test_a_page_that_comes_first_is_opened_before_anything_is_switched() -> None:
    """The hall light here need not be the one that is meant there."""
    request = "In the bedroom turn on the hall light."
    acts = (on("Hall light"), way("Bedroom"))
    plan = planned(home(), request, *acts, first("Bedroom"))
    assert told(plan.steps) == [("open", "Bedroom")]
    nothing(planned(home(), request, *acts, first("Bedroom", 0.5)), "unsure")


# ── in which order ──


def test_of_two_buttons_only_the_first_is_pressed() -> None:
    """A press can change what the window shows, so the next one is asked about after it."""
    request = "Next song, then pause."
    acts = (press("Next"), press("Pause"))
    plan = planned(player(), request, *acts)
    assert (told(plan.steps), plan.ends) == ([("press", "Next")], False)
    plan = planned(player(), request, *acts, first("Pause"))
    assert told(plan.steps) == [("press", "Pause")]
    # Nobody can tell which comes first.
    nothing(planned(player(), request, *acts, first("Next", 0.5)), "unsure")


@pytest.mark.parametrize("name", ["Shuffle", "Lyrics"])
def test_what_comes_first_is_done_first_whatever_the_order_in_the_window(name: str) -> None:
    plan = planned(player(), "Shuffle, and lyrics.", on("Shuffle"), on("Lyrics"), first(name))
    assert [step.item.name for step in plan.steps][0] == name and len(plan.steps) == 2


@pytest.mark.parametrize(
    ("request_text", "comes_first", "names"),
    [
        ("Reading Lamp and Hall Light on.", "", ["Reading lamp", "Hall light"]),
        # "Light" is in both names, so it does not say which of the two is meant.
        (
            "The light at the ceiling off, the one in the hall on.",
            "",
            ["Ceiling light", "Hall light"],
        ),
        ("Ceiling off, then hall on, of the lights.", "", ["Ceiling light", "Hall light"]),
        # The model only says which one is the first.
        (
            "Hall light on, then reading lamp on, then ceiling light off.",
            "Hall light",
            ["Hall light", "Reading lamp", "Ceiling light"],
        ),
    ],
)
def test_several_controls_are_used_in_the_order_in_which_the_person_names_them(
    request_text: str, comes_first: str, names: "list[str]"
) -> None:
    """The window has them as hall light, ceiling light and reading lamp."""
    every = (on("Hall light"), off("Ceiling light"), on("Reading lamp"))
    acts = [one for one in every if one.name in names]
    plan = planned(home(), request_text, *acts, first(comes_first))
    assert [step.item.name for step in plan.steps] == names


def test_a_button_is_not_pressed_where_the_person_takes_something_back() -> None:
    """It may be the one that was taken back, and a press cannot be unmade like a switch."""
    request = "Next song, no, just pause."
    nothing(planned(player(), request, press("Next"), back=0.8), "unsure")
    assert told(planned(player(), "Next song.", press("Next"), back=0.2).steps)
    plan = planned(home(), "Fan, no, hall light on.", on("Hall light"), back=0.8)
    assert told(plan.steps) == [("on", "Hall light")]


def test_nothing_is_done_when_something_else_has_to_come_first() -> None:
    request = "Turn on the hall light."
    nothing(planned(home(), request, on("Hall light"), first("Back", 0.7)), "unsure")


@pytest.mark.parametrize("acts", [(on("Lyrics"),), (press("Next"), press("Pause"))])
def test_what_is_mostly_not_in_this_window_is_not_begun_here(acts: "tuple[Said, ...]") -> None:
    request = "Lyrics, next song, and pause."
    nothing(planned(player(), request, *acts, here=0.1), "unsure")
    assert planned(player(), request, *acts).steps


# ── when it is done ──


@pytest.mark.parametrize(
    ("request_text", "more", "said"),
    [
        # Something that was asked for may not be in this window.
        ("Hall light on.", (), {"here": 0.6}),
        # Another control, or an entry of the window, may be meant as well.
        ("Hall light on.", (on("Night mode", 0.15),), {}),
        ("Hall light on.", (way("Bedroom", p=0.7),), {}),
        ("Hall light on.", (way("", p=0.7),), {}),
    ],
)
def test_a_run_looks_again_where_something_may_be_left(
    request_text: str, more: "tuple[Said, ...]", said: "dict[str, Any]"
) -> None:
    acts = (on("Hall light"), first("Hall light"), *more)
    plan = planned(home(), request_text, *acts, **said)
    assert (told(plan.steps), plan.ends) == ([("on", "Hall light")], False)


def test_a_run_looks_again_where_one_of_the_others_in_a_long_list_may_be_meant() -> None:
    """They have one question together, and "none of them" is a doubt there as well."""
    plan = planned(days(), "Only the third.", on("Day 3"))
    assert (told(plan.steps), plan.ends) == ([("on", "Day 3")], True)
    plan = planned(days(), "All but the third.", on("Day 3"), other("", 0.33))
    assert (told(plan.steps), plan.ends) == ([("on", "Day 3")], False)
    assert planned(days(), "All but the third.", begun=True, done=0.6).ends
    nothing(planned(days(), "All but the third.", other("", 0.33), begun=True, done=0.6), "unsure")


@pytest.mark.parametrize(
    ("page", "request_text", "ends"),
    [
        (home, "Hall light on.", True),
        (home, "Hall light on and feed the cat.", False),
        (home, "Hall light on, and feed the cat.", False),
        (home, "Hall light on; call Anna.", False),
        (jia, "走廊灯打开", True),
        (jia, "走廊灯打开，然后放点音乐", False),
        (jia, "走廊灯打开再放点音乐", False),
        (partial(room_in, "de"), "Mach das Flurlicht an und danach Musik", False),
        (partial(room_in, "es"), "Enciende la luz del pasillo y pon música", False),
        (partial(room_in, "fr"), "Allume la lumière du couloir puis la musique", False),
    ],
)
def test_a_sentence_with_more_parts_than_steps_is_looked_at_again(
    page: "Callable[[], Page]", request_text: str, ends: bool
) -> None:
    here = page()
    hall = next(item.name for item in here.of(SWITCH) if not item.on)
    plan = planned(here, request_text, on(hall))
    assert (told(plan.steps), plan.ends) == ([("on", hall)], ends)


def test_a_comma_inside_a_typed_text_is_no_part_of_the_request() -> None:
    plan = planned(form(), "Note: late, with a dog", types("Note", "late, with a dog"))
    assert (told(plan.steps), plan.ends) == ([("type", "Note", "late, with a dog")], True)


def test_what_is_so_already_is_told_and_not_pressed() -> None:
    plan = planned(home(), "Turn on the ceiling light.", done=0.95)
    assert (told(plan.found), plan.steps, plan.ends) == ([("on", "Ceiling light")], (), True)
    # Of two with the same name the one in the line that is named.
    plan = planned(rooms(), "The kitchen lamp on.", done=0.95)
    assert (told(plan.found), plan.ends) == ([("on", "Lamp Kitchen")], True)
    # What is chosen already has no question of its own.
    plan = planned(form(), "Set it to dinner.", done=0.95)
    assert (told(plan.found), plan.ends) == ([("on", "Dinner")], True)


@pytest.mark.parametrize(
    ("page", "request_text", "more", "said"),
    [
        # A button shows nothing of whether it was pressed.
        (player, "Pause.", (), {}),
        # None of the switches has a word of it.
        (home, "It is nice and bright.", (), {}),
        # It is not sure that the switch is to stay as it is.
        (home, "Turn on the ceiling light.", (off("Ceiling light", 0.15),), {}),
        # There are two of them, and nothing tells one from the other.
        (two_lamps, "The lamp on.", (), {}),
    ],
)
def test_nothing_is_called_done_that_the_window_does_not_show(
    page: "Callable[[], Page]", request_text: str, more: "tuple[Said, ...]", said: Any
) -> None:
    plan = planned(page(), request_text, *more, done=0.95, **said)
    assert (plan.steps, plan.found, plan.ends) == ((), (), False)


def test_what_may_still_be_missing_keeps_a_run_from_calling_it_done() -> None:
    request = "Turn on the ceiling light."
    nothing(planned(home(), request, done=0.5), "unsure")
    nothing(planned(home(), request, first("Ceiling light", 0.7), done=0.95), "unsure")
    nothing(planned(home(), request, on("Hall light", 0.3), done=0.95), "unsure")


def test_after_something_was_done_two_answers_say_that_nothing_is_left() -> None:
    """A press can change nothing in sight, so one answer alone is seldom sure of it."""
    plan = planned(player(), "Next song.", begun=True, done=0.6)
    assert (plan.steps, plan.found, plan.ends) == ((), (), True)
    # The window shows what came of the step: that outweighs a doubt about the rest.
    maybe = (on("Lyrics", 0.6), first(""))
    assert planned(player(), "Next song.", *maybe, begun=True, done=0.6).ends
    nothing(planned(player(), "Next song.", begun=True, done=0.4), "unsure")
    nothing(planned(player(), "Next song.", first("Previous", 0.5), begun=True, done=0.6), "unsure")
    more = (way("Heating", p=0.5), first(""))
    nothing(planned(home(), "Hall light on.", *more, begun=True, done=0.6), "unsure")
    # Nor does it count then that a switch is as it was asked for.
    nothing(planned(home(), "Ceiling light on.", first("", 0.5), begun=True, done=0.95), "unsure")


def test_a_box_in_the_line_that_was_opened_does_not_keep_a_finished_run_open() -> None:
    """It goes by the words of its line, and those asked for the line. Else the agent would get a
    request that is done."""
    lines = (line(box("Completed", False), one) for one in ("Water the beans", "Paint the fence"))
    window = a_window("Ledgerly", "Tasks", rows(*lines))
    page = page_of(window, {item.what for item in page_of(window).items})
    after = partial(planned, page, begun=True, done=0.9, opened="Water the beans")
    assert after("Show me the task water the beans, would you.").ends
    nothing(after("Open water the beans and mark it as completed."), "cannot")


@pytest.mark.parametrize("said", ["the light", "the lights"])
def test_a_switch_of_the_page_before_is_no_proof_in_whatever_form_it_is_named(said: str) -> None:
    """The hall's is on, and the kitchen's page is not there yet."""
    tabs = held_by("AXTabGroup", tab("Hall"), tab("Kitchen", True))
    window = a_window("Larkhouse", "Rooms", tabs, switch("Light", True))
    page = page_of(window, {item.what for item in page_of(window).items})
    request = f"Turn on {said} in the kitchen."
    nothing(planned(page, request, begun=True, done=0.9, opened="Kitchen"), "cannot")


def test_what_is_surely_left_is_not_forgotten_when_it_looks_done() -> None:
    looks_done: "dict[str, Any]" = {"begun": True, "done": 0.6}
    plan = planned(player(), "Next, and shuffle.", on("Shuffle"), first(""), **looks_done)
    assert told(plan.steps) == [("on", "Shuffle")]
    plan = planned(form(), "City: Porto", types("City", "Porto"), first(""), **looks_done)
    assert told(plan.steps) == [("type", "City", "Porto")]
    plan = planned(form(), "Send it.", press("Send invitation"), first(""), **looks_done)
    assert (plan.left, plan.ends) == (item_of(form(), "Send invitation"), False)


def test_a_button_that_this_run_has_pressed_is_not_pressed_once_more() -> None:
    """The window does not show that it was pressed, so the model can name it again."""
    again = press("Next")
    plan = planned(player(), "Next song, and shuffle.", on("Shuffle"), again, used=["Next"])
    assert told(plan.steps) == [("on", "Shuffle")]
    nothing(planned(player(), "Next song.", again, first("Next"), used=["Next"]), "unsure")
    assert planned(player(), "Next song.", again, first(""), used=["Next"], done=0.6).ends
    # Another one is, and a switch shows how it is now.
    plan = planned(player(), "Next song and back again.", press("Previous"), used=["Next"])
    assert told(plan.steps) == [("press", "Previous")]
    plan = planned(player(), "No more repeat.", off("Repeat"), used=["Repeat"])
    assert told(plan.steps) == [("off", "Repeat")]


# ── the one step that surely comes first ──


def test_where_the_whole_is_not_clear_what_surely_comes_first_is_done() -> None:
    request = "Turn on the hall light and then the usual."
    unclear = (on("Hall light"), on("Reading lamp", 0.7))
    plan = planned(home(), request, *unclear)
    assert (told(plan.steps), plan.ends) == ([("on", "Hall light")], False)
    nothing(planned(home(), request, *unclear, first("Hall light", 0.7)), "unsure")


def test_the_first_step_is_not_done_to_another_line_than_the_person_names() -> None:
    unclear = (press("Duplicate"), press("Select", p=0.7), first("Duplicate"))
    plan = planned(files(), "Duplicate the choir rehearsal and the usual.", *unclear)
    assert told(plan.steps) == [("press", "Duplicate")]
    nothing(planned(files(), "Duplicate the piano lesson and the usual.", *unclear), "unsure")


def test_a_page_that_surely_comes_first_is_opened() -> None:
    request = "Bedroom, hall light and the usual."
    unclear = (way("Bedroom"), on("Hall light", 0.7), first("Bedroom"))
    assert told(planned(home(), request, *unclear).steps) == [("open", "Bedroom")]
    nothing(planned(home(), request, *unclear, has=0.1), "unsure")


def test_a_text_that_surely_comes_first_is_typed() -> None:
    request = "City: Porto, vegetarian maybe."
    unclear = (types("City", "Porto"), on("Vegetarian", 0.7))
    plan = planned(form(), request, *unclear)
    assert (told(plan.steps), plan.ends) == ([("type", "City", "Porto")], False)
    nothing(planned(form(), request, *unclear, first("City", 0.85)), "unsure")


def test_what_is_here_comes_first_also_where_the_rest_is_on_another_page() -> None:
    request = "Hall light on, and the kettle in the kitchen."
    unclear = (on("Hall light"), on("Coffee machine", 0.7), way("Kitchen", p=0.7))
    plan = planned(home(), request, *unclear, here=0.1)
    assert (told(plan.steps), plan.ends) == ([("on", "Hall light")], False)


@pytest.mark.parametrize(
    ("request_text", "acts", "said"),
    [
        # "No, wait": the first thing that was named may be the one that was taken back.
        ("Hall light on, no, I mean the lamp.", (on("Hall light"),), {"back": 0.8}),
        # It may all be so already, or it is not in this window.
        ("Hall light on and the usual.", (on("Hall light"),), {"done": 0.6}),
        ("Hall light on and the usual.", (on("Hall light"),), {"here": 0.1}),
        # Whether it is meant at all, and how often, is open.
        ("Hall light on and the usual.", (on("Hall light", 0.3),), {}),
        ("Remove this room and the usual.", (press("Remove room", p=0.7),), {}),
        ("Warmer and the usual.", (press("Warmer", 3, p=0.9, counted=0.8),), {}),
    ],
)
def test_the_first_step_is_not_done_either_when_it_is_not_surely_wanted(
    request_text: str, acts: "tuple[Said, ...]", said: "dict[str, Any]"
) -> None:
    unclear = (*acts, on("Reading lamp", 0.7), first(acts[0].name))
    plan = planned(home(), request_text, *unclear, **said)
    assert (plan.steps, plan.ends) == ((), False)


# ── answers that were kept ──


@pytest.mark.parametrize("one", kept_answers(), ids=lambda one: one.say)
def test_what_the_live_model_answered_is_done_right_or_is_the_agents(one: Kept) -> None:
    """Invented windows with real answers, more than sixty for each sentence."""
    plan = kept_plan(one)
    assert told(plan.steps) == one.does
    assert not (plan.ends and one.more)


# ── what is said about a step ──


def test_the_agent_is_told_each_step_by_what_was_done() -> None:
    hall, following, city = (
        item_of(home(), "Hall light"),
        item_of(player(), "Next"),
        item_of(form(), "City"),
    )
    lamp = item_of(a_page("Larkhouse", "Hall", group(field(""), choice("", False))), "", "choice")
    bedroom = item_of(rooms(), "Lamp/Bedroom")
    steps = [
        Step(planner.ON, hall),
        Step(planner.OFF, hall),
        Step(PRESS, following),
        Step(PRESS, following, 3),
        Step(TYPE, city, text="Porto"),
        Step(OPEN, item_of(home(), "Bedroom")),
        Step(OPEN, item_of(mail(), "Ines Tarn")),
        Step(planner.ON, lamp),
        Step(planner.ON, bedroom),
    ]
    assert [step.said for step in steps] == [
        "Turned Hall light on.",
        "Turned Hall light off.",
        "Pressed Next.",
        "Pressed Next 3 times.",
        'Typed "Porto" into City.',
        "Opened Bedroom.",
        "Selected Ines Tarn.",
        "Turned radiobutton on.",
        'Turned Lamp of "Bedroom" on.',
    ]
    assert Step(planner.OFF, hall).said_so == "Found Hall light off already."
    # A mail whose row is selected is not open.
    assert Step(OPEN, item_of(mail(), "Ines Tarn")).said_so == "Found Ines Tarn selected already."


def test_a_field_is_judged_by_its_name_and_not_by_what_it_holds() -> None:
    page = a_page("Guestbook", "Guest", area("Note", "Please delete my account"), field("Pay to"))
    assert not Step(TYPE, item_of(page, "Note"), text="by train").refused
    assert Step(TYPE, item_of(page, "Pay to"), text="Anna").refused


def test_a_menu_that_shows_its_choice_is_used_as_a_way() -> None:
    page = a_page("Larkhouse", "Hall", menu("Scene", "Evening"), menu("Season", "Winter"))
    assert not Step(OPEN, item_of(page, "Scene")).possible
