"""What a short request asks for when each of its words is known: done without the decision model.

:func:`read` takes a request only when it is the whole name of one control of the window, one verb,
and else only small words of the lists here. One word more, and there is no plan: "turn on the hall
light when Anna comes" is not read as half of it, and two controls in one sentence are for the
decision model. A button whose name is an act, such as "Pause", needs no verb. Whether a request
can be one of these is known before the window is read (:func:`names_one`).

Nobody judges such a step again, so only a tab, an ordinary button and a plain switch are used so: a
button whose name is one of :data:`_ORDINARY`, a key of a calculator (:data:`_KEYS`), and a switch for
a light or for how something looks or plays, of whose name each word is known (:data:`_ROOM`,
:data:`_LOOKS`, :data:`_AROUND`).
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from typing import Iterator, Mapping

from kiro_crew.computer_use.desktop_agent.page import (
    BUTTON,
    CHOICE,
    LINK,
    ROW_ROLES,
    SWITCH,
    TEXT,
    WAY,
    Item,
    Page,
    named_whole,
    spaceless,
)
from kiro_crew.computer_use.desktop_agent.plan import OFF, ON, OPEN, PRESS, Plan, Step, parts

#: A request of more words and signs than this is read no further.
_MOST = 40
#: The verb of a request that is only the name of an act.
_ACT = "act"
#: What each verb does with each kind of control. A pair that is not here gives no step.
_DOES = {
    _ACT: {BUTTON: PRESS, LINK: OPEN},
    "on": {SWITCH: ON},
    "off": {SWITCH: OFF},
    "press": {BUTTON: PRESS, CHOICE: ON, LINK: OPEN, WAY: OPEN},
    "open": {LINK: OPEN, WAY: OPEN, CHOICE: ON},
    "choose": {CHOICE: ON, LINK: OPEN, WAY: OPEN},
}
_VERBS = {
    "on": "turn on|switch on|enable|activate|tick|打开|开启|启用|勾选|勾上|开",
    "off": "turn off|switch off|disable|deactivate|untick|uncheck|关闭|关掉|关上|停用|禁用|取消勾选|关",
    "press": "press|click|click on|tap|tap on|hit|点击|点一下|点|单击|按一下|按下|按",
    "open": "open|open up|go to|go back to|switch to|show|show me|到|切到|切换到|转到|进入|回到|显示|点开",
    "choose": "select|choose|pick|选择|选中|选",
}
#: What a verb is only behind the name, as in "turn the lamp off". Before one it says where
#: something is: "turn off notifications on mobile".
_BEHIND = {"behind on": "on", "behind off": "off"}
#: What stands before a name whose verb follows it: "turn the lamp off", "把灯关掉".
_OPENERS = "turn|switch|把|将"
_SMALL = (
    "please|pls|now|right now|for me|thanks|thank you|cheers|"
    "请|麻烦|帮我|给我|替我|现在|马上|快|一下|下|吧|啊|谢谢|,|.|;|!|、"
)
#: The small words that stand only before a name. Behind one they say that more was to come:
#: "turn on the hall light so that". "A" is none: it asks for any one, or for one more.
_AHEAD = (
    "the|my|our|this|that|hey|okay|so|"
    "can you|could you|would you|will you|i'd like|i would like|i want|i need|"
    "那个|这个|那|我的|你能不能|能不能|可以|能|我要|我想|我想要"
)
_KINDS = {
    "switch|toggle|checkbox|check box|box|option|setting|开关|复选框|选项|那个开关|这个开关|那个选项": (
        SWITCH,
        CHOICE,
    ),
    "button|key|按钮|键|那个按钮|这个按钮|那个键": (BUTTON,),
    "tab|page|section|view|标签页|标签|页面|页|那个标签页|那个标签|那个页面|那一页|那页": (
        LINK,
        WAY,
    ),
}
#: The names that say by themselves what is to be done. "Shuffle" is none: on, or off?
_ACTS = (
    "play|pause|next|previous|next song|previous song|next track|previous track|next page|"
    "previous page|next day|previous day|next week|previous week|next month|previous month|"
    "next year|previous year|zoom in|zoom out|rotate left|rotate right|show more|show less|expand|"
    "collapse|expand all|collapse all|show details|hide details|new tab|new window|new note|"
    "new message|new folder|new document|new chat|refresh|reload|minimize|"
    "播放|暂停|下一首|上一首|下一曲|上一曲|下一页|上一页|下一天|上一天|下一周|上一周|下个月|上个月|"
    "放大|缩小|向左旋转|向右旋转|显示更多|收起|展开|全部展开|全部折叠|显示详情|隐藏详情|新标签页|新窗口|"
    "新建备忘录|新建邮件|新建文件夹|新建文稿|刷新|最小化"
)
#: The buttons whose whole name says all that a press does, wherever they stand: it shows something,
#: goes on or back, or begins something empty. Not "Save", which can put an edit before everybody, not
#: "Close", which can end a ticket or sell a share, not "Cancel" and "撤销", which can end a contract
#: or withdraw a request, and not "Unmute", after which others hear the person.
_ORDINARY = (
    f"{_ACTS}|first page|last page|today|actual size|fit width|fit page|"
    "fit to page|fit to window|flip horizontal|flip horizontally|flip vertical|flip vertically|"
    "details|info|get info|quick look|help|settings|history|home|search|edit|copy|"
    "attach file|attach files|undo|redo|back|go back|mute|shuffle|repeat|volume up|volume down|"
    "maximize|full screen|enter full screen|exit full screen|rewind|skip back|show sidebar|"
    "hide sidebar|toggle sidebar|"
    "首页|末页|今天|实际大小|适合宽度|适合页面|水平翻转|垂直翻转|详情|简介|信息|"
    "快速查看|帮助|设置|历史记录|主页|搜索|编辑|复制|添加附件|重做|后退|返回|静音|"
    "随机播放|循环播放|最大化|全屏|进入全屏|快进|快退|显示边栏|隐藏边栏|显示侧边栏|隐藏侧边栏"
)
#: The keys of a calculator, which are that only beside all the others (:func:`_calculates`):
#: elsewhere "Add" can let a person into a group, and "7" can delete a message.
_KEYS = (
    "0|1|2|3|4|5|6|7|8|9|+|-|−|×|*|÷|/|=|add|subtract|multiply|divide|equals|plus|minus|point|"
    "percent|change sign|all clear|加|减|乘|除|等于"
)
#: What a plain switch is for: it changes only what the person sees or hears while it is on, and
#: the same switch takes it back. Of any other the name alone does not say what it does. First the
#: things of a room. In a row that says "Smoke alarm" a light can be a part of that.
_ROOM = (
    "light|lights|lighting|lamp|lamps|bulb|chandelier|flashlight|backlight|fan|blinds|curtain|"
    "curtains|air conditioner|air conditioning|air purifier|humidifier|dehumidifier|"
    "灯|照明|风扇|窗帘|空调|空气净化器|净化器|加湿器|除湿机|背光"
)
#: Then how something looks or plays, whatever its row is called.
_LOOKS = (
    "dark mode|light mode|night mode|dark theme|light theme|dark background|dark appearance|"
    "true tone|high contrast|increase contrast|transparency|reduce transparency|animation|"
    "animations|wallpaper|background graphics|accent color|accent colour|auto-brightness|"
    "larger text|large text|smooth scrolling|compact mode|compact view|zen mode|"
    "bold|italic|italics|underline|strikethrough|strike through|subscript|superscript|bullets|"
    "bullet list|bulleted list|numbered list|numbering|checklist|align left|align right|"
    "align center|align centre|left align|right align|center align|justify|fully justify|wrap text|"
    "text wrap|text wrapping|word wrap|line wrap|line wrapping|soft wrap|"
    "line numbers|line endings|whitespace|trailing spaces|current line|indent guides|"
    "matching brackets|minimap|overview map|right margin|margins|code folding|match case|"
    "case sensitive|match whole word|whole word|whole words|regular expression|"
    "regular expressions|regex|page numbers|week numbers|header row|headers and footers|gridlines|"
    "grid lines|show grid|grid pattern|ruler|rulers|snap to grid|page breaks|formula bar|autofilter|"
    "toolbar|toolbars|status bar|menu bar|title bar|tab bar|bookmarks bar|sidebar|"
    "side bar|side panel|preview pane|navigation pane|scroll bar|scroll bars|scrollbars|thumbnail|"
    "thumbnails|full screen|fullscreen|split view|list view|icon view|grid view|"
    "gallery view|column view|reading view|reader view|reading mode|reader mode|two pages|"
    "facing pages|continuous scroll|always on top|keep on top|fit to page|fit to window|"
    "picture in picture|mini player|theater mode|"
    "shuffle|autoplay|auto-play|crossfade|equalizer|equaliser|sound effects|trim silence|"
    "lyrics|subtitles|closed captions|unread only|only unread|show weekends|"
    "fahrenheit|celsius|metric units|"
    "深色模式|浅色模式|暗色模式|夜间模式|黑暗模式|护眼模式|深色主题|浅色主题|深色外观|夜览|原彩|"
    "高对比度|增强对比度|透明效果|透明度|降低透明度|动画|壁纸|强调色|自动亮度|大字体|平滑滚动|"
    "紧凑模式|紧凑视图|加粗|粗体|斜体|下划线|上标|下标|项目符号|编号|左对齐|右对齐|居中|"
    "居中对齐|两端对齐|自动换行|行号|换行符|当前行|缩进线|区分大小写|全字匹配|正则表达式|页码|周数|"
    "标题行|页眉和页脚|网格|网格线|标尺|页边距|分页符|编辑栏|自动筛选|工具栏|状态栏|菜单栏|标题栏|"
    "标签栏|格式栏|书签栏|边栏|侧边栏|侧栏|滚动条|缩略图|打印预览|全屏|分屏|列表视图|图标视图|"
    "网格视图|分栏视图|阅读视图|阅读模式|双页|连续滚动|窗口置顶|画中画|迷你播放器|随机播放|循环播放|"
    "单曲循环|自动播放|交叉淡化|均衡器|音效|歌词|字幕|只看未读|显示周末|华氏度|摄氏度"
)
#: What can stand beside that: where a light is, how it is set, and words that only lead up to it.
_AROUND = (
    "show|hide|display|use|enable|always|automatically|highlight|the|in|my|only|effects|on|off|%|:|,|"
    "hall|hallway|corridor|kitchen|bedroom|living room|dining room|bathroom|shower|toilet|office|"
    "study|library|playroom|nursery|laundry room|guest room|garden|yard|porch|patio|balcony|terrace|"
    "garage|driveway|attic|loft|basement|cellar|stairs|staircase|entrance|lobby|desk|table|floor|"
    "ceiling|wall|window|door|shelf|cabinet|closet|counter|mirror|bed|bedside|sofa|reading|night|"
    "fairy|string|tree|front|back|left|right|top|bottom|upper|lower|main|big|small|little|outdoor|"
    "indoor|outside|inside|standing|hanging|pendant|"
    "显示|隐藏|使用|启用|始终|总是|自动|突出显示|高亮|我的|的|效果|开|关|已开启|已关闭|"
    "走廊|过道|客厅|厨房|卧室|主卧|次卧|房间|客房|浴室|卫生间|洗手间|厕所|花园|院子|阳台|露台|书房|"
    "书桌|餐厅|餐桌|玄关|门厅|门口|楼梯|车库|地下室|阁楼|办公室|床头|床边|窗边|床|桌|吊|台|落地|壁|"
    "顶|吸顶|射|筒|夜|阅读|氛围|装饰|室内|室外|户外|左|右|前|后|上|下|大|小|主"
)

_Units = tuple[str, ...]


def _units(text: str) -> _Units:
    """*text* in its words and signs, in order. Where words are written without spaces, each
    sign is one."""
    out: "list[str]" = []
    word = ""
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'").replace("。", ".") + " "
    for char in text:
        if (char.isalnum() or word and char == "'") and not spaceless(char):
            word += char
            continue
        out += filter(None, (word, "" if char.isspace() else char))
        word = ""
    return tuple(out)


def _table(phrases: "Mapping[str, str]") -> "dict[_Units, str]":
    return {_units(one): what for what, text in phrases.items() for one in text.split("|")}


_KNOWN = _table(
    {"": _SMALL, "ahead": _AHEAD, "opener": _OPENERS, "behind on": "on", "behind off": "off"}
    | _VERBS
    | {kind: kind for kind in _KINDS}
)
_PLAIN = _table({"room": _ROOM, "look": _LOOKS, "": _AROUND})
_LONGEST = max(map(len, (*_KNOWN, *_PLAIN)))
_BUTTONS = frozenset(map(_units, _ORDINARY.split("|")))
_KEYPAD = frozenset(map(_units, _KEYS.split("|")))
_EQUALS = frozenset(map(_units, ("=", "equals", "等于")))
_SAYS_IT = frozenset(map(_units, _ACTS.split("|")))
#: To select these is to select all there is, and not to open the tab of that name.
_EVERYTHING = frozenset(map(_units, ("all", "everything", "全部", "所有")))


def _known(said: _Units, phrases: "Mapping[_Units, str]" = _KNOWN) -> "list[str] | None":
    """What each of the *phrases* in *said* is, the longest first, or ``None`` when a word is in
    none of them."""
    got, at = [], 0
    while at < len(said):
        ends = (end for end in range(at + _LONGEST, at, -1) if said[at:end] in phrases)
        end = next(ends, at)
        if end == at:
            return None
        got.append(phrases[said[at:end]])
        at = min(end, len(said))
    return [what for what in got if what]


def _order(request: str) -> _Units:
    """The words of *request*, or none where it is long or asks something."""
    said = _units(request)
    return () if len(said) > _MOST or "?" in said else said


def _verb(before: "list[str]", name: _Units, after: "list[str]") -> "str | None":
    """The one verb of a request, by what stands before a *name* and after it. ``""`` when it has
    none, and ``None`` when it cannot be read as one."""
    if "ahead" in after:
        return None
    verbs = [what for what in before if what not in _KINDS and what != "ahead"]
    verbs += [_BEHIND.get(what, what) for what in after if what not in _KINDS]
    if not verbs:
        return _ACT if name in _SAYS_IT else ""
    if verbs[0] == "opener":
        del verbs[0]
        if not verbs:
            return ""
    if verbs == ["choose"] and name in _EVERYTHING and _KINDS.keys().isdisjoint(before + after):
        return None
    return verbs[0] if len(verbs) == 1 and verbs[0] in _DOES else None


def _meant(item: Item, name: _Units, kinds: "set[str]") -> bool:
    """Whether a request that says *name* and these *kinds* of a control can mean *item*."""
    if any(item.kind not in _KINDS[kind] for kind in kinds):
        return False
    # One letter can be a word of the sentence, so a tab of that name has to be called one. Which
    # buttons and switches of one sign count, such as "7" and "灯", is for :func:`ordinary`.
    return len("".join(name)) > 1 or bool(kinds) or item.kind in (SWITCH, BUTTON)


def _step(verb: str, item: Item) -> "Step | None":
    how = _DOES[verb].get(item.kind)
    if how is None and verb == "press" and item.kind == SWITCH:
        how = OFF if item.on else ON
    return None if how is None else Step(how, item)


def _plain(said: _Units) -> "list[str] | None":
    """What the words of a plain switch in *said* are for, or ``None`` when it has any other word.
    Numbers count for nothing: "Lamp 2", "40 %"."""
    return _known(tuple(one for one in said if not one.isdigit()), _PLAIN)


def _calculates(page: Page) -> bool:
    """Whether *page* is that of a calculator. A phone has a button for each digit as well."""
    return page.keypad and any(_units(one.name) in _EQUALS for one in page.of(BUTTON))


def ordinary(item: Item, page: Page) -> bool:
    """Whether nobody has to judge what *item* of *page* does: a tab, a button whose name says all
    that a press does, or a plain switch. Not the tab "New Tab": who opens a new one wants another.
    """
    name = _units(item.name)
    if item.kind == SWITCH:
        what = _plain(name) or ()
        return "look" in what or "room" in what and _plain(_units(item.row)) is not None
    if item.tab:
        return name not in _SAYS_IT
    return item.kind == BUTTON and (name in _BUTTONS or name in _KEYPAD and _calculates(page))


def language_of(request: str, name: str) -> str:
    """The language of a *request* that :func:`read` took for the control *name*, as a code of the
    reply setting: that of the words around the name, which can be in another one."""
    its = _units(name)
    around = [one for one in Counter(_units(request)) - Counter(its) if one[0].isalpha()]
    return "zh-CN" if any(spaceless(one[0]) for one in around or its) else "en"


def _named(request: str) -> "Iterator[tuple[str, _Units, list[str]]]":
    """Each way to read *request* as a verb and one name: these two, and what else it says."""
    said = _order(request)
    heads = [(at, got) for at in range(len(said)) if (got := _known(said[:at])) is not None]
    tails = [(at + 1, _known(said[at + 1 :])) for at in range(len(said))]
    for at, before in heads:
        for end, after in tails:
            if after is not None and at < end and (verb := _verb(before, said[at:end], after)):
                yield verb, said[at:end], before + after


def names_one(request: str) -> bool:
    """Whether *request* can be one for :func:`read`, as far as its words tell without a window."""
    return any(verb not in ("on", "off") or _plain(name) for verb, name, _ in _named(request))


def names_a_control(request: str) -> bool:
    """Whether *request* says of the one thing it names that it is a control, and so no app: "open
    the Mail tab". In "open Mail and press the Send button" the app is an app."""
    return any(
        not _KINDS.keys().isdisjoint(said)
        and all((word,) not in _KNOWN for word in name)
        and parts(" ".join(name)) == 1
        for _, name, said in _named(request)
    )


