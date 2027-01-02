"""Tests for X11 pointer and keyboard input (``computer_use/x11_input.py``).

Most tests run over the fake X server (``computer_use_x11_fake``) on a
socketpair, with a frozen clock and a far deadline, so only a hang meets a
real-time bound. The keyboard is a US map shaped like Xvfb's: seven keysyms per
keycode and four keycodes per modifier.

A test that needs one exact request to fail uses :class:`StubConn` instead. A
dropped fake socket fails the next send or the next read depending on thread
timing, and the release-in-``finally`` paths need a failure at a known request.
"""

from __future__ import annotations

import struct
from typing import Iterator

import pytest
from computer_use_x11_fake import (
    DEFAULT_ROOT,
    DEFAULT_XTEST_OPCODE,
    FakeDisplay,
    FakeRequest,
    FakeXServer,
    connect_fake,
)

from kiro_crew.computer_use import keymap
from kiro_crew.computer_use import x11_input as xi
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.x11_windows import X11Window

XTEST = DEFAULT_XTEST_OPCODE
ROOT = DEFAULT_ROOT

TOP = 0x00C00001
CHILD = 0x00C00002
FOREIGN = 0x01000003
OTHER = 0x01200001

XK_SHIFT_L, XK_SHIFT_R = 0xFFE1, 0xFFE2
XK_CONTROL_L, XK_CONTROL_R = 0xFFE3, 0xFFE4
XK_CAPS_LOCK = 0xFFE5
XK_META_L, XK_ALT_L = 0xFFE7, 0xFFE9
XK_SUPER_L, XK_SUPER_R = 0xFFEB, 0xFFEC
XK_NUM_LOCK = 0xFF7F
XK_LEVEL3 = 0xFE03
XK_KP_END, XK_KP_1 = 0xFF9C, 0xFFB1
XK_CYRILLIC_EF, XK_CYRILLIC_EF_UPPER = 0x6C6, 0x6E6

#: keycode -> keysyms, like ``xmodmap -pke`` on a US layout.
US_KEYS: dict[int, tuple[int, ...]] = {
    9: (0xFF1B,),
    10: (0x31, 0x21),
    13: (0x34, 0x24),
    21: (0x3D, 0x2B),
    23: (0xFF09,),
    36: (0xFF0D,),
    37: (XK_CONTROL_L,),
    38: (0x61, 0x41, XK_CYRILLIC_EF, XK_CYRILLIC_EF_UPPER),
    41: (0x66,),
    47: (0xE9,),
    50: (XK_SHIFT_L,),
    54: (0x63, 0x43),
    56: (0x62, 0x42),
    62: (XK_SHIFT_R,),
    64: (XK_ALT_L, XK_META_L),
    65: (0x20,),
    66: (XK_CAPS_LOCK,),
    77: (XK_NUM_LOCK,),
    87: (XK_KP_END, XK_KP_1),
    92: (XK_LEVEL3,),
    105: (XK_CONTROL_R,),
    119: (0xFFFF,),
    133: (XK_SUPER_L,),
    134: (XK_SUPER_R,),
}
#: Shift, Lock, Control, Mod1 .. Mod5, as Xvfb's default XKB map sets them.
US_MODMAP: tuple[tuple[int, ...], ...] = (
    (50, 62),
    (66,),
    (37, 105),
    (64,),
    (77,),
    (),
    (133, 134),
    (92,),
)


def us_display(*, modmap: tuple[tuple[int, ...], ...] = US_MODMAP) -> FakeDisplay:
    display = FakeDisplay()
    count = display.setup.max_keycode - display.setup.min_keycode + 1
    display.per_keycode = 7
    display.keysyms = [0] * (count * display.per_keycode)
    for code, syms in US_KEYS.items():
        display.set_keysyms(code, *syms)
    display.modmap_per = 4
    display.modmap = tuple(code for row in modmap for code in (row + (0, 0, 0, 0))[:4])
    return display


def us_keymap(*, modmap: tuple[tuple[int, ...], ...] = US_MODMAP) -> xi.Keymap:
    display = us_display(modmap=modmap)
    return xi.Keymap(
        min_keycode=display.setup.min_keycode,
        max_keycode=display.setup.max_keycode,
        per_keycode=display.per_keycode,
        keysyms=tuple(display.keysyms),
        modifiers=modmap,
    )


def track_modifiers(
    server: FakeXServer, display: FakeDisplay, *, lose: frozenset[tuple[int, int]] = frozenset()
) -> None:
    """Make the fake's modifier state follow XTest key presses, as a real server does.

    A ``(type, detail)`` pair in *lose* is accepted and then ignored, like a
    release the server never applied.
    """
    per = display.modmap_per
    rows = [display.modmap[row * per : (row + 1) * per] for row in range(8)]

    def handler(req: FakeRequest) -> object:
        type_, detail = req.unpack("BB")
        if (type_, detail) in lose:
            return None
        answer = display._xtest(req)
        for row, codes in enumerate(rows):
            if detail and detail in codes:
                if type_ == xw.KEY_PRESS:
                    display.modifiers |= 1 << row
                elif type_ == xw.KEY_RELEASE:
                    display.modifiers &= ~(1 << row)
        return answer

    server.on(XTEST, handler, minor=xw.XTEST_FAKE_INPUT)


def key_events(display: FakeDisplay) -> list[tuple[int, int]]:
    return [(t, d) for t, d, *_rest in display.fake_inputs if t in (xw.KEY_PRESS, xw.KEY_RELEASE)]


def add_app(display: FakeDisplay) -> X11Window:
    """A top-level window with an own child and another client's embedded child."""
    display.add_window(TOP, x=100, y=50, width=400, height=300, title="KC Text Fixture")
    display.add_window(CHILD, parent=TOP, x=10, y=20, width=200, height=100)
    display.add_window(FOREIGN, parent=TOP, x=250, y=150, width=50, height=50)
    return X11Window(
        xid=TOP,
        frame=TOP,
        pid=4242,
        title="KC Text Fixture",
        wm_instance="fixture",
        wm_class="Fixture",
        comm="python3",
        exe_name="python3",
        flatpak_id="",
        bounds=(100, 50, 400, 300),
        viewable=True,
        hidden=False,
        stack_index=0,
    )


def decode_event(raw: bytes) -> dict[str, int]:
    fields = struct.unpack("<BBHIIIIhhhhHBx", raw)
    names = (
        "code",
        "detail",
        "seq",
        "time",
        "root",
        "event",
        "child",
        "root_x",
        "root_y",
        "event_x",
        "event_y",
        "state",
        "same_screen",
    )
    return dict(zip(names, fields))


@pytest.fixture
def display() -> FakeDisplay:
    return us_display()


@pytest.fixture
def server(display: FakeDisplay) -> Iterator[FakeXServer]:
    with FakeXServer(display=display) as srv:
        yield srv


@pytest.fixture
def conn(server: FakeXServer) -> Iterator[xw.X11Connection]:
    connection = connect_fake(server)
    yield connection
    connection.close()


class StepClock:
    """A clock that moves only when the code under test sleeps on it."""

    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.now += secs


