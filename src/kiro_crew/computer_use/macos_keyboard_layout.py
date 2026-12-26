"""Which key of the current macOS keyboard layout types a character.

``keymap.KEYCODES`` holds Carbon virtual keycodes (``kVK_ANSI_*``), and those name
key POSITIONS on a US keyboard, not characters. Measured with ``UCKeyTranslate`` and
the Command modifier: on the French (AZERTY) layout keycode 0, the US ``A``, types
``q``, so posting ``keymap.parse_key("cmd+a")`` reached Cmd+Q, and ``cmd+z`` reached
Cmd+W; on the German (QWERTZ) layout ``cmd+z`` reached Cmd+Y. So
``macos_driver.press_key`` sends a character key as the key that types the character
on the layout in use:

* :func:`current_table` reads the current keyboard layout
  (``TISCopyCurrentKeyboardLayoutInputSource``, or
  ``TISCopyCurrentASCIICapableKeyboardLayoutInputSource`` when the current source is
  an input method with no ``uchr`` data), copies its
  ``kTISPropertyUnicodeKeyLayoutData`` bytes, and asks ``UCKeyTranslate`` what each
  character key types for the keyboard type ``LMGetKbdType`` reports. The
  :class:`LayoutTable` keeps two answers per character, the plain one (unshifted,
  then shifted) and the one with Command held, unshifted.
* :func:`parse_key` turns a spec into ``(keycode, flags)``. A named key (Return, an
  arrow, F5, a keypad key) keeps its fixed code. A character key with Command or
  Control is looked up in what the keys type with Command held, then in what they
  type plainly, since AppKit matches a key equivalent against either; that is what
  reaches the Latin letters of a Cyrillic layout and the QWERTY letters of
  "Dvorak - QWERTY Command". Control goes with Command because the layout data says
  so: on every installed layout where the two maps put a letter on different keys
  ("Dvorak - QWERTY Command", Lao and Anjal), ``UCKeyTranslate`` with Control held
  types the letter's control character on the Command map's key (U+0003 on keycode
  8 for ``ctrl+c``) and not on the plain map's. A capital letter in a chord is Shift
  and its letter's Command key, so ``cmd+Z`` is ``cmd+shift+z``. Any other character
  key is looked up in what the keys type plainly. Shift is held when the layout
  needs it; a written ``shift+`` stays.

**It fails closed.** A character no key of the layout types with or without Shift,
or a layout that cannot be read, refuses the key with nothing sent, worded for the
model (:data:`ERR_NOT_ON_LAYOUT`, :data:`ERR_LAYOUT_UNREADABLE`): sending the US
position instead is the defect this module exists to remove. Option is never added
to reach a character.

**Threading.** Apple's ``TextInputSources.h`` says the API is not thread safe, and
that a process with no event loop must not call it from several threads at once.
The gateway runs no AppKit event loop and calls the driver from a small worker pool,
so every call here into TextInputSources and ``UCKeyTranslate``, the bind and the
table cache run under one module lock. :func:`current_table` never raises.

**Native-fault guard.** ``UCKeyTranslate`` follows offsets inside the layout data
it is handed, and a fault in native code ends the process, so it only ever reads a
private copy whose header (:func:`valid_layout_data`) names the documented format
and keeps every offset inside the copy.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import struct
import threading
from ctypes import POINTER, byref, c_int32, c_uint8, c_uint16, c_uint32, c_ulong, c_void_p
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from kiro_crew.computer_use import keymap, macos_ffi
from kiro_crew.computer_use.types import ComputerUseError

logger = logging.getLogger(__name__)

# ── Carbon (HIToolbox and CarbonCore through the umbrella framework) ──
_CARBON_NAME = "Carbon"
_CARBON_PATH = "/System/Library/Frameworks/Carbon.framework/Carbon"
_SYM_COPY_CURRENT = "TISCopyCurrentKeyboardLayoutInputSource"
_SYM_COPY_ASCII_CAPABLE = "TISCopyCurrentASCIICapableKeyboardLayoutInputSource"
_SYM_GET_PROPERTY = "TISGetInputSourceProperty"
_SYM_KBD_TYPE = "LMGetKbdType"
_SYM_TRANSLATE = "UCKeyTranslate"
_SYM_SECURE_ENTRY = "IsSecureEventInputEnabled"
_KEY_SOURCE_ID = "kTISPropertyInputSourceID"
_KEY_LAYOUT_DATA = "kTISPropertyUnicodeKeyLayoutData"

#: ``(symbol, restype, argtypes)``. Every row declares argtypes: an undeclared pointer
#: argument is marshalled as a 32-bit int and faults the process.
CARBON_FN_SPECS: tuple[tuple[str, Any, list[Any]], ...] = (
    # Copy rule: the caller releases the source.
    (_SYM_COPY_CURRENT, c_void_p, []),
    (_SYM_COPY_ASCII_CAPABLE, c_void_p, []),
    # Get rule: the value belongs to the source.
    (_SYM_GET_PROPERTY, c_void_p, [c_void_p, c_void_p]),
    (_SYM_KBD_TYPE, c_uint8, []),
    (_SYM_SECURE_ENTRY, c_uint8, []),
    (
        _SYM_TRANSLATE,
        c_int32,
        [
            c_void_p,  # const UCKeyboardLayout *
            c_uint16,  # virtualKeyCode
            c_uint16,  # keyAction
            c_uint32,  # modifierKeyState
            c_uint32,  # keyboardType
            c_uint32,  # keyTranslateOptions
            POINTER(c_uint32),  # deadKeyState
            c_ulong,  # maxStringLength (UniCharCount)
            POINTER(c_ulong),  # actualStringLength
            POINTER(c_uint16),  # unicodeString (UniChar[])
        ],
    ),
)

# ── UCKeyTranslate arguments (UnicodeUtilities.h, Events.h) ──
UC_KEY_ACTION_DOWN = 0  # kUCKeyActionDown
UC_KEY_TRANSLATE_NO_DEAD_KEYS = 1  # kUCKeyTranslateNoDeadKeysMask
#: ``modifierKeyState`` is ``(EventModifiers >> 8) & 0xFF``: cmdKey is bit 8, shiftKey
#: bit 9.
STATE_PLAIN = 0x00
STATE_COMMAND = 0x01
STATE_SHIFT = 0x02
#: UTF-16 units read back per key. A character key is kept only when it types one.
TRANSLATED_UNITS = 4

# ── The ``uchr`` header (UCKeyboardLayout, UCKeyboardTypeHeader) ──
UCHR_FORMAT = 0x1002  # kUCKeyLayoutHeaderFormat
UCHR_HEADER_SIZE = 12  # format, version, featureInfoOffset, keyboardTypeCount
UCHR_TYPE_ENTRY_SIZE = 28  # seven UInt32: two type bounds, five offsets
UCHR_MAX_KEYBOARD_TYPES = 64
#: Bytes copied out of one layout at most. The installed layouts measured 1.7 to 19 KB.
UCHR_MAX_BYTES = 1 << 20

#: The keycodes of the character keys: ``kVK_ANSI_A`` (0) to ``kVK_ANSI_Grave`` (50)
#: without Return (36), Tab (48) and Space (49), so ``kVK_ISO_Section`` (10) is in, and
#: the two JIS character keys, ``kVK_JIS_Yen`` (93) and ``kVK_JIS_Underscore`` (94).
CHARACTER_KEYCODES: tuple[int, ...] = (
    *(code for code in range(51) if code not in (36, 48, 49)),
    93,
    94,
)

#: Layout tables kept at most, one per input source and keyboard type.
TABLE_CACHE_LIMIT = 8

ERR_LAYOUT_UNREADABLE = (
    "the current keyboard layout could not be read, so nothing was sent for {key}: "
    "which key types '{char}' depends on the layout. Type text with "
    "computer_type_text, or use the app's own controls with computer_click, "
    "computer_set_value or computer_perform_action"
)
ERR_NOT_ON_LAYOUT = (
    "no key of the current keyboard layout ({layout}) types '{char}' with or without "
    "Shift (it may need Option, which Kiro Crew does not add), so nothing was sent for "
    "{key}. Type text with computer_type_text, or use the app's own controls with "
    "computer_click, computer_set_value or computer_perform_action"
)

_Translate = Callable[..., int]


@dataclass(frozen=True, eq=False)
class LayoutTable:
    """What the character keys of one keyboard layout type.

    ``typed`` maps a character to ``(keycode, needs_shift)`` for the keys with no
    modifier held, unshifted keys first. ``with_command`` maps a character to the
    keycode that types it with Command held and no Shift.
    """

    source_id: str
    typed: Mapping[str, tuple[int, bool]]
    with_command: Mapping[str, int]

    def key_for(self, char: str, *, shortcut: bool) -> "tuple[int, bool] | None":
        """``(keycode, needs_shift)`` for *char*, or None when no key types it.

        A *shortcut* (a chord holding Command or Control) takes the Command answer
        first, then the plain one. A capital letter there is Shift and its letter's
        Command answer, since ``keymap.parse_spec`` makes ``cmd+Z`` the spec
        ``cmd+shift+z`` is, and the Command map, read without Shift, holds no capital.
        """
        if shortcut:
            if char in self.with_command:
                return self.with_command[char], False
            letter = char.lower()
            if letter != char and letter in self.with_command:
                return self.with_command[letter], True
        return self.typed.get(char)


@dataclass(frozen=True)
class _Carbon:
    copy_current: Any
    copy_ascii_capable: Any
    get_property: Any
    kbd_type: Any
    secure_entry: Any
    translate: _Translate
    key_source_id: int
    key_layout_data: int


_lock = threading.Lock()
# Reset per test by ``_fresh_macos_keyboard_layout`` (test/conftest_resets_computer_use.py).
_carbon: "_Carbon | None" = None
_tables: "dict[tuple[str, int], LayoutTable]" = {}


def valid_layout_data(data: bytes) -> bool:
    """Does *data* start with a ``uchr`` header whose offsets all stay inside it?"""
    size = len(data)
    if not UCHR_HEADER_SIZE + UCHR_TYPE_ENTRY_SIZE <= size <= UCHR_MAX_BYTES:
        return False
    layout_format, _version, feature_offset, type_count = struct.unpack_from("<HHII", data, 0)
    if layout_format != UCHR_FORMAT or not 1 <= type_count <= UCHR_MAX_KEYBOARD_TYPES:
        return False
    if feature_offset >= size or UCHR_HEADER_SIZE + type_count * UCHR_TYPE_ENTRY_SIZE > size:
        return False
    for index in range(type_count):
        entry = struct.unpack_from("<7I", data, UCHR_HEADER_SIZE + index * UCHR_TYPE_ENTRY_SIZE)
        modifiers_offset, characters_offset, *optional = entry[2:]
        if not (0 < modifiers_offset < size and 0 < characters_offset < size):
            return False
        if any(offset >= size for offset in optional):
            return False
    return True


def _typed_char(
    translate: _Translate, layout: Any, keycode: int, state: int, kbd_type: int
) -> "str | None":
    """The one printable character *keycode* types in *state*, or None."""
    dead = c_uint32(0)
    length = c_ulong(0)
    units = (c_uint16 * TRANSLATED_UNITS)()
    status = translate(
        layout,
        keycode,
        UC_KEY_ACTION_DOWN,
        state,
        kbd_type,
        UC_KEY_TRANSLATE_NO_DEAD_KEYS,
        byref(dead),
        TRANSLATED_UNITS,
        byref(length),
        units,
    )
    if status != 0 or length.value != 1:
        return None
    char = chr(units[0])
    return char if char.isprintable() and not char.isspace() else None


def _build(
    data: bytes, kbd_type: int, source_id: str, translate: _Translate
) -> "LayoutTable | None":
    if not valid_layout_data(data):
        return None
    layout = ctypes.create_string_buffer(data, len(data))
    typed: dict[str, tuple[int, bool]] = {}
    for shift in (False, True):
        state = STATE_SHIFT if shift else STATE_PLAIN
        for keycode in CHARACTER_KEYCODES:
            char = _typed_char(translate, layout, keycode, state, kbd_type)
            if char is not None:
                typed.setdefault(char, (keycode, shift))
    with_command: dict[str, int] = {}
    for keycode in CHARACTER_KEYCODES:
        char = _typed_char(translate, layout, keycode, STATE_COMMAND, kbd_type)
        if char is not None:
            with_command.setdefault(char, keycode)
    if not typed and not with_command:
        return None
    return LayoutTable(source_id=source_id, typed=typed, with_command=with_command)


def _bind_carbon() -> "_Carbon | None":
    """Load and bind Carbon once, or None off macOS or without a symbol. Holds the lock."""
    global _carbon
    if _carbon is not None:
        return _carbon
    try:
        # The macOS frameworks refuse to bind off macOS, so Carbon is never looked
        # for there, and this module does not decide which platform it is on.
        macos_ffi.frameworks()
    except ComputerUseError:
        return None
    path = ctypes.util.find_library(_CARBON_NAME) or _CARBON_PATH
    try:
        lib = ctypes.CDLL(path)
        bound = {}
        for symbol, restype, argtypes in CARBON_FN_SPECS:
            fn = getattr(lib, symbol)
            fn.restype = restype
            fn.argtypes = list(argtypes)
            bound[symbol] = fn
        key_source_id = c_void_p.in_dll(lib, _KEY_SOURCE_ID).value
        key_layout_data = c_void_p.in_dll(lib, _KEY_LAYOUT_DATA).value
    except (OSError, AttributeError, ValueError):
        logger.debug("keyboard layout: Carbon could not be bound", exc_info=True)
        return None
    if not key_source_id or not key_layout_data:
        return None
    _carbon = _Carbon(
        copy_current=bound[_SYM_COPY_CURRENT],
        copy_ascii_capable=bound[_SYM_COPY_ASCII_CAPABLE],
        get_property=bound[_SYM_GET_PROPERTY],
        kbd_type=bound[_SYM_KBD_TYPE],
        secure_entry=bound[_SYM_SECURE_ENTRY],
        translate=bound[_SYM_TRANSLATE],
        key_source_id=key_source_id,
        key_layout_data=key_layout_data,
    )
    return _carbon


def _layout_bytes(carbon: _Carbon, source: Any) -> "bytes | None":
    """A private copy of *source*'s ``uchr`` bytes, or None when it carries none."""
    data = carbon.get_property(source, carbon.key_layout_data)
    if not macos_ffi.cf_is(data, macos_ffi.type_ids().data):
        return None
    cf = macos_ffi.frameworks().cf
    size = int(cf.CFDataGetLength(data))
    if not 0 < size <= UCHR_MAX_BYTES:
        return None
    pointer = cf.CFDataGetBytePtr(data)
    if not pointer:
        return None
    return ctypes.string_at(pointer, size)


