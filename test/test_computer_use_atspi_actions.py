"""Tests for ``kiro_crew.computer_use.atspi_actions`` against an in-memory AT-SPI bus.

The fake fails the test on any banned call. Every write here is followed by the
readback the module promises, and every unanswered write is proven not re-sent.
"""

from __future__ import annotations

import math

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    EDIT,
    FAILED,
    GTK3,
    GTK4,
    HANG,
    QT5,
    SHOWN,
    TEXT,
    VALUE,
    FakeAccessible,
    FakeAtspiBus,
    make_app,
)

from kiro_crew.computer_use import atspi_actions as aa
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use.atspi_tree import AtspiClient, Node, Ref, WalkRefs
from kiro_crew.computer_use.types import (
    READBACK_MATCHED,
    REFUSAL_SECURE_TARGET,
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
    SURFACE_NATIVE,
    ComputerUseError,
)
from kiro_crew.dbus_client import DBusConnectionLost, DBusTimeout
from kiro_crew.dbus_wire import Variant
from kiro_crew.testing.clock import ManualClock

APP = ":1.20"
PID = 4242
FRAME = "/org/a11y/atspi/accessible/1"
START = 1000.0
DEADLINE = START + 20.0
LABEL = "Calculator"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=START)


@pytest.fixture
def deadline(clock: ManualClock) -> float:
    """An action's deadline on the virtual clock: nothing here waits in real time."""
    return clock.monotonic() + DEADLINE - START


def shown(*extra: int) -> set[int]:
    return set(SHOWN) | set(extra)


def button(name: str, actions: tuple[str, ...] = ("click",), **kw: object) -> FakeAccessible:
    kw.setdefault("interfaces", [ACC, COMP, ACTION])
    return FakeAccessible(
        role=at.ROLE_PUSH_BUTTON,
        name=name,
        actions=[(a, "", "") for a in actions],
        **kw,  # type: ignore[arg-type]
    )


def entry(text: str = "", **kw: object) -> FakeAccessible:
    kw.setdefault("interfaces", [ACC, COMP, TEXT, EDIT])
    kw.setdefault("states", shown(at.STATE_EDITABLE, at.STATE_FOCUSABLE))
    kw.setdefault("role", at.ROLE_TEXT)
    return FakeAccessible(text=text, **kw)  # type: ignore[arg-type]


def copyable_entry() -> FakeAccessible:
    """A text field a toolkit that is not proven still shows is ordinary: it can copy."""
    return entry("", interfaces=[ACC, COMP, TEXT, EDIT, ACTION], actions=[("copy", "", "")])


def slider(value: float = 50.0, **kw: object) -> FakeAccessible:
    kw.setdefault("interfaces", [ACC, COMP, VALUE])
    kw.setdefault("role", at.ROLE_SLIDER)
    return FakeAccessible(value=value, **kw)  # type: ignore[arg-type]


class World:
    """One app on a fake bus, a client, and the snapshot a model would have seen."""

    def __init__(
        self,
        clock: ManualClock,
        objects: dict[str, FakeAccessible],
        *,
        toolkit: tuple[str, str] = GTK3,
        deadline: float = DEADLINE,
    ) -> None:
        nested = {c for o in objects.values() for c in o.children if isinstance(c, str)}
        children = [p for p in objects if p != FRAME and p not in nested]
        objects.setdefault(FRAME, FakeAccessible(role=at.ROLE_FRAME, name=LABEL, children=children))
        self.clock = clock
        self.toolkit = toolkit
        self.bus = FakeAtspiBus(
            [make_app(APP, PID, [FRAME], objects, toolkit=toolkit)], clock=clock
        )
        self.client = AtspiClient(self.bus, clock=clock.monotonic)
        walk = self.client.walk(
            Ref(APP, FRAME), max_nodes=500, max_depth=10, text_limit=100, deadline=deadline
        )
        self.paths = [n.ref.path for n in walk.nodes]
        self.refs = WalkRefs(
            window_key="0x3a00007",
            refs=tuple(n.ref for n in walk.nodes),
            roles=tuple(n.role for n in walk.nodes),
            names=tuple(n.name for n in walk.nodes),
            surfaces=(SURFACE_NATIVE,) * len(walk.nodes),
            toolkit=walk.toolkit,
            captured_at=START,
        )
        self.bus.calls.clear()
        self.bus.batches.clear()

    def obj(self, path: str) -> FakeAccessible:
        return self.bus.node(APP, path)

    def index(self, path: str) -> int:
        return self.paths.index(path)

    def check(
        self, path: str, *, for_write: bool = True, deadline: float = DEADLINE
    ) -> tuple[Ref, Node]:
        return aa.live_check(
            self.client,
            self.refs,
            self.index(path),
            app_label=LABEL,
            for_write=for_write,
            deadline=deadline,
        )


def plain(action_names: tuple[str, ...] = (), states: frozenset[int] = frozenset()) -> Node:
    return Node(
        ref=Ref(APP, "/x"),
        role=at.ROLE_PUSH_BUTTON,
        role_name="push button",
        name="x",
        states=states,
        interfaces=frozenset({ACC, ACTION}),
        child_count=0,
        depth=1,
        parent=0,
        action_names=action_names,
    )


# ---------------------------------------------------------------------------
# What an element offers
# ---------------------------------------------------------------------------


def test_chromium_generic_actions_are_never_advertised() -> None:
    node = plain(("clickancestor", "click", "showcontextmenu"))
    assert aa.vocabulary(node) == (aa.ACTION_PRESS,)
    assert aa.ladder_for(aa.ACTION_SHOWMENU, node) == ("showcontextmenu",)
    assert aa.ladder_for(aa.ACTION_PRESS, node) == ("click",)