class StubConn:
    """The X11Connection surface input uses, failing at one chosen input request.

    Input requests (FakeInput and SendEvent) are numbered from 0. At number
    *fail_at* the stub raises *exc*; with ``lost=True`` every later input request
    raises X11ConnectionLost too, as a closed x11_wire connection does.
    """

    def __init__(self, *, fail_at: int = -1, exc: BaseException | None = None, lost: bool = False):
        self.root = ROOT
        self.fail_at = fail_at
        self.exc = exc or xw.X11ConnectionLost("the connection broke")
        self.lost = lost
        self.mask = 0
        self.pointer = (0, 0)
        self.inputs: list[tuple] = []
        self._count = 0

    def _input(self, record: tuple) -> None:
        number = self._count
        self._count += 1
        if number == self.fail_at:
            raise self.exc
        if self.lost and 0 <= self.fail_at < number:
            raise xw.X11ConnectionLost("the connection is closed")
        self.inputs.append(record)

    def xtest_fake_input(self, opcode: int, *, type_: int, detail: int, **kw: int) -> None:
        self._input(("xtest", type_, detail))
        if type_ == xw.MOTION_NOTIFY:
            self.pointer = (kw.get("x", 0), kw.get("y", 0))

    def send_event(self, destination: int, event: bytes, *, event_mask: int, propagate: bool):
        self._input(("event", destination, decode_event(event)))

    def query_pointer(self, window: int) -> xw.PointerReply:
        return xw.PointerReply(True, ROOT, 0, *self.pointer, 0, 0, self.mask)

    def sync(self) -> None:
        pass


# The key and character tables.


def test_keysyms_cover_every_canonical_key_name() -> None:
    canonical = set(keymap.KEY_ALIASES.values())
    assert canonical - set(xi.KEYSYMS) == set()


@pytest.mark.parametrize(
    ("name", "keysym"),
    [
        ("a", 0x61),
        ("z", 0x7A),
        ("0", 0x30),
        ("9", 0x39),
        (" ", 0x20),
        ("return", 0xFF0D),
        ("delete", 0xFFFF),
        ("backspace", 0xFF08),
        ("f1", 0xFFBE),
        ("f12", 0xFFC9),
        ("f20", 0xFFD1),
        ("keypad0", 0xFFB0),
        ("keypad9", 0xFFB9),
        ("keypadenter", 0xFF8D),
        ("backtick", 0x60),
        ("volumeup", 0x1008FF13),
    ],
)
def test_keysym_values(name: str, keysym: int) -> None:
    assert xi.KEYSYMS[name] == keysym


def test_every_canonical_modifier_is_holdable_or_refused() -> None:
    canonical = set(keymap.MODIFIER_ALIASES.values())
    assert canonical == set(xi.MODIFIER_KEYSYMS) | set(xi.UNHOLDABLE_MODIFIERS)
    assert set(xi.MODIFIER_ORDER) == set(xi.MODIFIER_KEYSYMS)


@pytest.mark.parametrize(
    ("char", "keysym"),
    [
        ("a", 0x61),
        ("~", 0x7E),
        ("\n", 0xFF0D),
        ("\t", 0xFF09),
        ("\u00a0", 0xA0),
        ("\u00e9", 0xE9),
        ("\u20ac", 0x010020AC),
        ("\uf900", 0x0100F900),
    ],
)
def test_char_keysym(char: str, keysym: int) -> None:
    assert xi.char_keysym(char) == keysym


@pytest.mark.parametrize(
    "char", ["\x00", "\x08", "\x0b", "\r", "\x1b", "\x7f", "\ufffc", "\ue000", "\uf8ff"]
)
def test_char_keysym_refuses_control_characters(char: str) -> None:
    assert xi.char_keysym(char) is None


# The keyboard map.


def test_keymap_load_reads_the_keyboard_and_modifier_maps(conn: xw.X11Connection) -> None:
    km = xi.Keymap.load(conn)
    assert km.per_keycode == 7
    assert km.modifiers == US_MODMAP
    assert km.lookup(0x61) == (38, False)
    assert km.lookup(0x41) == (38, True)
    assert km.lookup(0x24) == (13, True)
    assert km.lookup(0xFF0D) == (36, False)
    assert km.lookup(0x7A) is None


def test_lookup_prefers_a_key_that_needs_no_shift() -> None:
    # "!" is level 2 of keycode 10 and level 1 of keycode 20.
    keysyms = [0] * (2 * 13)
    keysyms[2 * (10 - 8) : 2 * (10 - 8) + 2] = [0x31, 0x21]
    keysyms[2 * (20 - 8) : 2 * (20 - 8) + 2] = [0x21, 0x31]
    km = xi.Keymap(min_keycode=8, max_keycode=20, per_keycode=2, keysyms=tuple(keysyms))
    assert km.lookup(0x21) == (20, False)
    assert km.lookup(0x31) == (10, False)


def test_lookup_fills_a_lone_letter_with_its_capital() -> None:
    km = us_keymap()
    assert km.lookup(0x46) == (41, True)
    assert km.lookup(0xC9) == (47, True)
    assert km.lookup(0xFF1B) == (9, False)


def test_lookup_reads_the_second_layout_and_falls_back_for_shared_keys() -> None:
    km = us_keymap()
    assert km.lookup(XK_CYRILLIC_EF, group=1) == (38, False)
    assert km.lookup(XK_CYRILLIC_EF_UPPER, group=1) == (38, True)
    assert km.lookup(0x61, group=1) is None
    assert km.lookup(0xFF0D, group=1) == (36, False)
    assert km.lookup(XK_CYRILLIC_EF, group=0) is None


@pytest.mark.parametrize(
    ("keysym", "char"),
    [
        (0x1A3, "\u0141"),  # Lstroke
        (0x1B9, "\u0161"),  # scaron
        (0x1EC, "\u011b"),  # ecaron
        (0x1F8, "\u0159"),  # rcaron
        (0x2B9, "\u0131"),  # idotless
        (0x2BB, "\u011f"),  # gbreve
        (0x3BA, "\u0113"),  # emacron
        (0x4B1, "\u30a2"),  # kana_A
        (0x4DC, "\u30ef"),  # kana_WA
        (0x4DD, "\u30f3"),  # kana_N
        (0x4DF, "\u309c"),  # semivoicedsound
        (0x5C7, "\u0627"),  # Arabic_alef
        (0x5F2, "\u0652"),  # Arabic_sukun
        (0x6A3, "\u0451"),  # Cyrillic_io
        (0x6A7, "\u0457"),  # Ukrainian_yi
        (0x6AD, "\u0491"),  # Ukrainian_ghe_with_upturn
        (0x6AF, "\u045f"),  # Cyrillic_dzhe
        (0x6B0, "\u2116"),  # numerosign
        (0x6B3, "\u0401"),  # Cyrillic_IO
        (0x6BF, "\u040f"),  # Cyrillic_DZHE
        (0x6C0, "\u044e"),  # Cyrillic_yu
        (XK_CYRILLIC_EF, "\u0444"),
        (XK_CYRILLIC_EF_UPPER, "\u0424"),
        (0x6FF, "\u042a"),  # Cyrillic_HARDSIGN
        (0x7AB, "\u038f"),  # Greek_OMEGAaccent
        (0x7AF, "\u2015"),  # Greek_horizbar
        (0x7B1, "\u03ac"),  # Greek_alphaaccent
        (0x7BB, "\u03ce"),  # Greek_omegaaccent
        (0x7D2, "\u03a3"),  # Greek_SIGMA
        (0x7D4, "\u03a4"),  # Greek_TAU
        (0x7E1, "\u03b1"),  # Greek_alpha
        (0x7F2, "\u03c3"),  # Greek_sigma
        (0x7F3, "\u03c2"),  # Greek_finalsmallsigma
        (0x7F9, "\u03c9"),  # Greek_omega
        (0x8B0, "\u23ac"),  # rightmiddlecurlybrace
        (0x8C5, "\u2207"),  # nabla
        (0x8C9, "\u2243"),  # similarequal
        (0x8D6, "\u221a"),  # radical
        (0x8DF, "\u2228"),  # logicalor
        (0x8F6, "\u0192"),  # function
        (0x8FE, "\u2193"),  # downarrow
        (0xAAA, "\u2013"),  # endash
        (0xAAE, "\u2026"),  # ellipsis
        (0xABB, "\u2012"),  # figdash
        (0xAC9, "\u2122"),  # trademark
        (0xACF, "\u25af"),  # emopenrectangle
        (0xAD9, "\u271d"),  # latincross
        (0xAE6, "\u2022"),  # enfilledcircbullet
        (0xAF1, "\u2020"),  # dagger
        (0xAFE, "\u201e"),  # doublelowquotemark
        (0xCE0, "\u05d0"),  # hebrew_aleph
        (0xDA1, "\u0e01"),  # Thai_kokai
        (0x13BD, "\u0153"),  # oe
        (0x20AC, "\u20ac"),  # EuroSign
    ],
)
def test_lookup_finds_a_character_the_map_lists_by_its_legacy_keysym(
    keysym: int, char: str
) -> None:
    km = xi.Keymap(min_keycode=8, max_keycode=8, per_keycode=2, keysyms=(keysym, 0x21))
    wanted = xi.char_keysym(char)
    assert wanted is not None
    assert km.lookup(wanted) == (8, False)
    assert km.lookup(keysym) == (8, False)


