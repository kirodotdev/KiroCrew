"""A password field that is on the screen inside a part which says that it is not.

GTK 3 compares a part's place with how far its page is scrolled, and counts that place from
the nearest window around the part. In a list row or an event box that is not the page's own
window, so a field in the middle of the screen can say that it is not SHOWING. A browser's
part answers for its own box alone, so a dialog that stays in its place can lie inside a part
that was scrolled away. :func:`gtk_page` and :func:`web_page` build such windows with the
answers the toolkits give, and each test takes the driver's whole way from the walk to the
picture.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    EDIT,
    FAILED,
    GTK3,
    HANG,
    SHOWN,
    TEXT,
    VALUE,
    FakeAccessible,
)
from test_computer_use_linux_driver import (
    BUS,
    CALC_BOUNDS,
    FRAME,
    Desk,
    make_desk,
)

from conftest import requires_symlinks
from kiro_crew import dbus_wire
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import launch_linux, x11_capture
from kiro_crew.computer_use.render import render_tree
from kiro_crew.computer_use.types import (
    OMITTED_OBSCURED,
    SCROLL_DOWN,
    TREE_COMPLETE_CLAIM,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.dbus_client import Call

#: The desktop of every test has a /proc, in which a link names the program of each app.
pytestmark = requires_symlinks

PICTURE = SnapshotRequest(want_image=True)
JPEG = b"\xff\xd8jpeg"
AWAY: frozenset[int] = SHOWN - {at.STATE_SHOWING}
HIDDEN: frozenset[int] = AWAY - {at.STATE_VISIBLE}
AREA = "/area"
VIEW = "/view"
FIELD = "/field"
ENTRY = "/entry"
#: The text of a field while it shows it.
WORDS = "sunlit harbour"

#: How high the scrolled area is, and how far down its page the part with the field starts.
HEIGHT = CALC_BOUNDS[3]
TOP = 350
#: Scroll values at which the field is on the screen. The last one is past :data:`HEIGHT`.
IN_VIEW = (100, 150, 200, 250, 300, 350)
#: The place GTK gives a part that it takes to be out of view.
NO_PLACE = -(2**31)

INFO_BAR = 102
LANDMARK = 110
PLAIN = (at.ROLE_FILLER, False)
PANEL = (at.ROLE_PANEL, False)
WINDOW = (at.ROLE_PANEL, True)
ROW = (at.ROLE_LIST_ITEM, True)
#: Containers whose rows are read one by one.
LISTS = frozenset({at.ROLE_LIST_BOX, at.ROLE_TABLE})
#: What lies between the page and the field, from outside in: the role of each part, and
#: whether it has a window of its own. Read from real GTK 3.24 windows.
CONTAINERS: dict[str, tuple[tuple[int, bool], ...]] = {
    "boxes alone": (PLAIN,),
    "frame or overlay": (PANEL, PLAIN),
    "expander": ((at.ROLE_TOGGLE_BUTTON, False), PLAIN),
    "notebook": ((at.ROLE_PAGE_TAB_LIST, False), (at.ROLE_PAGE_TAB, False), PLAIN),
    "toolbar": ((at.ROLE_TOOL_BAR, False), PANEL, PLAIN),
    "event box, stack, revealer or layout": (WINDOW, PLAIN),
    "event box in an event box": (WINDOW, PLAIN, WINDOW, PLAIN),
    "list box": ((at.ROLE_LIST_BOX, True), ROW, PLAIN),
    "flow box": ((at.ROLE_TABLE, True), ROW, PLAIN),
    "split pane": ((at.ROLE_SPLIT_PANE, True), PLAIN),
    "info bar": ((INFO_BAR, True), PANEL, PLAIN, PLAIN, PLAIN),
    "scrolled area": ((at.ROLE_SCROLL_PANE, True), (at.ROLE_VIEWPORT, True), PLAIN),
}


def window(*children: str) -> FakeAccessible:
    return FakeAccessible(
        role=at.ROLE_FRAME, name="Calculator", children=list(children), extents=CALC_BOUNDS
    )


def scroll_bars(page: str, value: int) -> dict[str, FakeAccessible]:
    """The two bars GTK lists beside *page*: one that is not needed is there, and not drawn."""
    return {
        f"{page}_across": FakeAccessible(
            role=at.ROLE_SCROLL_BAR, states=set(AWAY), interfaces=[ACC, COMP, VALUE]
        ),
        f"{page}_down": FakeAccessible(
            role=at.ROLE_SCROLL_BAR, interfaces=[ACC, COMP, VALUE], value=value
        ),
    }


def gtk_page(
    kind: str,
    scrolled: int,
    *,
    field: int = at.ROLE_PASSWORD_TEXT,
    margin: int = 0,
    down: int = TOP,
) -> dict[str, FakeAccessible]:
    """A window with one page, scrolled by *scrolled*, and a field in a container of *kind*.

    The page starts *margin* below the top of what scrolls, and the container *down* below
    that. Each part answers by GTK's own rule: it says SHOWING when its place, counted from
    the nearest window around it, is within what the nearest viewport shows by its scroll value.
    """
    x, top, width, _height = CALC_BOUNDS
    chain = [
        (AREA, at.ROLE_SCROLL_PANE, True, 0, HEIGHT),
        (VIEW, at.ROLE_VIEWPORT, True, 0, HEIGHT),
        ("/page", at.ROLE_FILLER, False, margin, 2000),
        *(
            (f"/part{n}", role, windowed, 0 if n else down, 120)
            for n, (role, windowed) in enumerate(CONTAINERS[kind])
        ),
        (FIELD, field, True, 10, 30),
    ]
    objects = {FRAME: window(AREA)}
    near, place = 0, top
    first, last = 0, HEIGHT  # what the nearest viewport shows of its page
    below = [path for path, *_ in chain[1:]] + [""]
    for (path, role, windowed, off, high), child in zip(chain, below, strict=True):
        near, place = near + off, place + off
        if role == at.ROLE_VIEWPORT:
            first = scrolled if path == VIEW else 0
            last = first + high
        says = near + high >= first and near <= last
        objects[path] = FakeAccessible(
            role=role,
            name="Field" if path == FIELD else "",
            states=(SHOWN if says else AWAY)
            | ({at.STATE_MANAGES_DESCENDANTS} if role in LISTS else set()),
            children=[child] if child else [],
            extents=(x, place, width, high) if says else (NO_PLACE, NO_PLACE, width, high),
        )
        if role == at.ROLE_SCROLL_PANE:
            bars = scroll_bars(child, scrolled if child == VIEW else 0)
            objects[path].children += bars
            objects |= bars
        if windowed:
            near = 0
        if path == VIEW:
            place -= scrolled
    return objects


def web_page(*, field: int = at.ROLE_PASSWORD_TEXT) -> dict[str, FakeAccessible]:
    """A web page whose header was scrolled away, with a dialog in it that stays in its place."""
    chain = (at.ROLE_DOCUMENT_WEB, LANDMARK, at.ROLE_DIALOG, at.ROLE_LABEL, field)
    paths = ["/web", "/header", "/dialog", "/label", FIELD]
    objects = {
        path: FakeAccessible(role=role, children=[child] if child else [])
        for path, role, child in zip(paths, chain, [*paths[1:], ""], strict=True)
    }
    objects["/header"].states = set(AWAY)
    objects[FRAME] = window("/web")
    objects[FIELD].interfaces = [ACC, COMP, TEXT, EDIT]
    return objects


def scrolled_past(*, field: int = at.ROLE_TEXT) -> dict[str, FakeAccessible]:
    """:func:`web_page` with a dialog that was scrolled away together with its header."""
    objects = web_page(field=field)
    for path in ("/dialog", "/label", FIELD):
        objects[path].states = set(AWAY)
    return objects


def typed(text: str, *more: int, role: int = at.ROLE_ENTRY) -> FakeAccessible:
    """A field with *text* in it, in the plain states and in *more* of them."""
    return FakeAccessible(
        role=role, states={*SHOWN, *more}, interfaces=[ACC, COMP, TEXT, EDIT], text=text
    )


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture(autouse=True)
def captured(_floor_monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The windows whose pixels were read."""
    taken: list[int] = []

    def capture(_conn: Any, win: Any, **_kw: Any) -> x11_capture.CaptureResult:
        taken.append(win.xid)
        return x11_capture.CaptureResult(jpeg=JPEG, width=400, height=300)

    _floor_monkeypatch.setattr(x11_capture, "capture_window", capture)
    return taken