def read(request: str, page: Page) -> "Plan | None":
    """What *request* asks for in *page*, or ``None`` where a word is not known, where it can be
    read in two ways or mean two controls, or where the control is none that a run may use on the
    words alone."""
    said = _order(request)
    readings: "set[tuple[str, str]]" = set()
    for item in page.items:
        if item.kind == TEXT and not item.barred:
            continue
        name = _units(item.name.rstrip(" .…:："))
        for at in range(len(said) - len(name) + 1) if name else ():
            if said[at : at + len(name)] != name:
                continue
            if name[0][0].isdigit() and said[at - 1 : at] in ((".",), (",",)):
                continue  # ".5" is not the key 5
            before, after = _known(said[:at]), _known(said[at + len(name) :])
            if before is None or after is None or (verb := _verb(before, name, after)) is None:
                continue
            meant = _meant(item, name, _KINDS.keys() & {*before, *after})
            if item.role in ROW_ROLES and (verb in ("on", "off") or not meant):
                continue  # nobody turns a row on: it stands around the switch of its name
            # Any other control of that name counts, also where the verb is not for its kind: "open
            # Details" can be the button as well as the tab. So does one that is greyed out now.
            readings.add((verb if meant else "", item.key))
    if len(readings) != 1:
        return None
    [(verb, key)] = readings
    step = _step(verb, page.at(key)) if verb else None
    if step is None or step.refused or not step.possible or not ordinary(step.item, page):
        return None
    # "Open Budget" can be the button "Open" in the row of that name.
    in_rows = (one for one in page.of(SWITCH, CHOICE, BUTTON, LINK) if one.of)
    if any(named_whole(one, request) for one in in_rows):
        return None
    return Plan((step,), ends=True, by_words=True)


__all__ = ["language_of", "names_a_control", "names_one", "ordinary", "read"]