def test_a_toggle_is_both_a_press_and_a_toggle() -> None:
    node = plain(("toggle",))
    assert aa.vocabulary(node) == (aa.ACTION_PRESS, aa.ACTION_TOGGLE)


def test_the_press_ladder_keeps_its_own_order() -> None:
    node = plain(("open", "activate", "press"))
    assert aa.ladder_for(aa.ACTION_PRESS, node) == ("press", "activate", "open")


def test_expand_and_collapse_follow_the_expanded_state() -> None:
    names = ("expand or contract",)
    collapsed = plain(names, frozenset({at.STATE_EXPANDABLE}))
    expanded = plain(names, frozenset({at.STATE_EXPANDABLE, at.STATE_EXPANDED}))
    flat = plain(names)
    assert aa.vocabulary(collapsed) == (aa.ACTION_EXPAND,)
    assert aa.vocabulary(expanded) == (aa.ACTION_COLLAPSE,)
    assert aa.vocabulary(flat) == ()


def test_an_unknown_vocabulary_word_offers_nothing() -> None:
    assert aa.ladder_for("dance", plain(("click",))) == ()


# ---------------------------------------------------------------------------
# live_check
# ---------------------------------------------------------------------------


def test_live_check_returns_a_fresh_read(clock: ManualClock) -> None:
    world = World(clock, {"/b7": button("7")})
    ref, node = world.check("/b7")
    assert ref == Ref(APP, "/b7")
    assert node.action_names == ("click",)
    assert world.bus.calls_to("/b7")[:5] == [
        "GetRole",
        "GetState",
        "GetInterfaces",
        "Get:Name",
        "Get:ChildCount",
    ]


def test_live_check_refuses_an_index_out_of_range(deadline: float, clock: ManualClock) -> None:
    world = World(clock, {"/b7": button("7")})
    with pytest.raises(ComputerUseError) as raised:
        aa.live_check(
            world.client, world.refs, 99, app_label=LABEL, for_write=False, deadline=deadline
        )
    assert str(raised.value) == aa.ERR_ELEMENT_GONE.format(index=99, app=LABEL)
    assert world.bus.calls == []


def test_live_check_refuses_a_vanished_element(clock: ManualClock) -> None:
    world = World(clock, {"/b7": button("7")})
    del world.bus.apps[APP].objects["/b7"]
    with pytest.raises(ComputerUseError) as raised:
        world.check("/b7")
    assert str(raised.value) == aa.ERR_ELEMENT_GONE.format(index=world.index("/b7"), app=LABEL)


@pytest.mark.parametrize("change", ["role", "name"])
def test_live_check_refuses_a_changed_element(clock: ManualClock, change: str) -> None:
    world = World(clock, {"/b7": button("7")})
    if change == "role":
        world.obj("/b7").role = at.ROLE_TOGGLE_BUTTON
    else:
        world.obj("/b7").name = "8"
    with pytest.raises(ComputerUseError) as raised:
        world.check("/b7")
    assert str(raised.value) == aa.ERR_ELEMENT_CHANGED.format(index=world.index("/b7"), app=LABEL)


def test_live_check_refuses_to_write_a_secure_element(clock: ManualClock) -> None:
    world = World(clock, {"/pw": entry("x", role=at.ROLE_PASSWORD_TEXT)})
    _, node = world.check("/pw", for_write=False)
    assert node.secure_reason == at.SECURE_PASSWORD
    with pytest.raises(ComputerUseError) as raised:
        world.check("/pw")
    assert str(raised.value) == REFUSAL_SECURE_TARGET.format(
        index=world.index("/pw"), app=LABEL, subrole=at.SECURE_PASSWORD
    )


# ---------------------------------------------------------------------------
# do_ladder
# ---------------------------------------------------------------------------


def press(
    world: World,
    path: str,
    ladder: tuple[str, ...] = aa.PRESS_LADDER,
    *,
    deadline: float = DEADLINE,
) -> str:
    ref, node = world.check(path)
    name = aa.do_ladder(
        world.client,
        ref,
        node,
        ladder,
        toolkit=world.toolkit,
        verb="press",
        index=world.index(path),
        app_label=LABEL,
        deadline=deadline,
    )
    assert name is not None
    return name


def test_do_ladder_sends_the_ladder_name_never_position_zero(clock: ManualClock) -> None:
    world = World(clock, {"/b": button("OK", ("clickancestor", "press", "click"))})
    assert press(world, "/b") == "click"
    assert [c[4] for c in world.bus.members("DoAction")] == [(2,)]


def test_do_ladder_with_no_offered_name_sends_nothing(deadline: float, clock: ManualClock) -> None:
    world = World(clock, {"/b": button("OK", ("clickancestor",))})
    ref, node = world.check("/b")
    sent = aa.do_ladder(
        world.client,
        ref,
        node,
        aa.PRESS_LADDER,
        toolkit=world.toolkit,
        verb="press",
        index=1,
        app_label=LABEL,
        deadline=deadline,
    )
    assert sent is None
    assert world.bus.members("DoAction") == []


@pytest.mark.parametrize("refusal", ["false", "error"])
def test_do_ladder_reports_a_refusal(clock: ManualClock, refusal: str) -> None:
    world = World(clock, {"/b": button("OK")})
    if refusal == "false":
        world.obj("/b").action_result = False
    else:
        world.obj("/b").overrides = {"DoAction": FAILED}
    with pytest.raises(ComputerUseError) as raised:
        press(world, "/b")
    assert str(raised.value) == aa.ERR_ACTION_REFUSED.format(
        verb="press", index=world.index("/b"), app=LABEL
    )
    assert len(world.bus.members("DoAction")) == 1


