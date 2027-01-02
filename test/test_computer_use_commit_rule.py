"""Which Computer Use calls commit something, and that Approve for me leaves those to a card.

The rule (``desktop_agent/items.py``) is read on the session's last reading of the window
(``computer_use/commit_rule.py``).
"""

from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.computer_use import commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import what_changed
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import (
    AX_PICK_ACTION,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    AppRef,
    ElementRec,
    Snapshot,
)

CHAT = "com.apple.MobileSMS"
PRESS = ("AXPress",)


@pytest.fixture(autouse=True)
def fresh_index():
    cu_index.reset_shared_index()
    yield
    cu_index.reset_shared_index()


@pytest.fixture(autouse=True)
def no_hit_test(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The readings here are of no real window. ``test_computer_use_point_click.py`` has one."""
    no_answer = SimpleNamespace(point_target=lambda *_, **__: "It did not answer.")
    _floor_monkeypatch.setattr(commit_rule, "get_shared_service", lambda: no_answer)
    _floor_monkeypatch.setattr(commit_rule, "_may_look", lambda _app: True)


def _button(index: int, title: str, **more) -> ElementRec:
    return ElementRec(index=index, role="AXButton", title=title, actions=PRESS, **more)


def _field(index: int, title: str, **more) -> ElementRec:
    return ElementRec(index=index, role="TextField", title=title, **more)


def _read(
    *records: ElementRec,
    session: str = "s",
    bundle: str = "",
    title: str = "",
    window: int = 1,
    cut: tuple[ElementRec, ...] = (),
    bounds: "tuple[float, float, float, float] | None" = None,
    **more,
) -> None:
    """The last reading of a window. *cut* is what its reply had no room for."""
    app = AppRef(name="Shop", pid=7, bundle_id=bundle, window_id=window, window_title=title)
    snap = Snapshot(
        app=app,
        elements=records,
        walked=(*records, *cut) if cut else (),
        window_title=title,
        window_bounds=bounds,
        captured_at=time.monotonic(),
        **more,
    )
    cu_index.get_shared_index().put(snap, session_key=session)


def _commits(tool: str = "computer_click", **args) -> bool:
    return commit_rule.commits("s", tool, {"app": "Shop", **args})


def _on(monkeypatch, system: str) -> None:
    monkeypatch.setattr(commit_rule, "platform_id_for_current_os", lambda: system)


@pytest.mark.parametrize(
    "name",
    ["Send", "Pay now", "Delete row", "Force push", "Terminate", "Revoke", "发送", "Löschen"],
)
def test_a_click_that_commits(name):
    _read(_button(1, "Preview"), _button(4, name))
    assert _commits(element_index=4)
    assert _commits("computer_perform_action", element_index=4, action="AXPress")
    assert not _commits(element_index=1)
    assert not _commits("computer_scroll", element_index=4, direction="down")


@pytest.mark.parametrize("name", ["Next", "Next month", "Dana", "Zoom in", "Reply", "Reset zoom"])
def test_a_click_that_only_looks_or_moves_on(name):
    _read(_button(1, "Preview"), _button(4, name))
    assert not _commits(element_index=4)


def test_a_yes_counts_only_beside_what_it_agrees_to():
    _read(_button(4, "OK"))
    assert not _commits(element_index=4)
    _read(_button(4, "OK"), title="Delete 3 files?")
    assert _commits(element_index=4)


def test_every_window_the_name_can_mean_counts():
    _read(_button(4, "Send"))
    _read(_button(4, "Preview"), window=2)
    assert _commits(element_index=4)
    _read(_button(4, "Preview"))
    assert not _commits(element_index=4)
    # The app of that very name, and no other window that only speaks of it.
    downloads = AppRef(name="Files", pid=9, window_id=9, window_title="Shop downloads")
    snap = Snapshot(app=downloads, elements=(_button(4, "Send"),), captured_at=time.monotonic())
    cu_index.get_shared_index().put(snap, session_key="s")
    assert not _commits(element_index=4)
    # A name only the platform's driver can read, as the Mac's window number is.
    _read(_button(4, "Preview"), window=3)
    _read(_button(4, "Send"), window=8)
    assert not commit_rule.commits("s", "computer_click", {"app": "Shop#3", "element_index": 4})
    _read(_button(4, "Send"), window=3)
    assert commit_rule.commits("s", "computer_click", {"app": "Shop#3", "element_index": 4})
    assert not commit_rule.commits("other", "computer_click", {"app": "Shop", "element_index": 4})


def test_opening_the_menu_of_a_button_presses_nothing():
    _read(_button(4, "Delete"))
    assert not _commits(element_index=4, mouse_button="right")
    for action in ("AXShowMenu", "AXScrollToVisible", "expand", "showmenu"):
        assert not _commits("computer_perform_action", element_index=4, action=action)
    assert _commits(element_index=4, mouse_button="left")


@pytest.mark.parametrize("name", ["", "Send"])
def test_the_text_in_a_button_presses_the_button(name):
    menu = ("AXShowMenu", "AXScrollToVisible")
    text = ElementRec(index=5, role="AXStaticText", value=name, depth=2, actions=menu)
    _read(_button(4, "Send", depth=1), text)
    assert _commits(element_index=5)
    _read(_button(4, "Send", depth=1), replace(text, depth=1))
    assert not _commits(element_index=5)


@pytest.mark.parametrize(("own", "outer"), [((), ()), (PRESS, ()), (PRESS, PRESS)])
def test_a_click_can_press_each_control_near_around_the_one_it_names(own, outer):
    send = ElementRec(index=4, role="AXButton", title="Send", depth=2, actions=outer)
    text = ElementRec(index=5, role="AXStaticText", value="Send", depth=3, actions=own)
    row = ElementRec(index=3, role="AXRow", title="Draft", depth=1, actions=PRESS)
    _read(row, send, text)
    assert _commits(element_index=5)
    _read(row, replace(send, title="Preview"), text)
    assert not _commits(element_index=5)
    # The Mac driver goes no further than three.
    boxes = [ElementRec(index=n, role="AXGroup", depth=n) for n in (5, 6, 7)]
    _read(replace(send, depth=4), *boxes, replace(text, index=8, depth=8))
    assert not _commits(element_index=8)
    _read(replace(send, depth=4), *boxes[:2], replace(text, index=8, depth=8))
    assert _commits(element_index=8)


@pytest.mark.parametrize(
    "around",
    [
        dict(role="AXWindow", actions=("AXRaise",)),
        dict(role="AXGroup", subrole="AXApplicationDialog", actions=PRESS),
        dict(role="alert"),
        dict(role="Window"),
    ],
    ids=lambda around: around["role"] + around.get("subrole", ""),
)
def test_a_click_is_no_press_of_the_window_or_dialog_it_is_in(around):
    dialog = ElementRec(index=1, title="Delete project", depth=1, **around)
    text = ElementRec(index=4, role="AXStaticText", value="Two files", depth=2)
    _read(dialog, _button(2, "Cancel", depth=2), _button(3, "OK", depth=2), text)
    assert not _commits(element_index=2) and not _commits(element_index=4)
    # What a yes there agrees to is still said by the title.
    assert _commits(element_index=3)


@pytest.mark.parametrize(
    ("page", "actions", "commits"),
    [(True, PRESS, True), (True, ("AXShowMenu",), False), (False, ("AXShowMenu",), True)],
)
def test_a_part_of_a_page_is_pressed_only_where_it_lists_the_press(page, actions, commits):
    """The Mac driver tries the press on what is around an element of an app, listed or not."""
    top = ElementRec(index=0, role="AXWebArea" if page else "AXWindow")
    box = ElementRec(index=1, role="AXGroup", title="Send", depth=1, actions=actions)
    text = ElementRec(index=2, role="AXStaticText", value="now", depth=2)
    _read(top, box, text, _button(3, "Preview", depth=1))
    assert _commits(element_index=2) is commits


@pytest.mark.parametrize("role", ["AXButton", "AXLink", "AXMenuItem", "AXGroup"])
@pytest.mark.parametrize("woken", [False, True])
def test_the_first_press_in_a_page_of_chrome_can_press_what_lists_no_press_yet(role, woken):
    """Until then nothing in the page lists one, and the driver's press makes the page do so."""
    menu = ("AXShowMenu", "AXScrollToVisible")
    tab = _button(1, "New tab", depth=1)
    page = ElementRec(index=2, role="AXWebArea", title="Mail", depth=1)
    send = ElementRec(
        index=3, role=role, title="Send", depth=2, actions=menu, frame=(10, 10, 80, 20)
    )
    text = ElementRec(
        index=4, role="AXStaticText", value="Send", depth=3, actions=menu, frame=(20, 12, 40, 16)
    )
    other = _button(5, "Preview", depth=2, frame=(100, 10, 80, 20))
    other = other if woken else replace(other, actions=menu)
    _read(tab, page, send, text, other, bounds=(500, 400, 300, 200))
    # Where the page lists its presses, a group that lists none gets none.
    commits = not (woken and role == "AXGroup")
    assert _commits(element_index=4) is commits and _commits(x=530, y=420) is commits
    assert not _commits(element_index=5) and not _commits(x=620, y=420)


@pytest.mark.parametrize("role", ["checkbox", "textfield", "listitem", "statictext"])
@pytest.mark.parametrize(
    ("around", "commits"), [("landmark", False), ("grouping", False), ("button", True)]
)
def test_a_named_part_of_a_linux_page_that_lists_no_press_is_none(role, around, commits):
    """Linux never lists the press as a Mac does, so there nothing says that the page is asleep."""
    page = ElementRec(index=1, role="webarea", title="Shop", depth=1)
    part = ElementRec(index=2, role=around, title="Delete rows", depth=2, frame=(0, 0, 90, 90))
    inner = ElementRec(
        index=3, role=role, title="Gift", depth=3, actions=("press",), frame=(10, 10, 20, 20)
    )
    _read(page, part, inner, bounds=(0, 0, 200, 200))
    assert _commits(element_index=3) is commits and _commits(x=15, y=15) is commits
    # One that lists a press gets the click on what is in it. To open its menu is none.
    for action, asks in (("press", True), ("showmenu", commits)):
        _read(page, replace(part, actions=(action,)), inner, bounds=(0, 0, 200, 200))
        assert _commits(element_index=3) is asks and _commits(x=15, y=15) is asks


#: The name of what takes a press in a page, and whether it is an act there.
_SAID = [
    ("Anna Lee 2h I will send you the slides after the meeting", False),
    ("Your order has shipped and will arrive Monday", False),
    ("Send", True),
    ("Delete project", True),
    ("Delete this conversation permanently", True),
    ("删除奶奶的生日视频", True),
]


@pytest.mark.parametrize("described", [False, True], ids=["title", "description"])
@pytest.mark.parametrize(
    ("role", "press"),
    [
        *(("AXGroup", "AXPress"), ("AXLink", "AXPress")),
        *(("article", "press"), ("section", "press"), ("panel", "press")),
        *(("Group", "press"), ("Custom", "press")),
    ],
)
@pytest.mark.parametrize(("says", "asks"), _SAID)
def test_what_a_part_of_a_page_is_called_is_an_act_by_what_stands_first(
    role, press, described, says, asks
):
    """A post or a row that takes a press often has its whole text as its name."""
    mac = role.startswith("AX")
    page = ElementRec(index=1, role="AXWebArea" if mac else "document", depth=1)
    name = dict(value=says, described=True) if described else dict(title=says)
    post = ElementRec(2, role, actions=(press,), depth=2, frame=(0, 0, 90, 90), **name)
    text = ElementRec(
        3, "AXStaticText" if mac else "label", title="2h", depth=3, frame=(10, 10, 20, 20)
    )
    _read(page, post, text, bounds=(500, 400, 300, 200))
    for how in ({"element_index": 2}, {"element_index": 3}, {"x": 515, "y": 415}):
        assert _commits(**how) is asks, how


@pytest.mark.parametrize("role", ["AXButton", "button", "Button", "AXMenuItem", "MenuItem"])
def test_a_button_and_a_menu_item_count_by_an_act_anywhere_in_their_name(role):
    _read(ElementRec(2, role, title="Click here to send the message", actions=("press", *PRESS)))
    assert _commits(element_index=2)


@pytest.mark.parametrize(
    ("outer", "inner", "name"),
    [
        ("SplitButton", "Button", "More options"),
        ("SplitButton", "MenuButton", "More options"),
        ("AXMenuItem", "AXMenuItem", "Copy Link"),
    ],
)
def test_a_button_in_another_one_is_judged_by_its_own_name(outer, inner, name):
    around = ElementRec(index=1, role=outer, title="Send", actions=PRESS)
    for own, commits in ((name, False), ("Delete", inner != "MenuButton"), ("", True)):
        _read(around, ElementRec(index=2, role=inner, title=own, depth=1, actions=PRESS))
        assert _commits(element_index=2) is commits, own
    assert _commits(element_index=1)


def test_a_mac_button_that_lists_no_press_can_press_what_it_is_in():
    more = ElementRec(index=2, role="AXButton", title="More", depth=1, actions=("AXShowMenu",))
    _read(_button(1, "Send"), more)
    assert _commits(element_index=2)
    _read(_button(1, "Send"), replace(more, actions=PRESS))
    assert not _commits(element_index=2)


def test_an_ok_agrees_to_what_its_dialog_is_called():
    def read(name: str) -> None:
        dialog = ElementRec(index=1, role="dialog", title=name, depth=1)
        ok = ElementRec(index=3, role="Button", title="OK", depth=2)
        _read(dialog, _field(2, "Project name", focused=True, depth=2), ok, title="Projects")

    read("Delete project?")
    assert _commits(element_index=3) and _commits("computer_press_key", key="Return")
    read("New project")
    assert not _commits(element_index=3) and not _commits("computer_press_key", key="Return")


def test_a_number_field_takes_its_delete_for_a_digit():
    count = ElementRec(index=2, role="spinbutton", title="Quantity", focused=True)
    _read(replace(count, traits=("editable",)))
    assert not _commits("computer_press_key", key="Delete")
    _read(count)
    assert _commits("computer_press_key", key="Delete")


@pytest.mark.parametrize(
    ("program", "sends", "deletes"),
    [("OUTLOOK.EXE", True, True), ("explorer.exe", False, True), ("notepad.exe", False, False)],
)
def test_alt_and_s_sends_in_outlook_and_ctrl_and_d_deletes(program, sends, deletes, monkeypatch):
    """In Explorer Ctrl+D deletes the file that is picked."""
    _on(monkeypatch, PLATFORM_WINDOWS)
    _read(ElementRec(index=2, role="Document", focused=True, traits=("editable",)), bundle=program)
    assert _commits("computer_press_key", key="alt+s") is sends
    assert _commits("computer_press_key", key="ctrl+return") is sends
    assert _commits("computer_press_key", key="ctrl+d") is deletes
    assert not _commits("computer_press_key", key="win+d"), "it shows the desktop"


@pytest.mark.parametrize(
    ("app", "key", "sends"),
    [
        ("com.apple.mail", "cmd+shift+d", True),
        ("com.mimestream.Mimestream", "cmd+shift+d", True),
        ("com.microsoft.Outlook", "cmd+return", True),
        ("com.google.Chrome", "cmd+shift+d", False),
        ("com.microsoft.VSCode", "cmd+return", False),
    ],
)
def test_a_mail_app_sends_by_a_shortcut_that_is_another_one_elsewhere(app, key, sends):
    text = ElementRec(index=2, role="AXTextArea", title="Notes", focused=True, depth=1)
    _read(text, bundle=app)
    assert _commits("computer_press_key", key=key) is sends
    # Its Send can be in the toolbar.
    bar = ElementRec(index=3, role="AXToolbar", depth=1)
    _read(text, bar, _button(4, "Send", depth=2), bundle=app)
    assert _commits("computer_press_key", key=key)


def _list(
    role: str, *, focused: bool, row: str = "AXRow", entry: bool = False, **more
) -> "list[ElementRec]":
    """A list with one entry. With *entry* that one has the focus."""
    return [
        ElementRec(index=2, role=role, title="Files", focused=focused, depth=1),
        ElementRec(index=3, role=row, title="Report.docx", depth=2, focused=entry, **more),
        ElementRec(index=4, role="AXStaticText", title="Report.docx", depth=3),
    ]


#: What can have the focus in a window of a Mac, and is no text.
_NO_TEXTS = {
    "the open photo": [ElementRec(1, "AXImage", title="Sunset", focused=True)],
    "the grid of the photos": [ElementRec(1, "AXGroup", title="Library", focused=True)],
    "the open message": [ElementRec(1, "AXWebArea", title="Re: Invoice", focused=True)],
    "a list with one picked": _list("AXTable", focused=True, traits=("selected",)),
    "a list with none picked": _list("AXOutline", focused=True),
    "an entry": _list("AXTable", focused=False, entry=True),
    "not known": _list("AXTable", focused=False, traits=("selected",)),
}


@pytest.mark.parametrize("held", ["", "cmd+"])
@pytest.mark.parametrize("bundle", ["com.apple.Photos", "com.apple.mail", "com.apple.finder", ""])
@pytest.mark.parametrize("focus", [*_NO_TEXTS, "a search field", "a text"])
def test_backspace_and_delete_are_one_key_on_a_mac(focus, bundle, held):
    """It deletes what is picked or open. In a text it takes back what is written."""
    field = ElementRec(1, "AXTextField", title="Search", value="abc", focused=True)
    texts = {"a search field": [field], "a text": [replace(field, role="AXTextArea", title="")]}
    _read(*({**_NO_TEXTS, **texts}[focus]), _button(9, "New"), bundle=bundle)
    asks = {key: _commits("computer_press_key", key=held + key) for key in ("backspace", "delete")}
    assert asks == dict.fromkeys(asks, focus in _NO_TEXTS)


@pytest.mark.parametrize("system", [PLATFORM_MACOS, PLATFORM_WINDOWS, PLATFORM_LINUX])
def test_backspace_in_a_window_that_was_not_read_is_delete_on_a_mac_alone(system, monkeypatch):
    _on(monkeypatch, system)
    for held in ("", "cmd+"):
        call = {"app": "com.apple.Photos", "key": f"{held}delete"}
        assert commit_rule.commits("s", "computer_press_key", call)
        asks = commit_rule.commits("s", "computer_press_key", {**call, "key": f"{held}backspace"})
        assert asks is (system == PLATFORM_MACOS)


@pytest.mark.parametrize(
    "records",
    [
        _list("List", focused=True, row="ListItem", traits=("selected",)),
        _list("list", focused=False, row="listitem", entry=True),
        [ElementRec(1, "Document", title="News", focused=True)],
    ],
    ids=["windows", "linux", "a page"],
)
def test_backspace_goes_back_on_another_system_and_delete_says_what_it_does(records):
    _read(*records, ElementRec(9, "Button", title="New"))
    for key in ("backspace", "ctrl+backspace"):
        assert not _commits("computer_press_key", key=key)
    for key in ("delete", "forwarddelete", "shift+delete"):
        assert _commits("computer_press_key", key=key)


@pytest.mark.parametrize(
    ("system", "asks"), [(PLATFORM_WINDOWS, False), (PLATFORM_LINUX, False), (PLATFORM_MACOS, True)]
)
def test_the_logo_key_is_the_command_key_of_a_mac_alone(system, asks, monkeypatch):
    """Elsewhere its shortcuts are the system's own, also in a window that nobody read."""
    _on(monkeypatch, system)
    for app in ("explorer.exe", "Shop"):
        if app == "Shop":
            row = ElementRec(index=2, role="ListItem", title="Report.docx", focused=True)
            _read(row, bundle="explorer.exe")
        for key in ("q", "d"):
            call = {"app": app, "key": f"win+{key}"}
            assert commit_rule.commits("s", "computer_press_key", call) is asks
            assert commit_rule.commits("s", "computer_press_key", {**call, "key": f"ctrl+{key}"})


@pytest.mark.parametrize("key", ["backspace", "delete"])
@pytest.mark.parametrize("field", ["the search field", "the new name of a file"])
@pytest.mark.parametrize(
    ("app", "held"),
    [
        ("com.apple.finder", ("cmd+option", "cmd+shift", "cmd+option+shift")),
        ("com.apple.mail", ("cmd+shift",)),
        ("com.microsoft.Outlook", ("cmd+shift",)),
        ("com.apple.Photos", ("cmd+shift",)),
        ("com.apple.Notes", ()),
    ],
)
def test_a_menu_command_that_deletes_for_good_asks_in_a_text_too(app, held, field, key):
    """A Mac carries it out whatever has the focus. Command+Backspace alone is the text's own."""
    title, value = ("Search", "") if field == "the search field" else ("", "Report.docx")
    text = ElementRec(index=3, role="AXTextField", title=title, value=value, focused=True)
    _read(_button(2, "Back"), text, bundle=app)
    for keys in ("cmd", "cmd+option", "cmd+shift", "cmd+option+shift"):
        assert _commits("computer_press_key", key=f"{keys}+{key}") is (keys in held), keys
    assert not _commits("computer_press_key", key=key)


@pytest.mark.parametrize(("name", "asks"), [("Rename", False), ("Delete", True)])
def test_return_takes_the_item_of_an_open_menu(name, asks):
    """On a Mac it presses the window's own button from anything else."""
    menu = ElementRec(index=2, role="AXMenu", depth=1)
    item = ElementRec(index=3, role="AXMenuItem", title=name, focused=True, depth=2, actions=PRESS)
    _read(_button(1, "Send"), menu, item)
    assert _commits("computer_press_key", key="Return") is asks


def test_a_click_at_a_point_is_one_on_what_is_drawn_there():
    row = ElementRec(index=1, role="AXGroup", title="Delete", depth=1, frame=(0, 0, 300, 50))
    send = _button(2, "Send", depth=2, frame=(10, 10, 80, 20))
    label = ElementRec(index=3, role="AXStaticText", value="Send", depth=3, frame=(20, 12, 40, 16))
    quiet = _button(4, "Preview", depth=2, frame=(100, 10, 80, 20))
    _read(row, send, label, quiet, bounds=(500, 400, 300, 200))
    assert _commits(x=515, y=415)  # the button itself
    assert _commits(x=530, y=420)  # its label
    assert not _commits(x=620, y=420)
    assert not _commits(x=790, y=420) and not _commits(x=15, y=15)
    assert not _commits(x=515, y=415, mouse_button="right")
    # A label can lie deep in its button.
    boxes = [
        ElementRec(index=n, role="AXGroup", depth=n, actions=("AXShowMenu",)) for n in (3, 4, 5, 6)
    ]
    deep = replace(label, index=7, depth=7)
    _read(row, send, *boxes, deep, bounds=(500, 400, 300, 200))
    assert _commits(x=530, y=420) and not _commits(element_index=7)
    # A yes there is one to what its dialog is called.
    dialog = ElementRec(index=1, role="AXSheet", title="Delete project", frame=(0, 0, 300, 50))
    _read(dialog, replace(quiet, title="OK"), bounds=(500, 400, 300, 200))
    assert _commits(x=620, y=420)
    # A window whose place is not known has nothing at a point.
    _read(send)
    assert not _commits(x=515, y=415)


def test_a_drag_is_a_click_where_it_starts():
    send = _button(1, "Send", frame=(10, 10, 80, 20))
    quiet = _button(2, "Preview", frame=(100, 10, 80, 20))
    _read(send, quiet, bounds=(500, 400, 300, 200))

    def asks(x: float, to: float, **more) -> bool:
        return _commits("computer_drag", from_x=x, from_y=415, to_x=to, to_y=415, **more)

    assert asks(515, 517) and not asks(620, 515)
    assert not asks(515, 517, mouse_button="right")


_MAIL = ElementRec(index=1, role="AXRow", title="Dana, lunch", frame=(10, 10, 80, 20))


def _dropped_on(*there: ElementRec, dragged: ElementRec = _MAIL, **more) -> bool:
    """Whether the drag of *dragged* to the right, onto what is *there*, asks."""
    rows = (replace(rec, index=number) for number, rec in enumerate((dragged, *there), start=1))
    _read(*rows, bounds=(500, 400, 300, 200))
    ends = {"from_x": 515, "from_y": 415, "to_x": 615, "to_y": 415}
    return _commits("computer_drag", **ends, **more)


def _there(role: str, title: str = "", *, depth: int = 0, **more) -> ElementRec:
    """What is under the end of that drag, *depth* deep in what stands before it."""
    frame = more.pop("frame", (100, 0, 150, 40))
    return ElementRec(index=0, role=role, title=title, depth=depth, frame=frame, **more)


_ASIDE = (400, 400, 9, 9)


@pytest.mark.parametrize(
    ("name", "asks"),
    [
        *((name, True) for name in ("Trash", "Trash (3)", "Trash 3", "Bin", "Recycle Bin")),
        *((name, True) for name in ("废纸篓", "废纸篓（3）", "ごみ箱", "रद्दी", "ট্র্যাশ (৩)")),
        *((name, True) for name in ("Papelera de reciclaje", "Geri Dönüşüm Kutusu", "Çöp Sepeti")),
        *((name, True) for name in ("Trash (1,234)", "Corbeille (1\u202f234)", "Trash 99+")),
        *((name, True) for name in ("Papierkorb (1.234)", "Trash (1,00,000)", "Trash ( 3 )")),
        *((name, False) for name in ("bin", "bin64", "Trash2", "Trash-3", "Trash pickup, 9:00")),
        *((name, False) for name in ("Trash - 2026", "Trash (2026-12-31)", "Trash 31.12.2026")),
        ("Trash 2026 12 31", False),
        *((name, False) for name in ("Archive", "Delete", "3", "")),
    ],
)
def test_a_mail_that_is_dragged_to_the_trash_asks_by_the_name_of_the_place(name, asks):
    assert _dropped_on(_there("AXRow", name)) is asks
    assert not _dropped_on(_there("AXRow", name), mouse_button="right")


@pytest.mark.parametrize(
    ("dragged", "trash"),
    [
        ("ListItem", [_there("TreeItem", "Trash")]),
        ("AXRow", [_there("AXLink", "Trash")]),
        # A tree that gives its rows no element.
        ("cell", [_there("cell", "Trash")]),
        ("icon", [_there("row"), _there("cell", "Trash", depth=1)]),
        ("AXLink", [_there("AXRow"), _there("AXStaticText", value="Trash", depth=1)]),
        ("listitem", [_there("listitem", "3 items"), _there("image", "Trash", depth=1)]),
        ("listitem", [_there("listitem"), _there("static", "Trash", depth=1)]),  # Chrome on Linux
        ("AXRow", [_there("AXRow", "Trash"), _there("AXButton", "Empty", depth=1)]),
        ("row", [_there("row", "Trash"), _there("cell", "3", depth=1), _there("cell", depth=1)]),
    ],
)
def test_the_trash_is_an_entry_called_so_or_with_a_text_or_a_picture_that_says_so(dragged, trash):
    assert _dropped_on(*trash, dragged=replace(_MAIL, role=dragged))


@pytest.mark.parametrize(
    "there",
    [
        [
            _there("row", "Dana"),
            _there("button", "Trash", depth=1, frame=_ASIDE),
            _there("label", "Trash", depth=2, frame=_ASIDE),
        ],
        [_there("AXRow", "Dana"), _there("AXButton", "Trash", depth=1)],
        [_there("TreeItem", "Dana"), _there("TreeItem", "Trash", depth=1, frame=_ASIDE)],
        [_there("TreeItem", "Trash"), _there("TreeItem", "Receipts", depth=1)],
        *([_there(role, "Trash")] for role in ("AXButton", "AXStaticText", "AXGroup")),
        # A list of what is in store, whose cells are marked down to this row.
        [
            _there("AXRow"),
            _there("AXCell", "Bolts", depth=1),
            _there("AXCell", "Bin 3", depth=1, frame=_ASIDE),
        ],
        [
            _there("DataItem"),
            _there("DataItem", "Bin 3", depth=1),
            _there("DataItem", "Bolts", depth=1, frame=_ASIDE),
        ],
        # A thing to do, with the box that ticks it off.
        [_there("listitem"), _there("checkbox", depth=1), _there("label", "Trash", depth=2)],
        # A setting, with the field for its days.
        [_there("listitem", "Keep"), _there("TextField", "Trash", depth=1, frame=_ASIDE)],
    ],
)
def test_what_only_has_the_word_in_it_or_around_it_is_not_the_trash(there):
    """A button of an entry, and an entry in another one, is a thing of its own. What a cell says
    of a row is not what the row is called."""
    assert not _dropped_on(*there)


@pytest.mark.parametrize(
    ("role", "of_a_row"),
    [
        *((role, True) for role in ("AXStaticText", "AXGroup")),
        *((role, False) for role in ("AXSplitter", "AXButton", "AXSlider", "checkbox")),
        *((role, False) for role in ("AXComboBox", "AXDisclosureTriangle")),
    ],
)
def test_only_an_entry_of_a_list_is_dragged_to_the_trash(role, of_a_row):
    """A sash that is moved over it, or a text that is marked up to it, deletes nothing. In a row a
    text is a part of what is taken, and a slider or a list to choose from takes the drag itself."""
    trash = _there("AXRow", "Trash")
    assert not _dropped_on(trash, dragged=replace(_MAIL, role=role))
    assert _dropped_on(ElementRec(0, role, depth=1, frame=_MAIL.frame), trash) is of_a_row


def test_an_entry_that_has_both_ends_of_the_drag_in_it_stays_where_it_is():
    both = (0, 0, 250, 40)
    trash, aside = _there("TreeItem", "Trash", frame=both), replace(_MAIL, frame=_ASIDE)
    assert not _dropped_on(trash, dragged=aside), "it is dropped on itself"
    account = replace(_MAIL, role="TreeItem", frame=both)
    assert not _dropped_on(_there("TreeItem", "Trash", depth=1), dragged=account)
    texts = _there("text", depth=1, frame=_MAIL.frame), _there("text", depth=1)
    assert not _dropped_on(*texts, dragged=replace(trash, frame=None)), "its place is not told"


def test_a_drag_over_the_cells_of_a_table_marks_them_also_where_it_shows_no_rows():
    """Some lists of places give their rows no element either, and hold no cell of the start."""
    table = ElementRec(0, "table", frame=(0, 0, 250, 90))
    cell, bin_3 = replace(_MAIL, role="cell", depth=1), _there("cell", "Bin 3", depth=1)
    assert not _dropped_on(cell, bin_3, dragged=table)
    assert _dropped_on(cell, _there("treetable"), bin_3, dragged=table)
    for tree in ("treetable", "tree"):
        assert _dropped_on(cell, bin_3, dragged=replace(table, role=tree)), "a folder of a tree"


def test_a_file_is_dragged_by_its_name_but_a_name_that_is_being_written_is_marked():
    """Explorer shows the name of each file in a field of its row."""
    name = ElementRec(0, "Edit", title="Name", value="Notes.txt", depth=1, frame=_MAIL.frame)
    file, trash = replace(_MAIL, role="ListItem"), _there("TreeItem", "Recycle Bin")
    search = _there("Edit", "Search", frame=_ASIDE, focused=True)
    assert _dropped_on(name, trash, search, dragged=file)
    assert _dropped_on(name, trash, dragged=replace(file, focused=True)), "as after a click on it"
    assert not _dropped_on(replace(name, focused=True), trash, dragged=file)


def _now(monkeypatch, *, start="No answer.", end="No answer.") -> None:
    """What the hit test has at the two ends of that drag."""
    at = {(515, 415): start, (615, 415): end}
    service = SimpleNamespace(
        point_target=lambda _app, point, *, origin: at[point], point_click_roles=frozenset
    )
    monkeypatch.setattr(commit_rule, "get_shared_service", lambda: service)


def _says(text: str, depth: int = 1, **more) -> ElementRec:
    return _there("AXStaticText", value=text, depth=depth, **more)


@pytest.mark.parametrize(
    ("there", "at", "texts", "asks"),
    [
        ([_there("AXLink"), _says("Archive")], 0, ("Trash",), True),
        ([_there("AXLink"), _says("Trash")], 0, ("Archive",), False),
        ([_there("AXLink", value="Trash")], 0, ("Archive",), False),
        ([_there("AXLink"), _there("AXImage", "Trash", depth=1)], 0, ("Archive",), False),
        # Nothing that is new: no text, or only what the reading has there.
        ([_there("AXLink"), _says("Trash")], 0, (), True),
        ([_there("AXLink", "3 items"), _says("Trash")], 0, ("3 items",), True),
        # A description, which the reading has too, behind a title or in a group.
        ([_there("AXLink", "3 items", value="Trash")], 0, ("3 items", "Trash"), True),
        ([_there("AXLink", "Trash", value="3 items")], 0, ("Trash", "3 items"), True),
        ([_there("AXLink"), _there("AXGroup", value="Trash", depth=1)], 0, ("Trash",), True),
        ([_there("AXLink", "3 items", value="Trash")], 0, ("3 items",), False),
        ([_there("AXLink", "3 items", value="New"), _says("Trash")], 0, ("3 items", "New"), True),
        # A count at the point, and the name beside it.
        ([_there("AXLink"), _says("3"), _says("Trash", frame=_ASIDE)], 0, ("4",), True),
        # A part of a row that takes a press, and a button in one, whose texts do not name it.
        ([_there("AXRow"), _there("AXGroup", depth=1), _says("Archive", 2)], 1, ("Trash",), True),
        ([_there("AXRow", "Trash"), _there("AXButton", "New", depth=1)], 1, ("New", "Menu"), True),
        ([_there("AXRow", "Dana"), _there("AXButton", depth=1)], 1, ("Trash",), False),
        # Windows tells what a control without a name says of itself, and none of the texts in it.
        ([_there("ListItem"), _there("Text", "Trash", depth=1)], 0, ("A folder",), True),
        ([_there("ListItem"), _there("Text", "Archive", depth=1)], 0, ("Trash",), True),
    ],
)
def test_what_is_written_at_the_point_now_counts_in_the_place_of_what_was_read_there(
    monkeypatch, there, at, texts, asks
):
    """The control is the one that was read, by its role, title and place. A list can show another
    folder there since."""
    _now(monkeypatch, end=PointHit(there[at].role, there[at].title, there[at].frame, True, texts))
    assert _dropped_on(*there, dragged=replace(_MAIL, role=there[0].role)) is asks


@pytest.mark.parametrize(("frame", "asks"), [((100, 0, 150, 40), True), (None, False)])
def test_a_window_of_which_nothing_was_read_goes_by_what_is_there_now(monkeypatch, frame, asks):
    """An app can tell what it shows only at a point. With no *frame* nothing says where it is."""
    file = PointHit("ListItem", "Notes.txt", _MAIL.frame, True)
    _now(monkeypatch, start=file, end=PointHit("TreeItem", "Recycle Bin", frame, True))
    _read(bounds=(500, 400, 300, 200))
    assert _commits("computer_drag", from_x=515, from_y=415, to_x=615, to_y=415) is asks


def test_a_place_that_came_is_not_taken_for_a_text_that_came_in_the_mail(monkeypatch):
    """Both ends changed since the window was read, which has its places before its mails."""
    place, mail = _there("AXLink", "Archive"), replace(_MAIL, role="AXLink", title="")
    lunch = PointHit("AXLink", "", mail.frame, True, ("Lunch",))
    _now(monkeypatch, start=lunch, end=PointHit("AXLink", "Trash", place.frame, True))
    assert _dropped_on(mail, dragged=place), "from the second one of the two to the first"


@pytest.mark.parametrize(
    ("now", "asks"),
    [("ListItem", True), ("CheckBox", False), ("", False)],
    ids=["gone", "still there", "not told"],
)
def test_a_box_in_a_row_takes_the_drag_itself_only_while_it_is_there(monkeypatch, now, asks):
    """A row can show its box and its buttons only while the mouse is over it."""
    file, box = replace(_MAIL, role="ListItem"), ElementRec(0, "CheckBox", depth=1)
    title = file.title if now == "ListItem" else ""
    _now(monkeypatch, start=PointHit(now, title, file.frame, True) if now else "No answer.")
    trash = _there("TreeItem", "Recycle Bin")
    assert _dropped_on(replace(box, frame=file.frame), trash, dragged=file) is asks


@pytest.mark.parametrize("cut_off", ["truncated", "depth_truncated"])
@pytest.mark.parametrize(
    "role", ["Heading", "ListItem", "Image", "Button", "CheckBox", "TextField"]
)
def test_a_reading_that_was_cut_off_asks_no_more_than_a_whole_one(role, cut_off):
    """Linux, where nothing looks again. What was not read tells of no act."""
    shown = ElementRec(index=1, role=role, title="Your account", frame=(10, 10, 80, 20))
    drag = {"from_x": 515, "from_y": 415, "to_x": 710, "to_y": 510}
    send = _button(2, "Send", frame=(100, 10, 80, 20))
    _read(shown, send, bounds=(500, 400, 300, 200), **{cut_off: True})
    for x, asks in ((515, False), (620, True), (700, False)):
        assert _commits(x=x, y=415) is asks
        assert _commits("computer_drag", **{**drag, "from_x": x}) is asks


@pytest.mark.parametrize(
    ("role", "actions", "alone"),
    [("AXButton", PRESS, True), ("AXLink", PRESS, True), ("AXPopUpButton", PRESS, True)]
    + [("AXButton", (), False), ("AXStaticText", PRESS, False), ("AXGroup", PRESS, False)],
)
def test_a_button_that_lists_the_press_is_judged_and_pressed_alone(role, actions, alone):
    """What is around any other element is judged too, since the driver goes on to it."""
    send = _button(1, "Send", frame=(10, 10, 80, 20))
    more = ElementRec(
        index=2, role=role, title="More", depth=1, frame=(10, 10, 80, 20), actions=actions
    )
    _read(send, more)
    assert commit_rule.takes_it_itself(more) is alone
    assert _commits(element_index=2) is not alone


def test_a_click_at_a_point_goes_through_the_window_once(monkeypatch):
    read = []
    export = commit_rule.structured.export
    monkeypatch.setattr(commit_rule.structured, "export", lambda s: read.append(s) or export(s))
    boxes = [ElementRec(index=n, role="AXGroup", frame=(0, 0, 90, 90)) for n in range(1, 9)]
    _read(*boxes, bounds=(0, 0, 200, 200))
    assert not _commits(x=15, y=15) and len(read) == 1


def test_a_click_with_no_known_control_is_not_told_apart():
    assert not _commits(element_index=4)
    _read(_button(4, ""), _button(5, "Send"))
    assert not _commits(element_index=4)
    assert not _commits(x=10, y=20)
    assert not _commits(element_index=9)


@pytest.mark.parametrize(
    ("records", "bundle", "commits"),
    [
        ([_field(2, "", focused=True)], CHAT, True),
        ([ElementRec(index=2, role="Edit", focused=True)], "slack.exe", True),
        ([_field(2, "Message", focused=True)], "", True),
        ([_field(2, "To", focused=True), _button(3, "Send")], "", True),
        ([_field(2, "Search", focused=True), _button(3, "Send")], CHAT, False),
        ([_field(2, "Title", focused=True)], "", False),
        ([_field(2, "Query", focused=True, subrole="AXSearchField")], CHAT, False),
    ],
)
def test_return_in_a_field_that_sends(monkeypatch, records, bundle, commits):
    _on(monkeypatch, "windows")
    _read(*records, bundle=bundle)
    for number in ({}, {"element_index": 2}):
        assert _commits("computer_press_key", key="Return", **number) is commits
        for line_break in ("\n", "\r", "\r\n"):
            typed = f"see{line_break}you"
            assert _commits("computer_type_text", text=typed, **number) is commits
            # No driver lets one at the end count as Return.
            assert not _commits("computer_type_text", text=f"see you{line_break}", **number)
        assert not _commits("computer_type_text", text="see you", **number)
        assert not _commits("computer_press_key", key="a", **number)


def test_a_key_on_a_button_presses_it():
    _read(_button(4, "Send", focused=True), _button(5, "Preview"))
    assert _commits("computer_press_key", key="space")
    assert not _commits("computer_press_key", key="space", element_index=5)
    # Windows lists no action for a button with only a legacy one.
    _read(ElementRec(index=4, role="Button", title="Send", focused=True))
    assert _commits("computer_press_key", key="space")


def test_a_key_with_the_focus_not_known_asks_where_something_tells_of_an_act():
    """Nobody knows what it goes to. Return can press the window's own button, or send."""
    for name, asks in (("Preview", False), ("", False), ("Send", True), ("Delete", True)):
        _read(_button(4, name))
        assert _commits("computer_press_key", key="Return") is asks
        assert not _commits("computer_press_key", key="space")
        assert _commits("computer_press_key", key="Delete"), "the key says what it does"
    _read(_button(4, "Preview"), bundle=CHAT)
    assert _commits("computer_press_key", key="Return")


@pytest.mark.parametrize("role", ["AXWebArea", "webarea", "Document", "List", "AXTable", "Group"])
def test_a_page_or_a_list_that_has_the_focus_is_known(role):
    """Space scrolls it, plays or shows an entry. Return can still press the window's button."""
    _read(ElementRec(index=2, role=role, focused=True), _button(3, "Preview"))
    assert not _commits("computer_press_key", key="space")
    assert not _commits("computer_press_key", key="Return")
    _read(ElementRec(index=2, role=role, focused=True), _button(3, "Delete"))
    assert not _commits("computer_press_key", key="space")
    assert _commits("computer_press_key", key="Return")


@pytest.mark.parametrize(
    ("page", "role"),
    [("AXWebArea", "AXLink"), ("Document", "Hyperlink"), ("AXWebArea", "link")],
)
def test_space_on_a_link_of_a_page_scrolls_and_return_follows_it(page, role):
    link = ElementRec(index=2, role=role, title="Log out", depth=2, focused=True)
    _read(ElementRec(index=1, role=page, depth=1), link)
    for number in ({}, {"element_index": 2}):
        for key in ("space", "shift+space"):
            assert not _commits("computer_press_key", key=key, **number)
        for key in ("Return", "shift+Return"):
            assert _commits("computer_press_key", key=key, **number)
    assert _commits(element_index=2)


@pytest.mark.parametrize("role", ["AXTextArea", "Edit"])
def test_a_key_in_a_text_asks_beside_a_send_but_not_beside_one_switched_off(role, monkeypatch):
    """No key presses that one. A click on it is a press of a Send all the same."""
    _on(monkeypatch, PLATFORM_WINDOWS if role == "Edit" else PLATFORM_MACOS)
    text = ElementRec(index=2, role=role, title="Note", focused=True, traits=("editable",))
    for on in (True, False):
        _read(text, replace(_button(3, "Send"), enabled=on))
        for key in ("Return", "ctrl+Return", "ctrl+shift+d"):
            assert _commits("computer_press_key", key=key) is on
        assert _commits(element_index=3)
        # What is typed before a line break can switch it on.
        assert _commits("computer_type_text", text="see\nyou")


@pytest.mark.parametrize("name", ["Pay now", "Delete project"])
def test_return_in_a_field_asks_nobody_beside_a_button_switched_off(name):
    field = ElementRec(index=2, role="AXTextField", title="Name", focused=True)
    for on in (True, False):
        _read(field, replace(_button(3, name), enabled=on))
        assert _commits("computer_press_key", key="Return") is on


@pytest.mark.parametrize(
    ("says", "asks"),
    [
        ("Delete item", False),
        ("Delete post", False),
        ("Show payment form", False),
        ("Tap to send", False),
        ("Send", True),
        ("Comment", True),
        ("Send this message to everyone", True),
    ],
)
@pytest.mark.parametrize("answer", ["Preview", "Done"])
def test_return_in_a_field_takes_a_button_with_a_sign_only_for_a_send(says, asks, answer):
    """It can send what is written. Of the rest only the button itself tells, by its number."""
    field = ElementRec(index=2, role="AXTextField", title="Name", focused=True)
    sign = _button(3, "\u27a4", value=says, described=True, beside_sign=True)
    _read(field, sign, _button(4, answer))
    for tool, more in (
        ("computer_press_key", {"key": "Return"}),
        ("computer_press_key", {"key": "Return", "element_index": 2}),
        ("computer_perform_action", {"action": "AXConfirm", "element_index": 2}),
    ):
        assert _commits(tool, **more) is asks, (tool, more)
    assert not _commits(element_index=4)
    assert _commits("computer_press_key", key="ctrl+Return")
    # A page that has the focus is known as well.
    _read(replace(field, role="AXWebArea"), sign, _button(4, answer))
    assert _commits("computer_press_key", key="Return") is asks
    # Nobody knows what it goes to, so an act anywhere in three words counts.
    unnamed = replace(field, role="AXButton", title="")
    for focus in (replace(field, focused=False), unnamed, replace(field, unread=True)):
        _read(focus, sign, _button(4, answer))
        assert _commits("computer_press_key", key="Return")


@pytest.mark.parametrize("role", ["AXButton", "Button", "SplitButton", "Hyperlink", "MenuItem"])
def test_a_key_on_a_button_with_no_name_is_a_click_on_it(role):
    nameless = ElementRec(index=2, role=role, focused=True)
    for beside in ("Preview", "Send"):
        _read(nameless, _button(3, beside))
        assert not _commits(element_index=2)
        assert not _commits("computer_press_key", key="space")
        # But on a Mac Return presses the window's own button.
        own = role == "AXButton" and beside == "Send"
        assert _commits("computer_press_key", key="Return") is own


@pytest.mark.parametrize(("role", "action"), [("AXTextField", "AXConfirm"), ("textfield", "press")])
def test_an_action_of_a_field_is_judged_as_return_in_it(role, action):
    def asks(title: str, *buttons: str, name: str = "Project name", bundle: str = "") -> bool:
        field = ElementRec(index=2, role=role, title=name, actions=(action,))
        others = [_button(at, one) for at, one in enumerate(buttons, 3)]
        cu_index.reset_shared_index()
        _read(field, *others, title=title, bundle=bundle)
        asked = _commits("computer_perform_action", element_index=2, action=action)
        assert asked is _commits("computer_press_key", element_index=2, key="Return")
        # A click only puts the cursor there, and its menu opens.
        assert not _commits(element_index=2)
        assert not _commits("computer_perform_action", element_index=2, action="AXShowMenu")
        return asked

    assert asks("Delete project", "Cancel", "Delete")
    assert not asks("New project", "Cancel", "OK")
    assert asks("", name="Message") and asks("", name="", bundle=CHAT)
    assert not asks("", "Send", name="Search", bundle=CHAT)


def test_what_a_windows_field_holds_is_not_its_name():
    text = ElementRec(index=2, role="Edit", value="search tomorrow", focused=True)
    _read(text, _button(3, "Send"))
    assert _commits("computer_press_key", key="Return")
    assert not _commits("computer_press_key", key="Backspace")


@pytest.mark.parametrize("role", ["autocomplete", "spinbutton"])
def test_what_is_written_in_a_field_with_choices_is_not_its_name(role):
    text = ElementRec(index=2, role=role, focused=True, traits=("editable",), value="search it")
    _read(replace(text, title="search it"), bundle="slack")
    assert _commits("computer_press_key", key="Return")
    _read(replace(text, title="Search"), bundle="slack")
    assert not _commits("computer_press_key", key="Return")


@pytest.mark.parametrize("unread", [False, True])
def test_what_a_linux_field_gives_as_its_name_is_what_is_written_in_it(unread):
    text = "search tomorrow"
    _read(
        _field(2, text, value="" if unread else text, unread=unread, focused=True), bundle="slack"
    )
    assert _commits("computer_press_key", key="Return")
    _read(_field(2, "Search", value=text, focused=True), bundle="slack")
    assert not _commits("computer_press_key", key="Return")
    # With a text that could not be read, nobody knows which of the two its name is. What stands
    # beside it tells all the same.
    message = _field(2, "Message", unread=unread, focused=True)
    _read(message)
    assert _commits("computer_press_key", key="Return") is not unread
    _read(message, _button(3, "Send"))
    assert _commits("computer_press_key", key="Return")
    assert not _commits("computer_press_key", key="space")


@pytest.mark.parametrize(
    ("system", "focused", "numbered"),
    [("windows", True, True), ("mac", True, False), ("linux", False, False)],
)
def test_a_typed_line_break_counts_where_it_goes_out_as_a_key(
    monkeypatch, system, focused, numbered
):
    _on(monkeypatch, system)
    _read(_field(2, "Message", focused=True))
    assert _commits("computer_type_text", text="see\nyou") is focused
    assert _commits("computer_type_text", text="see\nyou", element_index=2) is numbered
    assert _commits("computer_press_key", key="Return", element_index=2)


def test_what_the_reply_had_no_room_for_counts():
    _read(_field(2, "Name", focused=True), cut=(_button(3, "Submit"),))
    assert _commits("computer_press_key", key="Return")
    _read(_field(2, "Name", focused=True), cut=(_button(3, "Preview"),))
    assert not _commits("computer_press_key", key="Return")


def test_return_on_a_button_of_a_mac_app_can_press_the_window_s_own():
    def read(role: str, *around: ElementRec) -> None:
        cancel = ElementRec(index=4, role=role, title="Cancel", focused=True, depth=1)
        _read(*around, cancel, ElementRec(index=5, role=role, title="Delete", depth=1))

    read("AXButton")
    assert _commits("computer_press_key", key="Return")
    assert not _commits("computer_press_key", key="space")
    read("AXButton", ElementRec(index=1, role="AXWebArea"))  # a page gives it to the one focused
    assert not _commits("computer_press_key", key="Return")
    read("Button")
    assert not _commits("computer_press_key", key="Return")


def test_return_on_a_button_of_a_chat_app_sends_nothing_when_no_button_there_does():
    _read(_button(4, "Cancel", focused=True), _button(5, "Preview"), bundle=CHAT)
    assert not _commits("computer_press_key", key="Return")


@pytest.mark.parametrize(
    ("name", "commits"),
    [("Send now", True), ("Pay", True), ("Submit", True), ("Delete row", True), ("Copy", False)],
)
def test_a_key_on_a_menu_item_is_a_press_of_it_also_by_its_drawn_copy(name, commits):
    """On a Mac a page's open list is there twice. The one in the page has its name as its value,
    and the driver presses the copy that macOS draws."""
    lists = []
    for at, title, value, actions in (
        (1, "", name, PRESS),
        (4, name, "", (*PRESS, AX_PICK_ACTION)),
    ):
        item = ElementRec(at + 1, "AXMenuItem", title=title, value=value, actions=actions, depth=2)
        other = replace(item, index=at + 2, title=title and "Rename", value=value and "Rename")
        lists += [ElementRec(at, "AXMenu", depth=1), item, other]
    _read(*lists)
    (shown,) = cu_index.get_shared_index().windows_named("Shop", session_key="s")
    pressed = what_changed.drawn(shown.elements[1], shown)
    assert pressed is not None and pressed.index == 5
    for key in ("Return", "Enter", "space"):
        for number in (2, pressed.index):
            assert _commits("computer_press_key", key=key, element_index=number) is commits


def test_the_first_part_of_a_split_button_is_a_button():
    _read(ElementRec(index=4, role="SplitButton", title="Send", focused=True))
    assert _commits("computer_press_key", key="space") and _commits(element_index=4)
    assert not _commits("computer_perform_action", element_index=4, action="expand")


def test_a_line_break_with_the_focus_not_known_asks_as_return_does(monkeypatch):
    _on(monkeypatch, "windows")
    text = "see\nyou"
    for number in ({}, {"element_index": 2}):
        # Of a window that nobody read the app's name is known.
        for app, asks in (("Shop", False), ("Slack", True), ("slack.exe", True), (CHAT, True)):
            assert _commits("computer_type_text", app=app, text=text, **number) is asks
            assert _commits("computer_press_key", app=app, key="Return", **number) is asks
    for name, asks in (("Preview", False), ("Send", True)):
        _read(_field(2, "Title"), _button(3, name))
        assert _commits("computer_type_text", text=text) is asks
        assert _commits("computer_type_text", text=text, element_index=2) is asks


def test_return_is_judged_by_the_button_it_presses():
    name = _field(2, "Project name", focused=True)
    ok = ElementRec(index=3, role="Button", title="OK")
    for title, commits in (("Delete project", True), ("New project", False)):
        _read(name, ok, title=title)
        assert _commits("computer_press_key", key="Return") is commits
        # The same with the focus on a row of the dialog's list.
        _read(ElementRec(index=2, role="AXRow", title="Notes", focused=True), ok, title=title)
        assert _commits("computer_press_key", key="Return") is commits
        assert not _commits("computer_press_key", key="space")
    # A toolbar's button is none that Return presses.
    bar = ElementRec(index=4, role="AXToolbar", depth=1)
    _read(name, bar, _button(5, "Delete Note", depth=2), title="Notes")
    assert not _commits("computer_press_key", key="Return")
    _read(name, bar, _button(5, "Delete Note", depth=1), title="Notes")
    assert _commits("computer_press_key", key="Return")


@pytest.mark.parametrize(
    ("role", "commits"),
    [("AXTextArea", True), ("Edit", True), ("textfield", True), ("AXTextField", False)],
)
def test_return_counts_the_send_in_the_toolbar_of_a_text_of_several_lines(role, commits):
    """Only the Mac says that a field has one line. There Return presses no button of a toolbar."""
    text = ElementRec(index=2, role=role, focused=True, depth=1)
    bar = ElementRec(index=4, role="AXToolbar", depth=1)
    for name, asks in (("Send", commits), ("Bold", False)):
        _read(text, bar, _button(5, name, depth=2))
        assert _commits("computer_press_key", key="Return") is asks


def test_return_on_a_file_called_message_opens_it():
    entry = ElementRec(index=2, role="ListItem", title="Message.txt", focused=True)
    _read(entry, _button(3, "New folder"))
    assert not _commits("computer_press_key", key="Return")


@pytest.mark.parametrize(
    ("role", "around", "commits"),
    [("AXPopUpButton", "AXWebArea", True), ("AXLink", "AXWebArea", False), ("ComboBox", "", False)],
)
def test_return_on_a_closed_list_of_a_page_sends_its_form(role, around, commits):
    """So a page does on a Mac. Elsewhere Return opens the list."""
    size = ElementRec(index=2, role=role, title="Size", focused=True, depth=1, actions=PRESS)
    for name, asks in (("Place order", commits), ("Preview", False)):
        _read(ElementRec(index=1, role=around or "Document"), size, _button(3, name, depth=1))
        assert _commits("computer_press_key", key="Return") is asks
        assert not _commits("computer_press_key", key="space")


def test_an_editable_document_of_windows_is_a_field():
    text = dict(index=2, role="Document", focused=True, traits=("editable",))
    _read(ElementRec(title="Message", **text))
    assert _commits("computer_press_key", key="Return")
    # What is written in it is no name.
    _read(ElementRec(value="a message to send", **text), _button(3, "Preview"))
    assert not _commits("computer_press_key", key="Return")
    assert not _commits("computer_press_key", key="Backspace")


def test_a_shortcut_that_sends_reaches_the_toolbar_from_a_field_of_one_line():
    """Return there presses the window's own button, which is in no toolbar."""
    field = ElementRec(index=2, role="AXTextField", title="Subject", focused=True)
    _read(field, ElementRec(index=3, role="AXToolbar"), _button(4, "Send", depth=1))
    for key, asks in (("Return", False), ("cmd+Return", True), ("cmd+shift+d", True)):
        assert _commits("computer_press_key", key=key) is asks


def test_a_shortcut_that_sends_does_so_from_any_button():
    _read(_button(4, "Bold"), _button(5, "Send"))
    assert _commits("computer_press_key", key="ctrl+enter", element_index=4)
    _read(_button(4, "Bold"), _button(5, "Italic"))
    assert not _commits("computer_press_key", key="ctrl+enter", element_index=4)


@pytest.mark.parametrize("key", ["ctrl+enter", "cmd+shift+d"])
def test_such_a_shortcut_asks_nobody_where_nothing_tells_of_a_send(key):
    """A button with no name can send, and so can one that nobody read. A click on it goes too."""
    text = ElementRec(index=2, role="AXTextArea", title="Notes", focused=True, depth=1)
    for more in ({}, {"truncated": True}, {"depth_truncated": True}):
        _read(text, _button(4, "", depth=1), **more)
        assert not _commits("computer_press_key", key=key)
        assert not _commits(element_index=4)
        _read(text, _button(4, "", depth=1), _button(5, "Send", depth=1), **more)
        assert _commits("computer_press_key", key=key)


def _turn(monkeypatch, name: str, grant: tuple[str, ...] = (), on: bool = True, **more):
    """A click on *name* that the engine found safe, in a chat on Approve for me."""
    import asyncio

    from turn_harness import UNANSWERED, Do, SlotSpec, TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        STOP_REASON_END_TURN,
        AcpEvent,
    )
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    monkeypatch.setattr("kiro_crew.dashboard.approve_for_me.owner_allows", lambda *_a: on)
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True)
    monkeypatch.setattr("kiro_crew.platform.governance.confirm_tools_unknown_now", lambda: False)

    def _prepare(ctx) -> None:
        from kiro_crew.hooks import HookManager, HooksConfig

        config = HooksConfig(auto_approve_tools=list(grant))
        ctx.state.context_builder = SimpleNamespace(hooks=HookManager(config))
        ctx.provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
        _read(_button(4, name), session=effective_session_key(ctx.slot))

    args = {"app": "Shop", "element_index": 4}
    call = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-1",
        title="@kirocrew-computer/computer_click",
        tool_name="computer_click",
        mcp_server_name="kirocrew-computer",
        raw_tool_params=args,
        raw_params_trusted=True,
        mcp_identity_trusted=True,
        shell_classified=True,
        kas_auto_approval="classifier",
        **more,
    )
    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    script = TurnScript(events=[Do(_prepare), call, done], answers={"req-1": UNANSWERED})
    return asyncio.run(run_turn(script, slot=SlotSpec()))


@pytest.mark.parametrize(("name", "cards"), [("Send", 1), ("Dana", 0)])
def test_approve_for_me_leaves_a_committing_click_to_a_card(monkeypatch, name, cards):
    assert len(_turn(monkeypatch, name).approval_cards) == cards
    # The engine judges the call of a sub-agent in the chat's own session as the chat's.
    assert len(_turn(monkeypatch, name, native_child_call=True).approval_cards) == cards


@pytest.mark.parametrize(("on", "cards"), [(True, 1), (False, 0)])
def test_a_standing_grant_answers_it_only_outside_approve_for_me(monkeypatch, on, cards):
    grant = ("@kirocrew-computer/computer_click",)
    assert len(_turn(monkeypatch, "Send", grant, on).approval_cards) == cards
    assert not _turn(monkeypatch, "Dana", grant, on).approval_cards


def test_a_press_that_can_not_be_read_asks(monkeypatch):
    def _fails(*_a, **_k):
        raise RuntimeError

    monkeypatch.setattr(commit_rule, "commits", _fails)
    assert len(_turn(monkeypatch, "Dana").approval_cards) == 1
