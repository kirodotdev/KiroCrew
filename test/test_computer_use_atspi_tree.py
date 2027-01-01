"""Tests for ``kiro_crew.computer_use.atspi_tree`` against an in-memory AT-SPI bus.

Every test runs on :class:`computer_use_atspi_fake.FakeAtspiBus`, which fails the
test on ``Properties.GetAll``, on any write of ``org.a11y.Status`` and on more than
``PIPELINE_CHUNK`` calls in flight. A hang advances a :class:`ManualClock` to the
bound the client set, so every deadline here is exact and nothing sleeps.
"""

from __future__ import annotations

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    EDIT,
    FAILED,
    GTK3,
    GTK4,
    QT5,
    SHOWN,
    TEXT,
    VALUE,
    FakeAccessible,
    FakeAtspiBus,
    make_app,
    state_words,
)

from kiro_crew.computer_use import atspi_text
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use.atspi_tree import AtspiClient, Ref
from kiro_crew.dbus_client import (
    BUS_NAME,
    Call,
    DBusConnectionLost,
    DBusRemoteError,
    DBusTimeout,
)
from kiro_crew.testing.clock import ManualClock

APP = ":1.20"
PID = 4242
FRAME = "/org/a11y/atspi/accessible/1"
START = 1000.0
DEADLINE = START + at.WALK_DEADLINE_SECS


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=START)


@pytest.fixture
def deadline(clock: ManualClock) -> float:
    """A walk's deadline on the virtual clock: nothing here waits in real time."""
    return clock.monotonic() + at.WALK_DEADLINE_SECS


@pytest.fixture
def soon(clock: ManualClock) -> float:
    """A deadline that passes before one call's bound does."""
    return clock.monotonic() + at.CALL_TIMEOUT_SECS / 2


@pytest.fixture
def expired(clock: ManualClock) -> float:
    return clock.monotonic()


def shown(*extra: int) -> set[int]:
    return set(SHOWN) | set(extra)


def frame(children: list, **kw: object) -> FakeAccessible:
    kw.setdefault("name", "Calculator")
    kw.setdefault("extents", (100, 100, 400, 500))
    return FakeAccessible(role=at.ROLE_FRAME, children=list(children), **kw)  # type: ignore[arg-type]


def button(name: str, actions: tuple[str, ...] = ("click",), **kw: object) -> FakeAccessible:
    kw.setdefault("interfaces", [ACC, COMP, ACTION])
    return FakeAccessible(
        role=at.ROLE_PUSH_BUTTON,
        name=name,
        actions=[(a, "", "") for a in actions],
        **kw,  # type: ignore[arg-type]
    )


def entry(text: str = "", role: int = at.ROLE_TEXT, **kw: object) -> FakeAccessible:
    kw.setdefault("interfaces", [ACC, COMP, TEXT, EDIT])
    kw.setdefault("states", shown(at.STATE_EDITABLE, at.STATE_FOCUSABLE))
    return FakeAccessible(role=role, text=text, **kw)  # type: ignore[arg-type]


def setup(
    clock: ManualClock,
    objects: dict[str, FakeAccessible],
    *,
    toolkit: tuple[str, str] | None = GTK3,
) -> tuple[FakeAtspiBus, AtspiClient]:
    bus = FakeAtspiBus([make_app(APP, PID, [FRAME], objects, toolkit=toolkit)], clock=clock)
    return bus, AtspiClient(bus, clock=clock.monotonic)


def walk(
    client: AtspiClient,
    *,
    max_nodes: int = 2000,
    max_depth: int = 20,
    text_limit: int = 1000,
    deadline: float = DEADLINE,
) -> at.Walk:
    return client.walk(
        Ref(APP, FRAME),
        max_nodes=max_nodes,
        max_depth=max_depth,
        text_limit=text_limit,
        deadline=deadline,
        app_label="Calculator",
    )


def by_path(result: at.Walk) -> dict[str, at.Node]:
    return {n.ref.path: n for n in result.nodes}


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def test_role_numbers_are_positions_in_the_atspi_enum() -> None:
    # Dense from 0 to the newest role the table knows, which is the enum's last.
    assert list(at.ROLE_NAMES) == list(range(at.ROLE_SWITCH + 1))
    # Spot values from atspi-constants.h, independent of how the table is built.
    assert at.ROLE_NAMES[0] == "invalid"
    assert at.ROLE_NAMES[7] == "check box"
    assert at.ROLE_NAMES[23] == "frame"
    assert at.ROLE_NAMES[40] == "password text"
    assert at.ROLE_NAMES[43] == "push button"
    assert at.ROLE_NAMES[61] == "text"
    assert at.ROLE_NAMES[79] == "entry"
    assert at.ROLE_NAMES[95] == "document web"
    assert at.ROLE_NAMES[116] == "static"
    assert at.ROLE_NAMES[129] == "push button menu"
    assert at.ROLE_NAMES[130] == "switch"


def test_every_named_role_constant_matches_its_table_row() -> None:
    named = {
        key: value
        for key, value in vars(at).items()
        if key.startswith("ROLE_") and isinstance(value, int) and value >= 0
    }
    assert len(named) > 60
    for key, value in named.items():
        assert at.ROLE_NAMES[value] == key[len("ROLE_") :].lower().replace("_", " "), key


def test_text_roles_and_range_roles_are_disjoint_from_toplevels() -> None:
    assert at.ROLE_PASSWORD_TEXT in at.TEXT_INPUT_ROLES
    assert not at.TOPLEVEL_ROLES & at.TEXT_INPUT_ROLES
    assert not at.RANGE_ROLES & at.TEXT_INPUT_ROLES


# ---------------------------------------------------------------------------
# The secure rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "toolkit, proven",
    [
        (("GTK", "3.24.43"), True),
        (("gtk", "3"), True),
        ((" GTK ", " 2.24 "), True),
        (("GAIL", "3.0"), True),
        (("GTK", "4.16.3"), False),
        (("GTK", ""), False),
        (("GTK", "x.1"), False),
        (("GTK", "٣.1"), False),
        (("Chromium", ""), True),
        (("Gecko", "128.0"), True),
        (("Qt", "5.15.13"), False),
        (("", ""), False),
    ],
)
def test_toolkit_proven(toolkit: tuple[str, str], proven: bool) -> None:
    assert at.toolkit_proven(toolkit) is proven


NONE: frozenset = frozenset()
EDITABLE_IFACE = frozenset({EDIT})
EDITABLE_STATE = frozenset({at.STATE_EDITABLE})


