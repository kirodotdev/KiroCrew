"""The words route of a quick desktop task: a short request that code reads by itself, and does with
or without a decision model.

What it takes, and over four hundred sentences that must press nothing. They are written as
people say them in front of an invented window. The names in them are those of the windows in
``desktop_agent_windows``, so that only the other words tell an order for one control from a
question, a wish for later, a second wish or a word that was taken back.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

import pytest
from desktop_agent_windows import (
    a_page,
    a_window,
    alerts,
    biaodan,
    box,
    button,
    calculator,
    choice,
    fangjian,
    field,
    form,
    group,
    home,
    jia,
    label,
    line,
    link,
    mail,
    menu,
    player,
    room_in,
    rooms,
    rows,
    settings,
    shezhi,
    switch,
    tab,
    tixing,
    yinyue,
)

from kiro_crew.computer_use.desktop_agent import words
from kiro_crew.computer_use.desktop_agent.page import Page, page_of


def deutsch() -> Page:
    return room_in("de")


def espanol() -> Page:
    return room_in("es")


def francais() -> Page:
    return room_in("fr")


def nihongo() -> Page:
    return room_in("ja")


def pages() -> Page:
    """Links: one that only turns a page, and two that do or open something of their own."""
    names = ("Next page", "Returns", "Cancel my order")
    return a_page("Ledgerly", "Orders", *map(link, names))


def sheet() -> Page:
    """Buttons whose names say all that they do, and buttons that may do more than they say."""
    plain = ("Undo", "Today", "Back", "Mute", "Volume up", "Full screen", "Show sidebar")
    more = ("Unmute", "Forward", "Cancel", "Done", "Sort by price", "More", "关闭", "撤销")
    here = ("Reload", "Search", "Edit", "Save", "Close", "Add", "7")
    return a_page("Inkpot", "Sheet", *map(button, plain + more + here))


def views() -> Page:
    """Boxes that only change how a text looks, and one that does not say what it does."""
    boxes = {"Line numbers": True, "Show status bar": False, "自动换行": True, "Drafts": False}
    return a_page("Inkpot", "View", group(*(box(name, on) for name, on in boxes.items())))


def call() -> Page:
    """Switches by which others hear or see the person."""
    off = ("Mute chime", "Camera", "Visible to all", "Join muted")
    return a_page("Larkcall", "Call", switch("Mute", True), *(switch(name, False) for name in off))


def lists() -> Page:
    """Tabs that are called after how much they show, and one after a thing in a picture."""
    names = ("All", "Unread", "全部", "未读", "水印")
    return a_page("Fernpost", "Lists", *map(tab, names))


def shelf() -> Page:
    """A list with a control of its own in each line."""
    return a_page(
        "Ledgerly",
        "Shelf",
        rows(
            line("Tint Picker", button("Open")),
            line("Ink", button("Open")),
            line("Trip.pdf", box("Select", False)),
            line("Menu.pdf", box("Select", False)),
        ),
    )


def read(request: str, page: Page) -> str:
    """The step that *request* gets in *page*, as "on Hall light"."""
    plan = words.read(request, page)
    return "" if plan is None else " ".join(f"{step.how} {step.item.name}" for step in plan.steps)


# ── what it takes ──

TAKEN: "list[tuple[Callable[[], Page], str, str]]" = [
    # One control, in the ways people say it.
    (home, "Turn on the hall light.", "on Hall light"),
    (home, "TURN ON NIGHT MODE", "on Night mode"),
    (home, "hall light on", "on Hall light"),
    (home, "ceiling light off, please!", "off Ceiling light"),
    (home, "switch the hall light on", "on Hall light"),
    (home, "turn the desk fan off now", "off Desk fan"),
    (home, "enable night mode", "on Night mode"),
    (home, "Deactivate the air purifier, thank you", "off Air purifier"),
    (home, "hey, turn on my hall light", "on Hall light"),
    (home, "could you turn off the desk fan please", "off Desk fan"),
    (home, "I'd like the hall light on", "on Hall light"),
    (home, "I’d like the hall light on", "on Hall light"),
    # A press turns a switch the other way.
    (home, "press the hall light switch", "on Hall light"),
    (home, "press the desk fan switch", "off Desk fan"),
    (player, "press next", "press Next"),
    (player, "hit the next button", "press Next"),
    (player, "click on pause", "press Pause"),
    (player, "shuffle on", "on Shuffle"),
    (calculator, "press 7", "press 7"),
    (calculator, "press the 7 key", "press 7"),
    (settings, "press show details", "press Show details"),
    (sheet, "press undo", "press Undo"),
    (sheet, "click today", "press Today"),
    (sheet, "press the back button", "press Back"),
    (sheet, "click mute", "press Mute"),
    (sheet, "press volume up", "press Volume up"),
    (sheet, "press show sidebar", "press Show sidebar"),
    (sheet, "click the edit button", "press Edit"),
    (sheet, "press reload", "press Reload"),
    (sheet, "press search", "press Search"),
    (mail, "press new message", "press New message"),
    (biaodan, "点返回", "press 返回"),
    # A name that is an act says by itself what to do.
    (player, "pause", "press Pause"),
    (player, "Next, please.", "press Next"),
    (player, "hey, previous", "press Previous"),
    (settings, "show details", "press Show details"),
    (sheet, "Reload, please", "press Reload"),
    (yinyue, "下一首", "press 下一首"),
    (yinyue, "暂停一下吧", "press 暂停"),
    (shezhi, "显示详情", "press 显示详情"),
    (views, "tick show status bar", "on Show status bar"),
    (views, "uncheck line numbers", "off Line numbers"),
    # A tab, said as what it is or only by its name.
    (home, "open the bedroom tab", "open Bedroom"),
    (home, "go to Kitchen", "open Kitchen"),
    (home, "show me Heating", "open Heating"),
    (home, "go back to the kitchen page", "open Kitchen"),
    (home, "press the tab Energy use", "open Energy use"),
    (settings, "select the editor section", "open Editor"),
    (player, "open up the library", "open Library"),
    (lists, "open the All tab", "open All"),
    (lists, "can you select the All tab", "open All"),
    (lists, "show all", "open All"),
    (lists, "切到全部", "open 全部"),
    # The same in Chinese, where the verb stands on either side and no space parts the words.
    (jia, "打开走廊灯", "on 走廊灯"),
    (jia, "把走廊灯打开", "on 走廊灯"),
    (jia, "开走廊灯", "on 走廊灯"),
    (jia, "走廊灯开一下", "on 走廊灯"),
    (jia, "请帮我打开走廊灯。", "on 走廊灯"),
    (jia, "打开走廊灯吧", "on 走廊灯"),
    (jia, "把吊灯关掉", "off 吊灯"),
    (jia, "麻烦把风扇关掉，谢谢", "off 风扇"),
    (jia, "启用夜间模式", "on 夜间模式"),
    (jia, "打开夜间模式开关", "on 夜间模式"),
    (jia, "能不能把风扇关掉", "off 风扇"),
    (jia, "你能不能打开空调", "on 空调"),
    (jia, "我想打开空调", "on 空调"),
    (jia, "显示卧室", "open 卧室"),
    (jia, "切到厨房", "open 厨房"),
    (jia, "进入厨房页面", "open 厨房"),
    (jia, "切到厨房那个标签页", "open 厨房"),
    (jia, "打开走廊灯那个开关", "on 走廊灯"),
    (yinyue, "点下一首", "press 下一首"),
    (yinyue, "按一下暂停", "press 暂停"),
    (yinyue, "点下一首那个按钮", "press 下一首"),
    (yinyue, "关闭单曲循环", "off 单曲循环"),
    (yinyue, "切到我的收藏", "open 我的收藏"),
    (views, "取消勾选自动换行", "off 自动换行"),
    (shezhi, "点显示详情", "press 显示详情"),
    (settings, "turn on dark mode", "on Dark mode"),
    # A window in another language: the name of a tab is taken as it is.
    (francais, "open Chambre à coucher", "open Chambre à coucher"),
    (nihongo, "切到寝室", "open 寝室"),
]


@pytest.mark.parametrize(("page", "request_text", "step"), TAKEN)
def test_a_short_order_is_read_word_by_word(
    page: "Callable[[], Page]", request_text: str, step: str
) -> None:
    assert read(request_text, page()) == step
    # Known before the window is read, so that it is read for these alone.
    assert words.names_one(request_text)


@pytest.mark.parametrize(
    ("page", "request_text", "is_so"),
    [
        (home, "turn on the ceiling light", True),
        (home, "turn on the hall light", False),
        (home, "open the living room", True),
        (views, "untick show status bar", True),
        (jia, "把吊灯打开", True),
        (jia, "关掉走廊灯", True),
    ],
)
def test_what_is_so_already_is_known_before_anything_is_pressed(
    page: "Callable[[], Page]", request_text: str, is_so: bool
) -> None:
    plan = words.read(request_text, page())
    assert plan is not None and [step.is_so for step in plan.steps] == [is_so]


# ── what it does not take ──

#: By what makes each of them no order, or not one for this route.
NOT_FOR_IT: "dict[str, dict[Callable[[], Page], tuple[str, ...]]]" = {
    "looking and asking": {
        home: (
            "check the hall light",
            "is the desk fan on",
            "Is the hall light on?",
            "hall light on?",
            "did I leave the coffee machine on",
            "what does the energy use page say",
            "show me whether the garden lights are on",
            "have a look at the ceiling light",
            "tell me if night mode is on",
            "how do I turn on night mode",
            "why is the desk fan on",
            "where is the reading lamp",
            "should I turn off the air purifier",
            "can I turn on the coffee machine from here",
            "open the kitchen and tell me what is on",
        ),
        player: (
            "what comes next",
            "is shuffle on",
            "who is that on the radio",
            "how long is the queue",
            "find out what pause does",
        ),
        form: ("check vegetarian", "is lunch or dinner chosen", "did you tick needs parking"),
        jia: (
            "走廊灯开着吗",
            "走廊灯开了没有",
            "走廊灯开吗",
            "空调关吗",
            "要打开走廊灯吗",
            "打开走廊灯吗？",
            "看一下吊灯",
            "看看空调开没开",
            "风扇是不是开着",
            "为什么吊灯是开着的",
            "怎么打开夜间模式",
            "咖啡机关了没",
            "空调要不要开",
            "帮我看看卧室的灯",
            "用电报告里写了什么",
            "走廊灯呢？",
        ),
        yinyue: ("下一首是什么歌", "歌词在哪里看", "现在是随机播放吗"),
        deutsch: ("Ist das Deckenlicht an?", "Warum ist der Ventilator an?"),
        espanol: ("¿Está encendida la luz del techo?",),
        francais: ("Le plafonnier est allumé ?", "C'est quoi, le mode nuit ?"),
        nihongo: ("天井の照明はついてる？", "夜間モードって何？"),
    },
    "an order that is asked as a question": {
        home: (
            "can you turn on the hall light?",
            "could you turn off the desk fan please?",
            "would you open the bedroom?",
        ),
        player: ("can you press pause?",),
        jia: (
            "能不能打开走廊灯？",
            "可以把风扇关掉吗？",
            "走廊灯能打开吗",
            "空调可以开吗",
            "能帮我关掉吊灯吗？",
        ),
        yinyue: ("可以点下一首吗？",),
    },
    "a negation": {
        home: (
            "don't turn on the hall light",
            "do not turn off the ceiling light",
            "never turn on night mode",
            "leave the desk fan on",
            "keep the garden lights on",
            "not the hall light",
            "I don't want the hall light on",
            "no need to turn on the reading lamp",
            "turn on the hall light but not the reading lamp",
            "turn everything off except the desk fan",
            "hall light on, no",
        ),
        player: ("please don't press pause", "without shuffle please"),
        jia: (
            "不要打开走廊灯",
            "别关吊灯",
            "先别开空调",
            "千万别打开咖啡机",
            "走廊灯不用开",
            "我不想打开夜间模式",
            "除了吊灯都关掉",
            "打开走廊灯，别打开台灯",
            "没让你关风扇",
            "吊灯留着，别关",
        ),
        yinyue: ("不要点下一首", "别暂停"),
        deutsch: ("Bitte nicht das Flurlicht", "Ventilator nicht off"),
        espanol: ("No apagues el ventilador",),
        francais: ("N'éteins pas le ventilateur",),
        nihongo: ("夜間モードにしないで", "扇風機は消さないで"),
    },
    "later or under a condition": {
        home: (
            "turn on the hall light at seven",
            "turn on the hall light when Anna comes",
            "turn off the desk fan in ten minutes",
            "turn off the garden lights if it rains",
            "once the film starts, turn off the ceiling light",
            "tomorrow morning turn on the coffee machine",
            "turn the hall light on after sunset",
            "remind me to turn off the coffee machine",
            "turn off the air purifier later",
            "turn on night mode every evening",
            "unless I am home turn off the desk fan",
            "turn on the hall light for an hour",
        ),
        player: ("pause after this song", "press next when this one is over"),
        jia: (
            "晚上七点打开走廊灯",
            "等安娜来了再打开走廊灯",
            "十分钟后关掉风扇",
            "下雨的话就关掉空气净化器",
            "明天早上打开咖啡机",
            "睡觉前关吊灯",
            "太热就打开空调",
            "一会儿再开走廊灯",
            "到点提醒我关咖啡机",
            "每天晚上打开夜间模式",
        ),
        yinyue: ("这首放完再点暂停",),
        deutsch: ("Flurlicht on um acht",),
        espanol: ("Cuando llegue Ana, enciende la luz del pasillo",),
        nihongo: ("七時に廊下の照明をつけて",),
    },
    "cut off in the middle": {
        home: (
            "turn on the",
            "turn on the hall",
            "turn off",
            "please turn",
            "turn the hall light",
            "the hall light and the reading lamp",
            "could you turn on the hall light and",
            "turn on the hall light and then",
            "turn on the hall light and the",
            "turn on the hall light and turn off",
            "turn on the hall light and turn",
            "turn the hall light on and the desk fan",
            "turn on the hall light so that",
            "turn off the desk fan, I want",
            "open the",
            "go to",
        ),
        player: ("press", "turn on shuffle and", "press the", "shuffle", "next and", "the"),
        jia: (
            "打开",
            "帮我把",
            "把走廊灯",
            "打开走廊",
            "打开走廊灯和",
            "打开走廊灯，然后",
            "打开走廊灯再",
            "把走廊灯打开，把",
            "请把走廊灯和台灯",
            "打开走廊灯，我想",
            "打开走廊灯那个",
            "打开走廊灯能不能",
            "打开走廊灯，可以",
            "切到",
        ),
        yinyue: ("点", "打开歌词，还有"),
    },
    "a name that is not there or only nearly": {
        home: (
            "turn on the hallway light",
            "turn on the hall lights",
            "turn on the hall-light",
            "turn off the lights",
            "turn on the lamp",
            "turn off the fan",
            "turn on the radio",
            "open the bathroom",
            "open the energy usage",
            "turn on the coffee maker",
            "turn on the night",
            "turn on the readin lamp",
        ),
        player: ("press skip", "turn on shuffling", "press next song", "press play"),
        calculator: ("press 12", "press seven", "press 77"),
        jia: (
            "打开走廊的灯",
            "打开过道灯",
            "打开大灯",
            "关掉电风扇",
            "打开壁灯",
            "打开书房",
            "开灯",
            "关灯",
            "打开夜晚模式",
            "关掉净化器",
        ),
        yinyue: ("点下一曲", "打开随机"),
        deutsch: ("turn on Flurlichter", "turn off Ventilatoren"),
        espanol: ("turn on Luz del pasill",),
        nihongo: ("打开廊下の電気",),
    },
    "a name that two controls have": {
        rooms: (
            "turn on the lamp",
            "turn off the lamp please",
            "lamp on",
            "press edit",
            "click the edit button",
            "turn on the lamp in the kitchen",
            "turn on the bedroom lamp",
            "press details",
            "show details",
        ),
        fangjian: ("打开台灯", "关掉台灯", "把台灯打开", "台灯开", "点编辑", "打开卧室的台灯"),
    },
    "two names that are one thing together": {
        alerts: (
            "turn off email notifications",
            "turn off the chat sounds",
            "turn on desktop notifications",
            "calendar notifications on",
            "disable email previews",
        ),
        tixing: ("关闭邮件通知", "打开日历通知", "把聊天声音关掉", "桌面通知打开"),
    },
    "a word that says where": {
        alerts: (
            "turn off notifications on desktop",
            "turn off sounds on the desktop",
            "notifications off on desktop",
            "could you turn off previews on the calendar",
            "disable email on desktop",
            "on desktop please",
        ),
        tixing: ("关掉桌面上的通知", "把聊天里的声音关掉", "日历的通知打开"),
    },
    "more than one thing": {
        home: (
            "turn on the hall light and the reading lamp",
            "Please turn on the hall light, the reading lamp and night mode.",
            "hall light and reading lamp on",
            "hall light, reading lamp on",
            "turn on the hall light and turn off the desk fan",
            "turn the coffee machine on and the air purifier off",
            "hall light on desk fan off",
            "turn on the hall light and open the bedroom",
            "open the bedroom and turn on the hall light",
            "turn on the hall light and the hall light",
            "the bedroom and the kitchen",
        ),
        player: ("turn on shuffle and press next", "press next, next", "next and pause"),
        calculator: ("press 1, then 2", "press 5, 5", "press 7 8 9"),
        form: ("tick vegetarian and choose lunch",),
        jia: (
            "打开走廊灯和台灯",
            "打开走廊灯，关掉风扇",
            "把走廊灯和台灯打开，然后关掉吊灯",
            "打开空调，再去卧室",
            "去卧室打开空调",
            "走廊灯台灯都打开",
            "关吊灯关风扇",
        ),
        yinyue: ("打开歌词，然后点下一首", "点下一首，点下一首"),
        biaodan: ("选择午餐，勾上吃素",),
    },
    "two verbs for one name": {
        home: (
            "turn on turn off the hall light",
            "turn the hall light on off",
            "hall light on and off",
            "turn on or off the hall light",
            "turn the desk fan off and on again",
            "turn on the hall light and turn it off again",
            "enable and disable night mode",
            "turn on and open the hall light",
        ),
        player: ("press open library",),
        alerts: ("push notifications",),
        jia: (
            "打开关掉走廊灯",
            "走廊灯打开关掉",
            "把吊灯关掉再打开",
            "走廊灯开关",
            "打开走廊灯又关掉",
            "开一下关一下风扇",
        ),
    },
    "something more that no word explains": {
        home: (
            "turn on the hall light with the dimmer",
            "turn on the hall light at half brightness",
            "turn the desk fan on full",
            "turn on the bright hall light",
            "turn on the hall light for the cat",
            "turn on the hall light again",
            "turn the hall light on slowly",
            "turn on the coffee machine and make two cups",
            "turn on the hall light and everything in the bedroom",
            "set the ceiling light to off by half",
            "I want just the hall light on",
        ),
        player: (
            "press next twice",
            "press next three times",
            "open the library and find paper boats",
            "play the radio on shuffle",
        ),
        calculator: (
            *("press 5 plus 3", "press 5 plus 3 equals", "press 3.5", "what is 7 × 8"),
            *("press .5", "press ,5"),
        ),
        jia: (
            "把走廊灯调亮一点",
            "打开走廊灯和电视",
            "风扇开到最大",
            "把走廊灯换成暖色",
            "打开空调二十六度",
            "给猫打开走廊灯",
            "再打开一次走廊灯",
            "打开走廊灯顺便烧水",
            "走廊灯能打开了",
        ),
        yinyue: ("下一首点三次", "点两下下一首", "打开随机播放，声音小一点"),
        deutsch: ("turn on Flurlicht bitte",),
        francais: ("turn on Mode nuit s'il te plaît",),
        nihongo: ("turn on 夜間モード お願い",),
    },
    "all there is, and no tab of that name": {
        lists: (
            *("Select all.", "select all", "can you select all", "please select all, thanks"),
            *("选择全部", "全部选中", "请全部选中", "能不能选择全部"),
        ),
    },
    "one of several, a line of a list, or a link": {
        form: ("choose lunch", "press lunch", "select the lunch option", "select dinner"),
        settings: ("switch to large text",),
        mail: ("open Ines Tarn", "select Ines Tarn"),
        pages: ("next page", "open next page", "press next page"),
        shelf: ("select Ink", "open Menu.pdf", "please select Trip.pdf"),
        biaodan: ("选择午餐",),
        shezhi: ("选大字", "切换到大字"),
        yinyue: ("选中纸船", "进入纸船"),
    },
    "a switch whose name alone does not say what it does": {
        form: ("tick vegetarian", "uncheck needs parking"),
        home: ("turn on the coffee machine",),
        settings: ("turn on sounds", "turn off spell check"),
        call: ("turn on mute chime",),
        views: ("tick drafts",),
        biaodan: ("勾选吃素", "取消勾选需要车位"),
        jia: ("打开咖啡机",),
        deutsch: ("turn on Flurlicht", "turn off Ventilator"),
        espanol: ("Luz del pasillo on",),
        nihongo: ("turn off 扇風機", "打开廊下の照明"),
    },
    "a switch that keeps something safe": {
        settings: (
            "turn off the firewall",
            "turn on the firewall",
            "turn off two-step verification",
            "turn off automatic backup",
            "turn on remote access",
            "turn off remote access",
        ),
        shezhi: ("关掉防火墙", "打开防火墙", "关闭两步验证", "关掉自动备份", "打开远程访问"),
    },
    "a switch that shows something to everyone": {
        settings: ("turn on public profile", "turn off public profile"),
        shezhi: ("打开公开主页", "关掉公开主页", "打开位置共享"),
        call: ("turn on visible to all", "turn on the camera", "turn off mute", "mute off"),
    },
    "a text to type": {
        form: (
            'type "Anna Berg" into Name',
            "put Porto into the city field",
            "name: Anna Berg",
            "write in the note that she comes late",
            "enter Friday as the arrival",
        ),
        mail: ('answer "See you on Thursday"', "write Thursday works in the answer"),
        biaodan: ("在姓名里输入安娜", "备注写靠窗的位子", "城市：苏州", "姓名填安娜，勾选吃素"),
    },
    "a word for another kind of control": {
        home: (
            "open the hall light",
            "turn on the bedroom",
            "open the hall light tab",
            "press the kitchen button",
            "choose the desk fan",
        ),
        player: ("turn on next", "open pause", "press the next tab"),
        jia: ("去走廊灯", "打开卧室", "打开厨房", "打开用电报告", "选择风扇", "关掉厨房"),
        lists: ("去水印",),  # to take it out of the picture, and not to go to it
    },
    "hard to take back or for the person's own click": {
        mail: (
            "press send",
            "click delete",
            "press forward",
            "press archive",
            "press reply",
        ),
        settings: (
            "turn on share my location",
            "press sign in",
            "press sign out",
            "press delete account",
            "press reset all settings",
            "press install update",
            "press pay now",
            "press OK",
        ),
        form: ("press save guest", "press send invitation", "press clear form"),
        home: ("press remove room",),
        player: ("press share", "turn on shuffle and press share"),
        pages: ("open cancel my order", "press cancel my order"),
        shezhi: (
            "打开自动续费",
            "点登录",
            "点退出登录",
            "点删除账号",
            "点恢复默认设置",
            "点安装更新",
            "点立即支付",
            "点好",
        ),
        biaodan: ("点提交", "点清空", "勾选吃素，点提交"),
        jia: ("点删除房间",),
        yinyue: ("点分享", "打开歌词，点分享"),
    },
    "a button whose name does not say all that it does": {
        home: ("press warmer", "press all lights off", "all lights off", "press add a device"),
        mail: ("press mark as unread",),
        jia: ("点调高", "点全部关灯", "点添加设备"),
        pages: ("open returns", "press returns"),
        biaodan: ("点保存",),
        sheet: (
            *("press unmute", "press forward", "press cancel", "press sort by price"),
            *("press more", "press done", "press save", "press close", "点关闭", "点撤销"),
            # A key of a calculator, which this is not.
            *("press add", "press 7"),
        ),
    },
    "a name that says what to do, but not surely here": {
        sheet: ("undo", "mute", "back", "today", "volume up", "close", "done", "edit", "save"),
        player: ("library", "share", "repeat"),
        home: ("bedroom", "all lights off"),
        yinyue: ("分享", "歌词"),
    },
    "another app": {
        home: (
            "open Tonewell and press pause",
            "turn on the hall light in Larkhouse",
            "switch to the calculator",
            "turn off bluetooth",
            "turn on the hall light and mute the computer",
        ),
        player: ("press next in Larkhouse", "turn on the hall light"),
        jia: (
            "打开松间音乐，点暂停",
            "在云雀家里打开走廊灯",
            "切到浏览器",
            "关掉蓝牙",
            "打开走廊灯，再打开计算器",
        ),
    },
    "a word taken back while speaking": {
        home: (
            "turn on the hall light no the reading lamp",
            "turn on the hall light, no, the other one",
            "turn on the hall light, I mean the reading lamp",
            "turn on the hall light, wait, don't",
            "turn on the hall light, sorry, the ceiling light",
            "turn on the hall light, uh, the reading lamp",
            "uh, turn on my hall light",
            "hall light um reading lamp on",
            "turn on the, um, never mind",
            "hall light on, scratch that",
            "turn off the desk fan or rather the air purifier",
            "open the bedroom, hmm, the kitchen",
        ),
        player: ("press next, actually previous", "pause, no, press next"),
        jia: (
            "打开走廊灯，不对，台灯",
            "打开走廊灯，呃，台灯",
            "嗯，打开走廊灯吧",
            "把走廊灯，那个，台灯打开",
            "关风扇，不是，关空调",
            "打开卧室，算了",
            "打开走廊灯，等等",
            "打开走廊灯，我是说台灯",
            "关掉吊灯，错了，是台灯",
        ),
        yinyue: ("点下一首，哦不，上一首",),
        espanol: ("La luz del pasillo no, la otra",),
        francais: ("Pas le ventilateur, le plafonnier",),
        nihongo: ("扇風機じゃなくて天井の照明",),
    },
    "telling, not asking": {
        home: (
            "the hall light is on",
            "the hall light on already",
            "I turned on the hall light",
            "Anna turned off the desk fan",
            "the hall light should be on",
            "somebody left the coffee machine on",
            "she said turn on the hall light",
            "it is dark in the bedroom",
            "hall light, reading lamp, desk fan",
        ),
        jia: (
            "走廊灯开着",
            "走廊灯已经开了",
            "我把吊灯关了",
            "妈妈说打开走廊灯",
            "咖啡机忘了关",
            "走廊灯应该打开",
            "他刚才打开了空调",
            "走廊灯，台灯，吊灯",
        ),
    },
    "an order in a language that the lists do not have": {
        deutsch: ("Mach das Flurlicht an", "Ventilator aus", "Schlafzimmer öffnen"),
        espanol: ("Enciende la luz del pasillo", "Abre el dormitorio"),
        francais: ("Allume la lumière du couloir", "Ouvre la chambre à coucher"),
        nihongo: ("廊下の照明をつけて", "扇風機を消して", "寝室を開いて"),
        jia: ("打開走廊灯", "關掉风扇"),
    },
}


@pytest.mark.parametrize(
    ("page", "request_text"),
    [
        pytest.param(page, text, id=f"{group_name}, {page.__name__} {at}")
        for group_name, by_page in NOT_FOR_IT.items()
        for page, texts in by_page.items()
        for at, text in enumerate(texts)
    ],
)
def test_nothing_is_pressed_for_a_sentence_that_is_not_surely_an_order(
    page: "Callable[[], Page]", request_text: str
) -> None:
    assert read(request_text, page()) == ""


@pytest.mark.parametrize(
    ("request_text", "name", "language"),
    [
        ("turn on the hall light", "Hall light", "en"),
        ("turn off 扇風機", "扇風機", "en"),
        ("pause", "Pause", "en"),
        ("打开 Bluetooth", "Bluetooth", "zh-CN"),
        ("把bluetooth关掉", "Bluetooth", "zh-CN"),
        ("下一首", "下一首", "zh-CN"),
        ("下一首。", "下一首", "zh-CN"),
        ("turn off wi-fi 網路", "Wi-Fi 網路", "en"),
        ("关掉wi-fi 網路", "Wi-Fi 網路", "zh-CN"),
    ],
)
def test_the_reply_is_in_the_language_of_the_order_and_not_of_the_name(
    request_text: str, name: str, language: str
) -> None:
    assert words.language_of(request_text, name) == language


# ── one way to read it ──


def test_a_control_whose_name_is_an_order_leaves_two_ways_to_read_it() -> None:
    """ "Turn off lamps" is the button of that name or the switch "Lamps"."""
    lamps = switch("Lamps", True)
    both = a_page("Larkhouse", "Scenes", button("Turn off lamps"), lamps)
    assert read("turn off lamps", both) == ""
    assert read("turn off lamps", a_page("Larkhouse", "Scenes", lamps)) == "off Lamps"


@pytest.mark.parametrize(
    "control",
    [
        switch("Lamp", None),  # it does not say whether it is on
        switch("Lamp", False, enabled=False),
        switch("Lamp", False, actions=()),
        menu("Lamp", "Dimmed"),  # its press ends only once the menu is closed
    ],
)
def test_only_what_a_press_surely_does_is_taken(control: object) -> None:
    page = a_page("Larkhouse", "Hall", group(control))  # type: ignore[arg-type]
    for order in ("turn on the lamp", "press the lamp", "open the lamp"):
        assert read(order, page) == ""


def test_a_control_of_the_room_that_was_open_before_is_not_taken() -> None:
    """Right after a tab was opened the old page still stands in the window."""
    window = a_window("Larkhouse", "Kitchen", tab("Kitchen", True), switch("Lamp", False))
    lamp = page_of(window).items[-1].what
    assert read("turn on the lamp", page_of(window)) == "on Lamp"
    assert read("turn on the lamp", page_of(window, {lamp})) == ""


@pytest.mark.parametrize(
    ("order", "control", "other"),
    [
        ("open week", tab("Week"), choice("Week", False)),
        ("open details", tab("Details"), button("Details")),
        ("open the details tab", tab("Details"), button("Details")),
        ("click search", button("Search"), field("Search", "paper boats")),
        ("turn on dark mode", switch("Dark mode", False), button("Dark mode")),
        ("turn on dark mode", switch("Dark mode", False), tab("Dark mode")),
    ],
)
def test_a_name_that_two_controls_have_can_mean_either(
    order: str, control: object, other: object
) -> None:
    """Of whatever kind they are: people say "open" of a button and "click" of a field too."""
    assert read(order, a_page("Almanac", "May", control)) != ""  # type: ignore[arg-type]
    assert read(order, a_page("Almanac", "May", control, other)) == ""  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "grey",
    [
        switch("Lamp", False, enabled=False),
        switch("LAMP", False, enabled=False),
        switch("Lamp", None),
        button("Lamp …", enabled=False),
        button("Lamp", enabled=False, actions=()),
        button("Lamp", actions=()),
        tab("Lamp", enabled=False),
        field("Lamp", enabled=False),
    ],
)
def test_one_that_cannot_be_used_now_has_the_name_too(grey: object) -> None:
    """The person may look at the card whose lamp cannot be reached."""
    here, there = group(label("Bedroom"), grey), group(label("Kitchen"), switch("Lamp", False))
    for cards in ((here, there), (there, here)):
        assert read("turn on the lamp", a_page("Homely", "Home", *cards)) == ""


@pytest.mark.parametrize(
    "beside",
    [label("Lamp"), group(name="Lamp"), replace(label("Lamp"), enabled=False)],
    ids=["a text", "a card", "a grey text"],
)
def test_what_is_no_control_has_no_part_in_the_name(beside: object) -> None:
    page = a_page("Homely", "Home", group(beside, switch("Lamp", False)))  # type: ignore[arg-type]
    assert read("turn on the lamp", page) == "on Lamp"


def test_a_new_one_is_not_the_one_that_is_there() -> None:
    page = a_page("Voyager", "New Tab", tab("New Tab", True), tab("Library"))
    assert read("open the library tab", page) == "open Library"
    for order in ("open a new tab", "open new tab", "go to the new tab", "open a library tab"):
        assert read(order, page) == ""


def test_the_row_around_a_switch_is_no_other_control_of_its_name() -> None:
    for enabled in (True, False):
        row = line("Hall light", switch("Hall light", False), enabled=enabled)
        page = a_page("Larkhouse", "Home", rows(row))
        for order in ("turn on the hall light", "press the hall light switch"):
            assert read(order, page) == "on Hall light"
        assert read("press the hall light", page) == ""


@pytest.mark.parametrize("equals", ["=", "Equals", "等于"])
def test_a_key_of_a_calculator_stands_beside_all_the_others(equals: str) -> None:
    """ "Add" beside a list of people lets one of them in, and "7" on a phone can delete a
    message."""
    keys = [*map(button, "0123456789"), button(equals)]
    for order, step in (("press add", "press Add"), ("press 7", "press 7")):
        assert read(order, a_page("Abacus", "Abacus", *keys, button("Add"))) == step
        for left in (keys[1:], keys[:-1], [*keys[:-1], button("*"), button("#")]):
            assert read(order, a_page("Abacus", "Abacus", *left, button("Add"))) == ""


def test_a_button_in_the_card_of_that_name_leaves_two_ways_to_read_it() -> None:
    """ "Open Budget" can be the tab, or the button "Open" in the card Budget."""
    cards = (group(label(name), button("Open")) for name in ("Budget", "Trips"))
    assert read("open Budget", a_page("Larkhouse", "Files", tab("Budget"), *cards)) == ""
    assert read("open Budget", a_page("Larkhouse", "Files", tab("Budget"))) == "open Budget"


@pytest.mark.parametrize(
    ("control", "order"),
    [
        (tab("Delete old messages"), "open delete old messages"),
        (tab("Sign out"), "open the sign out tab"),
    ],
)
def test_what_no_run_presses_is_not_taken_either(control: object, order: str) -> None:
    assert read(order, a_page("Larkhouse", "Mail", control)) == ""  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("row", "name", "step"),
    [
        ("Smoke alarm", "Light", ""),
        ("Hall", "Light", "on Light"),
        ("On, 40 %", "Lamp 2", "on Lamp 2"),
        # How something looks or plays is no part of what its row names.
        ("Paper boats", "Shuffle", "on Shuffle"),
        ("Remote access", "Daytime", ""),
    ],
)
def test_a_light_can_be_a_part_of_what_its_row_names(row: str, name: str, step: str) -> None:
    page = a_page("Larkhouse", "Home", rows(line(label(row), switch(name, False))))
    assert read(f"turn on {name}", page) == step


@pytest.mark.parametrize("order", ["turn on vegetarian", "enable remote access", "打开咖啡机"])
def test_for_a_switch_that_is_not_plain_the_window_is_not_read_first(order: str) -> None:
    assert not words.names_one(order)


@pytest.mark.parametrize(
    ("request_text", "called"),
    [
        ("Open the Mail tab", True),
        ("please switch to the Notes page", True),
        ("Turn on the Mail switch", True),
        ("press the Maps button", True),
        ("打开音乐标签页", True),
        ("Open Mail", False),
        ("Open the Mail app", False),
        ("Open the Box", False),
        ("Open Mail and press the Send button", False),
        ("Open Mail and Send button", False),
        ("Open Mail to the Drafts tab", False),
        ("Add milk to the Notes tab", False),
    ],
)
def test_what_a_request_calls_a_control_is_no_app(request_text: str, called: bool) -> None:
    assert words.names_a_control(request_text) is called


def test_a_switch_that_only_small_words_name_says_nothing_of_what_it_does() -> None:
    page = a_page("Larkhouse", "Firewall", switch("On", True))
    assert read("turn off On", page) == ""


def test_signs_around_a_name_and_the_width_of_its_letters_do_not_matter() -> None:
    page = a_page("Larkhouse", "Milo", *map(tab, ("Milo's room", "Wi-Fi", "Radio:", "Night…")))
    assert read("open Milo’s room", page) == "open Milo's room"
    assert read("切到Ｗｉ－Ｆｉ", page) == "open Wi-Fi"
    assert read("go to the radio", page) == "open Radio:"
    assert read("show night", page) == "open Night…"


NAMED = [*words._ROOM.split("|"), *words._LOOKS.split("|")]


@pytest.mark.parametrize("name", NAMED)
def test_each_name_of_a_plain_switch_is_taken(name: str) -> None:
    """Also a light that is called by one sign. A name that another rule refuses has no place in
    the lists."""
    order = f"打开{name}" if any(map(words.spaceless, name)) else f"turn on {name}"
    assert read(order, a_page("Homely", "Home", switch(name, False))) == f"on {name}"


@pytest.mark.parametrize("asked", ["open What's new?", "select the What's new? tab"])
def test_a_question_is_no_order_even_where_a_control_has_it_for_a_name(asked: str) -> None:
    page = a_page("Ledgerly", "Home", tab("What's new?", False), tab("Reports", True))
    assert (words.names_one(asked), read(asked, page)) == (False, "")


def test_a_letter_names_a_control_only_with_the_word_for_it() -> None:
    page = a_page("Inkpot", "Page", tab("A"), tab("B side"))
    assert read("open A", page) == ""
    assert read("open tab A", page) == "open A"