def test_an_unanswered_action_is_unconfirmed_and_not_resent(clock: ManualClock) -> None:
    world = World(clock, {"/b": button("OK")})
    world.obj("/b").overrides = {"DoAction": HANG}
    with pytest.raises(ComputerUseError) as raised:
        press(world, "/b")
    assert str(raised.value) == aa.ERR_WRITE_UNCONFIRMED.format(
        app=LABEL, secs=at.CALL_TIMEOUT_SECS, verb="press"
    )
    assert len(world.bus.members("DoAction")) == 1
    assert clock.monotonic() == START + at.CALL_TIMEOUT_SECS


def test_seven_times_six_by_element(clock: ManualClock) -> None:
    world = World(
        clock,
        {
            "/b7": button("7"),
            "/bx": button("×"),
            "/b6": button("6"),
            "/beq": button("="),
        },
    )
    for path in ("/b7", "/bx", "/b6", "/beq"):
        assert press(world, path) == "click"
    pressed = [c[1] for c in world.bus.members("DoAction")]
    assert pressed == ["/b7", "/bx", "/b6", "/beq"]
    assert world.bus.violations == []
    assert world.bus.sent_twice() == []


# ---------------------------------------------------------------------------
# grab_focus
# ---------------------------------------------------------------------------


def node_of(world: World, path: str) -> Node:
    """The node the caller re-read, built from the fake without a call on the bus."""
    obj = world.obj(path)
    return Node(
        ref=Ref(APP, path),
        role=obj.role,
        role_name="",
        name=obj.name,
        states=frozenset(obj.states),
        interfaces=frozenset(obj.interfaces),
        child_count=0,
        depth=1,
        parent=0,
        action_names=(),
    )


def focus(world: World, path: str, *, deadline: float = DEADLINE, **kw: object) -> bool:
    return aa.grab_focus(
        world.client,
        Ref(APP, path),
        node_of(world, path),
        toolkit=world.toolkit,
        index=world.index(path),
        app_label=LABEL,
        deadline=deadline,
        clock=world.clock.monotonic,
        sleep=world.clock.sleep,
        **kw,  # type: ignore[arg-type]
    )


def test_grab_focus_is_true_once_a_read_shows_focused(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry()})
    assert focus(world, "/e") is True
    assert clock.sleeps == ()
    # The caret and selection are read before the grab, and nothing else is sent first.
    assert world.bus.calls_to("/e")[:3] == ["Get:CaretOffset", "GetNSelections", "GrabFocus"]


@pytest.mark.parametrize("late", [False, True])
def test_grab_focus_polls_until_the_settle_bound(clock: ManualClock, late: bool) -> None:
    world = World(clock, {"/e": entry()})
    world.obj("/e").takes_focus = False
    assert focus(world, "/e", late=late) is False
    assert max(clock.sleeps) == aa.FOCUS_POLL_SECS
    left = aa.FOCUS_SETTLE_SECS - sum(clock.sleeps)
    assert -1e-9 <= left < aa.FOCUS_POLL_SECS
    assert world.bus.members("GrabFocus") and len(world.bus.members("GrabFocus")) == 1


@pytest.mark.parametrize(
    ("late", "shows_after", "waited"),
    [
        (False, 3, 5),
        (False, 7, 15),
        (False, 60, 75),
        (False, 80, 125),
        (True, 3, 50),
        (True, 60, 100),
    ],
)
def test_grab_focus_reads_again_soon_where_the_tree_is_not_late(
    clock: ManualClock, late: bool, shows_after: int, waited: int
) -> None:
    world = World(clock, {"/e": entry()})
    field = world.obj("/e")
    field.takes_focus = False
    shown_from = clock.monotonic() + shows_after / 1000

    def says_it_later(_call: object) -> None:
        if clock.monotonic() >= shown_from:
            field.states.add(at.STATE_FOCUSED)

    world.bus.on_call = says_it_later
    assert focus(world, "/e", late=late) is True
    assert sum(clock.sleeps) == pytest.approx(waited / 1000)


def test_grab_focus_refused_is_false(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry()})
    world.obj("/e").overrides = {"GrabFocus": FAILED}
    assert focus(world, "/e") is False
    assert world.bus.members("GetRole") == []


def test_an_unanswered_grab_focus_raises(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry()})
    world.obj("/e").overrides = {"GrabFocus": HANG}
    with pytest.raises(DBusTimeout):
        focus(world, "/e")
    assert len(world.bus.members("GrabFocus")) == 1


def test_grab_focus_on_a_field_that_turned_secure(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry()})
    world.obj("/e").role = at.ROLE_PASSWORD_TEXT
    assert focus(world, "/e", refuse_secure=True) is False
    assert focus(world, "/e") is True


def test_grab_focus_on_a_vanished_element(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry()})
    world.obj("/e").overrides = {"GetRole": "org.freedesktop.DBus.Error.UnknownObject"}
    assert focus(world, "/e") is False


# A focus grab leaves the caret and selection as they were. GTK's entry selects all
# its text on every GrabFocus while gtk-entry-select-on-focus is on, its default.

PUT_BACK = ("SetCaretOffset", "SetSelection")


def selecting(text: str, **kw: object) -> FakeAccessible:
    return entry(text, select_on_focus=True, **kw)


def put_back_calls(world: World) -> list[tuple[str, tuple]]:
    return [(c[3], c[4]) for c in world.bus.calls if c[3] in PUT_BACK]


