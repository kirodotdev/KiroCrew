"""Pointer and keyboard input for the native Linux driver, over one X connection.

Three routes, and which one a verb takes is the driver's decision, not this
module's:

* **Posted pointer events.** A click or drag is sent with SendEvent as core
  MotionNotify, ButtonPress and ButtonRelease events to the deepest window of the
  target app under the point (``x11_windows.post_target``). An event mask of 0
  delivers them to the client that created that window and to no one else, and
  the real pointer never moves. The server marks them synthetic and some toolkits
  ignore synthetic pointer events, so the driver reports them as unconfirmed.
* **XTest pointer.** FakeInput moves the operator's real pointer and clicks
  whatever is under it. Only the ``global`` click method reaches it.
* **XTest keyboard.** FakeInput key events go to whatever window holds keyboard
  focus, so :func:`focus_window` gives the target window focus and reads it back
  before any key is sent.

Keys are looked up in the server's own keyboard map (GetKeyboardMapping) and
modifier map (GetModifierMapping), in the keyboard group QueryPointer reports as
active. A shifted glyph such as ``@`` or ``I`` is looked up as itself, never as
the US key ``keymap`` folds it onto. A map may list a letter by a legacy keysym
(Cyrillic_ef) or by its Unicode one, and either is found. The map is never
changed: a character no key produces is refused before anything is sent, because
borrowing a spare keycode rewrites every client's keyboard map while the call runs.

Every key and button pressed here is released in the same call, newest first.
Buttons and modifiers are then read back from the server's pointer state, and a
release that could not be sent or did not take fails the call with a text that
names what may still be held (D9 rule 1 in the design record).
"""

from __future__ import annotations

import contextlib
import struct
import time
import unicodedata
from typing import Callable, Iterator, Sequence

from kiro_crew.computer_use import keymap
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import (
    MAX_CLICK_COUNT,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    NEXT_CLICK_SETTLE_SECS,
    ComputerUseError,
)
from kiro_crew.computer_use.x11_windows import (
    MAX_POST_HOPS,
    X11Window,
    client_base,
    has_foreign_child,
    post_target,
)
from kiro_crew.computer_use.x11_wire import X11Connection, X11Error

#: Model button names to X button numbers.
BUTTONS: dict[str, int] = {MOUSE_BUTTON_LEFT: 1, MOUSE_BUTTON_MIDDLE: 2, MOUSE_BUTTON_RIGHT: 3}
#: The state bit a held button sets, as QueryPointer and event ``state`` carry it.
BUTTON_MASKS: dict[int, int] = {1: 0x100, 2: 0x200, 3: 0x400}
_BUTTON_LABELS = {1: "left", 2: "middle", 3: "right"}

# Core modifier state bits (SETofKEYMASK).
STATE_SHIFT = 1
STATE_LOCK = 2
STATE_CONTROL = 4
STATE_MOD1 = 8
STATE_MOD2 = 16
STATE_MOD3 = 32
STATE_MOD4 = 64
STATE_MOD5 = 128

#: Modifiers that change what a key press produces or turn it into a shortcut
#: while someone holds them: Shift, Control, Alt (Mod1), Super (Mod4) and AltGr
#: (Mod5, ISO_Level3_Shift on default XKB maps). Lock is reported apart, because
#: Caps Lock stays on without being held. Mod2 is Num Lock, which only changes the
#: keypad and is handled by the lookup.
HELD_MODIFIER_MASK = STATE_SHIFT | STATE_CONTROL | STATE_MOD1 | STATE_MOD4 | STATE_MOD5
_HELD_NAMES: tuple[tuple[int, str], ...] = (
    (STATE_SHIFT, "Shift"),
    (STATE_CONTROL, "Ctrl"),
    (STATE_MOD1, "Alt"),
    (STATE_MOD4, "Super"),
    (STATE_MOD5, "AltGr"),
)
#: XKB puts the active keyboard group in bits 13 and 14 of the core state.
_GROUP_SHIFT = 13
_GROUP_BITS = 0x3

_KEYSYM_NUM_LOCK = 0xFF7F
#: IsKeypadKey in libX11: the KP_* keysyms Num Lock picks between.
_KEYPAD_FIRST, _KEYPAD_LAST = 0xFF80, 0xFFBD
_UNICODE_KEYSYM = 0x01000000