NewDesk = Callable[..., Desk]


@pytest.fixture
def new_desk(tmp_path: Path, request: pytest.FixtureRequest) -> NewDesk:
    return functools.partial(make_desk, tmp_path, request)


def read(desk: Desk, req: SnapshotRequest = PICTURE) -> Snapshot:
    """One read of the window with a picture."""
    result = desk.backend.snapshot(desk.app, req)
    assert result.ok and result.snapshot is not None, result.text
    return result.snapshot


def render(snap: Snapshot) -> str:
    """The reply the model reads."""
    return str(render_tree(snap, text_limit=500))


def questions(desk: Desk) -> int:
    """How often the app was asked to look for parts itself."""
    return len(desk.bus.members("GetMatches"))


#: What an app may say to that, and no answer that can be read or that names a part of the tree.
NO_ANSWER = {
    "refused": FAILED,
    "silent": HANG,
    "a text": ("s", ("",)),
    "a list of texts": ("as", ([],)),
    "no part at all": ("a(so)", ([],)),
    "a part of another app": ("a(so)", ([(BUS, FRAME), (":1.99", FIELD)],)),
}
NOT_LISTED = "some parts in view may not be listed"
NOT_CHECKED = "could not be checked for a password field. A larger max_tree_nodes does not help"


# ---------------------------------------------------------------------------
# A page of GTK 3
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", CONTAINERS)
def test_no_picture_shows_a_password_field_wherever_its_page_is_scrolled_to(
    new_desk: NewDesk, captured: list[int], kind: str
) -> None:
    desk = new_desk(objects=gtk_page(kind, 0))
    for scrolled in (*IN_VIEW, 0):  # at its start the page shows the field no more
        desk.bus.apps[BUS].objects.update(gtk_page(kind, scrolled))
        snap = read(desk)
        assert snap.has_secure, scrolled
        assert snap.image_jpeg == b""
        assert "Screenshot suppressed: this window contains a secure" in render(snap)
    assert captured == []