def test_a_grab_that_selected_the_text_puts_the_caret_back(clock: ManualClock) -> None:
    world = World(clock, {"/e": selecting("hello", caret=2)})
    assert focus(world, "/e") is True
    obj = world.obj("/e")
    assert (obj.caret, obj.selection) == (2, None)
    assert put_back_calls(world) == [("SetCaretOffset", (2,))]


@pytest.mark.parametrize(
    ("caret", "sent"),
    [(1, ("SetSelection", (0, 4, 1))), (4, ("SetSelection", (0, 1, 4)))],
    ids=["caret-at-start", "caret-at-end"],
)
def test_a_selection_the_grab_replaced_is_set_back_with_its_caret_end_last(
    clock: ManualClock, caret: int, sent: tuple[str, tuple]
) -> None:
    world = World(clock, {"/e": selecting("hello", caret=caret, selection=(1, 4))})
    assert focus(world, "/e") is True
    obj = world.obj("/e")
    assert (obj.caret, obj.selection) == (caret, (1, 4))
    assert put_back_calls(world) == [sent]


def test_a_whole_selection_the_grab_turned_around_gets_its_caret_back(
    clock: ManualClock,
) -> None:
    # The span is the same, but Shift and an arrow would now move the other end.
    world = World(clock, {"/e": selecting("hello", caret=0, selection=(0, 5))})
    assert focus(world, "/e") is True
    obj = world.obj("/e")
    assert (obj.caret, obj.selection) == (0, (0, 5))
    assert put_back_calls(world) == [("SetSelection", (0, 5, 0))]


def test_a_selection_the_grab_kept_is_left_alone(clock: ManualClock) -> None:
    # A selection the user or the model made stays, so typing still replaces it.
    world = World(clock, {"/e": entry("hello", caret=5, selection=(0, 5))})
    assert focus(world, "/e") is True
    assert world.obj("/e").selection == (0, 5)
    assert put_back_calls(world) == []


def test_an_unreported_caret_is_collapsed_where_the_grab_left_it(clock: ManualClock) -> None:
    # Gecko reports no caret for a field without focus, so there is no place to restore.
    world = World(clock, {"/e": selecting("hello", caret=-1)})
    assert focus(world, "/e") is True
    assert world.obj("/e").selection is None
    assert put_back_calls(world) == [("SetCaretOffset", (5,))]


def no_caret() -> tuple[str, tuple]:
    return ("v", (Variant("i", -1),))


@pytest.mark.parametrize(
    ("overrides", "sent"),
    [
        ({"SetCaretOffset": FAILED}, [("SetCaretOffset", (5,))]),
        ({"Get:CaretOffset": no_caret()}, []),
    ],
    ids=["put-back-refused", "no-caret-at-all"],
)
def test_a_selection_that_cannot_be_put_back_refuses(
    clock: ManualClock, overrides: dict[str, object], sent: list[tuple[str, tuple]]
) -> None:
    world = World(clock, {"/e": selecting("hello", caret=5)})
    world.obj("/e").overrides = dict(overrides)
    with pytest.raises(ComputerUseError) as caught:
        focus(world, "/e")
    assert str(caught.value) == aa.ERR_FOCUS_SELECTED_TEXT.format(
        index=world.index("/e"), app=LABEL
    )
    assert put_back_calls(world) == sent
    assert len(world.bus.members("GrabFocus")) == 1


def test_marks_unread_before_the_grab_refuse_without_grabbing(clock: ManualClock) -> None:
    world = World(clock, {"/e": selecting("hello", caret=5)})
    world.obj("/e").overrides = {"GetNSelections": FAILED}
    with pytest.raises(ComputerUseError) as caught:
        focus(world, "/e")
    assert str(caught.value) == aa.ERR_FOCUS_MARKS_UNREAD.format(index=world.index("/e"), app=LABEL)
    assert world.bus.members("GrabFocus") == []


def test_marks_unread_after_the_grab_refuse(clock: ManualClock) -> None:
    world = World(clock, {"/e": selecting("hello", caret=5)})
    grab = world.bus._m_GrabFocus

    def going_quiet(app: object, obj: FakeAccessible, args: tuple) -> object:
        obj.overrides = {"GetSelection": FAILED}
        return grab(app, obj, args)  # type: ignore[arg-type]

    world.bus._m_GrabFocus = going_quiet  # type: ignore[method-assign]
    with pytest.raises(ComputerUseError) as caught:
        focus(world, "/e")
    assert str(caught.value) == aa.ERR_FOCUS_MARKS_UNREAD.format(index=world.index("/e"), app=LABEL)
    assert put_back_calls(world) == []


def test_an_element_without_text_is_focused_without_reading_marks(clock: ManualClock) -> None:
    world = World(clock, {"/b": button("7", interfaces=[ACC, COMP, ACTION])})
    assert focus(world, "/b") is True
    assert world.bus.calls_to("/b")[0] == "GrabFocus"
    assert not [c for c in world.bus.calls if c[2] == TEXT]


def grabbing(world: World, then: object) -> None:
    """Run *then* on the element inside its GrabFocus, after the fake's own grab."""
    grab = world.bus._m_GrabFocus

    def hooked(app: object, obj: FakeAccessible, args: tuple) -> object:
        reply = grab(app, obj, args)  # type: ignore[arg-type]
        then(obj)  # type: ignore[operator]
        return reply

    world.bus._m_GrabFocus = hooked  # type: ignore[method-assign]