@pytest.mark.parametrize(
    "role, interfaces, states, actions, toolkit, complete, reason",
    [
        (at.ROLE_PASSWORD_TEXT, NONE, NONE, (), GTK3, True, at.SECURE_PASSWORD),
        (at.ROLE_PASSWORD_TEXT, NONE, NONE, ("copy",), ("Chromium", ""), True, at.SECURE_PASSWORD),
        (at.ROLE_UNREADABLE, NONE, NONE, (), GTK3, True, at.SECURE_UNPROVEN),
        (at.ROLE_TEXT, EDITABLE_IFACE, NONE, (), GTK3, True, ""),
        (at.ROLE_TEXT, EDITABLE_IFACE, NONE, (), GTK4, True, at.SECURE_UNPROVEN),
        (at.ROLE_ENTRY, NONE, NONE, (), QT5, True, at.SECURE_UNPROVEN),
        (at.ROLE_ENTRY, NONE, NONE, ("copy",), QT5, True, ""),
        (at.ROLE_ENTRY, NONE, NONE, ("clipboard.cut",), GTK4, True, ""),
        (at.ROLE_ENTRY, NONE, NONE, (), ("Chromium", "130"), True, ""),
        (at.ROLE_AUTOCOMPLETE, NONE, NONE, (), ("Gecko", "128"), True, ""),
        (at.ROLE_COMBO_BOX, NONE, NONE, (), QT5, True, ""),
        (at.ROLE_COMBO_BOX, EDITABLE_IFACE, NONE, (), QT5, True, at.SECURE_UNPROVEN),
        (at.ROLE_SPIN_BUTTON, NONE, EDITABLE_STATE, (), QT5, True, at.SECURE_UNPROVEN),
        (at.ROLE_COMBO_BOX, NONE, NONE, (), QT5, False, at.SECURE_UNPROVEN),
        (at.ROLE_PUSH_BUTTON, NONE, NONE, (), QT5, False, ""),
        (at.ROLE_LABEL, EDITABLE_IFACE, NONE, (), QT5, True, ""),
        (200, NONE, NONE, (), QT5, True, ""),
        (200, EDITABLE_IFACE, NONE, (), QT5, True, at.SECURE_UNPROVEN),
        (200, NONE, NONE, (), QT5, False, at.SECURE_UNPROVEN),
        (200, EDITABLE_IFACE, NONE, (), GTK3, True, ""),
    ],
)
def test_secure_verdict(
    role: int,
    interfaces: frozenset,
    states: frozenset,
    actions: tuple,
    toolkit: tuple[str, str],
    complete: bool,
    reason: str,
) -> None:
    assert at.secure_verdict(role, interfaces, states, actions, toolkit, complete=complete) == (
        reason
    )


# ---------------------------------------------------------------------------
# The registry and frames
# ---------------------------------------------------------------------------


def test_applications_keep_only_roots_with_a_pid(deadline: float, clock: ManualClock) -> None:
    first = make_app(":1.20", 10, [FRAME], {FRAME: frame([])})
    second = make_app(":1.21", 20, [FRAME], {FRAME: frame([])})
    bus = FakeAtspiBus([first, second], clock=clock)
    bus.registry_override = (
        "a(so)",
        (
            [
                (":1.20", at.ROOT_PATH),
                (":1.20", at.ROOT_PATH),
                ("", at.NULL_PATH),
                ("not a bus name", at.ROOT_PATH),
                (":1.77", at.ROOT_PATH),
                (":1.21", at.ROOT_PATH),
            ],
        ),
    )
    client = AtspiClient(bus, clock=clock.monotonic)
    assert client.applications(deadline=deadline) == (
        (Ref(":1.20", at.ROOT_PATH), 10),
        (Ref(":1.21", at.ROOT_PATH), 20),
    )
    pid_reads = bus.members("GetConnectionUnixProcessID")
    assert [c[4][0] for c in pid_reads] == [":1.20", ":1.77", ":1.21"]
    assert all(c[0] == BUS_NAME for c in pid_reads)
    assert bus.batches == [3]