#: Canonical ``keymap`` key names to X keysyms (X11 keysymdef.h, XF86keysym.h).
KEYSYMS: dict[str, int] = {
    **{chr(c): c for c in range(ord("a"), ord("z") + 1)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    " ": 0x20,
    "space": 0x20,
    "spacebar": 0x20,
    "return": 0xFF0D,
    "tab": 0xFF09,
    "backspace": 0xFF08,
    "delete": 0xFFFF,
    "forwarddelete": 0xFFFF,
    "escape": 0xFF1B,
    "insert": 0xFF63,
    "help": 0xFF6A,
    "home": 0xFF50,
    "arrowleft": 0xFF51,
    "arrowup": 0xFF52,
    "arrowright": 0xFF53,
    "arrowdown": 0xFF54,
    "pageup": 0xFF55,
    "pagedown": 0xFF56,
    "end": 0xFF57,
    **{f"f{n}": 0xFFBD + n for n in range(1, 21)},
    **{f"keypad{n}": 0xFFB0 + n for n in range(10)},
    "keypadmultiply": 0xFFAA,
    "keypadplus": 0xFFAB,
    "keypadminus": 0xFFAD,
    "keypaddecimal": 0xFFAE,
    "keypaddivide": 0xFFAF,
    "keypadenter": 0xFF8D,
    "keypadequals": 0xFFBD,
    "keypadclear": 0xFF0B,
    "minus": 0x2D,
    "equals": 0x3D,
    "leftbracket": 0x5B,
    "rightbracket": 0x5D,
    "backslash": 0x5C,
    "semicolon": 0x3B,
    "apostrophe": 0x27,
    "comma": 0x2C,
    "period": 0x2E,
    "slash": 0x2F,
    "backtick": 0x60,
    "mute": 0x1008FF12,
    "volumedown": 0x1008FF11,
    "volumeup": 0x1008FF13,
}

#: The keysym each holdable canonical modifier is pressed as.
MODIFIER_KEYSYMS: dict[str, int] = {"shift": 0xFFE1, "ctrl": 0xFFE3, "alt": 0xFFE9, "win": 0xFFEB}
#: Keysyms that count as each modifier when looking for its key in the modifier
#: map, preferred first. Some maps carry Alt only as Meta.
_MODIFIER_CHOICES: dict[str, tuple[int, ...]] = {
    "shift": (0xFFE1, 0xFFE2),
    "ctrl": (0xFFE3, 0xFFE4),
    "alt": (0xFFE9, 0xFFEA, 0xFFE7, 0xFFE8),
    "win": (0xFFEB, 0xFFEC),
}
#: Press order of a chord. Releases run in the reverse order.
MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")
_MODIFIER_LABELS = {"shift": "Shift", "ctrl": "Ctrl", "alt": "Alt", "win": "Super"}

#: Modifiers that make a key press a shortcut, which types no text.
_SHORTCUT_MODIFIERS = frozenset({"ctrl", "alt", "win"})

UNHOLDABLE_MODIFIERS: dict[str, str] = {
    "capslock": (
        "'capslock' cannot be used as a modifier on Linux: pressing Caps Lock toggles a "
        "lock that stays on after this call and changes everything the operator types "
        "next. Send 'shift+<key>' for one capital, or type the character with "
        "computer_type_text"
    ),
    "fn": (
        "'fn' cannot be sent on Linux: the Fn key is handled inside the keyboard and "
        "never reaches the X server. Name the key it produces instead, such as 'volumeup'"
    ),
}

#: Characters never typed as keystrokes: C0 controls other than Tab and line feed
#: (so carriage return too), DEL, the U+FFFC object placeholder and the
#: private-use block icon fonts draw with.
CONTROL_CHARS: frozenset[int] = frozenset(
    (*range(0x00, 0x09), *range(0x0B, 0x20), 0x7F, 0xFFFC, *range(0xE000, 0xF900))
)

#: Round trip after this many typed characters, so an X error stops the typing
#: early instead of after the whole text.
_SYNC_EVERY_CHARS = 32
_INT16 = (-(1 << 15), (1 << 15) - 1)
#: How long a release may take to show in the server's state. A window manager
#: that grabs a button or key synchronously (click to focus, a shortcut) freezes
#: the device until it replays the press, so the release queued behind it lands
#: only then; on Openbox that takes one round of the window manager's loop.
RELEASE_SETTLE_SECS = 0.25
_RELEASE_POLL_SECS = 0.01
#: How often a grab is asked for when the window that it was meant for is gone each time.
PROBE_TRIES = 3

ERR_UNMAPPED_KEY = "the key '{key}' is not on this X server's keyboard map"
ERR_UNMAPPED_GLYPH = (
    "no key of the active keyboard layout types '{key}' with or without Shift (it may "
    "need AltGr, which Kiro Crew does not press), so no keystrokes were sent"
)
ERR_UNMAPPED_CHAR = (
    "the character {char!r} is not on this X server's keyboard map, so it cannot be "
    "typed without changing the map, which Kiro Crew does not do. Use computer_set_value"
)
ERR_CONTROL_CHAR = (
    "the text contains a control character that cannot be typed. Remove it, or use "
    "computer_set_value"
)
ERR_WINDOW_FOCUS = (
    "keyboard focus did not stay on {app}'s window after the X server was asked to move "
    "it there (another program, such as the window manager, took it), so no keystrokes "
    "were sent"
)
ERR_WINDOW_NOT_SHOWN = (
    "{app}'s window is minimized or not on screen, so it cannot take keyboard focus and "
    "no keystrokes were sent. Restore the window, then try again"
)
ERR_EMBEDDED_WINDOW = (
    "{app}'s window holds a window of another program embedded in it, and keystrokes "
    "would go to that program whenever the pointer rests on it, so none were sent. Use "
    "computer_set_value, which sends no keystrokes"
)
ERR_KEYBOARD_GRABBED = (
    "a program holds the keyboard right now (a password prompt, a screen locker or an "
    "open menu, which may be {app}'s own), so keystrokes could go to it instead of the "
    "element, and none were sent. Pick a menu item by its element_index, or try again "
    "once the keyboard is let go"
)
ERR_POINTER_GRABBED = (
    "a program holds the pointer right now (an open menu, which may be {app}'s own, a "
    "drag or a password prompt), so a click could go to it instead of {app} and was not "
    "sent. Use an element_index or click_method 'app_post', or try again once the pointer "
    "is let go"
)
ERR_GRAB_UNKNOWN = (
    "the X server could not say whether another program holds the {device}, so no input "
    "was sent to {app}"
)
ERR_LAYOUT_GROUP = (
    "the keyboard is switched to its layout number {group} right now, and Kiro Crew "
    "reads only the first two layouts of an X keyboard map, so no keystrokes were sent. "
    "Switch the keyboard back to its first layout, or use computer_set_value"
)
ERR_NO_XTEST = "the X server has no XTEST extension, so {what} is not available"
ERR_OLD_XTEST = (
    "the X server has XTEST {major}.{minor}, and Kiro Crew needs version 2, so {what} "
    "is not available"
)
ERR_NOT_RELEASED = (
    "Kiro Crew could not verify the release of {held}, so {held} may still be held "
    "down on this X server, and the {gesture} may have landed. Press and release "
    "{held} once, then check the result with computer_get_state"
)
ERR_POST_NOT_RELEASED = (
    "the X connection broke after a {button}-button press was posted to the window and "
    "before its release, so the window may treat the button as still held down and the "
    "{gesture} may have landed. Post one more click to the window, then check the "
    "result with computer_get_state"
)


ERR_POINTER_NOT_THERE = (
    "the X server put the real pointer at {at}, not at ({x}, {y}), so nothing was "
    "pressed. The point is one the pointer cannot reach, such as a gap between "
    "monitors, or the pointer was moved at the same time. Aim inside the visible part "
    "of the window"
)
#: Where :data:`ERR_POINTER_NOT_THERE` says the pointer was when the read found it
#: on a screen other than the one aimed at.
_ON_ANOTHER_SCREEN = "{at} on another X screen"


class InputRefused(ComputerUseError):
    """Input this module will not send, or could not finish cleanly. ``str`` is final."""


# Keyboard and modifier maps.


def _case_pair(keysym: int) -> tuple[int, int]:
    """The (lowercase, uppercase) keysyms an alphabetic *keysym* stands for.

    The core protocol's rule for a key whose second keysym is NoSymbol. A keysym
    with no case pair stands for itself on both levels.
    """
    if 0x20 <= keysym <= 0xFF:
        char = chr(keysym)
    elif keysym & 0xFF000000 == _UNICODE_KEYSYM:
        char = chr(keysym & 0x00FFFFFF) if keysym & 0x00FFFFFF <= 0x10FFFF else ""
    else:
        return keysym, keysym
    lower, upper = char.lower(), char.upper()
    if len(lower) != 1 or len(upper) != 1 or lower == upper:
        return keysym, keysym
    return _char_to_keysym(lower), _char_to_keysym(upper)


def _char_to_keysym(char: str) -> int:
    code = ord(char)
    return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else _UNICODE_KEYSYM | code


#: Legacy keysym sets whose low byte is the character's byte in an 8-bit charset
#: (keysymdef.h): (first keysym, codec).
_LEGACY_CHARSETS: tuple[tuple[int, str], ...] = (
    (0x01A1, "iso8859_2"),
    (0x02A1, "iso8859_3"),
    (0x03A1, "iso8859_4"),
    (0x05AC, "iso8859_6"),
    (0x06C0, "koi8_r"),
    (0x07C1, "iso8859_7"),
    (0x0CDF, "iso8859_8"),
    (0x0DA1, "tis_620"),
    (0x13BC, "iso8859_15"),
)
#: Legacy keysyms that follow no charset: (first keysym, characters of it and the
#: keysyms after it). A space is a keysym with no character.
_LEGACY_RUNS: tuple[tuple[int, str], ...] = (
    # Kana, whose keysyms are the JIS X 0201 bytes of the full-width characters.
    (0x04A1, unicodedata.normalize("NFKC", bytes(range(0xA1, 0xDE)).decode("shift_jis"))),
    (0x04DE, "\u309b\u309c"),
    # Serbian, Macedonian, Ukrainian and Belarusian letters, small then capital.
    (0x06A1, "\u0452\u0453\u0451\u0454\u0455\u0456\u0457\u0458"),
    (0x06A9, "\u0459\u045a\u045b\u045c\u0491\u045e\u045f\u2116"),
    (0x06B1, "\u0402\u0403\u0401\u0404\u0405\u0406\u0407\u0408"),
    (0x06B9, "\u0409\u040a\u040b\u040c\u0490\u040e\u040f"),
    # Accented Greek, and the sigmas, which sit apart from their ISO 8859-7 bytes.
    (0x07A1, "\u0386\u0388\u0389\u038a\u03aa \u038c\u038e\u03ab \u038f  \u0385\u2015"),
    (0x07B1, "\u03ac\u03ad\u03ae\u03af\u03ca\u0390\u03cc\u03cd\u03cb\u03b0\u03ce"),
    (0x07D2, "\u03a3"),
    (0x07F2, "\u03c3\u03c2"),
    # The technical set: bracket pieces, mathematical signs and arrows.
    (0x08A1, "\u23b7\u250c\u2500\u2320\u2321\u2502\u23a1\u23a3"),
    (0x08A9, "\u23a4\u23a6\u239b\u239d\u239e\u23a0\u23a8\u23ac"),
    (0x08BC, "\u2264\u2260\u2265\u222b\u2234\u221d\u221e  \u2207  \u223c\u2243"),
    (0x08CD, "\u21d4\u21d2\u2261      \u221a   \u2282\u2283\u2229\u222a\u2227\u2228"),
    (0x08EF, "\u2202      \u0192    \u2190\u2191\u2192\u2193"),
    # The publishing set: spaces, dashes, fractions, quotation marks, bullets, shapes.
    (0x0AA1, "\u2003\u2002\u2004\u2005\u2007\u2008\u2009\u200a\u2014\u2013 \u2423 \u2026\u2025"),
    (0x0AB0, "\u2153\u2154\u2155\u2156\u2157\u2158\u2159\u215a\u2105  \u2012"),
    (0x0AC3, "\u215b\u215c\u215d\u215e  \u2122\u2613 \u25c1\u25b7\u25cb\u25af"),
    (0x0AD0, "\u2018\u2019\u201c\u201d\u211e\u2030\u2032\u2033 \u271d"),
    (0x0ADB, "\u25ac\u25c0\u25b6\u25cf\u25ae\u25e6\u25ab\u25ad\u25b3\u25bd\u2606\u2022"),
    (0x0AE7, "\u25aa\u25b2\u25bc\u261c\u261e\u2663\u2666\u2665 \u2720\u2020\u2021"),
    (0x0AF3, "\u2713\u2717\u266f\u266d\u2642\u2640\u260e\u2315\u2117\u2038\u201a\u201e"),
    # Currency signs.
    (0x20A0, "".join(map(chr, range(0x20A0, 0x20AD)))),
)


def _legacy_keysyms() -> dict[int, int]:
    """Each legacy keysym to the keysym :func:`_char_to_keysym` gives its character.

    A character has one legacy keysym, in the first set that holds it, and none
    when it is in Latin-1.
    """
    charsets = (
        (first, bytes(range(first & 0xFF, 0x100)).decode(codec, errors="replace"))
        for first, codec in _LEGACY_CHARSETS
    )
    table: dict[int, int] = {}
    seen = {"\ufffd"}
    for first, chars in (*_LEGACY_RUNS, *charsets):
        for keysym, char in enumerate(chars, start=first):
            if ord(char) > 0xFF and char not in seen:
                seen.add(char)
                table[keysym] = _char_to_keysym(char)
    return table


_LEGACY_KEYSYMS = _legacy_keysyms()


def _canonical(keysym: int) -> int:
    """*keysym*, or the Unicode keysym of the same character when it is a legacy one."""
    return _LEGACY_KEYSYMS.get(keysym, keysym)


def _is_non_latin_letter(keysym: int) -> bool:
    """Whether canonical *keysym* is a letter, or a vowel sign, of a non-Latin script.

    Of the combining marks only one that Unicode names a vowel sign: a tone mark or an
    accent is no letter.
    """
    code = keysym - _UNICODE_KEYSYM
    if not 0xFF < code <= 0x10FFFF:
        return False
    char = chr(code)
    kind, name = unicodedata.category(char)[0], unicodedata.name(char, "LATIN")
    return (kind == "L" and "LATIN" not in name) or (kind == "M" and "VOWEL SIGN" in name)


def _is_keypad(keysym: int) -> bool:
    return _KEYPAD_FIRST <= keysym <= _KEYPAD_LAST


class Keymap:
    """The server's keyboard and modifier maps, read once per dispatch."""

    def __init__(
        self,
        *,
        min_keycode: int,
        max_keycode: int,
        per_keycode: int,
        keysyms: tuple[int, ...],
        modifiers: tuple[tuple[int, ...], ...] = ((),) * 8,
    ) -> None:
        if len(keysyms) != per_keycode * (max_keycode - min_keycode + 1):
            raise ValueError("the keysym table does not match the keycode range")
        if len(modifiers) != 8:
            raise ValueError("an X modifier map has eight rows")
        self.min_keycode = min_keycode
        self.max_keycode = max_keycode
        self.per_keycode = per_keycode
        self.keysyms = keysyms
        #: Keycodes of Shift, Lock, Control and Mod1 to Mod5, zeros dropped.
        self.modifiers = modifiers
        self._index: dict[tuple[int, bool], dict[int, tuple[int, bool]]] = {}

    @classmethod
    def load(cls, conn: X11Connection) -> Keymap:
        setup = conn.setup
        count = setup.max_keycode - setup.min_keycode + 1
        mapping = conn.get_keyboard_mapping(setup.min_keycode, count)
        mods = conn.get_modifier_mapping()
        per = mods.keycodes_per_modifier
        rows = tuple(
            tuple(code for code in mods.keycodes[row * per : (row + 1) * per] if code)
            for row in range(8)
        )
        return cls(
            min_keycode=setup.min_keycode,
            max_keycode=setup.max_keycode,
            per_keycode=mapping.keysyms_per_keycode,
            keysyms=mapping.keysyms,
            modifiers=rows,
        )

    def _row(self, keycode: int) -> tuple[int, ...]:
        start = (keycode - self.min_keycode) * self.per_keycode
        return self.keysyms[start : start + self.per_keycode]

    def _levels(self, keycode: int, group: int) -> tuple[int, int]:
        """The (unshifted, shifted) keysyms of *keycode* in *group* (0 or 1).

        A legacy keysym is given as its Unicode one (:func:`_canonical`). A key
        whose list holds at most two keysyms reads the same in both groups, as the
        core protocol says.
        """
        row = self._row(keycode)
        used = len(row)
        while used and not row[used - 1]:
            used -= 1
        base = 2 * group if used > 2 else 0
        first = _canonical(row[base]) if base < len(row) else 0
        second = _canonical(row[base + 1]) if base + 1 < len(row) else 0
        if not second:
            return _case_pair(first)
        return first, second

    def _lookup_index(self, group: int, numlock: bool) -> dict[int, tuple[int, bool]]:
        key = (group, numlock)
        index = self._index.get(key)
        if index is not None:
            return index
        index = {}
        levels = [
            (code, self._levels(code, group))
            for code in range(self.min_keycode, self.max_keycode + 1)
        ]
        # Every unshifted keysym first, as libX11 XKeysymToKeycode searches,
        # so a key that needs no Shift wins over one that does.
        for want_shift in (False, True):
            for code, (first, second) in levels:
                if numlock and _is_keypad(second):
                    # Num Lock on swaps the keypad's levels: no Shift gives the
                    # second keysym, Shift gives the first.
                    produced = first if want_shift else second
                else:
                    produced = second if want_shift else first
                if produced and produced not in index:
                    index[produced] = (code, want_shift)
        self._index[key] = index
        return index

    def lookup(
        self, keysym: int, *, group: int = 0, numlock: bool = False
    ) -> tuple[int, bool] | None:
        """``(keycode, needs_shift)`` for a key that produces *keysym*, or None.

        Only levels 1 and 2 of the active group are read: a keysym reached only
        through AltGr or another layout is not found.
        """
        if group not in (0, 1) or not keysym:
            return None
        return self._lookup_index(group, numlock).get(_canonical(keysym))

    def shortcut_lookup(
        self, keysym: int, *, group: int, numlock: bool, shift: bool
    ) -> tuple[int, bool] | None:
        """:meth:`lookup` for a chord, in the other layout when *group* lacks *keysym*.

        An app matches a shortcut against each layout of the pressed key, so Ctrl and
        the ``s`` key saves while a Cyrillic layout is active. The other layout's key
        is taken only when, with *shift* as the chord holds it, the active one types a
        non-Latin letter there: a key that types a Latin letter, a digit or a sign, or
        is a named key, could be read as another chord than the one asked for.
        """
        found = self.lookup(keysym, group=group, numlock=numlock)
        if found is not None:
            return found
        found = self.lookup(keysym, group=1 - group, numlock=numlock)
        if found is None:
            return None
        keycode, needs_shift = found
        typed = self._levels(keycode, group)[needs_shift or shift]
        return found if _is_non_latin_letter(typed) else None

    def modifier_bit(self, keycode: int) -> int:
        """The state bit pressing *keycode* sets, or 0 when it is no modifier."""
        for row, codes in enumerate(self.modifiers):
            if keycode in codes:
                return 1 << row
        return 0

    def modifier_key(self, name: str) -> tuple[int, int] | None:
        """``(keycode, state bit)`` of a key that holds canonical modifier *name*.

        Read from the modifier map, so the key found really sets a modifier; a
        Super key the map leaves out would reach the app as a plain key press.
        """
        for keysym in _MODIFIER_CHOICES.get(name, ()):
            for row, codes in enumerate(self.modifiers):
                for code in codes:
                    if self.min_keycode <= code <= self.max_keycode and keysym in self._row(code):
                        return code, 1 << row
        return None

    @property
    def numlock_mask(self) -> int:
        for row, codes in enumerate(self.modifiers):
            for code in codes:
                if self.min_keycode <= code <= self.max_keycode:
                    if _KEYSYM_NUM_LOCK in self._row(code):
                        return 1 << row
        return 0


def char_keysym(ch: str) -> int | None:
    """The keysym that types *ch*, or None for a character never typed."""
    if len(ch) != 1:
        raise ValueError("char_keysym takes one character")
    code = ord(ch)
    if ch == "\n":
        return 0xFF0D
    if ch == "\t":
        return 0xFF09
    if code in CONTROL_CHARS:
        return None
    return _char_to_keysym(ch)


# Server checks.


def require_xtest(conn: X11Connection, *, what: str) -> int:
    """The XTEST major opcode, or :class:`InputRefused` naming *what* is lost."""
    info = conn.query_extension(xw.EXT_XTEST)
    if not info.present:
        raise InputRefused(ERR_NO_XTEST.format(what=what))
    major, minor = conn.xtest_get_version(info.major_opcode)
    if major != xw.XTEST_VERSION[0]:
        raise InputRefused(ERR_OLD_XTEST.format(major=major, minor=minor, what=what))
    return info.major_opcode


def _state(conn: X11Connection) -> int:
    """The core state: held buttons, effective modifiers, and the keyboard group.

    It is also a round trip, so it raises any pending error of an earlier request.
    """
    return conn.query_pointer(conn.root).mask


def held_modifiers(conn: X11Connection) -> int:
    """The held modifier bits that would combine with a synthetic key, plus Lock."""
    return _state(conn) & (HELD_MODIFIER_MASK | STATE_LOCK)


def held_names(mask: int) -> tuple[str, ...]:
    """Names of the :data:`HELD_MODIFIER_MASK` bits set in *mask*, for a refusal."""
    return tuple(name for bit, name in _HELD_NAMES if mask & bit)


def _within(conn: X11Connection, window: int, ancestor: int, *, max_hops: int = 16) -> bool:
    """Whether *window* is *ancestor* or one of its descendants."""
    current = window
    for _ in range(max_hops + 1):
        if current == ancestor:
            return True
        if current in (0, 1, conn.root):
            return False
        current = conn.query_tree(current).parent
    return False


def _quiet_window(conn: X11Connection, *, keyboard: bool) -> int:
    """The window to take a grab on so that the app does not hear it.

    A grab takes the focus or the pointer to its window until it is let go. A page in
    Firefox acts on both: it selects the text of a field that it selects on focus, which
    the next key then replaces, and it closes a menu that is open under the pointer.

    The pointer goes nowhere when the grab is on the window it is in. A window keeps the
    focus while it is in a window inside it, and GTK, which Firefox uses, has one in each
    of its windows. A window with none hears the focus go and come back.
    """
    if not keyboard:
        window = conn.root
        for _ in range(MAX_POST_HOPS):
            child = conn.query_pointer(window).child
            if not child:
                break
            window = child
        return window
    focus = conn.get_input_focus().focus
    if focus in (0, 1, conn.root):
        return conn.root
    for child in conn.query_tree(focus).children:
        if conn.get_window_attributes(child).map_state == xw.MAP_VIEWABLE:
            return child
    return focus


def _probe_grab(conn: X11Connection, *, keyboard: bool, app_label: str) -> None:
    """Refuse when another client holds an active grab of the keyboard or the pointer.

    A grab sends every XTest event of that device to the grabbing client,
    whatever the focus or the pointer position says. The protocol has no query
    for it, so this asks for the grab itself: AlreadyGrabbed or Frozen means
    someone else has it, and a grab that succeeds is let go at once.

    A window that closes or is hidden just before is looked for anew. The root does not
    stand in for it: the app would hear that grab, and its page could select the text of a
    field whose caret was read and put back just before.
    """
    grab = conn.grab_keyboard if keyboard else conn.grab_pointer
    status = xw.GRAB_NOT_VIEWABLE
    for _ in range(PROBE_TRIES):
        try:
            status = grab(_quiet_window(conn, keyboard=keyboard))
        except xw.X11RequestError:  # that window is gone
            continue
        if status != xw.GRAB_NOT_VIEWABLE:
            break
    if status == xw.GRAB_SUCCESS:
        (conn.ungrab_keyboard if keyboard else conn.ungrab_pointer)()
        conn.sync()
        return
    if status in (xw.GRAB_ALREADY_GRABBED, xw.GRAB_FROZEN):
        text = ERR_KEYBOARD_GRABBED if keyboard else ERR_POINTER_GRABBED
        raise InputRefused(text.format(app=app_label))
    device = "keyboard" if keyboard else "pointer"
    raise InputRefused(ERR_GRAB_UNKNOWN.format(device=device, app=app_label))


def require_keyboard_free(conn: X11Connection, *, app_label: str) -> None:
    """Refuse XTest keys while another client holds an active keyboard grab."""
    _probe_grab(conn, keyboard=True, app_label=app_label)


def require_pointer_free(conn: X11Connection, *, app_label: str) -> None:
    """Refuse an XTest click while another client holds an active pointer grab."""
    _probe_grab(conn, keyboard=False, app_label=app_label)


def focus_window(
    conn: X11Connection,
    win: X11Window,
    *,
    app_label: str,
    asking: Callable[[], None] | None = None,
) -> bool:
    """Give *win* keyboard focus and read it back, or raise :class:`InputRefused`.

    True when another window had it, so that the app hears of it. An app whose own window had
    it does not hear it move inside.

    XTest key events go to the focus window, so a focus that went elsewhere would
    deliver the keys to a window no check has seen. A window manager may move the
    focus back between this read and the keys; that window is the residual. A
    window that is minimized or unmapped cannot take focus (SetInputFocus would
    fail with BadMatch), so it is refused first with a sentence that says so.

    The X server sends a key to the window under the pointer when that window is
    inside the focus window, so a window another client embedded in *win* would
    get the keys while the user's pointer rests on it. The pointer can move at
    any moment, so such a window refuses wherever the pointer is now. Both
    refusals come before the focus is asked for, so neither moves it.

    *asking* runs just before SetInputFocus is sent. Whatever this raises after
    that may come after the focus moved, so the caller can say so.
    """
    if not win.viewable or win.hidden:
        raise InputRefused(ERR_WINDOW_NOT_SHOWN.format(app=app_label))
    if has_foreign_child(conn, win):
        raise InputRefused(ERR_EMBEDDED_WINDOW.format(app=app_label))
    try:
        came = not _has_focus(conn, win)
    except xw.X11RequestError:  # the window that had it is gone
        came = True
    if asking is not None:
        asking()
    conn.set_input_focus(win.xid, revert_to=xw.REVERT_TO_PARENT, time=0)
    require_focus(conn, win, app_label=app_label)
    return came


def require_focus(conn: X11Connection, win: X11Window, *, app_label: str) -> None:
    """Refuse unless the keyboard focus is *win* or a window of its client inside it.

    A child another client embedded in the window is another process, which no
    check of this app has seen, so focus there refuses too.
    """
    if not _has_focus(conn, win):
        raise InputRefused(ERR_WINDOW_FOCUS.format(app=app_label))


def _has_focus(conn: X11Connection, win: X11Window) -> bool:
    focus = conn.get_input_focus().focus
    same_client = focus not in (0, 1) and client_base(conn, focus) == client_base(conn, win.xid)
    return same_client and _within(conn, focus, win.xid)


def _join(labels: Sequence[str]) -> str:
    if len(labels) <= 1:
        return "".join(labels)
    return ", ".join(labels[:-1]) + " and " + labels[-1]


# XTest presses and their releases.


class _Pressed:
    """XTest keys and buttons this call holds down, released newest first."""

    def __init__(self, conn: X11Connection, opcode: int) -> None:
        self._conn = conn
        self._opcode = opcode
        self._down: list[tuple[int, int, str]] = []

    def press(self, type_: int, detail: int, label: str) -> None:
        self._conn.xtest_fake_input(self._opcode, type_=type_, detail=detail)
        # Recorded only once the request is out: a send that failed did not press.
        self._down.append((type_ + 1, detail, label))

    def release_last(self) -> None:
        release, detail, _label = self._down[-1]
        self._conn.xtest_fake_input(self._opcode, type_=release, detail=detail)
        self._down.pop()

    def release_all(self) -> tuple[str, ...]:
        """Release what is still down. Labels of the releases that could not be sent."""
        failed: list[str] = []
        while self._down:
            release, detail, label = self._down.pop()
            if failed:
                # One failed send closes the connection, so the rest cannot go out.
                failed.append(label)
                continue
            try:
                self._conn.xtest_fake_input(self._opcode, type_=release, detail=detail)
            except X11Error:
                failed.append(label)
        return tuple(failed)


@contextlib.contextmanager
def _holding(conn: X11Connection, opcode: int, *, gesture: str) -> Iterator[_Pressed]:
    pressed = _Pressed(conn, opcode)
    try:
        yield pressed
    except BaseException as exc:
        failed = pressed.release_all()
        if failed:
            held = _join(failed)
            raise InputRefused(ERR_NOT_RELEASED.format(held=held, gesture=gesture)) from exc
        raise
    failed = pressed.release_all()
    if failed:
        raise InputRefused(ERR_NOT_RELEASED.format(held=_join(failed), gesture=gesture))


def _check_released(
    conn: X11Connection,
    before: int,
    bits: Sequence[tuple[int, str]],
    gesture: str,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    """Fail when a bit this call set is still set once its release had time to land.

    The state is read again for up to :data:`RELEASE_SETTLE_SECS` while a bit
    stays set, because a device a window manager froze with a synchronous grab
    applies the queued release only when it is let go. A bit that was already
    set before the call is the operator's own and is not checked.
    """
    give_up = clock() + RELEASE_SETTLE_SECS
    while True:
        after = _state(conn)
        stuck = [label for bit, label in bits if bit and after & bit and not before & bit]
        if not stuck:
            return
        if clock() >= give_up:
            raise InputRefused(ERR_NOT_RELEASED.format(held=_join(stuck), gesture=gesture))
        sleep(_RELEASE_POLL_SECS)


def _button(button: int) -> int:
    if button not in BUTTON_MASKS:
        raise ValueError(f"unknown X button {button!r}")
    return button


def _count(count: int) -> int:
    if not 1 <= count <= MAX_CLICK_COUNT:
        raise ValueError(f"a click count is 1 to {MAX_CLICK_COUNT}")
    return count


def _button_label(button: int) -> str:
    return f"the {_BUTTON_LABELS[button]} mouse button"


def xtest_click(
    conn: X11Connection,
    opcode: int,
    x: int,
    y: int,
    *,
    button: int,
    count: int,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    moved: Callable[[], None] | None = None,
    went_out: Callable[[], None] = lambda: None,
    elsewhere: Callable[[], str | None] = lambda: None,
) -> None:
    """Move the real pointer to root (*x*, *y*) and click *count* times.

    The checks of :func:`_aim` run first, so a point the server keeps the
    pointer from refuses before any button goes down. Then the motion is sent
    again with each press right behind it, with no read between them, so a
    move during the aim's read back is undone before the press. See :func:`_aim`
    for what this cannot see.

    *elsewhere* says why the next click would not reach the app any more, or ``None``. It
    is asked before each click after the first, once the app had ``NEXT_CLICK_SETTLE_SECS``
    for the one before, which can close the window over another app's. Another program can
    take the pointer meanwhile. With a reason no further click is sent.

    *moved* runs once the motion is out. Whatever this raises after that comes
    after the real pointer moved, so the caller can say so. *went_out* runs after each
    click, for the same.
    """
    b, n = _button(button), _count(count)
    gesture = f"{_BUTTON_LABELS[b]}-click"
    label = _button_label(b)
    before = _state(conn)
    why = None
    _aim(conn, opcode, x, y, moved)
    with _holding(conn, opcode, gesture=gesture) as pressed:
        for sent in range(n):
            if sent:
                sleep(NEXT_CLICK_SETTLE_SECS)
                if why := elsewhere():
                    break
            _move(conn, opcode, x, y)
            pressed.press(xw.BUTTON_PRESS, b, label)
            pressed.release_last()
            went_out()
    _check_released(conn, before, [(BUTTON_MASKS[b], label)], gesture, clock=clock, sleep=sleep)
    if why:
        raise InputRefused(why)


def _is_at(where: xw.PointerReply, x: int, y: int) -> bool:
    return where.same_screen and (where.root_x, where.root_y) == (x, y)


def _pointer_at(where: xw.PointerReply) -> str:
    """Where a read found the pointer, for an error that says it is not at its point."""
    at = f"({where.root_x}, {where.root_y})"
    return at if where.same_screen else _ON_ANOTHER_SCREEN.format(at=at)


def _move(conn: X11Connection, opcode: int, x: int, y: int) -> None:
    conn.xtest_fake_input(opcode, type_=xw.MOTION_NOTIFY, detail=0, root=conn.root, x=x, y=y)


def _aim(
    conn: X11Connection, opcode: int, x: int, y: int, moved: Callable[[], None] | None
) -> None:
    """Move the real pointer to root (*x*, *y*) and refuse unless it is there now.

    The server keeps the pointer on the screen and out of any gap between
    monitors, so a motion it moved elsewhere would press on whatever is under the
    pointer instead. The read back is a round trip, which the motion precedes on
    the same connection, so it sees where the motion left the pointer, and this
    refusal comes before any button goes down.

    What this cannot see: another client's requests and the user's own mouse can
    move the pointer between any two of ours, and no X request makes a motion and
    a press one step for the server. So the gestures send the motion again with
    the press right behind it, and a move that lands between those two still
    moves where the press lands, which the result does not report.
    """
    _move(conn, opcode, x, y)
    if moved is not None:
        moved()
    where = conn.query_pointer(conn.root)
    if not _is_at(where, x, y):
        raise InputRefused(ERR_POINTER_NOT_THERE.format(at=_pointer_at(where), x=x, y=y))


def xtest_drag(
    conn: X11Connection,
    opcode: int,
    points: Sequence[tuple[int, int]],
    *,
    button: int,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    moved: Callable[[], None] | None = None,
    went_out: Callable[[], None] = lambda: None,
) -> int:
    """Drag the real pointer through *points* with *button* held. Returns the count.

    Aimed as :func:`xtest_click` is: :func:`_aim` first, then the first motion
    again with the press right behind it.

    *moved* runs once the first motion is out, as in :func:`xtest_click`, and *went_out*
    once the press is.
    """
    b = _button(button)
    if len(points) < 2:
        raise ValueError("a drag needs at least two points")
    label = _button_label(b)
    before = _state(conn)
    x0, y0 = points[0]
    _aim(conn, opcode, x0, y0, moved)
    with _holding(conn, opcode, gesture="drag") as pressed:
        _move(conn, opcode, x0, y0)
        pressed.press(xw.BUTTON_PRESS, b, label)
        went_out()
        for px, py in points[1:]:
            _move(conn, opcode, px, py)
        pressed.release_last()
    _check_released(conn, before, [(BUTTON_MASKS[b], label)], "drag", clock=clock, sleep=sleep)
    return len(points)


def _keyboard_state(conn: X11Connection, km: Keymap) -> tuple[int, int, bool]:
    """``(state, group, numlock)`` for a lookup, refusing a group the map cannot describe."""
    state = _state(conn)
    group = (state >> _GROUP_SHIFT) & _GROUP_BITS
    if group > 1:
        raise InputRefused(ERR_LAYOUT_GROUP.format(group=group + 1))
    numlock = bool(km.numlock_mask and state & km.numlock_mask)
    return state, group, numlock


def _modifier_key(km: Keymap, name: str) -> tuple[int, int]:
    found = km.modifier_key(name)
    if found is None:
        raise InputRefused(ERR_UNMAPPED_KEY.format(key=name))
    return found


def send_chord(
    conn: X11Connection,
    opcode: int,
    km: Keymap,
    spec: keymap.KeySpec,
    *,
    glyph: str | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Press *spec*'s modifiers, tap its key, release everything, newest first.

    *glyph* is :func:`keymap.shifted_glyph` of the string *spec* was parsed from.
    *spec* holds such a glyph as Shift and its US base key (``@`` as Shift+2,
    which types ``"`` on a UK layout; ``I`` as Shift+i, which types a dotted
    capital on a Turkish one), so with a glyph the key looked up is the glyph's
    own keysym, and Shift is held only when the live map puts the glyph on the
    shifted level (``@`` is Shift and the apostrophe key on a UK layout, ``#`` is
    its own key). A glyph the first two levels of the active group do not hold,
    such as the AltGr ``@`` of a German layout, refuses; it is never sent as Shift
    and the US key.

    A chord that holds Ctrl, Alt or Super may take its key from the other layout
    (:meth:`Keymap.shortcut_lookup`); the layout itself stays as it is. A bare or
    shifted key is text, so it follows the active layout alone.

    Every name is resolved before the first press, so a refusal sends nothing.
    """
    for name in spec.modifiers:
        if name in UNHOLDABLE_MODIFIERS:
            raise InputRefused(UNHOLDABLE_MODIFIERS[name])
        if name not in MODIFIER_KEYSYMS:
            raise InputRefused(ERR_UNMAPPED_KEY.format(key=name))
    if glyph is None:
        key, keysym, held = spec.key, KEYSYMS.get(spec.key), set(spec.modifiers)
        missing = ERR_UNMAPPED_KEY.format(key=key)
    else:
        key, keysym, held = glyph, char_keysym(glyph), set(spec.modifiers) - {"shift"}
        missing = ERR_UNMAPPED_GLYPH.format(key=key)
    if keysym is None:
        raise InputRefused(missing)
    before, group, numlock = _keyboard_state(conn, km)
    if held & _SHORTCUT_MODIFIERS:
        found = km.shortcut_lookup(keysym, group=group, numlock=numlock, shift="shift" in held)
    else:
        found = km.lookup(keysym, group=group, numlock=numlock)
    if found is None:
        raise InputRefused(missing)
    keycode, needs_shift = found
    names = held | ({"shift"} if needs_shift else set())
    mods = [(name, _modifier_key(km, name)) for name in MODIFIER_ORDER if name in names]
    with _holding(conn, opcode, gesture="key press") as pressed:
        for name, (code, _bit) in mods:
            pressed.press(xw.KEY_PRESS, code, _MODIFIER_LABELS[name])
        pressed.press(xw.KEY_PRESS, keycode, f"the '{key}' key")
    bits = [(bit, _MODIFIER_LABELS[name]) for name, (_code, bit) in mods]
    _check_released(conn, before, bits, "key press", clock=clock, sleep=sleep)


def type_chars(
    conn: X11Connection,
    opcode: int,
    km: Keymap,
    text: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Type *text* as key presses into the focus window. Returns the characters sent.

    Every character is looked up before the first press, so a character no key
    produces refuses the whole text. Shift is held only for the character that
    needs it.
    """
    before, group, numlock = _keyboard_state(conn, km)
    plan: list[tuple[int, bool, str]] = []
    for ch in text:
        keysym = char_keysym(ch)
        if keysym is None:
            raise InputRefused(ERR_CONTROL_CHAR)
        found = km.lookup(keysym, group=group, numlock=numlock)
        if found is None:
            raise InputRefused(ERR_UNMAPPED_CHAR.format(char=ch))
        plan.append((found[0], found[1], f"the key for {ch!r}"))
    shift = _modifier_key(km, "shift") if any(needs for _c, needs, _l in plan) else None
    with _holding(conn, opcode, gesture="typing") as pressed:
        for sent, (keycode, needs_shift, label) in enumerate(plan, start=1):
            if needs_shift and shift is not None:
                pressed.press(xw.KEY_PRESS, shift[0], "Shift")
            pressed.press(xw.KEY_PRESS, keycode, label)
            pressed.release_last()
            if needs_shift and shift is not None:
                pressed.release_last()
            if sent % _SYNC_EVERY_CHARS == 0:
                conn.sync()
    bits = [(shift[1], "Shift")] if shift is not None else []
    _check_released(conn, before, bits, "typing", clock=clock, sleep=sleep)
    return len(plan)


# Posted pointer events.


def _pointer_event(
    code: int,
    *,
    detail: int,
    root: int,
    window: int,
    root_xy: tuple[int, int],
    local_xy: tuple[int, int],
    state: int,
) -> bytes:
    """A 32-byte core ButtonPress, ButtonRelease or MotionNotify event.

    Time 0 and child None; same-screen is true. The server stamps the sequence
    number and the SendEvent bit when it delivers the event.
    """
    for value in (*root_xy, *local_xy):
        if not isinstance(value, int) or not _INT16[0] <= value <= _INT16[1]:
            raise ValueError("a pointer coordinate must be an int in the X coordinate range")
    return struct.pack(
        "<BBHIIIIhhhhHBx",
        code,
        detail,
        0,
        0,
        root,
        window,
        0,
        root_xy[0],
        root_xy[1],
        local_xy[0],
        local_xy[1],
        state,
        1,
    )


def _post(conn: X11Connection, window: int, event: bytes) -> None:
    conn.send_event(window, event, event_mask=0, propagate=False)


def _post_release(
    conn: X11Connection, window: int, event: bytes, *, button: int, gesture: str
) -> None:
    try:
        _post(conn, window, event)
    except X11Error as exc:
        text = ERR_POST_NOT_RELEASED.format(button=_BUTTON_LABELS[button], gesture=gesture)
        raise InputRefused(text) from exc


def post_click(
    conn: X11Connection,
    win: X11Window,
    x: int,
    y: int,
    *,
    button: int,
    count: int,
    went_out: Callable[[], None] = lambda: None,
) -> None:
    """Post a click at root (*x*, *y*) to *win*'s app. The real pointer does not move.

    *went_out* runs after each click, as in :func:`xtest_click`.
    """
    b, n = _button(button), _count(count)
    gesture = f"{_BUTTON_LABELS[b]}-click"
    target, lx, ly = post_target(conn, win, x, y)

    def event(code: int, state: int) -> bytes:
        return _pointer_event(
            code,
            detail=0 if code == xw.MOTION_NOTIFY else b,
            root=conn.root,
            window=target,
            root_xy=(x, y),
            local_xy=(lx, ly),
            state=state,
        )

    _post(conn, target, event(xw.MOTION_NOTIFY, 0))
    for _ in range(n):
        _post(conn, target, event(xw.BUTTON_PRESS, 0))
        _post_release(
            conn, target, event(xw.BUTTON_RELEASE, BUTTON_MASKS[b]), button=b, gesture=gesture
        )
        went_out()
    conn.sync()


def post_drag(
    conn: X11Connection,
    win: X11Window,
    points: Sequence[tuple[int, int]],
    *,
    button: int,
    went_out: Callable[[], None] = lambda: None,
) -> int:
    """Post a drag through *points* to *win*'s app. Returns the number of points sent.

    Every event goes to the window under the first point, as a real drag keeps
    its implicit grab there, with coordinates relative to that window. *went_out* runs
    once the press is out.
    """
    b = _button(button)
    if len(points) < 2:
        raise ValueError("a drag needs at least two points")
    mask = BUTTON_MASKS[b]
    x0, y0 = points[0]
    target, lx0, ly0 = post_target(conn, win, x0, y0)

    def event(code: int, point: tuple[int, int], state: int) -> bytes:
        px, py = point
        return _pointer_event(
            code,
            detail=0 if code == xw.MOTION_NOTIFY else b,
            root=conn.root,
            window=target,
            root_xy=(px, py),
            local_xy=(lx0 + px - x0, ly0 + py - y0),
            state=state,
        )

    # Every event is encoded first, so a coordinate out of range sends nothing.
    press = event(xw.BUTTON_PRESS, points[0], 0)
    motions = [event(xw.MOTION_NOTIFY, p, mask) for p in points[1:]]
    releases = [event(xw.BUTTON_RELEASE, p, mask) for p in points]
    _post(conn, target, press)
    went_out()
    reached = 0
    try:
        for motion in motions:
            _post(conn, target, motion)
            reached += 1
    except BaseException:
        _post_release(conn, target, releases[reached], button=b, gesture="drag")
        raise
    _post_release(conn, target, releases[-1], button=b, gesture="drag")
    conn.sync()
    return len(points)