def test_a_caret_that_moved_with_nothing_selected_is_left_where_it_is(
    clock: ManualClock,
) -> None:
    # A terminal's caret is its cursor, which output moves between two reads, and VTE
    # answers False to every SetCaretOffset. Nothing is selected, so no key replaces text.
    terminal = FakeAccessible(
        role=at.ROLE_TERMINAL,
        text="$ make\n",
        caret=7,
        interfaces=[ACC, COMP, TEXT],
        states=shown(at.STATE_FOCUSABLE),
        overrides={"SetCaretOffset": ("b", (False,))},
    )
    world = World(clock, {"/t": terminal})

    def output(obj: FakeAccessible) -> None:
        obj.text += "cc -c a.c\n"
        obj.caret = len(obj.text)

    grabbing(world, output)
    assert focus(world, "/t", refuse_secure=True) is True
    assert put_back_calls(world) == []
    assert world.obj("/t").caret == len("$ make\ncc -c a.c\n")


def test_a_grab_whose_focus_never_shows_still_puts_the_text_back(clock: ManualClock) -> None:
    # GTK selects in gtk_widget_grab_focus even when the window manager keeps the
    # window from taking focus, and typing through EditableText needs no focus.
    world = World(clock, {"/e": selecting("hello", caret=2)})
    world.obj("/e").takes_focus = False
    assert focus(world, "/e", refuse_secure=True) is False
    obj = world.obj("/e")
    assert (obj.caret, obj.selection) == (2, None)
    assert put_back_calls(world) == [("SetCaretOffset", (2,))]


@pytest.mark.parametrize("refuse_secure", [True, False], ids=["refused", "allowed"])
def test_a_field_that_turned_secure_in_the_grab_is_not_written(
    clock: ManualClock, refuse_secure: bool
) -> None:
    world = World(clock, {"/e": selecting("hello", caret=2)})

    def masked(obj: FakeAccessible) -> None:
        obj.role = at.ROLE_PASSWORD_TEXT

    grabbing(world, masked)
    assert focus(world, "/e", refuse_secure=refuse_secure) is (not refuse_secure)
    assert put_back_calls(world) == []


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, toolkit, length",
    [
        ("abc", "GTK", 3),
        ("é", "GTK", 2),
        ("é", "gail", 2),
        ("😀", "Qt", 2),
        ("é", "Qt", 1),
        ("abc", "Chromium", 3),
        ("é", "Chromium", None),
        ("", "", 0),
    ],
)
def test_insert_length(text: str, toolkit: str, length: int | None) -> None:
    assert aa.insert_length(text, toolkit) == length


def insert(world: World, path: str, text: str, *, deadline: float = DEADLINE) -> aa.InsertResult:
    ref, node = world.check(path)
    return aa.insert_text(
        world.client,
        ref,
        node,
        text,
        toolkit=world.toolkit,
        index=world.index(path),
        app_label=LABEL,
        deadline=deadline,
    )


def test_insert_text_goes_in_at_the_caret_and_is_counted(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("ab", caret=1)})
    assert insert(world, "/e", "xé") == aa.InsertResult(inserted=2, expected=2)
    assert world.obj("/e").text == "axéb"
    assert [c[4] for c in world.bus.members("InsertText")] == [(1, "xé", 3)]


@pytest.mark.parametrize("caret", [-1, 99])
def test_insert_text_without_a_usable_caret_appends(clock: ManualClock, caret: int) -> None:
    world = World(clock, {"/e": entry("ab", caret=caret)})
    insert(world, "/e", "c")
    assert world.obj("/e").text == "abc"


def test_insert_text_reports_a_short_insert(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("")})
    world.obj("/e").insert_takes = lambda text: text[:1]
    assert insert(world, "/e", "xy") == aa.InsertResult(inserted=1, expected=2)


@pytest.mark.parametrize("span", [(1, 3), (3, 1)])
def test_typing_replaces_the_selection(clock: ManualClock, span: tuple[int, int]) -> None:
    world = World(clock, {"/e": entry("abcd", caret=3, selection=span)})
    assert insert(world, "/e", "xy") == aa.InsertResult(inserted=2, expected=2, removed=2)
    assert world.obj("/e").text == "axyd"
    assert [c[4] for c in world.bus.members("DeleteText")] == [(1, 3)]
    assert [c[4][0] for c in world.bus.members("InsertText")] == [1]


def test_select_all_then_type_leaves_only_the_new_text(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("old", caret=3, selection=(0, 3))})
    assert insert(world, "/e", "new") == aa.InsertResult(inserted=3, expected=3, removed=3)
    assert world.obj("/e").text == "new"


def test_an_empty_selection_types_at_the_caret(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("ab", caret=1, selection=(1, 1))})
    insert(world, "/e", "x")
    assert world.obj("/e").text == "axb"
    assert world.bus.members("DeleteText") == []


def test_a_selection_past_the_text_is_clamped(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("abc", caret=0, selection=(1, 99))})
    insert(world, "/e", "x")
    assert [c[4] for c in world.bus.members("DeleteText")] == [(1, 3)]
    assert world.obj("/e").text == "ax"


@pytest.mark.parametrize(
    "override",
    [
        {"GetNSelections": FAILED},
        {"GetSelection": FAILED},
        {"GetNSelections": ("s", ("1",))},
        {"GetSelection": ("is", (0, "3"))},
    ],
)
def test_nothing_is_typed_when_the_selection_is_unreadable(
    clock: ManualClock, override: dict[str, object]
) -> None:
    world = World(clock, {"/e": entry("abc", caret=0, selection=(0, 3))})
    world.obj("/e").overrides = override
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "x")
    assert str(raised.value) == aa.ERR_TEXT_LENGTH_UNREAD.format(index=world.index("/e"), app=LABEL)
    assert world.bus.members("DeleteText") == [] and world.bus.members("InsertText") == []
    assert world.obj("/e").text == "abc"


