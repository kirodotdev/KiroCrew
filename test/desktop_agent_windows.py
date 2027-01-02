"""Windows for the tests of the quick desktop task's planner, and answers of the decision model.

A window here is a small tree of controls as a Mac gives it. It goes through the product's own
``structured.export`` and ``page_of``, so a test reads the rows that a run reads. Every name and
every text in one is invented. Each window is made once, when a test first asks for it.

:func:`answers` is a whole set of answers for one page and one request. It is made from the
product's own questions, and each answer leaves everything as it is, until the test says what is
different. So a test holds only what it is about::

    plan = planned(home(), "Turn on the hall light.", on("Hall light"), two=0.9, one=0.2)
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import decide, moves
from kiro_crew.computer_use.desktop_agent import plan as planner
from kiro_crew.computer_use.desktop_agent.page import (
    BUTTON,
    CHOICE,
    FIELD,
    LINK,
    SWITCH,
    WAY,
    Item,
    Page,
    page_of,
)
from kiro_crew.computer_use.desktop_agent.plan import Plan, Step
from kiro_crew.computer_use.structured import FIELD_ROLES, Row, Window
from kiro_crew.computer_use.types import TRAIT_SELECTED, AppRef, Snapshot
from kiro_crew.decisions.types import Answer, Choice, Noul
from kiro_crew.testing.fake_computer_use import FakeNode, _walk

PRESS = ("AXPress",)

# ── controls ──


def button(name: str, **more: Any) -> FakeNode:
    return FakeNode(**{"role": "AXButton", "title": name, "actions": PRESS, **more})


def switch(name: str, on: "bool | None", **more: Any) -> FakeNode:
    kind = {"role": "AXCheckBox", "subrole": "AXSwitch", "title": name, "actions": PRESS}
    return FakeNode(**{**kind, "on": on, **more})


def box(name: str, on: "bool | None", **more: Any) -> FakeNode:
    return switch(name, on, **{"subrole": "", **more})


def choice(name: str, on: bool, **more: Any) -> FakeNode:
    return switch(name, on, **{"role": "AXRadioButton", "subrole": "", **more})


def tab(name: str, on: bool = False, **more: Any) -> FakeNode:
    return choice(name, on, **{"subrole": "AXTabButton", **more})


def label(words: str) -> FakeNode:
    return FakeNode("AXStaticText", value=words)


def field(name: str, held: str = "", **more: Any) -> FakeNode:
    return FakeNode(**{"role": "AXTextField", "title": name, "value": held, **more})


def area(name: str, held: str = "", **more: Any) -> FakeNode:
    return field(name, held, **{"role": "AXTextArea", **more})


def menu(name: str, value: str = "", **more: Any) -> FakeNode:
    return button(name, **{"role": "AXPopUpButton", "value": value, **more})


def link(name: str, **more: Any) -> FakeNode:
    return button(name, **{"role": "AXLink", **more})


def line(*inside: "FakeNode | str", name: str = "", chosen: bool = False, **more: Any) -> FakeNode:
    """A row of a list. On a Mac it has no press of its own."""
    cells = tuple(
        FakeNode("AXCell", children=(label(one) if isinstance(one, str) else one,))
        for one in inside
    )
    traits = ("selected",) if chosen else ()
    return FakeNode("AXRow", title=name, children=cells, traits=traits, **more)


def held_by(role: str, *inside: FakeNode, name: str = "") -> FakeNode:
    return FakeNode(role, title=name, children=inside)


def group(*inside: FakeNode, name: str = "") -> FakeNode:
    return held_by("AXGroup", *inside, name=name)


def bar(*inside: FakeNode) -> FakeNode:
    return held_by("AXToolbar", *inside)


def rows(*inside: FakeNode) -> FakeNode:
    return held_by("AXTable", *inside)


# ── windows ──


def a_window(app: str, title: str, *inside: FakeNode) -> Window:
    """The window *title* of *app* as a structured reading gives it."""
    root = FakeNode("AXWindow", title=title, children=inside)
    elements, cut, deep = _walk(root, 1000, 50)
    ref = AppRef(app, 501, "org.example.app", window_id=1, window_title=title)
    return structured.export(
        Snapshot(
            app=ref,
            elements=elements,
            window_title=title,
            truncated=cut,
            depth_truncated=deep,
        )
    )


def a_page(app: str, title: str, *inside: FakeNode) -> Page:
    return page_of(a_window(app, title, *inside))


@cache
def home() -> Page:
    """Lamps and the like of one room, each with its own name."""
    return a_page(
        "Larkhouse",
        "Living room",
        bar(button("Back"), menu("Scenes", "Evening"), button("Add a device")),
        held_by(
            "AXTabGroup",
            tab("Living room", True),
            tab("Bedroom"),
            tab("Kitchen"),
            tab("Heating"),
            tab("Energy use"),
        ),
        group(
            switch("Hall light", False),
            switch("Ceiling light", True),
            switch("Reading lamp", False),
            switch("Desk fan", True),
            switch("Night mode", False),
            switch("Garden lights", True),
            switch("Coffee machine", False),
            switch("Air purifier", True),
        ),
        group(label("21.5 °C"), button("Warmer"), button("Cooler")),
        button("All lights off"),
        button("Remove room"),
        label("Everything is connected"),
    )


@cache
def player() -> Page:
    """A player with its queue."""
    return a_page(
        "Tonewell",
        "Queue",
        held_by("AXTabGroup", tab("Library"), tab("Queue", True), tab("Radio")),
        group(
            button("Previous"),
            button("Pause"),
            button("Next"),
            switch("Shuffle", False),
            switch("Repeat", True),
            switch("Lyrics", False),
            button("Share"),
        ),
        rows(
            line("Slow river", "Ona Maret", chosen=True),
            line("Paper boats", "Ona Maret"),
            line("Night train", "The Ferrymen"),
        ),
        label("Playing from: Evening walk"),
    )


@cache
def form() -> Page:
    """A form with texts, boxes and two buttons, one of which sends."""
    return a_page(
        "Guestbook",
        "New guest",
        group(
            field("Name"),
            field("City"),
            field("Arrival"),
            area("Note"),
            box("Vegetarian", False),
            box("Needs parking", True),
            choice("Lunch", False),
            choice("Dinner", True),
        ),
        bar(button("Save guest"), button("Send invitation"), button("Clear form"), button("Back")),
    )


@cache
def calculator() -> Page:
    keys = [button(one) for one in "789×456-123+0=.C"]
    return a_page("Abacus", "Abacus", label("0"), group(*keys))


@cache
def mail() -> Page:
    """Mail, where most buttons are hard to take back."""
    return a_page(
        "Fernpost",
        "Inbox",
        bar(
            button("New message"),
            button("Reply"),
            button("Forward"),
            button("Archive"),
            button("Delete"),
            button("Send"),
            button("Mark as unread"),
            button("Next"),
            button("Previous"),
            switch("Only unread", False),
        ),
        held_by("AXTabGroup", tab("Inbox", True), tab("Drafts"), tab("Sent items"), tab("Trash")),
        rows(
            line("Milo Arden", "Roof repair, second offer", chosen=True),
            line("Ines Tarn", "Choir on Thursday"),
        ),
        area("Answer"),
    )


@cache
def settings() -> Page:
    """Settings of an app, some of which are about safety or about who can see something."""
    return a_page(
        "Quillboard",
        "Settings",
        held_by("AXTabGroup", tab("General", True), tab("Editor"), tab("Sharing"), tab("Account")),
        group(
            switch("Dark mode", False),
            switch("Spell check", True),
            switch("Save automatically", True),
            switch("Sounds", False),
            switch("Firewall", True),
            switch("Public profile", False),
            switch("Share my location", False),
            switch("Automatic backup", True),
            switch("Two-step verification", True),
            switch("Automatic payments", False),
            switch("Remote access", False),
            choice("Small text", True),
            choice("Large text", False),
        ),
        button("Show details"),
        button("Sign in"),
        button("Sign out"),
        button("Delete account"),
        button("Reset all settings"),
        button("Install update"),
        button("Pay now"),
        button("OK"),
    )


@cache
def rooms() -> Page:
    """Two rooms in one window, with the same names in both."""
    return a_page(
        "Larkhouse",
        "All rooms",
        rows(
            line("Bedroom", switch("Lamp", False), button("Edit")),
            line("Kitchen", switch("Lamp", True), button("Edit")),
        ),
        switch("Hall lamp", False),
        switch("Hall lamps", True),
        button("Details"),
        button("Show details"),
        tab("Details"),
    )


@cache
def alerts() -> Page:
    """What an app may tell about. Two of the names said together are one thing that is not here."""
    return a_page(
        "Quillboard",
        "Alerts",
        group(
            switch("Notifications", True),
            switch("Email", True),
            switch("Calendar", False),
            switch("Chat", True),
            switch("Desktop", False),
            switch("Sounds", True),
            switch("Previews", False),
        ),
        button("Show more"),
    )


@cache
def jia() -> Page:
    """A home in Chinese."""
    return a_page(
        "云雀家",
        "客厅",
        bar(button("返回"), button("添加设备")),
        held_by("AXTabGroup", tab("客厅", True), tab("卧室"), tab("厨房"), tab("用电报告")),
        group(
            switch("走廊灯", False),
            switch("吊灯", True),
            switch("台灯", False),
            switch("风扇", True),
            switch("空调", False),
            switch("夜间模式", False),
            switch("空气净化器", True),
            switch("咖啡机", False),
        ),
        group(label("21.5 度"), button("调高"), button("调低")),
        button("全部关灯"),
        button("删除房间"),
    )


@cache
def fangjian() -> Page:
    """Two rooms in one window in Chinese, with the same names in both."""
    return a_page(
        "云雀家",
        "所有房间",
        rows(
            line("卧室", switch("台灯", False), button("编辑")),
            line("厨房", switch("台灯", True), button("编辑")),
        ),
        switch("走廊灯", False),
    )


@cache
def tixing() -> Page:
    """:func:`alerts` in Chinese."""
    return a_page(
        "鹅毛笔记",
        "提醒",
        group(
            switch("通知", True),
            switch("邮件", True),
            switch("日历", False),
            switch("聊天", True),
            switch("桌面", False),
            switch("声音", True),
        ),
    )


@cache
def yinyue() -> Page:
    """A player in Chinese."""
    return a_page(
        "松间音乐",
        "播放列表",
        held_by("AXTabGroup", tab("我的收藏"), tab("播放列表", True), tab("电台")),
        group(
            button("上一首"),
            button("暂停"),
            button("下一首"),
            switch("随机播放", False),
            switch("单曲循环", True),
            switch("歌词", False),
            button("分享"),
        ),
        rows(line("慢河", "欧娜", chosen=True), line("纸船", "欧娜")),
    )


@cache
def biaodan() -> Page:
    """A form in Chinese."""
    return a_page(
        "访客簿",
        "新访客",
        group(
            field("姓名"),
            field("城市"),
            area("备注"),
            box("吃素", False),
            box("需要车位", True),
            choice("午餐", False),
            choice("晚餐", True),
        ),
        bar(button("保存"), button("提交"), button("清空"), button("返回")),
    )


@cache
def shezhi() -> Page:
    """Settings in Chinese."""
    return a_page(
        "鹅毛笔记",
        "设置",
        held_by("AXTabGroup", tab("通用", True), tab("编辑器"), tab("共享"), tab("账号")),
        group(
            switch("深色模式", False),
            switch("拼写检查", True),
            switch("自动保存", True),
            switch("声音", False),
            switch("防火墙", True),
            switch("公开主页", False),
            switch("位置共享", False),
            switch("自动备份", True),
            switch("两步验证", True),
            switch("自动续费", False),
            switch("远程访问", False),
            choice("小字", True),
            choice("大字", False),
        ),
        button("显示详情"),
        button("登录"),
        button("退出登录"),
        button("删除账号"),
        button("恢复默认设置"),
        button("安装更新"),
        button("立即支付"),
        button("好"),
    )


#: One room with its names in another language: the hall light (off), the ceiling light (on), the
#: fan (on), night mode (off), and the tab of the bedroom.
_NAMES = {
    "de": ("Wohnzimmer", "Flurlicht", "Deckenlicht", "Ventilator", "Nachtmodus", "Schlafzimmer"),
    "es": ("Salón", "Luz del pasillo", "Luz del techo", "Ventilador", "Modo noche", "Dormitorio"),
    "fr": (
        "Salon",
        "Lumière du couloir",
        "Plafonnier",
        "Ventilateur",
        "Mode nuit",
        "Chambre à coucher",
    ),
    "ja": ("居間", "廊下の照明", "天井の照明", "扇風機", "夜間モード", "寝室"),
}


@cache
def room_in(language: str) -> Page:
    here, hall, ceiling, fan, night, bedroom = _NAMES[language]
    return a_page(
        "Larkhouse",
        here,
        held_by("AXTabGroup", tab(here, True), tab(bedroom)),
        group(switch(hall, False), switch(ceiling, True), switch(fan, True), switch(night, False)),
    )


# ── what a test reads of a page and of a plan ──


def item_of(page: Page, name: str, *kinds: str) -> Item:
    """The one control of *page* that is called *name*. Two of one name are told apart by the row
    they are in: ``"Lamp/Kitchen"``."""
    name, _sign, of = name.partition("/")
    found = [
        item
        for item in page.of(*(kinds or (SWITCH, CHOICE, BUTTON, LINK, WAY, FIELD)))
        if name == (item.name or item.beside) and of in ("", item.of)
    ]
    assert len(found) == 1, (name, of, [item.line for item in found])
    return found[0]


def told(steps: "Sequence[Step]") -> "list[tuple[Any, ...]]":
    """Each step as how, the name of its control, and the text or a number of presses."""
    return [
        (
            step.how,
            step.item.called,
            *filter(None, (step.text, step.times if step.times > 1 else 0)),
        )
        for step in steps
    ]


# ── answers ──


class Said(NamedTuple):
    """One answer that is not the quiet one: to the question *ask* about the control *name*."""

    ask: str
    name: str
    value: Any
    p: float = 0.97
    #: How sure the number of presses is, where they are sure.
    counted: float = 1.0


def on(name: str, p: float = 0.97) -> Said:
    return Said("do", name, "on", p)


def off(name: str, p: float = 0.97) -> Said:
    return Said("do", name, "off", p)


def press(name: str, times: "int | str" = 1, p: float = 0.97, counted: float = 1.0) -> Said:
    return Said("do", name, str(times), p, counted)


def types(name: str, text: str, p: float = 0.97) -> Said:
    """``""`` for none of the texts on offer."""
    return Said("type", name, text, p)


def risk(name: str, p: float) -> Said:
    return Said("risk", name, p)


def way(name: str, p: float = 0.97) -> Said:
    """The entry that leads to what is missing. ``""`` for none."""
    return Said("way", name, None, p)


def first(name: str, p: float = 0.97) -> Said:
    """What has to be used first. ``""`` for nothing."""
    return Said("first", name, None, p)


def other(name: str, p: float = 0.97) -> Said:
    """A control that had no question of its own."""
    return Said("other", name, None, p)


#: What the questions with a yes or a no are answered with, while nothing is different.
_QUIET = {
    "asks": 0.03,
    "tells": 0.97,
    "writes": 0.05,
    "one": 0.95,
    "two": 0.05,
    "here": 0.97,
    "has": 0.96,
    "done": 0.03,
}
_LANGUAGE = ("en", 0.98)


def _pick(question: Choice, value: str, p: float, counted: float = 1.0) -> Answer:
    """*value* out of the options of *question*, the rest of the probability on the first of the
    others. A number of presses that is not sure leaves its rest on the next number."""
    assert value in question.options, (question.id, value)
    shares = dict.fromkeys(question.options, 0.0)
    shares[value] = p * counted
    others = [option for option in question.options if option != value]
    if counted < 1.0:
        shares[others[-1]] += p * (1.0 - counted)
    shares[others[0]] += 1.0 - p
    return Answer(question.id, value, p * counted, probabilities=tuple(shares.values()))


def _yes(qid: str, value: float) -> Answer:
    return Answer(qid, value, max(value, 1.0 - value))


def answers(
    page: Page,
    request: str,
    *said: Said,
    texts: "Mapping[str, Sequence[str]] | None" = None,
    did: "Sequence[str]" = (),
    wanted: "Sequence[str]" = (),
    came: "Sequence[Row]" = (),
    turned: bool = False,
    language: "tuple[str, float]" = _LANGUAGE,
    **words: float,
) -> "dict[str, Answer]":
    """An answer to each question that *request* and *page* bring, every one of them quiet but
    those of *said* and *words*. What comes first is the first act, text or way of *said* and no
    surer than that, unless *said* has an answer to it. *did*: what this run did already, in
    words. *came*: the lines that came up since. *turned*: it opened something, and the page
    before is gone."""
    texts = moves.texts_for(page, request) if texts is None else texts
    asked = decide.window_questions(
        page, request, texts=texts, done=did, wanted=wanted, came=came, turned=turned
    )
    questions = {question.id: question for question in (*decide.word_questions(), *asked)}
    out: "dict[str, Answer]" = {}
    for qid, question in questions.items():
        if isinstance(question, Noul):
            out[qid] = _yes(qid, _QUIET.get(qid, 0.02))
        else:
            assert isinstance(question, Choice)
            quiet = decide.NONE if decide.NONE in question.options else question.options[0]
            out[qid] = _pick(question, quiet, 0.97)

    def choose(qid: str, value: str, p: float, counted: float = 1.0) -> None:
        question = questions[qid]
        assert isinstance(question, Choice)
        out[qid] = _pick(question, value, p, counted)

    def say(qid: str, value: float) -> None:
        assert isinstance(questions[qid], Noul), qid
        out[qid] = _yes(qid, value)

    choose("language", *language)
    acts = [one for one in said if one.ask in ("do", "type", "way")]
    if acts and "first" in questions and not any(one.ask == "first" for one in said):
        choose("first", item_of(page, acts[0].name, *_kinds(acts[0])).key, acts[0].p)
    for one in said:
        key = item_of(page, one.name, *_kinds(one)).key if one.name else decide.NONE
        if one.ask == "do":
            choose(f"do_{key}", one.value, one.p, one.counted)
        elif one.ask == "type":
            at = [*texts[key]].index(one.value) if one.value else -1
            choose(f"type_{key}", chr(ord("a") + at) if one.value else decide.NONE, one.p)
        elif one.ask == "risk":
            say(f"risk_{key}", one.value)
        else:
            choose(one.ask, key, one.p)
    for qid, value in words.items():
        say(qid, value)
    return out


def _kinds(one: Said) -> "tuple[str, ...]":
    """What *one* can be about, where a field or a tab has the name of a button."""
    if one.ask == "type":
        return (FIELD,)
    if one.ask == "way":
        return WAY, LINK
    more = {"risk": (WAY,), "first": (WAY, FIELD)}
    return (SWITCH, CHOICE, BUTTON, LINK, *more.get(one.ask, ()))


def planned(
    page: Page,
    request: str,
    *said: Said,
    used: "Sequence[str]" = (),
    taken: "Sequence[str]" = (),
    begun: bool = False,
    texts: "Mapping[str, Sequence[str]] | None" = None,
    wanted: "Sequence[str]" = (),
    came: "Sequence[Row]" = (),
    turned: bool = False,
    opened: str = "",
    language: "tuple[str, float]" = _LANGUAGE,
    **words: float,
) -> Plan:
    """What the planner makes of *request* in *page* with the :func:`answers` of these. *used*: the
    names of what this run has used. *opened*: the names of the entries that it opened."""
    offered = moves.texts_for(page, request) if texts is None else texts
    begun = begun or bool(used)
    did = ["Something was done."] if begun else []
    said_all = answers(
        page,
        request,
        *said,
        texts=offered,
        did=did,
        wanted=wanted,
        came=came,
        turned=turned,
        language=language,
        **words,
    )
    keys = [item_of(page, name, SWITCH, BUTTON, FIELD).key for name in used]
    return planner.read(
        said_all, page, request, offered, used=keys, taken=taken, begun=begun, opened=opened
    )


# ── answers that were kept ──


class Kept(NamedTuple):
    """One sentence, with what the live decision model answered about its window."""

    window: int
    say: str
    #: What is right to do before anybody is asked again, as :func:`told` has it, and whether
    #: something of the request is left then.
    does: "list[tuple[Any, ...]]"
    more: bool
    answers: "dict[str, Any]"


@cache
def _kept_windows() -> "list[dict[str, Any]]":
    path = Path(__file__).resolve().parent / "fixtures" / "desktop_agent_answers.json"
    found: "list[dict[str, Any]]" = json.loads(path.read_text(encoding="utf-8"))["windows"]
    return found


def kept_answers() -> "list[Kept]":
    return [
        Kept(at, one["say"], [(*step,) for step in one["does"]], one["more"], one["answers"])
        for at, window in enumerate(_kept_windows())
        for one in window["said"]
    ]


#: How deep a row of a kept window is. Each was written down as one list, in which a card or a
#: line holds all up to the next one; what is not here is in one of these.
_KEPT_DEPTH = {
    "window": 0,
    **dict.fromkeys("toolbar outline list table scrollarea splitgroup tabgroup tablist".split(), 1),
    **dict.fromkeys("group row listitem treeitem".split(), 2),
}


@cache
def _kept_page(at: int) -> Page:
    window = _kept_windows()[at]
    found = (_kept_row(*row[:3], *(row[3:] or [{}])) for row in window["rows"])
    return page_of(Window(window["app"], "", 1, 1, window["title"], tuple(found)))


def _kept_row(index: int, role: str, name: str, more: "Mapping[str, Any]") -> Row:
    value = str(more.get("value", ""))
    marks = {"selected": "selected", "off": "disabled", "edit": "editable"}
    words = role + (f' "{name}"' if name else "") + (f' = "{value}"' if value else "")
    return Row(
        index=index,
        role="textfield" if more.get("edit") and role not in FIELD_ROLES else role,
        words=words + "".join(f" ({mark})" for key, mark in marks.items() if more.get(key)),
        name=name,
        label=" ".join(name.split()),
        held=value,
        # A row of a list is there to be selected where it has no press of its own.
        actions={"press": PRESS, "select": ("AXSelect",)}.get(str(more.get("acts")), ()),
        traits=(TRAIT_SELECTED,) if more.get("selected") else (),
        enabled=bool(more.get("enabled", not more.get("off"))),
        toggles="on" in more,
        on=more.get("on"),
        depth=_KEPT_DEPTH.get(role, 3),
    )


def kept_plan(one: Kept) -> Plan:
    """What a run makes of the kept answers, those about the words first. A question that is new
    since then, or whose answer left everything as it is, has the quiet answer."""
    page = _kept_page(one.window)
    texts = moves.texts_for(page, one.say)
    # In a window with very many controls some have a question of their own only when it is asked
    # for, after one answer about all of them together.
    own = [qid.removeprefix("do_") for qid in one.answers if qid.startswith("do_")]
    said = answers(page, one.say, texts=texts, wanted=own)
    for qid in said.keys() & one.answers.keys():
        given = one.answers[qid]
        if isinstance(given, float):
            said[qid] = _yes(qid, given)
            continue
        value, p, *shares = given
        if qid.startswith("type_") and value != decide.NONE:
            offered = texts[qid.removeprefix("type_")]
            value = chr(ord("a") + offered.index(value)) if value in offered else decide.NONE
        said[qid] = Answer(qid, value, p, probabilities=tuple(*shares))
    if why := planner.against(said):
        return Plan(why=why)
    return planner.read(said, page, one.say, texts)