@pytest.mark.parametrize("bars", [SHOWN, AWAY, HIDDEN], ids=["drawn", "not drawn", "hidden"])
def test_no_picture_of_a_page_that_goes_back_to_its_start_while_the_walk_runs(
    new_desk: NewDesk, captured: list[int], bars: frozenset[int]
) -> None:
    def page(scrolled: int) -> dict[str, FakeAccessible]:
        objects = gtk_page("list box", scrolled, down=0)
        for path in objects[AREA].children[1:]:
            objects[path].states = set(bars)
        return objects

    desk = new_desk(objects=page(200))

    def scroll_back(call: Call) -> None:
        if call.member == "GetExtents":  # the walk went through the parts, and read no bar yet
            desk.bus.apps[BUS].objects.update(page(0))

    desk.bus.on_call = scroll_back
    assert read(desk).has_secure
    assert captured == []


def test_a_page_that_starts_lower_down_counts_as_scrolled_all_the_same(new_desk: NewDesk) -> None:
    # Nothing of the page has left the area yet, and the field is 90 below its top.
    kind = "event box, stack, revealer or layout"
    objects = gtk_page(kind, 60, margin=140, down=0, field=at.ROLE_TEXT)
    assert at.STATE_SHOWING not in objects[FIELD].states
    assert read(new_desk(objects=objects)).truncated


@pytest.mark.parametrize(
    ("states", "value"),
    [(AWAY, None), (HIDDEN, None), (SHOWN, HANG), (SHOWN, ("v", (dbus_wire.Variant("s", "0"),)))],
    ids=["not drawn", "hidden by the app", "silent", "not a number"],
)
def test_a_scrolled_page_is_known_by_its_scroll_bars(
    new_desk: NewDesk, states: frozenset[int], value: Any
) -> None:
    objects = gtk_page("list box", 200, field=at.ROLE_TEXT)
    for path in objects[AREA].children[1:]:
        objects[path].states = set(states)
        objects[path].overrides = {} if value is None else {"Get:CurrentValue": value}
    assert read(new_desk(objects=objects)).truncated


def test_a_page_without_scroll_bars_counts_as_scrolled(new_desk: NewDesk) -> None:
    objects = gtk_page("list box", 200, field=at.ROLE_TEXT)
    objects[AREA].children = [VIEW]
    assert read(new_desk(objects=objects)).truncated


def test_a_page_that_was_scrolled_when_the_walk_read_its_bar_counts_as_scrolled(
    new_desk: NewDesk,
) -> None:
    desk = new_desk(objects=gtk_page("list box", 200, field=at.ROLE_TEXT))
    bar = desk.node(f"{VIEW}_down")
    reads: list[float] = []

    def scroll_back(call: Call) -> None:
        if call.path == f"{VIEW}_down" and call.args[1:] == ("CurrentValue",):
            bar.value = 0 if reads else 200
            reads.append(bar.value)

    desk.bus.on_call = scroll_back
    assert read(desk).truncated
    assert reads == [200, 0]


@pytest.mark.parametrize("bars", [SHOWN, AWAY, HIDDEN], ids=["drawn", "not drawn", "hidden"])
@pytest.mark.parametrize("kind", ["boxes alone", "list box"])
def test_a_page_at_its_start_without_a_password_field_keeps_its_picture_and_is_complete(
    new_desk: NewDesk, kind: str, bars: frozenset[int]
) -> None:
    # The field is below what the area shows, and GTK's answer is right there.
    objects = gtk_page(kind, 0, field=at.ROLE_TEXT)
    for path in objects[AREA].children[1:]:
        objects[path].states = set(bars)
    snap = read(new_desk(objects=objects))
    assert (snap.image_jpeg, snap.has_secure, snap.truncated) == (JPEG, False, False)


@pytest.mark.parametrize("role", [at.ROLE_TEXT, at.ROLE_PASSWORD_TEXT])
def test_a_part_that_scrolls_by_itself_is_looked_through_on_a_page_at_its_start(
    new_desk: NewDesk, role: int
) -> None:
    # A layout has a page of its own, and GTK compares what it holds with the page around it.
    objects = gtk_page("scrolled area", 0, down=0, field=role)
    objects["/part1"].role = at.ROLE_PANEL
    objects["/part1_down"].value = 880
    objects["/part2"].states = set(AWAY)
    snap = read(new_desk(objects=objects))
    assert snap.truncated
    assert snap.has_secure is (role == at.ROLE_PASSWORD_TEXT)
    assert bool(snap.image_jpeg) is not snap.has_secure