def test_a_refused_delete_types_nothing(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("abc", caret=0, selection=(0, 3))})
    world.obj("/e").overrides = {"DeleteText": ("b", (False,))}
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "x")
    assert str(raised.value) == aa.ERR_TEXT_REFUSED.format(app=LABEL, index=world.index("/e"))
    assert world.bus.members("InsertText") == []


def test_an_unanswered_delete_is_unconfirmed_and_types_nothing(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("abc", caret=0, selection=(0, 3))})
    world.obj("/e").overrides = {"DeleteText": HANG}
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "x")
    assert "typing may or may not have happened" in str(raised.value)
    assert world.bus.members("InsertText") == []


def test_qt_counts_utf16_units(clock: ManualClock) -> None:
    world = World(clock, {"/e": copyable_entry()}, toolkit=QT5)
    world.obj("/e").insert_takes = lambda text: "xx"
    result = insert(world, "/e", "😀")
    assert result.expected == 2
    assert [c[4][2] for c in world.bus.members("InsertText")] == [2]


def test_nothing_is_typed_when_the_count_is_unreadable(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("ab")})
    world.obj("/e").overrides = {"Get:CharacterCount": FAILED}
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "c")
    assert str(raised.value) == aa.ERR_TEXT_LENGTH_UNREAD.format(index=world.index("/e"), app=LABEL)
    assert world.bus.members("InsertText") == []


def test_a_malformed_count_is_unreadable(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("ab")})
    world.obj("/e").overrides = {"Get:CharacterCount": ("v", (Variant("s", "2"),))}
    with pytest.raises(ComputerUseError):
        insert(world, "/e", "c")
    assert world.bus.members("InsertText") == []


def test_unknown_units_type_nothing(clock: ManualClock) -> None:
    world = World(clock, {"/e": copyable_entry()}, toolkit=("Tk", "8.6"))
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "é")
    assert str(raised.value) == aa.ERR_TEXT_UNITS_UNKNOWN.format(app=LABEL, index=world.index("/e"))
    assert world.bus.members("InsertText") == []


def test_a_refused_insert(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("ab")})
    world.obj("/e").edit_result = False
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "c")
    assert str(raised.value) == aa.ERR_TEXT_REFUSED.format(app=LABEL, index=world.index("/e"))


def test_an_unanswered_insert_is_unconfirmed_and_not_resent(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("ab")})
    world.obj("/e").overrides = {"InsertText": HANG}
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "c")
    assert "typing may or may not have happened" in str(raised.value)
    assert len(world.bus.members("InsertText")) == 1


# Typing over a selection removes it before the text goes in. From then on the field
# has changed, so every outcome names what was removed, never "nothing happened".


def selected_all(text: str = "1234") -> FakeAccessible:
    return entry(text, caret=len(text), selection=(0, len(text)))


def lost() -> DBusConnectionLost:
    return DBusConnectionLost("the bus closed the connection")


def answer_after_the_insert(obj: FakeAccessible, key: str, answer: object) -> None:
    """Answer *key* with *answer* once InsertText has run, as a field that stopped answering."""

    def takes(text: str) -> str:
        obj.overrides[key] = answer
        return text

    obj.insert_takes = takes


def test_an_insert_filtered_out_over_a_selection_counts_the_removal(clock: ManualClock) -> None:
    world = World(clock, {"/e": selected_all()})
    world.obj("/e").insert_takes = lambda text: ""
    assert insert(world, "/e", "ab") == aa.InsertResult(inserted=0, expected=2, removed=4)
    assert world.obj("/e").text == ""


@pytest.mark.parametrize(
    "failure, left",
    [
        ("refused", ""),
        ("false", ""),
        ("unanswered", ""),
        ("lost", ""),
        ("count refused", "ab"),
        ("count unanswered", "ab"),
        ("count lost", "ab"),
    ],
)
def test_a_failure_after_the_selection_was_removed_names_the_removal(
    clock: ManualClock, failure: str, left: str
) -> None:
    world = World(clock, {"/e": selected_all()})
    obj = world.obj("/e")
    if failure == "refused":
        obj.overrides = {"InsertText": FAILED}
    elif failure == "false":
        obj.overrides = {"InsertText": ("b", (False,))}
    elif failure == "unanswered":
        obj.overrides = {"InsertText": HANG}
    elif failure == "lost":
        obj.overrides = {"InsertText": DBusConnectionLost("the bus closed the connection")}
    elif failure == "count refused":
        answer_after_the_insert(obj, "Get:CharacterCount", FAILED)
    elif failure == "count lost":
        answer_after_the_insert(obj, "Get:CharacterCount", lost())
    else:
        answer_after_the_insert(obj, "Get:CharacterCount", HANG)
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "ab")
    message = str(raised.value)
    index = world.index("/e")
    assert message.startswith(
        f"{LABEL} removed the 4 selected character(s) of element {index} to type over them"
    )
    assert message.endswith("read the field with computer_get_state before retrying")
    assert obj.text == left
    assert len(world.bus.members("InsertText")) == 1


@pytest.mark.parametrize("failure", ["refused", "unanswered"])
def test_a_failed_insert_with_nothing_selected_names_no_removal(
    clock: ManualClock, failure: str
) -> None:
    world = World(clock, {"/e": entry("12", caret=2)})
    world.obj("/e").overrides = {"InsertText": FAILED if failure == "refused" else HANG}
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "ab")
    assert "removed" not in str(raised.value)
    assert world.obj("/e").text == "12"


def test_a_lost_insert_with_nothing_selected_keeps_the_transport_failure(
    clock: ManualClock,
) -> None:
    world = World(clock, {"/e": entry("12", caret=2)})
    world.obj("/e").overrides = {"InsertText": lost()}
    with pytest.raises(DBusConnectionLost):
        insert(world, "/e", "ab")
    assert world.obj("/e").text == "12"