def _read_current() -> "LayoutTable | None":
    """The current layout's table, from the cache or freshly built. Holds the lock."""
    carbon = _bind_carbon()
    if carbon is None:
        return None
    kbd_type = int(carbon.kbd_type())
    cf = macos_ffi.frameworks().cf
    for copy in (carbon.copy_current, carbon.copy_ascii_capable):
        source = copy()
        if not source:
            continue
        try:
            source_id = macos_ffi.cf_string_value(carbon.get_property(source, carbon.key_source_id))
            cached = _tables.get((source_id, kbd_type)) if source_id else None
            if cached is not None:
                return cached
            data = _layout_bytes(carbon, source)
        finally:
            cf.CFRelease(source)
        if data is None:
            continue
        table = _build(data, kbd_type, source_id, carbon.translate)
        if table is None:
            continue
        if source_id:
            if len(_tables) >= TABLE_CACHE_LIMIT:
                _tables.clear()
            _tables[(source_id, kbd_type)] = table
        return table
    return None


def current_table() -> "LayoutTable | None":
    """The current keyboard layout's table, or None when it cannot be read. Never raises."""
    try:
        with _lock:
            return _read_current()
    except Exception:
        logger.debug("keyboard layout: the current layout could not be read", exc_info=True)
        return None


def secure_entry() -> bool:
    """Whether secure keyboard entry is on: a password field has the focus in some app, or a
    program such as a terminal keeps it on. Reads one flag, and needs no permission. Raises
    :class:`ComputerUseError` when it cannot be read."""
    with _lock:
        carbon = _bind_carbon()
    if carbon is None:
        raise ComputerUseError("whether secure keyboard entry is on could not be read")
    return bool(carbon.secure_entry())