def test_legacy_keysyms_leave_every_other_keysym_alone() -> None:
    assert not set(xi._LEGACY_KEYSYMS) & set(xi.KEYSYMS.values())
    # One legacy keysym a character, and none for a Latin-1 one.
    assert len(set(xi._LEGACY_KEYSYMS.values())) == len(xi._LEGACY_KEYSYMS)
    assert min(xi._LEGACY_KEYSYMS.values()) > 0x010000FF


def test_lookup_fills_a_lone_legacy_letter_with_its_capital() -> None:
    km = xi.Keymap(min_keycode=8, max_keycode=8, per_keycode=2, keysyms=(XK_CYRILLIC_EF, 0))
    assert km.lookup(0x01000444) == (8, False)
    assert km.lookup(0x01000424) == (8, True)


def test_lookup_keypad_follows_num_lock() -> None:
    km = us_keymap()
    assert km.lookup(XK_KP_1) == (87, True)
    assert km.lookup(XK_KP_1, numlock=True) == (87, False)
    assert km.lookup(XK_KP_END, numlock=True) == (87, True)


def test_lookup_finds_nothing_for_nosymbol_or_an_unreadable_group() -> None:
    km = us_keymap()
    assert km.lookup(0) is None
    assert km.lookup(0x61, group=2) is None


def test_modifier_keys_come_from_the_modifier_map() -> None:
    km = us_keymap()
    assert km.modifier_key("shift") == (50, xi.STATE_SHIFT)
    assert km.modifier_key("ctrl") == (37, xi.STATE_CONTROL)
    assert km.modifier_key("alt") == (64, xi.STATE_MOD1)
    assert km.modifier_key("win") == (133, xi.STATE_MOD4)
    assert km.modifier_key("capslock") is None
    assert km.numlock_mask == xi.STATE_MOD2
    assert km.modifier_bit(105) == xi.STATE_CONTROL
    assert km.modifier_bit(38) == 0


def test_a_modifier_key_the_modifier_map_leaves_out_is_not_used() -> None:
    no_super = US_MODMAP[:6] + ((), US_MODMAP[7])
    km = us_keymap(modmap=no_super)
    assert km.modifier_key("win") is None


def test_alt_is_found_through_meta() -> None:
    keysyms = [0] * (2 * 3)
    keysyms[0:2] = [XK_META_L, 0]
    km = xi.Keymap(
        min_keycode=8,
        max_keycode=10,
        per_keycode=2,
        keysyms=tuple(keysyms),
        modifiers=((), (), (), (8,), (), (), (), ()),
    )
    assert km.modifier_key("alt") == (8, xi.STATE_MOD1)


def test_keymap_refuses_a_table_that_does_not_fit_its_keycodes() -> None:
    with pytest.raises(ValueError):
        xi.Keymap(min_keycode=8, max_keycode=9, per_keycode=2, keysyms=(1, 2, 3))


# Server checks.


def test_require_xtest_returns_the_opcode(server: FakeXServer, conn: xw.X11Connection) -> None:
    assert xi.require_xtest(conn, what="a key press") == XTEST
    assert server.opcodes() == [xw.OP_QUERY_EXTENSION, XTEST]