def long_list(
    kind: str, in_view: Callable[[int], bool], scrolled: int = 0, *, field: int = at.ROLE_TEXT
) -> dict[str, FakeAccessible]:
    """:func:`gtk_page` with more rows in its list than the walk reads, and the field in the last
    one. What lies in a row says SHOWING, as in GTK, wherever the row is."""
    objects = gtk_page(kind, scrolled, down=0, field=field)
    rows = [f"/row{n}" for n in range(at.MANAGED_CHILD_LIMIT + 6)]
    for n, row in enumerate(rows):
        states = set(SHOWN if in_view(n) else AWAY)
        objects[row] = FakeAccessible(role=at.ROLE_LIST_ITEM, states=states, children=[f"{row}_in"])
        objects[f"{row}_in"] = FakeAccessible(role=at.ROLE_LABEL, name=f"Row {n}")
    objects["/part0"].children = rows
    objects[rows[-1]].children = [FIELD]
    return objects


@pytest.mark.parametrize("scrolled", [0, 50])
@pytest.mark.parametrize("more", [False, True], ids=["the rest out of view", "all in view"])
@pytest.mark.parametrize("role", [at.ROLE_TEXT, at.ROLE_PASSWORD_TEXT])
def test_a_field_past_the_rows_the_walk_reads_of_a_list_on_a_page_is_asked_for(
    new_desk: NewDesk, role: int, more: bool, scrolled: int
) -> None:
    desk = new_desk(
        objects=long_list("list box", lambda row: row < 9 or more, scrolled, field=role)
    )
    snap = read(desk)
    assert snap.truncated is (more or scrolled > 0)
    assert snap.has_secure is (role == at.ROLE_PASSWORD_TEXT)
    assert bool(snap.image_jpeg) is not snap.has_secure
    # Only at the start of a page does a row say rightly whether it is in view.
    assert questions(desk) == (1 if scrolled else 2)


@pytest.mark.parametrize(
    "kind,in_view,complete",
    [
        ("list box", lambda row: row < 9, True),
        ("list box", lambda row: row < at.MANAGED_CHILD_LIMIT, True),
        ("list box", lambda row: row in (3, 66), False),
        ("flow box", lambda row: row % 20 < 9, False),
    ],
    ids=["its first rows", "each row that was read", "what a search left", "a part of each line"],
)
def test_a_page_at_its_start_is_complete_when_its_list_shows_no_other_row(
    new_desk: NewDesk, kind: str, in_view: Callable[[int], bool], complete: bool
) -> None:
    snap = read(new_desk(objects=long_list(kind, in_view)))
    assert (snap.image_jpeg, snap.has_secure) == (JPEG, False)
    assert snap.truncated is not complete
    assert (NOT_LISTED in render(snap)) is not complete


def test_a_list_that_does_not_say_which_rows_it_shows_may_show_more(new_desk: NewDesk) -> None:
    objects = long_list("list box", lambda row: row < 9)
    objects["/part0"].overrides["GetMatches"] = FAILED
    snap = read(new_desk(objects=objects))
    assert snap.image_jpeg == JPEG and NOT_LISTED in render(snap)


def test_no_picture_when_what_may_be_a_page_does_not_give_its_role(
    new_desk: NewDesk, captured: list[int]
) -> None:
    objects = gtk_page("boxes alone", 350)
    assert at.STATE_SHOWING not in objects[VIEW].states
    objects[VIEW].overrides["GetRole"] = FAILED
    snap = read(new_desk(objects=objects))
    assert NOT_CHECKED in render(snap) and captured == []
    assert not snap.has_secure  # nothing said that there is a password field


def test_a_password_field_counts_when_another_page_does_not_answer(
    new_desk: NewDesk, captured: list[int]
) -> None:
    objects = gtk_page("list box", 200)
    objects[FRAME].children.append("/other")
    objects["/other"] = FakeAccessible(role=at.ROLE_SCROLL_PANE, children=["/other_view"])
    objects["/other"].overrides["GetMatches"] = FAILED
    objects["/other_view"] = FakeAccessible(role=at.ROLE_VIEWPORT, children=["/below"])
    objects["/below"] = FakeAccessible(role=at.ROLE_LABEL, states=set(AWAY))
    desk = new_desk(objects=objects)
    assert read(desk).has_secure
    assert questions(desk) == 2 and captured == []


def test_a_page_of_which_all_is_in_view_is_asked_nothing(new_desk: NewDesk) -> None:
    desk = new_desk(objects=gtk_page("boxes alone", 200, field=at.ROLE_TEXT))
    snap = read(desk)
    assert (snap.image_jpeg, snap.has_secure, snap.truncated) == (JPEG, False, False)
    assert questions(desk) == 0