def table_from_layout_data(data: bytes, kbd_type: int, source_id: str) -> "LayoutTable | None":
    """Build the table of layout *data* (``uchr`` bytes) without selecting the layout.

    For a check that reads another installed layout's data. None when the data fails
    :func:`valid_layout_data` or Carbon cannot be bound. Never raises.
    """
    try:
        with _lock:
            carbon = _bind_carbon()
            if carbon is None:
                return None
            return _build(bytes(data), int(kbd_type), source_id, carbon.translate)
    except Exception:
        logger.debug("keyboard layout: layout data could not be read", exc_info=True)
        return None


def table_for(spec: str) -> "LayoutTable | None":
    """The current table when *spec* names a character key, else None.

    A named key needs no layout, so none is read for it. Raises
    ``keymap.KeyParseError`` for a spec ``keymap.parse_spec`` refuses.
    """
    return current_table() if keymap.key_character(spec) is not None else None


def parse_key(spec: str, table: "LayoutTable | None") -> "tuple[int, int]":
    """``(keycode, flags)`` for *spec* on the layout *table* describes.

    A named key keeps ``keymap.parse_key``'s code. A character key is sent on the key
    that types it, with Shift held when the layout needs it; a glyph's implied Shift
    is dropped first, so ``@`` is not Shift and the US ``2`` on a layout where ``@`` has
    a key of its own. Raises ``keymap.KeyParseError`` for an unknown key or modifier,
    and :class:`ComputerUseError` when *table* is None or no key of it types the
    character, so nothing is sent.
    """
    keycode, flags = keymap.parse_key(spec)
    char = keymap.key_character(spec)
    if char is None:
        return keycode, flags
    if table is None:
        raise ComputerUseError(ERR_LAYOUT_UNREADABLE.format(key=spec, char=char))
    if keymap.shifted_glyph(spec) is not None:
        flags &= ~keymap.FLAG_SHIFT
    shortcut = bool(flags & (keymap.FLAG_COMMAND | keymap.FLAG_CONTROL))
    found = table.key_for(char, shortcut=shortcut)
    if found is None:
        raise ComputerUseError(
            ERR_NOT_ON_LAYOUT.format(layout=table.source_id or "unnamed", char=char, key=spec)
        )
    code, shift = found
    return code, flags | (keymap.FLAG_SHIFT if shift else 0)