@pytest.mark.parametrize("answer", [FAILED, HANG], ids=["refused", "unanswered"])
def test_an_uncounted_insert_with_nothing_selected_is_unconfirmed(
    clock: ManualClock, answer: object
) -> None:
    world = World(clock, {"/e": entry("12", caret=2)})
    answer_after_the_insert(world.obj("/e"), "Get:CharacterCount", answer)
    with pytest.raises(ComputerUseError) as raised:
        insert(world, "/e", "ab")
    assert "typing may or may not have happened" in str(raised.value)
    assert "removed" not in str(raised.value)
    assert len(world.bus.members("InsertText")) == 1


def test_an_insert_whose_count_is_lost_with_nothing_selected_keeps_the_transport_failure(
    clock: ManualClock,
) -> None:
    world = World(clock, {"/e": entry("12", caret=2)})
    answer_after_the_insert(world.obj("/e"), "Get:CharacterCount", lost())
    with pytest.raises(DBusConnectionLost):
        insert(world, "/e", "ab")
    assert len(world.bus.members("InsertText")) == 1


def set_text(world: World, path: str, value: str, *, deadline: float = DEADLINE) -> bool:
    ref, _ = world.check(path)
    return aa.set_text(
        world.client, ref, value, index=world.index(path), app_label=LABEL, deadline=deadline
    )


def test_set_text_reads_back_exactly(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("old")})
    assert set_text(world, "/e", "hello KC") is True
    assert world.obj("/e").text == "hello KC"
    assert [c[4] for c in world.bus.members("GetText")] == [(0, 8)]


def test_set_text_with_a_different_readback_is_false(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("old")})
    world.obj("/e").overrides = {"GetText": ("s", ("HELLO",))}
    assert set_text(world, "/e", "hello") is False


def test_set_text_does_not_read_back_far_more_than_it_wrote(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("old")})
    world.obj("/e").overrides = {"Get:CharacterCount": ("v", (Variant("i", 10_000),))}
    assert set_text(world, "/e", "hi") is False
    assert world.bus.members("GetText") == []


def test_set_text_refused(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("old")})
    world.obj("/e").edit_result = False
    with pytest.raises(ComputerUseError) as raised:
        set_text(world, "/e", "new")
    assert str(raised.value) == aa.ERR_TEXT_REFUSED.format(app=LABEL, index=world.index("/e"))
    assert world.obj("/e").text == "old"


def test_set_text_unanswered_is_unconfirmed_and_not_resent(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("old")})
    world.obj("/e").overrides = {"SetTextContents": HANG}
    with pytest.raises(ComputerUseError) as raised:
        set_text(world, "/e", "new")
    assert "text change may or may not have happened" in str(raised.value)
    assert len(world.bus.members("SetTextContents")) == 1


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def set_number(world: World, path: str, value: float, *, deadline: float = DEADLINE) -> float:
    ref, _ = world.check(path)
    return aa.set_number(
        world.client, ref, value, index=world.index(path), app_label=LABEL, deadline=deadline
    )


def test_set_number_writes_a_double_and_reads_it_back(clock: ManualClock) -> None:
    world = World(clock, {"/s": slider(10.0)})
    assert set_number(world, "/s", 42) == 42.0
    writes = world.bus.members("Set")
    assert len(writes) == 1
    assert writes[0][4] == (VALUE, "CurrentValue", Variant("d", 42.0))
    assert world.bus.violations == []


@pytest.mark.parametrize("value", [-1.0, 100.5])
def test_set_number_refuses_out_of_range_before_writing(clock: ManualClock, value: float) -> None:
    world = World(clock, {"/s": slider()})
    with pytest.raises(ComputerUseError) as raised:
        set_number(world, "/s", value)
    assert str(raised.value) == aa.ERR_OUT_OF_RANGE.format(
        index=world.index("/s"), app=LABEL, low=0.0, high=100.0
    )
    assert world.bus.members("Set") == []


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_set_number_refuses_a_non_finite_value(clock: ManualClock, value: float) -> None:
    world = World(clock, {"/s": slider()})
    with pytest.raises(ComputerUseError):
        set_number(world, "/s", value)
    assert world.bus.members("Set") == []


def test_set_number_on_an_unanswered_range_writes_nothing(clock: ManualClock) -> None:
    world = World(clock, {"/s": slider()})
    world.obj("/s").overrides = {"Get:MaximumValue": HANG}
    with pytest.raises(at.AtspiAppUnresponsive):
        set_number(world, "/s", 5)
    assert world.bus.members("Set") == []


def test_set_number_without_a_readable_range_still_writes(clock: ManualClock) -> None:
    world = World(clock, {"/s": slider()})
    world.obj("/s").overrides = {"Get:MinimumValue": FAILED}
    assert set_number(world, "/s", 7.5) == 7.5


def test_set_number_reports_what_the_app_kept(clock: ManualClock) -> None:
    world = World(clock, {"/s": slider(10.0)})
    world.obj("/s").value_writable = False
    assert set_number(world, "/s", 42) == 10.0


def test_set_number_refused(clock: ManualClock) -> None:
    world = World(clock, {"/s": slider()})
    world.obj("/s").overrides = {"Set": FAILED}
    with pytest.raises(ComputerUseError) as raised:
        set_number(world, "/s", 5)
    assert str(raised.value) == aa.ERR_ACTION_REFUSED.format(
        verb=aa.VERB_VALUE_CHANGE, index=world.index("/s"), app=LABEL
    )