@pytest.mark.parametrize("scrolled", [200, 350])
def test_a_scrolled_page_without_a_password_field_keeps_its_picture(
    new_desk: NewDesk, scrolled: int
) -> None:
    desk = new_desk(objects=gtk_page("list box", scrolled, field=at.ROLE_TEXT))
    snap = read(desk)
    assert (snap.image_jpeg, snap.has_secure) == (JPEG, False)
    assert questions(desk) == 1
    # The text field is on the screen and not in the tree, and the reply says so.
    assert "Field" not in {rec.title for rec in snap.elements}
    assert snap.truncated
    assert NOT_LISTED in render(snap)


def test_a_page_that_may_miss_parts_is_not_called_complete_without_its_picture(
    new_desk: NewDesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    covered = x11_capture.CaptureResult(omitted=OMITTED_OBSCURED)
    monkeypatch.setattr(x11_capture, "capture_window", lambda *_a, **_kw: covered)
    text = render(read(new_desk(objects=gtk_page("list box", 200, field=at.ROLE_TEXT))))
    assert "another window covers part of this one" in text
    assert TREE_COMPLETE_CLAIM not in text


@pytest.mark.parametrize("role", [at.ROLE_TEXT, at.ROLE_PASSWORD_TEXT])
def test_a_scrolled_page_of_plain_boxes_is_complete(new_desk: NewDesk, role: int) -> None:
    # Scrolled past the field: it says so, and among plain boxes that is right.
    desk = new_desk(objects=gtk_page("boxes alone", TOP + 60, field=role))
    snap = read(desk)
    assert not snap.truncated
    assert snap.has_secure is (role == at.ROLE_PASSWORD_TEXT)
    assert bool(snap.image_jpeg) is not snap.has_secure
    assert questions(desk) == 1


@pytest.mark.parametrize("scrolled", [0, 200])
def test_no_picture_of_a_page_whose_text_fields_may_hide_their_text(
    new_desk: NewDesk, captured: list[int], scrolled: int
) -> None:
    objects = gtk_page("list box", scrolled, field=at.ROLE_TEXT)
    desk = new_desk(objects=objects, toolkit=("Other", "1.0"))
    assert NOT_CHECKED in render(read(desk))
    assert questions(desk) == 0 and captured == []


def test_a_walk_that_was_cut_gets_no_picture_and_is_not_asked(
    new_desk: NewDesk, captured: list[int]
) -> None:
    desk = new_desk(objects=gtk_page("list box", 200))
    assert read(desk, SnapshotRequest(want_image=True, max_nodes=3)).truncated
    assert questions(desk) == 0 and captured == []


def test_a_named_page_that_gives_no_place_is_listed_without_one(new_desk: NewDesk) -> None:
    objects = gtk_page("boxes alone", 350, field=at.ROLE_TEXT)
    objects[VIEW].name = "Details"
    assert new_desk(objects=objects).rec("Details").frame is None


# ---------------------------------------------------------------------------
# A page in a browser
# ---------------------------------------------------------------------------

CHROMIUM = ("Chromium", "1.0")
GECKO = ("Gecko", "162.0.2")
BROWSERS = pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO])


@BROWSERS
def test_no_picture_shows_a_password_field_in_a_part_that_was_scrolled_away(
    new_desk: NewDesk, captured: list[int], toolkit: tuple[str, str]
) -> None:
    snap = read(new_desk(objects=web_page(), toolkit=toolkit))
    assert snap.has_secure and snap.image_jpeg == b""
    assert captured == []


@BROWSERS
def test_a_dialog_in_a_part_that_was_scrolled_away_is_reported_missing(
    new_desk: NewDesk, toolkit: tuple[str, str]
) -> None:
    desk = new_desk(objects=web_page(field=at.ROLE_TEXT), toolkit=toolkit)
    snap = read(desk)
    assert (snap.image_jpeg, snap.has_secure, snap.truncated) == (JPEG, False, True)
    assert questions(desk) == 2, "not one for what was left out and one for the page"
    assert NOT_LISTED in render(snap)


@BROWSERS
@pytest.mark.parametrize("role", [at.ROLE_TEXT, at.ROLE_PASSWORD_TEXT])
def test_a_page_with_nothing_on_the_screen_left_out_is_complete(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int
) -> None:
    desk = new_desk(objects=scrolled_past(field=role), toolkit=toolkit)
    snap = read(desk)
    assert (snap.image_jpeg, snap.has_secure, snap.truncated) == (JPEG, False, False)
    assert questions(desk) == 2, "not one for what was left out and one for the page"


def test_an_app_that_does_not_give_its_name_may_be_a_browser(
    new_desk: NewDesk, captured: list[int]
) -> None:
    assert NOT_CHECKED in render(read(new_desk(objects=web_page(), toolkit=None)))
    assert captured == []