def test_require_xtest_refuses_without_the_extension(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    del display.extensions[xw.EXT_XTEST]
    with pytest.raises(xi.InputRefused) as caught:
        xi.require_xtest(conn, what="a key press")
    assert (
        str(caught.value) == "the X server has no XTEST extension, so a key press is not available"
    )


def test_require_xtest_refuses_another_major_version(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    display.xtest_version = (1, 0)
    with pytest.raises(xi.InputRefused) as caught:
        xi.require_xtest(conn, what="typing")
    assert str(caught.value) == xi.ERR_OLD_XTEST.format(major=1, minor=0, what="typing")


def test_held_modifiers_reports_held_keys_and_lock_only(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    display.modifiers = xi.STATE_SHIFT | xi.STATE_LOCK | xi.STATE_MOD2 | (1 << 13)
    display.buttons = 0x100
    assert xi.held_modifiers(conn) == xi.STATE_SHIFT | xi.STATE_LOCK
    display.modifiers = xi.STATE_MOD5
    assert xi.held_modifiers(conn) == xi.STATE_MOD5


def test_held_names() -> None:
    mask = xi.STATE_MOD5 | xi.STATE_SHIFT | xi.STATE_CONTROL | xi.STATE_LOCK
    assert xi.held_names(mask) == ("Shift", "Ctrl", "AltGr")
    assert xi.held_names(xi.STATE_MOD1 | xi.STATE_MOD4) == ("Alt", "Super")


# The focus rule.


def add_focus_app(display: FakeDisplay) -> X11Window:
    """:func:`add_app` with the embedded child unmapped: a mapped one refuses keys first."""
    win = add_app(display)
    display.windows[FOREIGN].map_state = xw.MAP_UNMAPPED
    return win


def test_focus_window_gives_focus_and_reads_it_back(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    win = add_focus_app(display)
    xi.focus_window(conn, win, app_label="Fixture")
    assert display.focus == TOP
    focus_requests = [r for r in server.requests if r.opcode == xw.OP_SET_INPUT_FOCUS]
    assert len(focus_requests) == 1
    assert focus_requests[0].data == xw.REVERT_TO_PARENT
    assert focus_requests[0].unpack("II") == (TOP, 0)
    opcodes = server.opcodes()
    at = opcodes.index(xw.OP_SET_INPUT_FOCUS)
    # The embedded-window walk comes first, then the focus and its read-back.
    assert xw.OP_QUERY_TREE in opcodes[:at]
    assert opcodes[at : at + 2] == [xw.OP_SET_INPUT_FOCUS, xw.OP_GET_INPUT_FOCUS]


def test_focus_on_an_own_child_counts(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    win = add_focus_app(display)

    def redirect(req: FakeRequest) -> None:
        display.focus = CHILD

    server.on(xw.OP_SET_INPUT_FOCUS, redirect)
    xi.focus_window(conn, win, app_label="Fixture")
    # The server put focus on the app's own child, and that is accepted as the app.
    assert display.focus == CHILD
    assert server.opcodes().count(xw.OP_SET_INPUT_FOCUS) == 1


@pytest.mark.parametrize(
    ("before", "came"),
    [
        (TOP, False),
        (CHILD, False),
        (OTHER, True),
        (FOREIGN, True),
        (xw.REVERT_TO_POINTER_ROOT, True),
        (0, True),
    ],
)
def test_focus_window_says_whether_the_focus_came_from_another_window(
    display: FakeDisplay, conn: xw.X11Connection, before: int, came: bool
) -> None:
    win = add_focus_app(display)
    display.add_window(OTHER, x=0, y=0, width=50, height=50)
    display.focus = before
    assert xi.focus_window(conn, win, app_label="Fixture") is came


def test_focus_comes_from_a_window_that_is_gone_by_the_time_it_is_looked_up(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    """A dialog of the same app that closes has no window above it to read any more."""
    win = add_focus_app(display)
    dialog = display.add_window(TOP + 0x10, x=0, y=0, width=50, height=50).xid
    display.focus = dialog

    def app(req: FakeRequest) -> None:
        if req.opcode == xw.OP_QUERY_TREE and req.unpack("I")[0] == dialog in display.windows:
            display.remove_window(dialog)

    display.other_client = app
    assert xi.focus_window(conn, win, app_label="Fixture") is True
    assert (display.focus, dialog in display.windows) == (TOP, False)


@pytest.mark.parametrize("kept", [OTHER, FOREIGN, xw.REVERT_TO_POINTER_ROOT, 0])
def test_focus_elsewhere_refuses(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection, kept: int
) -> None:
    win = add_focus_app(display)
    display.add_window(OTHER, x=0, y=0, width=50, height=50)

    def keep(req: FakeRequest) -> None:
        display.focus = kept

    server.on(xw.OP_SET_INPUT_FOCUS, keep)
    asked: list[bool] = []
    with pytest.raises(xi.InputRefused) as caught:
        xi.focus_window(conn, win, app_label="Fixture", asking=lambda: asked.append(True))
    assert str(caught.value) == (
        "keyboard focus did not stay on Fixture's window after the X server was asked to "
        "move it there (another program, such as the window manager, took it), so no "
        "keystrokes were sent"
    )
    # The refusal came after the focus was asked for, so the caller was told.
    assert asked == [True]


def test_focus_on_an_unviewable_window_raises_the_servers_error(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    win = add_focus_app(display)
    display.windows[TOP].map_state = xw.MAP_UNMAPPED
    with pytest.raises(xw.X11RequestError) as caught:
        xi.focus_window(conn, win, app_label="Fixture")
    assert caught.value.code == 8


# Posted pointer events.


def test_post_click_goes_to_the_deepest_own_window_and_never_moves_the_pointer(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    win = add_app(display)
    before = conn.query_pointer(ROOT)
    xi.post_click(conn, win, 120, 80, button=1, count=1)
    after = conn.query_pointer(ROOT)
    assert (after.root_x, after.root_y) == (before.root_x, before.root_y)
    assert display.fake_inputs == []
    assert XTEST not in server.opcodes()
    assert [(dest, mask, prop) for dest, mask, prop, _ in display.sent_events] == [
        (CHILD, 0, False)
    ] * 3
    events = [decode_event(raw) for *_head, raw in display.sent_events]
    common = dict(
        seq=0, time=0, root=ROOT, event=CHILD, child=0, root_x=120, root_y=80, same_screen=1
    )
    assert events == [
        dict(code=xw.MOTION_NOTIFY, detail=0, event_x=10, event_y=10, state=0, **common),
        dict(code=xw.BUTTON_PRESS, detail=1, event_x=10, event_y=10, state=0, **common),
        dict(code=xw.BUTTON_RELEASE, detail=1, event_x=10, event_y=10, state=0x100, **common),
    ]
    opcodes = server.opcodes()
    last_event = len(opcodes) - 1 - opcodes[::-1].index(xw.OP_SEND_EVENT)
    assert xw.OP_GET_INPUT_FOCUS in opcodes[last_event:]


def test_post_click_double_right(display: FakeDisplay, conn: xw.X11Connection) -> None:
    win = add_app(display)
    xi.post_click(conn, win, 120, 80, button=3, count=2)
    codes = [
        (e["code"], e["detail"], e["state"])
        for e in map(decode_event, (r for *_, r in display.sent_events))
    ]
    assert codes == [
        (xw.MOTION_NOTIFY, 0, 0),
        (xw.BUTTON_PRESS, 3, 0),
        (xw.BUTTON_RELEASE, 3, 0x400),
        (xw.BUTTON_PRESS, 3, 0),
        (xw.BUTTON_RELEASE, 3, 0x400),
    ]


def test_post_click_never_enters_another_clients_embedded_window(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    win = add_app(display)
    xi.post_click(conn, win, 355, 205, button=1, count=1)
    assert {dest for dest, *_ in display.sent_events} == {TOP}
    first = decode_event(display.sent_events[0][3])
    assert (first["event_x"], first["event_y"]) == (255, 155)


@pytest.mark.parametrize(("button", "count"), [(4, 1), (0, 1), (1, 0), (1, 4)])
def test_post_click_checks_its_arguments_before_sending(
    display: FakeDisplay, conn: xw.X11Connection, button: int, count: int
) -> None:
    win = add_app(display)
    with pytest.raises(ValueError):
        xi.post_click(conn, win, 120, 80, button=button, count=count)
    assert display.sent_events == []


def test_post_click_surfaces_a_bad_window_at_its_round_trip(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    win = add_app(display)
    server.fail_next(xw.OP_SEND_EVENT, 3, resource=CHILD)
    with pytest.raises(xw.X11RequestError) as caught:
        xi.post_click(conn, win, 120, 80, button=1, count=1)
    assert caught.value.code == 3


def test_post_click_reports_a_release_it_could_not_post(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xi, "post_target", lambda conn, win, x, y: (CHILD, 10, 10))
    stub = StubConn(fail_at=2, lost=True)
    with pytest.raises(xi.InputRefused) as caught:
        xi.post_click(stub, object(), 120, 80, button=1, count=1)  # type: ignore[arg-type]
    assert str(caught.value) == xi.ERR_POST_NOT_RELEASED.format(button="left", gesture="left-click")
    assert isinstance(caught.value.__cause__, xw.X11ConnectionLost)


def test_post_drag_presses_moves_and_releases_in_one_window(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    win = add_app(display)
    before = conn.query_pointer(ROOT)
    points = [(120, 80), (130, 85), (400, 300)]
    assert xi.post_drag(conn, win, points, button=1) == 3
    after = conn.query_pointer(ROOT)
    assert (after.root_x, after.root_y) == (before.root_x, before.root_y)
    assert XTEST not in server.opcodes()
    assert {dest for dest, *_ in display.sent_events} == {CHILD}
    events = [decode_event(raw) for *_head, raw in display.sent_events]
    assert [
        (e["code"], e["detail"], e["state"], e["root_x"], e["root_y"], e["event_x"], e["event_y"])
        for e in events
    ] == [
        (xw.BUTTON_PRESS, 1, 0, 120, 80, 10, 10),
        (xw.MOTION_NOTIFY, 0, 0x100, 130, 85, 20, 15),
        (xw.MOTION_NOTIFY, 0, 0x100, 400, 300, 290, 230),
        (xw.BUTTON_RELEASE, 1, 0x100, 400, 300, 290, 230),
    ]


def test_post_drag_releases_where_it_stopped_and_keeps_the_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xi, "post_target", lambda conn, win, x, y: (CHILD, 10, 10))
    stub = StubConn(
        fail_at=2, exc=xw.X11RequestError(code=3, major=25, minor=0, resource=CHILD, sequence=9)
    )
    points = [(120, 80), (130, 85), (140, 90)]
    with pytest.raises(xw.X11RequestError):
        xi.post_drag(stub, object(), points, button=1)  # type: ignore[arg-type]
    sent = [(e["code"], e["root_x"]) for _kind, _dest, e in stub.inputs]
    assert sent == [(xw.BUTTON_PRESS, 120), (xw.MOTION_NOTIFY, 130), (xw.BUTTON_RELEASE, 130)]


def test_post_drag_reports_a_release_it_could_not_post(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xi, "post_target", lambda conn, win, x, y: (CHILD, 10, 10))
    stub = StubConn(fail_at=1, lost=True)
    with pytest.raises(xi.InputRefused) as caught:
        xi.post_drag(stub, object(), [(120, 80), (130, 85)], button=1)  # type: ignore[arg-type]
    assert str(caught.value) == xi.ERR_POST_NOT_RELEASED.format(button="left", gesture="drag")


@pytest.mark.parametrize("points", [[(120, 80)], [(120, 80), (40000, 80)], [(120, 80), (1.5, 2)]])
def test_post_drag_checks_its_points_before_sending(
    monkeypatch: pytest.MonkeyPatch, points: list
) -> None:
    monkeypatch.setattr(xi, "post_target", lambda conn, win, x, y: (CHILD, 10, 10))
    stub = StubConn()
    with pytest.raises(ValueError):
        xi.post_drag(stub, object(), points, button=1)  # type: ignore[arg-type]
    assert stub.inputs == []


# XTest pointer.


def test_xtest_click_moves_the_real_pointer_and_releases(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    xi.xtest_click(conn, XTEST, 300, 200, button=1, count=2)
    # Aimed, read back, then aimed again right before each press.
    assert [(t, d) for t, d, *_ in display.fake_inputs] == [
        (xw.MOTION_NOTIFY, 0),
        (xw.MOTION_NOTIFY, 0),
        (xw.BUTTON_PRESS, 1),
        (xw.BUTTON_RELEASE, 1),
        (xw.MOTION_NOTIFY, 0),
        (xw.BUTTON_PRESS, 1),
        (xw.BUTTON_RELEASE, 1),
    ]
    assert display.fake_inputs[0][2:5] == (ROOT, 300, 200)
    assert display.pointer == (300, 200)
    assert display.buttons == 0
    assert display.sent_events == []


def test_xtest_click_presses_nothing_where_the_server_kept_the_pointer_elsewhere(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    # A gap between monitors: the server keeps the pointer on the left one.
    display.confine_pointer = lambda x, y: (min(x, 799), y)
    moved: list[bool] = []
    with pytest.raises(xi.InputRefused) as caught:
        xi.xtest_click(conn, XTEST, 900, 200, button=1, count=1, moved=lambda: moved.append(True))
    assert str(caught.value) == xi.ERR_POINTER_NOT_THERE.format(at="(799, 200)", x=900, y=200)
    assert [(t, d) for t, d, *_ in display.fake_inputs] == [(xw.MOTION_NOTIFY, 0)]
    assert moved == [True]
    assert display.buttons == 0


def test_xtest_drag_presses_nothing_where_the_server_kept_the_pointer_elsewhere(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    display.confine_pointer = lambda x, y: (x, min(y, 499))
    with pytest.raises(xi.InputRefused) as caught:
        xi.xtest_drag(conn, XTEST, [(300, 600), (300, 200)], button=1)
    assert str(caught.value) == xi.ERR_POINTER_NOT_THERE.format(at="(300, 499)", x=300, y=600)
    assert [(t, d) for t, d, *_ in display.fake_inputs] == [(xw.MOTION_NOTIFY, 0)]
    assert display.buttons == 0


def test_xtest_click_reports_a_button_the_server_still_holds(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    track_modifiers(server, display, lose=frozenset({(xw.BUTTON_RELEASE, 1)}))
    t = StepClock()
    with pytest.raises(xi.InputRefused) as caught:
        xi.xtest_click(conn, XTEST, 300, 200, button=1, count=1, clock=t.clock, sleep=t.sleep)
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(
        held="the left mouse button", gesture="left-click"
    )
    assert t.now >= xi.RELEASE_SETTLE_SECS


def test_xtest_click_leaves_a_button_the_operator_holds_alone(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    display.buttons = 0x100
    track_modifiers(server, display, lose=frozenset({(xw.BUTTON_RELEASE, 1)}))
    xi.xtest_click(conn, XTEST, 300, 200, button=1, count=1)
    # The release was sent, so the button the operator held is theirs and no error.
    sent = [r.unpack("BB") for r in server.requests if r.opcode == XTEST]
    assert sent == [
        (xw.MOTION_NOTIFY, 0),
        (xw.MOTION_NOTIFY, 0),
        (xw.BUTTON_PRESS, 1),
        (xw.BUTTON_RELEASE, 1),
    ]
    assert display.buttons == 0x100


def test_xtest_drag_moves_through_every_point(display: FakeDisplay, conn: xw.X11Connection) -> None:
    points = [(10, 10), (20, 15), (30, 20)]
    assert xi.xtest_drag(conn, XTEST, points, button=3) == 3
    assert [(t, d, x, y) for t, d, _r, x, y, _ in display.fake_inputs] == [
        (xw.MOTION_NOTIFY, 0, 10, 10),
        (xw.MOTION_NOTIFY, 0, 10, 10),
        (xw.BUTTON_PRESS, 3, 0, 0),
        (xw.MOTION_NOTIFY, 0, 20, 15),
        (xw.MOTION_NOTIFY, 0, 30, 20),
        (xw.BUTTON_RELEASE, 3, 0, 0),
    ]
    assert display.pointer == (30, 20)
    assert display.buttons == 0


def test_xtest_drag_releases_the_button_when_a_motion_fails() -> None:
    stub = StubConn(fail_at=3, exc=RuntimeError("stop"))
    with pytest.raises(RuntimeError):
        xi.xtest_drag(stub, XTEST, [(10, 10), (20, 15), (30, 20)], button=1)  # type: ignore[arg-type]
    assert stub.inputs[-1] == ("xtest", xw.BUTTON_RELEASE, 1)


def test_xtest_drag_names_the_button_when_its_release_cannot_be_sent() -> None:
    # Inputs: the aim, the aim again, the press, then the motion that breaks it.
    stub = StubConn(fail_at=3, lost=True)
    with pytest.raises(xi.InputRefused) as caught:
        xi.xtest_drag(stub, XTEST, [(10, 10), (20, 15)], button=1)  # type: ignore[arg-type]
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(
        held="the left mouse button", gesture="drag"
    )
    assert isinstance(caught.value.__cause__, xw.X11ConnectionLost)


def test_xtest_drag_needs_two_points(display: FakeDisplay, conn: xw.X11Connection) -> None:
    with pytest.raises(ValueError):
        xi.xtest_drag(conn, XTEST, [(10, 10)], button=1)
    assert display.fake_inputs == []


# XTest pointer: another program moving the pointer during a gesture.

#: Where the other program puts the pointer, on whatever lies there.
ELSEWHERE = (700, 400)


def _clicks(display: FakeDisplay) -> list[tuple[int, tuple[int, int]]]:
    """``(type, where it landed)`` for every button event the server applied."""
    return [(type_, where) for type_, _button, where in display.button_log]


def _request_names(server: FakeXServer) -> list[str]:
    """A name for every request the client sent, in order, so none can hide between two."""
    names = []
    for req in server.requests:
        if req.opcode == XTEST and req.data == xw.XTEST_FAKE_INPUT:
            type_, detail, _pad, _delay, _root, x, y = req.unpack("BBHII8xhh")
            if type_ == xw.MOTION_NOTIFY:
                names.append(f"motion ({x}, {y})")
            else:
                kind = "press" if type_ == xw.BUTTON_PRESS else "release"
                names.append(f"{kind} {detail}")
        elif req.opcode == xw.OP_QUERY_POINTER:
            names.append("query")
        else:
            names.append(f"request {req.opcode}.{req.data}")
    return names


def _up_to_the_first_press(names: list[str]) -> list[str]:
    """The aim's motion, its read back, the motion sent again, and the first press."""
    first_press = next(i for i, name in enumerate(names) if name.startswith("press "))
    return names[first_press - 3 : first_press + 1]


def test_xtest_click_aims_again_right_before_the_press(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    # The pointer is moved while the aim is being read back; the press still lands
    # where it was asked, because the motion is sent again right before it.
    acted = display.warp_after_query(ELSEWHERE, nth=2)
    xi.xtest_click(conn, XTEST, 300, 200, button=1, count=1)
    assert acted
    assert _clicks(display) == [(xw.BUTTON_PRESS, (300, 200)), (xw.BUTTON_RELEASE, (300, 200))]
    # No request of any kind goes between the motion sent again and the press.
    assert _up_to_the_first_press(_request_names(server)) == [
        "motion (300, 200)",
        "query",
        "motion (300, 200)",
        "press 1",
    ]


def test_xtest_drag_aims_again_right_before_the_press(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    acted = display.warp_after_query(ELSEWHERE, nth=2)
    xi.xtest_drag(conn, XTEST, [(10, 10), (30, 20)], button=1)
    assert acted
    assert _clicks(display) == [(xw.BUTTON_PRESS, (10, 10)), (xw.BUTTON_RELEASE, (30, 20))]
    assert _up_to_the_first_press(_request_names(server)) == [
        "motion (10, 10)",
        "query",
        "motion (10, 10)",
        "press 1",
    ]


class OnAnotherScreen(StubConn):
    """Reports the pointer on another X screen, at the asked numbers, once *after* inputs."""

    def __init__(self, *, after: int) -> None:
        super().__init__()
        self.after = after

    def query_pointer(self, window: int) -> xw.PointerReply:
        if len(self.inputs) >= self.after:
            # Another screen's root, and no child or window position on ours.
            return xw.PointerReply(False, ROOT + 1, 0, *self.pointer, 0, 0, self.mask)
        return super().query_pointer(window)


def test_a_click_aimed_at_a_point_on_another_screen_presses_nothing() -> None:
    stub = OnAnotherScreen(after=1)
    with pytest.raises(xi.InputRefused) as caught:
        xi.xtest_click(stub, XTEST, 300, 200, button=1, count=1)  # type: ignore[arg-type]
    assert str(caught.value) == xi.ERR_POINTER_NOT_THERE.format(
        at="(300, 200) on another X screen", x=300, y=200
    )
    assert [t for _k, t, _d in stub.inputs] == [xw.MOTION_NOTIFY]


# Chords.


def chord(conn: xw.X11Connection, spec: str) -> None:
    """Send *spec* as ``linux_driver.press_key`` does."""
    t = StepClock()
    xi.send_chord(
        conn,
        XTEST,
        xi.Keymap.load(conn),
        keymap.parse_spec(spec),
        glyph=keymap.shifted_glyph(spec),
        clock=t.clock,
        sleep=t.sleep,
    )


@pytest.mark.parametrize(
    ("spec", "presses"),
    [
        ("ctrl+shift+a", [37, 50, 38]),
        ("cmd+a", [37, 38]),
        ("A", [50, 38]),
        ("$", [50, 13]),
        ("win+alt+return", [64, 133, 36]),
        ("delete", [119]),
        ("escape", [9]),
    ],
)
def test_send_chord_presses_in_order_and_releases_newest_first(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection, spec: str, presses: list
) -> None:
    track_modifiers(server, display)
    chord(conn, spec)
    expected = [(xw.KEY_PRESS, c) for c in presses] + [
        (xw.KEY_RELEASE, c) for c in reversed(presses)
    ]
    assert key_events(display) == expected
    assert display.held_keys == set()
    assert display.modifiers == 0


@pytest.mark.parametrize("modifier", ["capslock", "fn"])
def test_send_chord_refuses_a_modifier_that_cannot_be_held(
    display: FakeDisplay, conn: xw.X11Connection, modifier: str
) -> None:
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, f"{modifier}+a")
    assert str(caught.value) == xi.UNHOLDABLE_MODIFIERS[modifier]
    assert display.fake_inputs == []


@pytest.mark.parametrize("spec", ["keypadclear", "f5", "ctrl+z"])
def test_send_chord_refuses_a_key_the_map_lacks(
    display: FakeDisplay, conn: xw.X11Connection, spec: str
) -> None:
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, spec)
    assert str(caught.value) == xi.ERR_UNMAPPED_KEY.format(key=keymap.parse_spec(spec).key)
    assert display.fake_inputs == []


def test_send_chord_refuses_a_modifier_the_map_lacks() -> None:
    no_super = US_MODMAP[:6] + ((), US_MODMAP[7])
    display = us_display(modmap=no_super)
    with FakeXServer(display=display) as own:
        conn = connect_fake(own)
        with pytest.raises(xi.InputRefused) as caught:
            chord(conn, "win+a")
        conn.close()
    assert str(caught.value) == "the key 'win' is not on this X server's keyboard map"
    assert display.fake_inputs == []


def test_send_chord_keypad_follows_num_lock(display: FakeDisplay, conn: xw.X11Connection) -> None:
    chord(conn, "keypad1")
    assert key_events(display)[0] == (xw.KEY_PRESS, 50)
    display.fake_inputs.clear()
    display.modifiers = xi.STATE_MOD2
    chord(conn, "keypad1")
    assert key_events(display) == [(xw.KEY_PRESS, 87), (xw.KEY_RELEASE, 87)]


def test_send_chord_reads_the_second_layout(display: FakeDisplay, conn: xw.X11Connection) -> None:
    display.modifiers = 1 << 13
    chord(conn, "return")
    assert key_events(display) == [(xw.KEY_PRESS, 36), (xw.KEY_RELEASE, 36)]
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, "a")
    assert str(caught.value) == xi.ERR_UNMAPPED_KEY.format(key="a")
    display.fake_inputs.clear()
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, "A")
    assert str(caught.value) == xi.ERR_UNMAPPED_GLYPH.format(key="A")
    assert display.fake_inputs == []


#: Keys of a ``us,ru`` map as ``xmodmap -pke`` prints them, and of a ``us,gr`` one:
#: the Greek layout types ';' on the q key.
US_RU_KEYS: dict[int, tuple[int, ...]] = {
    12: (0x33, 0x23, 0x33, 0x6B0),
    34: (0x5B, 0x7B, 0x6C8, 0x6E8),
    39: (0x73, 0x53, 0x6D9, 0x6F9),
    54: (0x63, 0x43, 0x6D3, 0x6F3),
}
US_GR_KEYS: dict[int, tuple[int, ...]] = {
    24: (0x71, 0x51, 0x3B, 0x3A),
    39: (0x73, 0x53, 0x7F2, 0x7D2),
}
#: ``us,de``: '[' is AltGr there and its US key types an u with diaeresis.
US_DE_KEYS: dict[int, tuple[int, ...]] = {34: (0x5B, 0x7B, 0xFC, 0xDC)}
#: ``us,tr``: '[' types a g with breve there, a Latin letter past Latin-1.
US_TR_KEYS: dict[int, tuple[int, ...]] = {34: (0x5B, 0x7B, 0x2BB, 0x2AB)}
#: ``us,in``: the s key types a Devanagari vowel sign, and a vowel with Shift.
US_IN_KEYS: dict[int, tuple[int, ...]] = {39: (0x73, 0x53, 0x01000947, 0x0100090F)}
#: ``us,vn`` and ``us,th``: a combining accent and a tone mark.
US_VN_KEYS: dict[int, tuple[int, ...]] = {14: (0x35, 0x25, 0x01000300, 0x25)}
US_TH_KEYS: dict[int, tuple[int, ...]] = {44: (0x6A, 0x4A, 0xDE8, 0xDEB)}
#: The Russian layout first, as in ``ru,us``.
RU_US_KEYS = {code: (*syms[2:], *syms[:2]) for code, syms in US_RU_KEYS.items()}
#: A map whose second layout has a named key, or no key, where the first has a letter.
ODD_KEYS: dict[int, tuple[int, ...]] = {
    39: (0x73, 0x53, 0xFFFF, 0xFFFF),
    54: (0x63, 0x43, 0, 0, 0x63),
    56: (0x62, 0x42, 0x01000061, 0x01000041),
}


def group_chord(keys: dict[int, tuple[int, ...]], group: int, spec: str) -> list[int]:
    """The keycodes *spec* presses with layout *group* of *keys* active."""
    display = us_display()
    for code, syms in keys.items():
        display.set_keysyms(code, *syms)
    display.modifiers = group << 13
    with FakeXServer(display=display) as own:
        conn = connect_fake(own)
        try:
            chord(conn, spec)
        finally:
            conn.close()
            pressed = [code for type_, code in key_events(display) if type_ == xw.KEY_PRESS]
    return pressed


@pytest.mark.parametrize(
    ("keys", "group", "spec", "presses"),
    [
        (US_RU_KEYS, 1, "ctrl+s", [37, 39]),
        (US_RU_KEYS, 1, "ctrl+c", [37, 54]),
        (US_RU_KEYS, 1, "alt+c", [64, 54]),
        (US_RU_KEYS, 1, "win+s", [133, 39]),
        (US_RU_KEYS, 1, "ctrl+shift+s", [37, 50, 39]),
        (US_RU_KEYS, 1, "ctrl+S", [37, 50, 39]),
        (US_RU_KEYS, 1, "ctrl+leftbracket", [37, 34]),
        (US_RU_KEYS, 0, "ctrl+s", [37, 39]),
        (RU_US_KEYS, 0, "ctrl+s", [37, 39]),
        (US_GR_KEYS, 1, "ctrl+s", [37, 39]),
        (US_IN_KEYS, 1, "ctrl+s", [37, 39]),
        (US_IN_KEYS, 1, "ctrl+shift+s", [37, 50, 39]),
    ],
)
def test_send_chord_takes_a_shortcut_key_from_the_other_layout(
    keys: dict[int, tuple[int, ...]], group: int, spec: str, presses: list[int]
) -> None:
    try:
        pressed = group_chord(keys, group, spec)
    except xi.InputRefused as exc:
        pytest.fail(f"{spec} was refused: {exc}")
    assert pressed == presses


@pytest.mark.parametrize(
    ("keys", "group", "spec"),
    [
        # Text follows the active layout.
        (US_RU_KEYS, 1, "s"),
        (US_RU_KEYS, 1, "shift+s"),
        (US_RU_KEYS, 1, "S"),
        (RU_US_KEYS, 0, "s"),
        # The active layout types a sign, a Latin letter or a named key there, so an
        # app could read another chord.
        (US_GR_KEYS, 1, "ctrl+q"),
        (US_DE_KEYS, 1, "ctrl+leftbracket"),
        (US_TR_KEYS, 1, "ctrl+leftbracket"),
        (US_RU_KEYS, 1, "ctrl+#"),
        (US_VN_KEYS, 1, "ctrl+5"),
        (US_TH_KEYS, 1, "ctrl+j"),
        (ODD_KEYS, 1, "ctrl+alt+s"),
        (ODD_KEYS, 1, "ctrl+c"),
        (ODD_KEYS, 1, "ctrl+b"),
        # Neither layout has the key.
        (US_RU_KEYS, 1, "ctrl+f5"),
    ],
)
def test_send_chord_refuses_a_key_the_active_layout_reads_otherwise(
    keys: dict[int, tuple[int, ...]], group: int, spec: str
) -> None:
    with pytest.raises(xi.InputRefused):
        group_chord(keys, group, spec)


def test_a_refused_shortcut_presses_nothing(display: FakeDisplay, conn: xw.X11Connection) -> None:
    for code, syms in US_GR_KEYS.items():
        display.set_keysyms(code, *syms)
    display.modifiers = 1 << 13
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, "ctrl+q")
    assert str(caught.value) == xi.ERR_UNMAPPED_KEY.format(key="q")
    assert display.fake_inputs == []


def test_send_chord_refuses_a_layout_past_the_second(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    display.modifiers = 2 << 13
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, "return")
    assert str(caught.value) == xi.ERR_LAYOUT_GROUP.format(group=3)
    assert display.fake_inputs == []


#: Keys of a UK (GB) layout where it differs from a US one, as ``xmodmap -pke``
#: prints them: Shift+2 is '"', '@' is Shift on the apostrophe key, Shift+3 is
#: the pound sign and '#' has a key of its own.
GB_KEYS: dict[int, tuple[int, ...]] = {
    11: (0x32, 0x22),
    12: (0x33, 0xA3),
    48: (0x27, 0x40),
    51: (0x23, 0x7E),
}
#: The same four keys on a US layout.
US_GLYPH_KEYS: dict[int, tuple[int, ...]] = {
    11: (0x32, 0x40),
    12: (0x33, 0x23),
    48: (0x27, 0x22),
    51: (0x5C, 0x7C),
}
#: A German layout: '@' is AltGr+q, the third level of the q key, Shift+2 is '"'
#: and '/' is Shift+7.
DE_KEYS: dict[int, tuple[int, ...]] = {
    11: (0x32, 0x22, 0x32, 0x22, 0xB2),
    16: (0x37, 0x2F, 0x37, 0x2F, 0x7B),
    24: (0x71, 0x51, 0x71, 0x51, 0x40),
}
#: A Turkish Q layout: the i key shifts to a dotted capital (Iabovedot), and 'I'
#: is Shift on the dotless i key (idotless).
TR_KEYS: dict[int, tuple[int, ...]] = {
    31: (0x2B9, 0x49),
    48: (0x69, 0x2A9),
}


def layout_chord(keys: dict[int, tuple[int, ...]], spec: str) -> list[tuple[int, int]]:
    """Send *spec* on the US display with *keys* replaced. Returns the key events."""
    display = us_display()
    for code, syms in keys.items():
        display.set_keysyms(code, *syms)
    with FakeXServer(display=display) as own:
        track_modifiers(own, display)
        conn = connect_fake(own)
        try:
            chord(conn, spec)
        finally:
            conn.close()
    assert display.modifiers == 0
    return key_events(display)


@pytest.mark.parametrize(
    ("keys", "spec", "presses"),
    [
        (GB_KEYS, "@", [50, 48]),
        (GB_KEYS, "#", [51]),
        (GB_KEYS, "ctrl+@", [37, 50, 48]),
        (GB_KEYS, "shift+@", [50, 48]),
        (GB_KEYS, '"', [50, 11]),
        (GB_KEYS, "~", [50, 51]),
        (GB_KEYS, "ctrl+#", [37, 51]),
        # A written shift+2 names the 2 key, so it stays Shift+2 on any layout.
        (GB_KEYS, "shift+2", [50, 11]),
        (US_GLYPH_KEYS, "@", [50, 11]),
        (US_GLYPH_KEYS, "#", [50, 12]),
        (US_GLYPH_KEYS, '"', [50, 48]),
        (DE_KEYS, '"', [50, 11]),
        (DE_KEYS, "slash", [50, 16]),
        (TR_KEYS, "I", [50, 31]),
        (TR_KEYS, "ctrl+I", [37, 50, 31]),
        (TR_KEYS, "i", [48]),
        # A written shift+i names the i key, which shifts to a dotted capital here.
        (TR_KEYS, "shift+i", [50, 48]),
    ],
)
def test_send_chord_presses_a_shifted_glyph_as_the_live_layout_types_it(
    keys: dict[int, tuple[int, ...]], spec: str, presses: list[int]
) -> None:
    expected = [(xw.KEY_PRESS, c) for c in presses] + [
        (xw.KEY_RELEASE, c) for c in reversed(presses)
    ]
    assert layout_chord(keys, spec) == expected


@pytest.mark.parametrize("spec", ["@", "ctrl+@", "shift+@"])
def test_send_chord_refuses_a_glyph_only_altgr_reaches(spec: str) -> None:
    display = us_display()
    for code, syms in DE_KEYS.items():
        display.set_keysyms(code, *syms)
    with FakeXServer(display=display) as own:
        conn = connect_fake(own)
        with pytest.raises(xi.InputRefused) as caught:
            chord(conn, spec)
        conn.close()
    assert str(caught.value) == xi.ERR_UNMAPPED_GLYPH.format(key="@")
    assert display.fake_inputs == []


def test_send_chord_reports_a_modifier_still_held(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    track_modifiers(server, display, lose=frozenset({(xw.KEY_RELEASE, 37)}))
    with pytest.raises(xi.InputRefused) as caught:
        chord(conn, "ctrl+a")
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(held="Ctrl", gesture="key press")


def test_send_chord_names_every_key_it_could_not_release() -> None:
    stub = StubConn(fail_at=2, lost=True)
    with pytest.raises(xi.InputRefused) as caught:
        xi.send_chord(stub, XTEST, us_keymap(), keymap.parse_spec("ctrl+shift+a"))  # type: ignore[arg-type]
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(
        held="Shift and Ctrl", gesture="key press"
    )
    assert isinstance(caught.value.__cause__, xw.X11ConnectionLost)
    assert stub.inputs == [("xtest", xw.KEY_PRESS, 37), ("xtest", xw.KEY_PRESS, 50)]


def test_send_chord_releases_and_keeps_the_error_when_the_connection_survives() -> None:
    stub = StubConn(fail_at=2, exc=RuntimeError("stop"))
    with pytest.raises(RuntimeError):
        xi.send_chord(stub, XTEST, us_keymap(), keymap.parse_spec("ctrl+shift+a"))  # type: ignore[arg-type]
    assert stub.inputs == [
        ("xtest", xw.KEY_PRESS, 37),
        ("xtest", xw.KEY_PRESS, 50),
        ("xtest", xw.KEY_RELEASE, 50),
        ("xtest", xw.KEY_RELEASE, 37),
    ]


# Typing.


def type_text(conn: xw.X11Connection, text: str) -> int:
    t = StepClock()
    return xi.type_chars(conn, XTEST, xi.Keymap.load(conn), text, clock=t.clock, sleep=t.sleep)


def test_type_chars_holds_shift_only_for_the_character_that_needs_it(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    track_modifiers(server, display)
    assert type_text(conn, "aB$ ") == 4
    p, r = xw.KEY_PRESS, xw.KEY_RELEASE
    assert key_events(display) == [
        (p, 38), (r, 38),
        (p, 50), (p, 56), (r, 56), (r, 50),
        (p, 50), (p, 13), (r, 13), (r, 50),
        (p, 65), (r, 65),
    ]  # fmt: skip
    assert display.held_keys == set()
    assert display.modifiers == 0


def test_type_chars_types_letters_the_active_layout_lists_by_legacy_keysym(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    track_modifiers(server, display)
    display.set_keysyms(12, 0x1B9, 0x33)  # A Czech number-row key: scaron, 3.
    display.modifiers = 1 << 13
    assert type_text(conn, "\u0444\u0424\u0161") == 3
    p, r = xw.KEY_PRESS, xw.KEY_RELEASE
    assert key_events(display) == [
        (p, 38), (r, 38),
        (p, 50), (p, 38), (r, 38), (r, 50),
        (p, 12), (r, 12),
    ]  # fmt: skip


def test_type_chars_sends_return_and_tab_for_line_feed_and_tab(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    assert type_text(conn, "\n\t") == 2
    assert [d for t, d in key_events(display) if t == xw.KEY_PRESS] == [36, 23]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("ab\u20ac", xi.ERR_UNMAPPED_CHAR.format(char="\u20ac")),
        ("abz", xi.ERR_UNMAPPED_CHAR.format(char="z")),
        ("a\rb", xi.ERR_CONTROL_CHAR),
        ("a\x1b", xi.ERR_CONTROL_CHAR),
    ],
)
def test_type_chars_refuses_the_whole_text_before_sending(
    display: FakeDisplay, conn: xw.X11Connection, text: str, message: str
) -> None:
    with pytest.raises(xi.InputRefused) as caught:
        type_text(conn, text)
    assert str(caught.value) == message
    assert display.fake_inputs == []


def test_type_chars_round_trips_during_a_long_text(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    assert type_text(conn, "a" * 70) == 70
    assert server.opcodes().count(xw.OP_GET_INPUT_FOCUS) == 2
    assert len(key_events(display)) == 140


def test_type_chars_reports_shift_still_held(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    track_modifiers(server, display, lose=frozenset({(xw.KEY_RELEASE, 50)}))
    with pytest.raises(xi.InputRefused) as caught:
        type_text(conn, "A")
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(held="Shift", gesture="typing")


def test_type_chars_names_shift_when_the_connection_breaks_under_it() -> None:
    stub = StubConn(fail_at=1, lost=True)
    with pytest.raises(xi.InputRefused) as caught:
        xi.type_chars(stub, XTEST, us_keymap(), "A")  # type: ignore[arg-type]
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(held="Shift", gesture="typing")
    assert stub.inputs == [("xtest", xw.KEY_PRESS, 50)]


def test_type_chars_releases_shift_and_keeps_the_error() -> None:
    # Input 3 is the press of "b" with Shift already down.
    stub = StubConn(fail_at=3, exc=RuntimeError("stop"))
    with pytest.raises(RuntimeError):
        xi.type_chars(stub, XTEST, us_keymap(), "aB")  # type: ignore[arg-type]
    assert stub.inputs == [
        ("xtest", xw.KEY_PRESS, 38),
        ("xtest", xw.KEY_RELEASE, 38),
        ("xtest", xw.KEY_PRESS, 50),
        ("xtest", xw.KEY_RELEASE, 50),
    ]


def test_type_chars_refuses_a_layout_past_the_second(
    display: FakeDisplay, conn: xw.X11Connection
) -> None:
    display.modifiers = 3 << 13
    with pytest.raises(xi.InputRefused) as caught:
        type_text(conn, "a")
    assert str(caught.value) == xi.ERR_LAYOUT_GROUP.format(group=4)
    assert display.fake_inputs == []