def test_the_registry_counts_the_entries_it_did_not_read(
    deadline: float, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    apps = [make_app(f":1.{20 + n}", 10 + n, [FRAME], {FRAME: frame([])}) for n in range(3)]
    bus = FakeAtspiBus(apps, clock=clock)
    listed = [(f":1.{20 + n}", at.ROOT_PATH) for n in range(3)]
    bus.registry_override = (
        "a(so)",
        ([*listed[:1], ("not a bus name", at.ROOT_PATH), *listed[1:]],),
    )
    monkeypatch.setattr(at, "MAX_APPLICATIONS", 3)
    client = AtspiClient(bus, clock=clock.monotonic)
    read = client.registry(deadline=deadline)
    # The malformed entry and the one past the cap may each be an app with a window.
    assert read.apps == ((Ref(":1.20", at.ROOT_PATH), 10), (Ref(":1.21", at.ROOT_PATH), 11))
    assert read.cut == 2
    assert client.applications(deadline=deadline) == read.apps


def test_the_registry_counts_an_unanswered_pid_and_an_unreadable_listing(
    deadline: float, clock: ManualClock
) -> None:
    apps = [make_app(f":1.{20 + n}", 10 + n, [FRAME], {FRAME: frame([])}) for n in range(2)]
    bus = FakeAtspiBus(apps, clock=clock)
    client = AtspiClient(bus, clock=clock.monotonic)
    assert client.registry(deadline=deadline).cut == 0
    bus.hang_members.add("GetConnectionUnixProcessID")
    assert client.registry(deadline=deadline) == at.Registry(apps=(), cut=2)
    bus.hang_members.clear()
    bus.registry_override = ("s", ("not a listing",))
    assert client.registry(deadline=deadline) == at.Registry(apps=(), cut=1)


def test_top_levels_page_past_hidden_children_and_say_what_they_left(
    deadline: float, clock: ManualClock
) -> None:
    hidden = {f"/h{n}": frame([], states=set()) for n in range(at.TOPLEVEL_PAGE + 3)}
    shown = {f"/w{n}": frame([], name=f"W{n}") for n in range(3)}
    client = frames_app(clock, {**hidden, **shown}, [*hidden, *shown])
    root = Ref(APP, at.ROOT_PATH)
    full = client.top_levels(root, max_windows=8, deadline=deadline)
    assert [n.name for n in full.windows] == ["W0", "W1", "W2"] and not full.cut
    # A cap on the windows kept leaves later children unread, which is a cut.
    capped = client.top_levels(root, max_windows=2, deadline=deadline)
    assert [n.name for n in capped.windows] == ["W0", "W1"] and capped.cut


def test_top_levels_that_fill_the_windows_asked_for_leave_the_rest_as_a_cut(
    deadline: float, clock: ManualClock
) -> None:
    # The windows asked for are all found in the first round; the rounds after it
    # are never read, so whatever they hold is a cut.
    shown = {f"/w{n}": frame([], name=f"W{n}") for n in range(2)}
    hidden = {f"/h{n}": frame([], states=set()) for n in range(at.TOPLEVEL_PAGE)}
    client = frames_app(clock, {**shown, **hidden}, [*shown, *hidden])
    read = client.top_levels(Ref(APP, at.ROOT_PATH), max_windows=2, deadline=deadline)
    assert [n.name for n in read.windows] == ["W0", "W1"] and read.cut


def test_top_levels_count_a_child_that_did_not_answer_as_a_cut(
    deadline: float, clock: ManualClock
) -> None:
    silent = FakeAccessible(
        role=at.ROLE_FRAME,
        overrides={
            key: DBusTimeout("no reply")
            for key in ("GetRole", "GetState", "GetInterfaces", "Get:Name", "Get:ChildCount")
        },
    )
    client = frames_app(clock, {"/s": silent, "/w": frame([], name="W")}, ["/s", "/w"])
    read = client.top_levels(Ref(APP, at.ROOT_PATH), max_windows=8, deadline=deadline)
    assert [n.name for n in read.windows] == ["W"] and read.cut


def test_top_levels_count_a_child_whose_role_did_not_answer_as_a_cut(
    deadline: float, clock: ManualClock
) -> None:
    # Its other reads answered, so only the role says whether it is a window.
    silent = frame([], name="Calc", overrides={"GetRole": DBusTimeout("no reply")})
    client = frames_app(clock, {"/s": silent, "/w": frame([], name="W")}, ["/s", "/w"])
    read = client.top_levels(Ref(APP, at.ROOT_PATH), max_windows=8, deadline=deadline)
    assert [n.name for n in read.windows] == ["W"] and read.cut


def test_top_levels_read_a_hidden_child_by_its_role_and_state_alone(
    deadline: float, clock: ManualClock
) -> None:
    client = frames_app(
        clock, {"/h": frame([], states=set()), "/w": frame([], name="W")}, ["/h", "/w"]
    )
    read = client.top_levels(Ref(APP, at.ROOT_PATH), max_windows=8, deadline=deadline)
    assert [n.name for n in read.windows] == ["W"] and not read.cut
    bus = client._conn  # type: ignore[attr-defined]
    assert bus.calls_to("/h") == ["GetRole", "GetState"]
    assert bus.calls_to("/w") == [
        "GetRole",
        "GetState",
        "GetRole",
        "GetState",
        "GetInterfaces",
        "Get:Name",
        "Get:ChildCount",
    ]


def test_top_levels_count_a_child_that_could_not_be_listed_as_a_cut(
    deadline: float, clock: ManualClock
) -> None:
    client = frames_app(clock, {"/w": frame([], name="W")}, ["/w"])
    root = Ref(APP, at.ROOT_PATH)
    assert not client.top_levels(root, max_windows=8, deadline=deadline).cut
    bus = client._conn  # type: ignore[attr-defined]
    bus.apps[APP].objects[at.ROOT_PATH].overrides["GetChildAtIndex"] = "org.example.Error.Failed"
    read = client.top_levels(root, max_windows=8, deadline=deadline)
    assert read.windows == () and read.cut


def test_top_levels_past_the_child_bound_are_a_cut(
    deadline: float, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = {f"/h{n}": frame([], states=set()) for n in range(4)}
    client = frames_app(clock, {**hidden, "/w": frame([], name="W")}, [*hidden, "/w"])
    monkeypatch.setattr(at, "MAX_CHILDREN_PER_NODE", 4)
    read = client.top_levels(Ref(APP, at.ROOT_PATH), max_windows=8, deadline=deadline)
    assert read.windows == () and read.cut


def test_find_frame_past_the_child_bound_says_the_window_was_not_read(
    deadline: float, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = {f"/o{n}": frame([], name=f"Other {n}", extents=(0, 0, 5, 5)) for n in range(2)}
    client = frames_app(clock, {**others, "/f": frame([], name="Calc")}, [*others, "/f"])
    assert client.find_frame(PID, "Calc", (0, 0, 10, 10), deadline=deadline) == Ref(APP, "/f")
    monkeypatch.setattr(at, "MAX_CHILDREN_PER_NODE", 2)
    with pytest.raises(at.AtspiFramesCut) as raised:
        client.find_frame(PID, "Calc", (0, 0, 10, 10), deadline=deadline, app_label="calc")
    assert str(raised.value) == at.ERR_FRAMES_CUT.format(app="calc")


def test_find_frame_with_its_app_past_the_registry_bound_says_it_was_not_read(
    deadline: float, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make_app(":1.20", 10, [FRAME], {FRAME: frame([])})
    second = make_app(":1.21", 20, [FRAME], {FRAME: frame([])})
    client = AtspiClient(FakeAtspiBus([first, second], clock=clock), clock=clock.monotonic)
    monkeypatch.setattr(at, "MAX_APPLICATIONS", 1)
    with pytest.raises(at.AtspiFramesCut):
        client.find_frame(20, "Calculator", (100, 100, 400, 500), deadline=deadline)


FRAME_READS = {
    # A candidate whose role went unanswered may be the window.
    "role": (
        {"/o": {"name": "Other", "extents": (0, 0, 5, 5)}, "/f": {"name": "Calc"}},
        ("/f", "GetRole"),
    ),
    # A candidate whose name went unanswered may carry the title.
    "name": (
        {
            "/o": {"name": "Other", "extents": (0, 0, 5, 5)},
            "/f": {"name": "Calc", "extents": (500, 500, 10, 10)},
        },
        ("/f", "Get:Name"),
    ),
    # A frame sharing the title whose extents went unanswered may be the one that fits.
    "extents": (
        {
            "/o": {"name": "Calc", "extents": (500, 500, 10, 10)},
            "/f": {"name": "Calc", "extents": (0, 0, 10, 10)},
        },
        ("/f", "GetExtents"),
    ),
    # A toolkit that went unanswered may be one whose extents are window-relative.
    "toolkit": (
        {
            "/o": {"name": "Calc", "extents": (500, 500, 10, 10)},
            "/f": {"name": "Calc", "extents": (600, 600, 10, 10)},
        },
        (at.ROOT_PATH, "Get:ToolkitName", "Get:Version"),
    ),
}


@pytest.mark.parametrize("case", sorted(FRAME_READS))
def test_find_frame_with_a_read_that_did_not_answer_says_the_window_was_not_read(
    deadline: float, clock: ManualClock, case: str
) -> None:
    frames, (path, *members) = FRAME_READS[case]
    objects = {key: frame([], **kw) for key, kw in frames.items()}  # type: ignore[arg-type]
    client = frames_app(clock, objects, list(frames))
    bus = client._conn  # type: ignore[attr-defined]
    for member in members:
        bus.apps[APP].objects[path].overrides[member] = DBusTimeout("no reply")
    with pytest.raises(at.AtspiFramesCut):
        client.find_frame(PID, "Calc", (0, 0, 10, 10), deadline=deadline, app_label="calc")


def test_toolkit_is_read_property_by_property(deadline: float, clock: ManualClock) -> None:
    bus, client = setup(clock, {FRAME: frame([])})
    assert client.toolkit(APP, deadline=deadline) == GTK3
    assert bus.calls_to(at.ROOT_PATH) == ["Get:ToolkitName", "Get:Version"]


def test_toolkit_without_the_application_interface(deadline: float, clock: ManualClock) -> None:
    _, client = setup(clock, {FRAME: frame([])}, toolkit=None)
    assert client.toolkit(APP, deadline=deadline) == ("", "")


def test_toolkit_fields_are_clipped(deadline: float, clock: ManualClock) -> None:
    _, client = setup(clock, {FRAME: frame([])}, toolkit=("G" * 500, "3." + "9" * 500))
    name, version = client.toolkit(APP, deadline=deadline)
    assert len(name) == len(version) == at.TOOLKIT_FIELD_LIMIT


@pytest.mark.parametrize(
    "name",
    ["org.freedesktop.DBus.Error.NameHasNoOwner", "org.freedesktop.DBus.Error.ServiceUnknown"],
)
def test_no_application_is_registered_while_nothing_has_started_the_registry(
    deadline: float, clock: ManualClock, name: str
) -> None:
    # The first accessible application starts the registry, and this client never
    # does: before then the bus says the name has no owner.
    bus = FakeAtspiBus([make_app(":1.20", 10, [FRAME], {FRAME: frame([])})], clock=clock)
    bus.registry_override = DBusRemoteError(name)
    client = AtspiClient(bus, clock=clock.monotonic)
    assert client.applications(deadline=deadline) == ()
    with pytest.raises(at.AtspiNoApplication):
        client.find_frame(10, "Calculator", (100, 100, 400, 500), deadline=deadline)


def test_any_other_refusal_of_the_registry_listing_still_fails(
    deadline: float, clock: ManualClock
) -> None:
    bus = FakeAtspiBus([], clock=clock)
    bus.registry_override = DBusRemoteError("org.freedesktop.DBus.Error.AccessDenied")
    client = AtspiClient(bus, clock=clock.monotonic)
    with pytest.raises(DBusRemoteError):
        client.applications(deadline=deadline)


def frames_app(clock: ManualClock, objects: dict, frames: list) -> AtspiClient:
    bus = FakeAtspiBus([make_app(APP, PID, frames, objects)], clock=clock)
    return AtspiClient(bus, clock=clock.monotonic)


def test_find_frame_takes_the_one_titled_frame(deadline: float, clock: ManualClock) -> None:
    client = frames_app(
        clock,
        {"/f1": frame([], name="Prefs", extents=(0, 0, 10, 10)), "/f2": frame([], name="Calc")},
        ["/f1", "/f2"],
    )
    assert client.find_frame(PID, "Calc", (0, 0, 10, 10), deadline=deadline) == Ref(APP, "/f2")


def test_find_frame_falls_back_to_the_largest_overlap(deadline: float, clock: ManualClock) -> None:
    client = frames_app(
        clock,
        {
            "/f1": frame([], name="One", extents=(0, 0, 100, 100)),
            "/f2": frame([], name="Two", extents=(50, 50, 400, 400)),
        },
        ["/f1", "/f2"],
    )
    found = client.find_frame(PID, "Untitled", (60, 60, 300, 300), deadline=deadline)
    assert found == Ref(APP, "/f2")


def test_find_frame_chooses_among_frames_sharing_the_title(
    deadline: float, clock: ManualClock
) -> None:
    client = frames_app(
        clock,
        {
            "/f1": frame([], name="Doc", extents=(0, 0, 100, 100)),
            "/f2": frame([], name="Other", extents=(500, 500, 100, 100)),
            "/f3": frame([], name="Doc", extents=(500, 500, 100, 100)),
        },
        ["/f1", "/f2", "/f3"],
    )
    found = client.find_frame(PID, "Doc", (500, 500, 100, 100), deadline=deadline)
    assert found == Ref(APP, "/f3")


def test_find_frame_refuses_an_exact_tie_even_with_one_frame_active(
    deadline: float, clock: ManualClock
) -> None:
    # Which of two identical frames is active says nothing about which window this is.
    client = frames_app(
        clock,
        {
            "/f1": frame([], name="A", extents=(0, 0, 100, 100)),
            "/f2": frame([], name="B", extents=(0, 0, 100, 100), states=shown(at.STATE_ACTIVE)),
        },
        ["/f1", "/f2"],
    )
    with pytest.raises(at.AtspiFrameAmbiguous) as raised:
        client.find_frame(PID, "", (0, 0, 100, 100), deadline=deadline, app_label="gedit")
    assert str(raised.value) == at.ERR_FRAME_AMBIGUOUS.format(app="gedit")


def test_find_frame_skips_defunct_and_non_toplevel_children(
    deadline: float, clock: ManualClock
) -> None:
    client = frames_app(
        clock,
        {
            "/f1": frame([], name="Calc", states=shown(at.STATE_DEFUNCT)),
            "/p": FakeAccessible(role=at.ROLE_PANEL, name="Calc"),
            "/f2": frame([], name="Calc", extents=(0, 0, 5, 5)),
        },
        ["/f1", "/p", "/f2", (":1.77", "/foreign")],
    )
    assert client.find_frame(PID, "Calc", (900, 900, 5, 5), deadline=deadline) == Ref(APP, "/f2")


def test_find_frame_takes_a_qt_top_level_widget_reported_as_a_filler(
    deadline: float, clock: ManualClock
) -> None:
    # Qt reports a plain top-level QWidget, neither a main window nor a dialog, so.
    widget = FakeAccessible(role=at.ROLE_FILLER, name="Qt Fixture", extents=(0, 0, 400, 300))
    client = frames_app(clock, {"/w": widget}, ["/w"])
    assert client.find_frame(PID, "Qt Fixture", (0, 0, 400, 300), deadline=deadline) == Ref(
        APP, "/w"
    )


def test_find_frame_takes_a_lone_frame_without_extents(deadline: float, clock: ManualClock) -> None:
    client = frames_app(clock, {"/f1": frame([], name="X", interfaces=[ACC])}, ["/f1"])
    assert client.find_frame(PID, "Y", (0, 0, 10, 10), deadline=deadline) == Ref(APP, "/f1")


def test_find_frame_refuses_frames_that_do_not_overlap(deadline: float, clock: ManualClock) -> None:
    client = frames_app(
        clock,
        {"/f1": frame([], name="A", extents=(0, 0, 5, 5)), "/f2": frame([], name="B")},
        ["/f1", "/f2"],
    )
    with pytest.raises(at.AtspiNoFrame) as raised:
        client.find_frame(PID, "C", (900, 900, 5, 5), deadline=deadline, app_label="gedit")
    assert str(raised.value) == at.ERR_NO_FRAME.format(app="gedit")
    # The pid has an application, so this is not the no-application case.
    assert not isinstance(raised.value, at.AtspiNoApplication)


def test_find_frame_for_a_pid_with_no_application(deadline: float, clock: ManualClock) -> None:
    client = frames_app(clock, {"/f1": frame([])}, ["/f1"])
    with pytest.raises(at.AtspiNoApplication) as raised:
        client.find_frame(PID + 1, "Calc", (0, 0, 1, 1), deadline=deadline)
    assert at.DEFAULT_APP_LABEL in str(raised.value)
    # Every caller that catches a missing frame still catches it, in the same words.
    assert isinstance(raised.value, at.AtspiNoFrame)
    assert str(raised.value) == str(at.AtspiNoFrame())


def test_find_frame_on_a_hung_app_is_unresponsive_and_bounded(
    deadline: float, clock: ManualClock
) -> None:
    bus = FakeAtspiBus([make_app(APP, PID, ["/f1"], {"/f1": frame([])})], clock=clock)
    bus.hang_buses = {APP}
    client = AtspiClient(bus, clock=clock.monotonic)
    with pytest.raises(at.AtspiAppUnresponsive) as raised:
        client.find_frame(PID, "Calc", (0, 0, 1, 1), deadline=deadline, app_label="Calculator")
    assert "Calculator" in str(raised.value)
    assert clock.monotonic() == START + at.CALL_TIMEOUT_SECS
    assert bus.sent_twice() == []


# ---------------------------------------------------------------------------
# Walking
# ---------------------------------------------------------------------------


def calculator() -> dict[str, FakeAccessible]:
    return {
        FRAME: frame(["/a", "/b"]),
        "/a": FakeAccessible(role=at.ROLE_PANEL, children=["/a1", "/a2"]),
        "/a1": button("7"),
        "/a2": button("8"),
        "/b": FakeAccessible(role=at.ROLE_PANEL, children=["/b1"]),
        "/b1": entry("42", interfaces=[ACC, COMP, TEXT]),
    }


def test_walk_is_pre_order_with_parents_and_depths(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    result = walk(client)
    assert [n.ref.path for n in result.nodes] == [FRAME, "/a", "/a1", "/a2", "/b", "/b1"]
    assert [n.parent for n in result.nodes] == [-1, 0, 1, 1, 0, 4]
    assert [n.depth for n in result.nodes] == [0, 1, 2, 2, 1, 2]
    assert not result.truncated and not result.depth_truncated
    assert result.toolkit == GTK3
    assert result.nodes[0].role_name == "frame"
    assert result.nodes[2].name == "7"
    assert result.nodes[5].text == "42"
    assert bus.violations == []


def test_walk_reads_properties_one_by_one(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    walk(client)
    assert bus.members("GetAll") == []
    for _dest, _path, _iface, _member, args in bus.members("Get"):
        assert len(args) == 2
    assert bus.calls_to(FRAME)[:5] == [
        "GetRole",
        "GetState",
        "GetInterfaces",
        "Get:Name",
        "Get:ChildCount",
    ]
    # Only the text field is asked again, last: it can start to hide its text meanwhile.
    again = [call[1:4:2] for call in bus.sent_twice()]
    assert sorted(again) == [("/b1", "GetRole"), ("/b1", "GetState")]
    assert [call[1:4:2] for call in bus.calls[-2:]] == again


def test_walk_reads_states_names_and_extents(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].states = shown(at.STATE_FOCUSED, at.STATE_CHECKED, at.STATE_READ_ONLY)
    objects["/a1"].extents = (110, 210, 40, 30)
    objects["/a1"].name = "a\x01b\ue000c\ufffcd\te"
    bus, client = setup(clock, objects)
    node = by_path(walk(client))["/a1"]
    assert {at.STATE_FOCUSED, at.STATE_CHECKED, at.STATE_READ_ONLY} <= node.states
    assert node.extents == (110, 210, 40, 30)
    assert node.name == "a b c d\te"
    extents = [c for c in bus.members("GetExtents") if c[1] == "/a1"]
    assert [c[4] for c in extents] == [(at.COORD_SCREEN,)]


def test_names_are_clipped(clock: ManualClock) -> None:
    """As far as a credential may reach past the longest text a reply shows."""
    objects = calculator()
    objects["/a1"].name = "x" * (atspi_text.NAME_LIMIT + 50)
    objects["/a2"].name = "y" * (atspi_text.NAME_LIMIT + 90_000)
    _, client = setup(clock, objects)
    nodes = by_path(walk(client))
    # The two parts kept of it meet, so nothing stands between them.
    assert nodes["/a1"].name == objects["/a1"].name
    ends = "y" * atspi_text.NAME_LIMIT, "y" * atspi_text.READ_END
    assert nodes["/a2"].name == atspi_text.GAP.join(ends)


def test_wide_levels_are_pipelined_in_bounded_chunks(clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(150)]
    objects = {FRAME: frame(kids), **{k: button(k) for k in kids}}
    bus, client = setup(clock, objects)
    result = walk(client)
    assert len(result.nodes) == 151
    assert max(bus.batches) == at.PIPELINE_CHUNK
    assert bus.violations == []


def test_the_node_budget_truncates_and_reads_nothing_past_it(clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(150)]
    objects = {FRAME: frame(kids), **{k: button(k) for k in kids}}
    bus, client = setup(clock, objects)
    result = walk(client, max_nodes=50)
    assert len(result.nodes) == 50
    assert result.truncated
    assert bus.calls_to("/k48") != []
    assert bus.calls_to("/k49") == []


def test_the_depth_budget_sets_depth_truncated(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    result = walk(client, max_depth=1)
    assert [n.ref.path for n in result.nodes] == [FRAME, "/a", "/b"]
    assert result.depth_truncated and not result.truncated
    assert "GetChildren" not in bus.calls_to("/a")


def test_a_container_that_manages_descendants_is_read_by_index(clock: ManualClock) -> None:
    cells = [f"/c{i}" for i in range(100)]
    table = FakeAccessible(
        role=at.ROLE_TABLE,
        children=cells,
        child_count=10_000,
        states=shown(at.STATE_MANAGES_DESCENDANTS),
    )
    objects = {FRAME: frame(["/t"]), "/t": table}
    objects.update({c: FakeAccessible(role=at.ROLE_TABLE_CELL) for c in cells})
    bus, client = setup(clock, objects)
    result = walk(client)
    indexed = [c[4][0] for c in bus.members("GetChildAtIndex")]
    assert indexed == list(range(at.MANAGED_CHILD_LIMIT))
    assert "GetChildren" not in bus.calls_to("/t")
    assert len(result.nodes) == 2 + at.MANAGED_CHILD_LIMIT
    assert not result.truncated


def test_an_oversized_ordinary_container_is_cut_and_truncated(clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(at.MAX_CHILDREN_PER_NODE + 1)]
    objects = {FRAME: frame(["/p"]), "/p": FakeAccessible(role=at.ROLE_PANEL, children=kids)}
    objects.update({k: button(k) for k in kids})
    bus, client = setup(clock, objects)
    result = walk(client)
    assert len(bus.members("GetChildAtIndex")) == at.MANAGED_CHILD_LIMIT
    assert result.truncated


def test_a_listing_longer_than_its_count_is_cut(clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(at.MAX_CHILDREN_PER_NODE + 5)]
    panel = FakeAccessible(role=at.ROLE_PANEL, children=kids, child_count=3)
    objects = {FRAME: frame(["/p"]), "/p": panel, **{k: button(k) for k in kids}}
    _, client = setup(clock, objects)
    result = walk(client)
    assert len(result.nodes) == 2 + at.MAX_CHILDREN_PER_NODE
    assert result.truncated


def test_defunct_and_hidden_nodes_are_left_out_with_their_subtrees(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a"].states = {at.STATE_ENABLED, at.STATE_VISIBLE}
    objects["/b1"].states = shown(at.STATE_DEFUNCT)
    bus, client = setup(clock, objects)
    result = walk(client)
    assert [n.ref.path for n in result.nodes] == [FRAME, "/b"]
    assert "GetChildren" not in bus.calls_to("/a")
    assert bus.calls_to("/a1") == []


def test_a_defunct_frame_has_no_frame(clock: ManualClock) -> None:
    objects = calculator()
    objects[FRAME].states = shown(at.STATE_DEFUNCT)
    _, client = setup(clock, objects)
    with pytest.raises(at.AtspiNoFrame):
        walk(client)


def test_a_hidden_frame_is_still_read(clock: ManualClock) -> None:
    objects = calculator()
    objects[FRAME].states = {at.STATE_ENABLED}
    _, client = setup(clock, objects)
    assert len(walk(client).nodes) == 6


def test_an_unreadable_role_is_secure_and_its_text_is_never_read(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"].overrides = {"GetRole": FAILED}
    objects["/b1"].text = "s3cret"
    bus, client = setup(clock, objects)
    node = by_path(walk(client))["/b1"]
    assert (node.role, node.role_name) == (at.ROLE_UNREADABLE, "unknown")
    assert node.secure_reason == at.SECURE_UNPROVEN
    assert node.text == ""
    assert not {"Get:CharacterCount", "GetText"} & set(bus.calls_to("/b1"))


def test_a_password_field_is_never_asked_for_its_text_or_value(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"] = entry(
        "hunter2", role=at.ROLE_PASSWORD_TEXT, interfaces=[ACC, COMP, TEXT, EDIT, VALUE]
    )
    objects["/b1"].states.add(at.STATE_FOCUSED)
    objects["/b1"].selection = (0, 7)
    bus, client = setup(clock, objects)
    result = walk(client)
    node = by_path(result)["/b1"]
    assert node.secure_reason == at.SECURE_PASSWORD
    assert node.text == "" and node.value is None
    assert result.selected_text == ""
    assert bus.calls_to("/b1") == [
        "GetRole",
        "GetState",
        "GetInterfaces",
        "Get:Name",
        "Get:ChildCount",
        "GetExtents",
    ]
    assert "hunter2" not in repr(result)


def test_text_from_an_unproven_toolkit_is_not_read(clock: ManualClock) -> None:
    objects = calculator()
    bus, client = setup(clock, objects, toolkit=GTK4)
    node = by_path(walk(client))["/b1"]
    assert node.secure_reason == at.SECURE_UNPROVEN
    assert node.text == ""
    assert "GetText" not in bus.calls_to("/b1")


def test_a_copy_action_proves_an_unproven_toolkit_field(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"].interfaces = [ACC, COMP, TEXT, ACTION]
    objects["/b1"].actions = [("Copy", "", "")]
    _, client = setup(clock, objects, toolkit=QT5)
    node = by_path(walk(client))["/b1"]
    assert node.secure_reason == ""
    assert node.text == "42"


def test_a_node_whose_reads_time_out_is_kept_and_secure(clock: ManualClock) -> None:
    objects = calculator()
    bus, client = setup(clock, objects)
    bus.hang_paths = {(APP, "/b1")}
    result = walk(client)
    node = by_path(result)["/b1"]
    assert node.role == at.ROLE_UNREADABLE
    assert node.secure_reason == at.SECURE_UNPROVEN
    assert result.truncated
    assert bus.sent_twice() == []


def test_unreadable_states_make_a_conditional_role_secure(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"] = FakeAccessible(
        role=at.ROLE_COMBO_BOX, interfaces=[ACC, COMP, TEXT], text="Large"
    )
    objects["/b1"].overrides = {"GetState": FAILED}
    _, client = setup(clock, objects, toolkit=QT5)
    node = by_path(walk(client))["/b1"]
    assert node.secure_reason == at.SECURE_UNPROVEN
    assert node.text == ""


@pytest.mark.parametrize("length", [11, 9_000, 60_000])
def test_text_is_read_past_the_limit_as_far_as_a_credential_may_reach(
    clock: ManualClock, length: int
) -> None:
    """The text is cut at the limit once what lies across it is known. Of a longer text the
    end is read too, for a key that goes on in the next node."""
    objects = calculator()
    objects["/b1"].text = "hello world".ljust(length, "x")
    bus, client = setup(clock, objects)
    node = by_path(walk(client, text_limit=5))["/b1"]
    end = min(length, 5 + atspi_text.READ_PAST_LIMIT)
    tail = max(end, length - atspi_text.READ_END)
    whole = objects["/b1"].text
    gap = "" if tail == end else atspi_text.GAP
    assert node.text == whole[:end] + (gap + whole[tail:] if tail < length else "")
    ends = [(0, end), (tail, length)] if tail < length else [(0, end)]
    assert [c[4] for c in bus.members("GetText")] == ends


def test_the_end_of_a_text_does_not_stand_for_its_start(clock: ManualClock) -> None:
    assert atspi_text.joined("", 9_000, "the end", 5) == ""
    assert atspi_text.joined("start", 9_000, "the end", 5) == f"start{atspi_text.GAP}the end"


@pytest.mark.parametrize(
    "fails, answer",
    [
        ("Get:CharacterCount", FAILED),
        ("GetText", FAILED),
        ("GetText", ("s", ("",))),  # cleared between its count and its text
        ("GetInterfaces", FAILED),
        ("", None),
    ],
)
def test_a_text_that_did_not_answer_is_told_from_an_empty_one(
    clock: ManualClock, fails: str, answer: object
) -> None:
    objects = calculator()
    objects["/b1"].text = "hello" if fails else ""
    if fails:
        objects["/b1"].overrides = {fails: answer}
    _bus, client = setup(clock, objects)
    node = by_path(walk(client))["/b1"]
    assert (node.text, node.text_unread) == ("", bool(fails))
    if fails:
        objects["/b1"].overrides = {}
        node = by_path(walk(client))["/b1"]
        assert (node.text, node.text_unread) == ("hello", False)


@pytest.mark.parametrize(
    "text, names, own",
    [
        ("see you", ("Message", "Message"), True),
        ("", ("Message", "Message"), True),
        ("see you", ("see you", "see you"), True),  # the reader of the two tells that it is
        ("", ("see you", ""), False),  # it gives its text as its name, and was cleared
        ("see you soon", ("see you", "see you soon"), False),
        ("see you", ("Message", None), False),
    ],
)
def test_a_field_whose_name_changed_while_it_was_read_says_so(
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    names: tuple[str, str | None],
    own: bool,
) -> None:
    objects = calculator()
    objects["/b1"] = field = entry(text, name=names[0])
    objects["/b"].children.append("/b2")
    objects["/b2"] = entry(text, role=at.ROLE_LABEL, name=names[0], interfaces=[ACC, COMP, TEXT])
    bus, client = setup(clock, objects)
    answer = bus._property

    def then_renamed(app: object, path: str, obj: object, call: object) -> object:
        result = answer(app, path, obj, call)  # type: ignore[arg-type]
        if path == "/b1" and call.args[1] == "CharacterCount":  # type: ignore[attr-defined]
            field.name = names[1] or ""
            field.overrides = {"Get:Name": FAILED} if names[1] is None else {}
        return result

    monkeypatch.setattr(bus, "_property", then_renamed)
    nodes = by_path(walk(client))
    assert (nodes["/b1"].name, nodes["/b1"].text_unread) == (names[0], not own)
    # A label's name is its own, and is read once.
    assert [bus.calls_to(path).count("Get:Name") for path in ("/b1", "/b2")] == [2, 1]


def test_a_field_that_offers_no_text_says_so(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"] = entry(name="see you", interfaces=[ACC, COMP])
    _bus, client = setup(clock, objects)
    assert by_path(walk(client))["/b1"].text_unread


def test_a_zero_text_limit_reads_no_text(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    node = by_path(walk(client, text_limit=0))["/b1"]
    assert node.text == "" and node.text_unread
    assert "Get:CharacterCount" not in bus.calls_to("/b1")


def test_values_are_read_only_for_range_roles(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"] = FakeAccessible(role=at.ROLE_SLIDER, interfaces=[ACC, COMP, VALUE], value=42.5)
    objects["/a2"] = button("8", interfaces=[ACC, COMP, ACTION, VALUE], value=3.0)
    bus, client = setup(clock, objects)
    nodes = by_path(walk(client))
    assert nodes["/a1"].value == 42.5
    assert nodes["/a2"].value is None
    assert "Get:CurrentValue" not in bus.calls_to("/a2")


def test_action_names_are_read_by_position(deadline: float, clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].actions = [(" Click ", "", ""), ("", "", ""), ("", "", "")]
    objects["/a1"].action_names = {1: "Press"}
    bus, client = setup(clock, objects)
    node = by_path(walk(client, deadline=deadline))["/a1"]
    assert node.action_names == ("click", "press", "action2")
    assert [c[4] for c in bus.members("GetName") if c[1] == "/a1"] == [(0,), (1,), (2,)]
    assert "Get:NActions" in bus.calls_to("/a1")


def test_get_actions_is_never_sent(deadline: float, clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    walk(client, deadline=deadline)
    client.read_node(Ref(APP, "/a1"), toolkit=GTK3, deadline=deadline)
    assert bus.members("GetActions") == []
    assert bus.violations == []


def test_action_names_past_the_cap_are_not_read(deadline: float, clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].actions = [(f"do{i}", "", "") for i in range(at.MAX_ACTIONS + 8)]
    bus, client = setup(clock, objects)
    node = by_path(walk(client, deadline=deadline))["/a1"]
    assert len(node.action_names) == at.MAX_ACTIONS
    assert node.action_names[-1] == f"do{at.MAX_ACTIONS - 1}"
    assert len([c for c in bus.members("GetName") if c[1] == "/a1"]) == at.MAX_ACTIONS


def test_an_unreadable_action_count_reads_no_names(deadline: float, clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].overrides = {"Get:NActions": FAILED}
    bus, client = setup(clock, objects)
    assert by_path(walk(client, deadline=deadline))["/a1"].action_names == ()
    assert "GetName" not in bus.calls_to("/a1")


def test_hung_action_names_are_unresponsive(deadline: float, clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(4)]
    bus, client = setup(clock, {FRAME: frame(kids), **{k: button(k) for k in kids}})
    bus.hang_members = {"GetName"}
    with pytest.raises(at.AtspiAppUnresponsive):
        walk(client, deadline=deadline)
    assert bus.sent_twice() == []


def test_an_unknown_role_asks_for_its_name(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a2"] = FakeAccessible(role=131, role_name="newer role")
    bus, client = setup(clock, objects)
    nodes = by_path(walk(client))
    assert (nodes["/a2"].role, nodes["/a2"].role_name) == (131, "newer role")
    assert len(bus.members("GetRoleName")) == 1


def test_selected_text_of_the_focused_field(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"].text = "hello"
    objects["/b1"].states.add(at.STATE_FOCUSED)
    objects["/b1"].selection = (1, 4)
    _, client = setup(clock, objects)
    assert walk(client).selected_text == "ell"


def test_a_child_on_another_bus_is_not_followed(clock: ManualClock) -> None:
    objects = calculator()
    objects[FRAME].children.append((":1.77", "/plug"))
    bus, client = setup(clock, objects)
    result = walk(client)
    assert result.truncated
    assert all(c[0] != ":1.77" for c in bus.calls)


def test_a_malformed_child_reference_truncates(clock: ManualClock) -> None:
    objects = calculator()
    objects[FRAME].overrides = {"GetChildren": ("a(so)", ([("not a bus", "/x"), (APP, "/a")],))}
    _, client = setup(clock, objects)
    result = walk(client)
    assert result.truncated
    assert [n.ref.path for n in result.nodes][:2] == [FRAME, "/a"]


def test_a_child_whose_path_is_past_the_cap_truncates_and_is_never_read(
    clock: ManualClock,
) -> None:
    # A kept ref holds its path for as long as a window id or a remembered walk names it.
    objects = calculator()
    over = "/" + "o" * at.MAX_REF_PATH_CHARS
    at_cap = "/" + "c" * (at.MAX_REF_PATH_CHARS - 1)
    objects[over] = button("Over")
    objects[at_cap] = button("At cap")
    objects[FRAME].children += [over, at_cap]
    bus, client = setup(clock, objects)
    result = walk(client)
    assert result.truncated
    paths = [n.ref.path for n in result.nodes]
    assert at_cap in paths
    assert over not in paths
    assert bus.calls_to(over) == []


def test_an_application_whose_root_path_is_past_the_cap_is_left_out(
    deadline: float, clock: ManualClock
) -> None:
    bus, client = setup(clock, calculator())
    bus.registry_extra.append((APP, "/" + "r" * at.MAX_REF_PATH_CHARS))
    assert client.applications(deadline=deadline) == ((Ref(APP, at.ROOT_PATH), PID),)


def test_a_null_child_is_skipped_quietly(clock: ManualClock) -> None:
    objects = calculator()
    objects[FRAME].children += [("", at.NULL_PATH), (APP, at.NULL_PATH)]
    bus, client = setup(clock, objects)
    result = walk(client)
    assert not result.truncated
    assert bus.calls_to(at.NULL_PATH) == []


def test_a_cycle_is_read_once(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].children = [FRAME, "/a"]
    bus, client = setup(clock, objects)
    assert len(walk(client).nodes) == 6
    assert bus.calls_to(FRAME).count("GetRole") == 1


def test_an_unreadable_child_count_truncates(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a"].overrides = {"Get:ChildCount": FAILED}
    bus, client = setup(clock, objects)
    result = walk(client)
    assert result.truncated
    assert "GetChildren" not in bus.calls_to("/a")


# ---------------------------------------------------------------------------
# Hung applications, deadlines and drops
# ---------------------------------------------------------------------------


def test_a_streak_of_hung_nodes_is_unresponsive_after_one_bound(clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(6)]
    bus, client = setup(clock, {FRAME: frame(kids), **{k: button(k) for k in kids}})
    bus.hang_paths = {(APP, "/k1"), (APP, "/k2"), (APP, "/k3")}
    with pytest.raises(at.AtspiAppUnresponsive) as raised:
        walk(client)
    assert str(raised.value) == at.ERR_APP_UNRESPONSIVE.format(app="Calculator")
    assert clock.monotonic() == START + at.CALL_TIMEOUT_SECS
    assert bus.sent_twice() == []
    assert bus.members("GetExtents") == []


def test_two_hung_nodes_are_not_a_streak(clock: ManualClock) -> None:
    kids = [f"/k{i}" for i in range(6)]
    bus, client = setup(clock, {FRAME: frame(kids), **{k: button(k) for k in kids}})
    bus.hang_paths = {(APP, "/k1"), (APP, "/k2")}
    result = walk(client)
    assert len(result.nodes) == 7
    assert by_path(result)["/k1"].secure


def test_a_hung_frame_is_unresponsive(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    bus.hang_paths = {(APP, FRAME)}
    with pytest.raises(at.AtspiAppUnresponsive):
        walk(client)
    assert bus.calls_to("/a") == []


def test_a_hung_application_costs_one_bound(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    bus.hang_buses = {APP}
    with pytest.raises(at.AtspiAppUnresponsive):
        walk(client)
    assert clock.monotonic() == START + at.CALL_TIMEOUT_SECS
    assert bus.calls_to(at.ROOT_PATH) == ["Get:ToolkitName", "Get:Version"]
    assert len(bus.calls) == 2


def test_a_passed_deadline_sends_nothing(
    deadline: float, expired: float, clock: ManualClock
) -> None:
    bus, client = setup(clock, calculator())
    with pytest.raises(at.AtspiAppUnresponsive):
        walk(client, deadline=expired)
    assert bus.calls == []


def test_the_deadline_passing_mid_walk_is_unresponsive(
    deadline: float, soon: float, clock: ManualClock
) -> None:
    bus, client = setup(clock, calculator())
    bus.hang_paths = {(APP, "/b")}
    with pytest.raises(at.AtspiAppUnresponsive):
        walk(client, deadline=soon)
    assert clock.monotonic() == soon
    assert bus.calls_to("/a1") == []
    assert bus.sent_twice() == []


def test_a_batch_stops_sending_after_a_silent_chunk(deadline: float, clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    bus.hang_buses = {APP}
    calls = [Call(APP, f"/k{i}", ACC, "GetRole") for i in range(130)]
    results = client.batch(calls, deadline=deadline)
    assert len(results) == 130
    assert all(isinstance(r, DBusTimeout) for r in results)
    assert bus.batches == [at.PIPELINE_CHUNK]
    assert clock.monotonic() == START + at.CALL_TIMEOUT_SECS


def test_a_dropped_connection_ends_the_walk(clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    bus.drop_after = 9
    with pytest.raises(DBusConnectionLost):
        walk(client)
    assert client.closed
    assert len(bus.calls) == 10


# ---------------------------------------------------------------------------
# scan and read_node
# ---------------------------------------------------------------------------


def test_scan_reads_only_the_basics(deadline: float, clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    nodes = client.scan(
        Ref(APP, "/b"), max_nodes=10, max_depth=3, max_children=10, toolkit=GTK4, deadline=deadline
    )
    assert [n.ref.path for n in nodes] == ["/b", "/b1"]
    assert nodes[1].secure_reason == at.SECURE_UNPROVEN
    assert bus.members("GetExtents") == [] and bus.members("GetText") == []


def test_read_node_reads_actions_and_extents_but_no_text(
    deadline: float, clock: ManualClock
) -> None:
    bus, client = setup(clock, calculator())
    node = client.read_node(Ref(APP, "/a1"), toolkit=GTK3, deadline=deadline)
    assert (node.name, node.role, node.action_names) == ("7", at.ROLE_PUSH_BUTTON, ("click",))
    assert node.extents == (0, 0, 10, 10)
    text = client.read_node(Ref(APP, "/b1"), toolkit=GTK3, deadline=deadline)
    assert text.text == ""
    assert "GetText" not in bus.calls_to("/b1")


@pytest.mark.parametrize("ref", [Ref(APP, "/missing"), Ref(":1.55", "/a1")])
def test_read_node_of_a_vanished_object_is_gone(
    deadline: float, clock: ManualClock, ref: Ref
) -> None:
    _, client = setup(clock, calculator())
    with pytest.raises(at.AtspiElementGone):
        client.read_node(ref, toolkit=GTK3, deadline=deadline)


def test_read_node_of_a_defunct_object_is_gone(deadline: float, clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].states.add(at.STATE_DEFUNCT)
    _, client = setup(clock, objects)
    with pytest.raises(at.AtspiElementGone):
        client.read_node(Ref(APP, "/a1"), toolkit=GTK3, deadline=deadline)


def test_read_node_of_a_hung_object_times_out(deadline: float, clock: ManualClock) -> None:
    bus, client = setup(clock, calculator())
    bus.hang_paths = {(APP, "/a1")}
    with pytest.raises(DBusTimeout):
        client.read_node(Ref(APP, "/a1"), toolkit=GTK3, deadline=deadline)
    assert clock.monotonic() == START + at.CALL_TIMEOUT_SECS


# ---------------------------------------------------------------------------
# Decoding untrusted replies
# ---------------------------------------------------------------------------


def test_state_words_decode_past_the_first_word() -> None:
    reply = (state_words({at.STATE_FOCUSED, at.STATE_READ_ONLY}),)
    assert at._states(reply) == frozenset({at.STATE_FOCUSED, at.STATE_READ_ONLY})
    assert at._states(([1, True],)) is None
    assert at._states(("x",)) is None
    assert at._states(DBusTimeout("t")) is None


def test_a_state_set_longer_than_its_two_words_is_unreadable() -> None:
    # Every state is below 64; a longer array would be decoded bit by bit into a set
    # of the app's choosing for every node of the walk.
    assert at._states(([0xFFFFFFFF] * (at.STATE_WORDS + 1),)) is None
    assert at._states(([0xFFFFFFFF] * 16384,)) is None
    assert at._states(([0, 1 << (at.STATE_READ_ONLY - 32)],)) == frozenset({at.STATE_READ_ONLY})


def test_a_long_state_reply_makes_a_conditional_role_secure(clock: ManualClock) -> None:
    objects = calculator()
    objects["/b1"] = FakeAccessible(
        role=at.ROLE_COMBO_BOX, interfaces=[ACC, COMP, TEXT], text="Large"
    )
    objects["/b1"].overrides = {"GetState": ("au", ([0xFFFFFFFF] * 4096,))}
    _, client = setup(clock, objects, toolkit=QT5)
    node = by_path(walk(client))["/b1"]
    assert node.states == frozenset()
    assert node.secure_reason == at.SECURE_UNPROVEN
    assert node.text == ""


def test_a_node_keeps_only_the_interfaces_the_driver_reads(clock: ManualClock) -> None:
    objects = calculator()
    objects["/a1"].interfaces = [ACC, COMP, ACTION] + [f"org.example.I{i}" for i in range(2000)]
    _, client = setup(clock, objects)
    node = by_path(walk(client))["/a1"]
    assert node.interfaces == frozenset({ACC, COMP, ACTION})
    assert node.action_names == ("click",)


def test_clean_text_blanks_controls_placeholders_and_private_use() -> None:
    assert at.clean_text("a\x07b\x7fc\ufffcd\ue000e\n\tf") == "a b c d e\n\tf"


def test_error_texts_carry_the_label_only() -> None:
    assert "gedit" in str(at.AtspiAppUnresponsive("gedit"))
    assert at.DEFAULT_APP_LABEL in str(at.AtspiNoFrame())