@pytest.mark.parametrize("role", [at.ROLE_TEXT, at.ROLE_PASSWORD_TEXT])
@pytest.mark.parametrize("path", ["/web", "/label"], ids=["listed", "not listed"])
def test_a_part_that_does_not_give_its_role_is_no_password_field_and_gives_no_picture(
    new_desk: NewDesk, captured: list[int], path: str, role: int
) -> None:
    desk = new_desk(objects=web_page(field=role), toolkit=CHROMIUM)

    def go_silent(call: Call) -> None:
        if call.member == "GetMatches":
            desk.node(path).overrides["GetRole"] = FAILED

    desk.bus.on_call = go_silent
    snap = read(desk)
    assert snap.has_secure is (role == at.ROLE_PASSWORD_TEXT)
    assert captured == []
    assert snap.has_secure or NOT_CHECKED in render(snap)


@pytest.mark.parametrize(
    ("kept", "high", "missing"),
    [(HIDDEN, 20, False), (AWAY, 0, False), (AWAY, 20, True)],
    ids=["the choice of a closed selection box", "what a closed part folds away", "on the screen"],
)
def test_a_part_is_missing_when_it_has_a_size_and_what_holds_it_is_visible(
    new_desk: NewDesk, kept: frozenset[int], high: int, missing: bool
) -> None:
    objects = scrolled_past()
    objects["/web"].children.append("/holder")
    objects["/holder"] = FakeAccessible(states=set(kept), children=["/held"])
    objects["/held"] = FakeAccessible(role=at.ROLE_LABEL, extents=(120, 80, 60, high))
    snap = read(new_desk(objects=objects, toolkit=CHROMIUM))
    assert (snap.image_jpeg, snap.truncated) == (JPEG, missing)


def test_a_part_that_came_after_the_walk_is_not_a_missing_one(new_desk: NewDesk) -> None:
    objects = {**scrolled_past(), "/new": FakeAccessible(role=at.ROLE_LABEL)}
    desk = new_desk(objects=objects, toolkit=CHROMIUM)

    def comes(call: Call) -> None:
        if call.member == "GetMatches":
            desk.node("/web").children[1:] = ["/new"]

    desk.bus.on_call = comes
    snap = read(desk)
    assert (snap.image_jpeg, snap.truncated) == (JPEG, False)


def test_no_picture_of_a_browser_window_that_says_it_shows_nothing(
    new_desk: NewDesk, captured: list[int]
) -> None:
    objects = scrolled_past()
    objects["/web"].states = set(AWAY)
    assert NOT_CHECKED in render(read(new_desk(objects=objects, toolkit=CHROMIUM)))
    assert captured == []


# ---------------------------------------------------------------------------
# A field that hides its text while the walk runs
# ---------------------------------------------------------------------------

SCROLLED = functools.partial(gtk_page, "boxes alone", 600, field=at.ROLE_TEXT)


def one_document() -> dict[str, FakeAccessible]:
    return {FRAME: window("/web"), "/web": FakeAccessible(role=at.ROLE_DOCUMENT_WEB)}


#: Where such a field can be: the window, what holds the field, the toolkit, and the field's role.
#: In the first three the app is asked for the password fields there.
PLACES: dict[str, tuple[Callable[[], dict[str, FakeAccessible]], str, tuple[str, str], int]] = {
    "on a page of GTK": (SCROLLED, "/page", GTK3, at.ROLE_TEXT),
    "on a page of Chromium": (scrolled_past, "/web", CHROMIUM, at.ROLE_ENTRY),
    # A field that offers words to choose from is a combo box until it hides its text.
    "on a page of Firefox": (scrolled_past, "/web", GECKO, at.ROLE_COMBO_BOX),
    "beside a page of GTK": (SCROLLED, FRAME, GTK3, at.ROLE_TEXT),
    "in a window without a page": (lambda: {FRAME: window()}, FRAME, GTK3, at.ROLE_SPIN_BUTTON),
    "on a page that is all in view": (one_document, "/web", GECKO, at.ROLE_ENTRY),
}
#: What the field is when the walk has read it.
BY_THEN = (
    "hides its text",
    "hides its text and gives no states",
    "is gone",
    "gives no role",
    "gives no states",
)


def become(desk: Desk, holder: str, by_then: str) -> None:
    """:data:`ENTRY`, which lies in *holder*, is now what *by_then* says."""
    field = desk.node(ENTRY)
    if "hides its text" in by_then:
        field.role = at.ROLE_PASSWORD_TEXT
    if by_then == "is gone":  # another one is in its place
        field.states = {at.STATE_DEFUNCT}
        beside = desk.node(holder).children
        beside[beside.index(ENTRY)] = "/hiding"
        desk.bus.apps[BUS].objects["/hiding"] = typed("", role=at.ROLE_PASSWORD_TEXT)
    if "gives no" in by_then:
        field.overrides["GetState" if "states" in by_then else "GetRole"] = FAILED