def test_set_number_unanswered_is_unconfirmed_and_not_resent(clock: ManualClock) -> None:
    world = World(clock, {"/s": slider()})
    world.obj("/s").overrides = {"Set": HANG}
    with pytest.raises(ComputerUseError) as raised:
        set_number(world, "/s", 5)
    assert "value change may or may not have happened" in str(raised.value)
    assert len(world.bus.members("Set")) == 1


# ---------------------------------------------------------------------------
# Scrolling
# ---------------------------------------------------------------------------


def do_scroll(
    world: World, path: str, direction: str, pages: float, *, deadline: float = DEADLINE
) -> aa.ScrollResult | None:
    ref, node = world.check(path, for_write=False)
    return aa.scroll(
        world.client,
        ref,
        node,
        direction,
        pages,
        toolkit=world.toolkit,
        deadline=deadline,
        index=world.index(path),
        app_label=LABEL,
    )


def pane(bar_states: set[int], value: float = 50.0) -> dict[str, FakeAccessible]:
    return {
        "/pane": FakeAccessible(role=at.ROLE_SCROLL_PANE, children=["/view", "/bar"]),
        "/view": FakeAccessible(role=at.ROLE_VIEWPORT),
        "/bar": slider(value, role=at.ROLE_SCROLL_BAR, states=shown(*bar_states)),
    }


@pytest.mark.parametrize("pages, sent", [(0.2, 1), (3, 3), (40, aa.MAX_NAMED_SCROLLS)])
def test_a_named_scroll_action_is_sent_per_page(
    clock: ManualClock, pages: float, sent: int
) -> None:
    world = World(clock, {"/l": button("list", ("click", "scroll down"))})
    result = do_scroll(world, "/l", SCROLL_DOWN, pages)
    assert result == aa.ScrollResult(moved=True, via="scroll down", edge="")
    assert [c[4] for c in world.bus.members("DoAction")] == [(1,)] * sent


def test_a_refused_named_scroll(clock: ManualClock) -> None:
    world = World(clock, {"/l": button("list", ("scrollup",))})
    world.obj("/l").action_result = False
    with pytest.raises(ComputerUseError):
        do_scroll(world, "/l", SCROLL_UP, 2)
    assert len(world.bus.members("DoAction")) == 1


def test_a_scroll_bar_below_the_element_moves_by_a_page_share(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_VERTICAL}, value=50.0))
    result = do_scroll(world, "/pane", SCROLL_DOWN, 2)
    assert result == aa.ScrollResult(
        moved=True, via=aa.VIA_SCROLL_BAR, edge="", readback=READBACK_MATCHED
    )
    assert world.obj("/bar").value == pytest.approx(70.0)
    assert [c[1] for c in world.bus.members("Set")] == ["/bar"]


def test_a_scroll_is_clamped_to_the_range(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_VERTICAL}, value=95.0))
    do_scroll(world, "/pane", SCROLL_DOWN, 3)
    assert world.obj("/bar").value == 100.0


def test_a_scroll_bar_at_its_edge_is_not_written(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_VERTICAL}, value=0.0))
    assert do_scroll(world, "/pane", SCROLL_UP, 1) == aa.ScrollResult(
        moved=False, via=aa.VIA_SCROLL_BAR, edge="top"
    )
    assert world.bus.members("Set") == []


def test_a_scroll_bar_on_the_other_axis_is_no_route(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_HORIZONTAL}))
    assert do_scroll(world, "/pane", SCROLL_DOWN, 1) is None
    assert world.bus.members("Set") == []


def test_the_element_itself_can_be_the_scroll_bar(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_HORIZONTAL}, value=50.0))
    result = do_scroll(world, "/bar", SCROLL_LEFT, 1)
    assert result is not None and result.moved
    assert world.obj("/bar").value == pytest.approx(40.0)
    assert do_scroll(world, "/bar", SCROLL_RIGHT, 0.5) is not None
    assert world.obj("/bar").value == pytest.approx(45.0)


def test_a_scroll_bar_that_does_not_move_is_refused(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_VERTICAL}, value=50.0))
    world.obj("/bar").value_writable = False
    with pytest.raises(ComputerUseError) as raised:
        do_scroll(world, "/pane", SCROLL_DOWN, 1)
    assert str(raised.value) == aa.ERR_ACTION_REFUSED.format(
        verb=aa.VERB_SCROLL, index=world.index("/pane"), app=LABEL
    )


def test_no_scroll_route_at_all(clock: ManualClock) -> None:
    world = World(clock, {"/b": button("OK")})
    assert do_scroll(world, "/b", SCROLL_DOWN, 1) is None


def test_an_unanswered_scroll_bar_read_writes_nothing(clock: ManualClock) -> None:
    world = World(clock, pane({at.STATE_VERTICAL}))
    world.obj("/bar").overrides = {"Get:CurrentValue": HANG}
    with pytest.raises(at.AtspiAppUnresponsive) as raised:
        do_scroll(world, "/pane", SCROLL_DOWN, 1)
    assert str(raised.value) == at.ERR_APP_UNRESPONSIVE.format(app=LABEL)
    assert world.bus.members("Set") == []


def test_the_scroll_bar_search_skips_hidden_bars(clock: ManualClock) -> None:
    objects = pane({at.STATE_VERTICAL})
    objects["/bar"].states.discard(at.STATE_SHOWING)
    world = World(clock, objects)
    assert do_scroll(world, "/pane", SCROLL_DOWN, 1) is None


def test_gtk4_text_is_secure_so_it_is_never_written(clock: ManualClock) -> None:
    world = World(clock, {"/e": entry("2+2")}, toolkit=GTK4)
    with pytest.raises(ComputerUseError) as raised:
        world.check("/e")
    assert "unproven text" in str(raised.value)
    assert world.bus.members("SetTextContents") == []