def shortcut_key(char: str, table: "LayoutTable | None") -> "tuple[int, bool] | None":
    """``(keycode, needs_shift)`` of the key a menu shortcut's character is on, or None.

    *char* is a menu item's ``AXMenuItemCmdChar``, which always goes with Command. A
    one-character name of a named key (a space) keeps its fixed code; any other
    character is looked up as a Command chord's character is, so a chord and an item
    compare in one form.
    """
    named = keymap.KEYCODES.get(char)
    if named is not None and keymap.canonical_key(char) not in keymap.KEY_CHARACTERS:
        return named, False
    if table is None:
        return None
    return table.key_for(char, shortcut=True)


def reset() -> None:
    """Forget the bound Carbon handle and every cached table (for tests)."""
    global _carbon
    with _lock:
        _carbon = None
        _tables.clear()


__all__ = [
    "CARBON_FN_SPECS",
    "CHARACTER_KEYCODES",
    "ERR_LAYOUT_UNREADABLE",
    "ERR_NOT_ON_LAYOUT",
    "STATE_COMMAND",
    "STATE_PLAIN",
    "STATE_SHIFT",
    "TABLE_CACHE_LIMIT",
    "UCHR_FORMAT",
    "LayoutTable",
    "current_table",
    "parse_key",
    "reset",
    "secure_entry",
    "shortcut_key",
    "table_for",
    "table_from_layout_data",
    "valid_layout_data",
]