def while_it_walks(desk: Desk, change: Callable[[], object], *, read_first: bool = True) -> None:
    """*change* happens once during a walk: after :data:`ENTRY` was read with its text and what is
    selected in it, or else as the walk comes to it."""
    was_read = not read_first

    def watch(call: Call) -> None:
        nonlocal was_read
        if (call.path, call.member) == (ENTRY, "GetText"):
            was_read = True
        elif was_read and call.member in ("GetMatches", "GetRole", "GetName"):
            if read_first or call.path == ENTRY:
                desk.bus.on_call = lambda _call: None
                change()

    desk.bus.on_call = watch


@pytest.mark.parametrize("by_then", BY_THEN)
@pytest.mark.parametrize("place", PLACES)
def test_the_reply_has_no_text_of_a_field_that_may_hide_it_by_the_end_of_the_walk(
    new_desk: NewDesk, captured: list[int], place: str, by_then: str
) -> None:
    make, holder, toolkit, role = PLACES[place]
    objects = make()
    objects[holder].children += [ENTRY, "/name"]
    objects[ENTRY] = typed(WORDS, at.STATE_FOCUSED, role=role)
    objects[ENTRY].name = WORDS  # some fields give their text as their name
    objects[ENTRY].selection = (0, len("sunlit"))
    objects["/name"] = typed("ada", role=role)
    desk = new_desk(objects=objects, toolkit=toolkit)
    shown = read(desk)
    assert (shown.selected_text, shown.has_secure) == ("sunlit", False)
    assert WORDS in render(shown) and len(captured) == 1

    while_it_walks(desk, lambda: become(desk, holder, by_then))
    snap = read(desk)
    text = render(snap)
    assert "sunlit" not in text and "harbour" not in text
    assert (snap.selected_text, snap.selected_from) == ("", "")
    assert "ada" in text  # the field beside it keeps its own
    assert len(captured) == 1
    asked = place in list(PLACES)[:3]
    assert snap.has_secure is ("hides its text" in by_then or asked and by_then == "is gone")
    assert snap.has_secure or NOT_CHECKED in text


@pytest.mark.parametrize("role", [at.ROLE_TEXT, at.ROLE_LABEL], ids=["a text view", "a label"])
def test_a_field_that_passed_because_it_offers_copy_must_still_offer_it(
    new_desk: NewDesk, captured: list[int], role: int
) -> None:
    """GTK 4, where a label offers it as well, and only while a part of it is selected."""
    objects = {FRAME: window(ENTRY), ENTRY: typed(WORDS, role=role)}
    objects[ENTRY].interfaces = [*objects[ENTRY].interfaces, ACTION]
    objects[ENTRY].actions = [("clipboard.copy", "", ""), ("menu.popup", "", "")]
    desk = new_desk(objects=objects, toolkit=("GTK", "4.14.5"))
    snap = read(desk)
    assert WORDS in render(snap) and not snap.has_secure and len(captured) == 1

    while_it_walks(desk, lambda: desk.node(ENTRY).actions.pop(0))
    snap = read(desk)
    assert snap.has_secure is (role == at.ROLE_TEXT)
    assert (WORDS in render(snap)) is not snap.has_secure
    assert len(captured) == (1 if snap.has_secure else 2)


@pytest.mark.parametrize("offers", [("copy", "cut"), ("cut", "copy", "paste")])
def test_a_field_that_lost_cut_passes_while_it_offers_copy(
    new_desk: NewDesk, captured: list[int], offers: tuple[str, ...]
) -> None:
    objects = {FRAME: window(ENTRY), ENTRY: typed(WORDS)}
    objects[ENTRY].interfaces = [*objects[ENTRY].interfaces, ACTION]
    objects[ENTRY].actions = [(f"clipboard.{name}", "", "") for name in offers]
    desk = new_desk(objects=objects, toolkit=("GTK", "4.14.5"))
    copy = [("clipboard.copy", "", "")]
    while_it_walks(desk, lambda: setattr(desk.node(ENTRY), "actions", copy))
    snap = read(desk)
    assert desk.node(ENTRY).actions == copy
    assert WORDS in render(snap) and not snap.has_secure and len(captured) == 1


@pytest.mark.parametrize(
    "by_then,read_first",
    [
        *((by_then, True) for by_then in BY_THEN),
        ("hides its text", False),
        ("gives no role", False),
    ],
    ids=[*BY_THEN, "hides its text before it is read", "gives no role when it is read"],
)
@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["Chromium", "Firefox"])
def test_no_part_of_a_web_page_is_named_after_the_text_of_such_a_field(
    new_desk: NewDesk, toolkit: tuple[str, str], by_then: str, read_first: bool
) -> None:
    """A browser names a label and a button after the field they belong to, and anew with it."""
    objects = one_document()
    objects["/web"].children = ["/around", "/clear", "/clock"]
    objects["/around"] = FakeAccessible(
        role=at.ROLE_LABEL, name=f"Key word {WORDS}", children=[ENTRY]
    )
    objects["/clear"] = FakeAccessible(role=at.ROLE_PUSH_BUTTON, name=f"Clear {WORDS}")
    objects["/clock"] = FakeAccessible(role=at.ROLE_LABEL, name="12:00", text="12:00")
    objects[ENTRY] = typed(WORDS)
    desk = new_desk(objects=objects, toolkit=toolkit)
    shown = render(read(desk))
    assert shown.count(WORDS) == 3 and "12:00" in shown

    def change() -> None:
        become(desk, "/around", by_then)
        for path, name in (("/around", "Key word"), ("/clear", "Clear"), ("/clock", "12:01")):
            desk.node(path).name = name

    while_it_walks(desk, change, read_first=read_first)
    text = render(read(desk))
    assert WORDS not in text
    assert "Key word" in text and "Clear" in text
    assert "12:01" in text and "12:00" not in text  # what has another name keeps no older text


@pytest.mark.parametrize(
    "toolkit,role,times",
    [
        (GTK3, at.ROLE_PASSWORD_TEXT, 1),
        (CHROMIUM, at.ROLE_ENTRY, 1),
        (CHROMIUM, at.ROLE_PASSWORD_TEXT, 2),
    ],
    ids=["GTK", "no password field", "a browser with a password field"],
)
def test_names_are_asked_for_again_in_a_browser_with_a_password_field_alone(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int, times: int
) -> None:
    front = FakeAccessible(role=at.ROLE_LABEL, name="Front")
    objects = {FRAME: window("/front", ENTRY), "/front": front, ENTRY: typed("", role=role)}
    desk = new_desk(objects=objects, toolkit=toolkit)
    assert "Front" in render(read(desk))
    assert desk.bus.calls_to("/front").count("Get:Name") == times


@pytest.mark.parametrize("by_then", ["hides its text", "gives no role"])
def test_a_walk_that_was_cut_has_no_text_of_such_a_field_either(
    new_desk: NewDesk, by_then: str
) -> None:
    objects = {FRAME: window(ENTRY, "/more"), ENTRY: typed(WORDS), "/more": typed("ada")}
    desk = new_desk(objects=objects)
    budget = SnapshotRequest(want_image=True, max_nodes=2)
    assert WORDS in render(read(desk, budget))
    while_it_walks(desk, lambda: become(desk, FRAME, by_then))
    snap = read(desk, budget)
    assert snap.truncated and WORDS not in render(snap)
    assert NOT_CHECKED not in render(snap)  # a larger budget does help here


# ---------------------------------------------------------------------------
# An app that does not answer, and what is left alone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", NO_ANSWER.values(), ids=list(NO_ANSWER))
@pytest.mark.parametrize("browser", [False, True], ids=["GTK", "a browser"])
def test_no_picture_when_the_app_does_not_look_for_itself(
    new_desk: NewDesk, captured: list[int], browser: bool, answer: Any
) -> None:
    role = at.ROLE_TEXT
    objects = web_page(field=role) if browser else gtk_page("list box", 200, field=role)
    objects[FRAME if browser else AREA].overrides["GetMatches"] = answer
    desk = new_desk(objects=objects, toolkit=CHROMIUM if browser else GTK3)
    snap = read(desk)
    assert questions(desk) == 1
    text = render(snap)
    assert NOT_CHECKED in text and "cannot be confirmed free of a secure" in text
    assert "Re-run with a higher" not in text
    assert captured == []


@pytest.mark.parametrize("toolkit", [GTK3, ("VCL", "24.2"), ("Qt", "6.7.2")])
def test_a_window_without_a_scrolled_page_is_asked_nothing(
    new_desk: NewDesk, toolkit: tuple[str, str]
) -> None:
    objects = {
        FRAME: window("/front", "/behind", "/bar"),
        "/front": FakeAccessible(role=at.ROLE_LABEL, name="Front"),
        "/behind": FakeAccessible(states=set(AWAY)),
        "/bar": FakeAccessible(role=at.ROLE_SCROLL_BAR, states=set(AWAY), interfaces=[ACC, VALUE]),
    }
    desk = new_desk(objects=objects, toolkit=toolkit)
    snap = read(desk)
    assert (snap.image_jpeg, snap.truncated) == (JPEG, False)
    assert questions(desk) == 0
    assert "Get:CurrentValue" not in desk.bus.calls_to("/bar")


def test_a_search_for_a_scroll_bar_does_not_go_into_a_page_that_is_not_showing(
    new_desk: NewDesk,
) -> None:
    desk = new_desk(objects=gtk_page("boxes alone", 350))
    area = next(rec for rec in read(desk).elements if rec.role == "scrollarea")
    before = len(desk.bus.calls)
    assert not desk.backend.scroll(desk.app, area, SCROLL_DOWN, 1).ok
    asked = {path for _bus, path, *_ in desk.bus.calls[before:]}
    assert VIEW in asked and "/page" not in asked
