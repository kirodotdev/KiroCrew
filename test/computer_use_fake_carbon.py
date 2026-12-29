"""A fake Carbon for the fake macOS frameworks of ``test_computer_use_ffi.py``.

It answers the TextInputSources and ``UCKeyTranslate`` calls
``macos_keyboard_layout`` makes, over the shared fake heap, so the real bind,
read, release and table-building code runs on every platform. It serves a US
layout unless a test adds another and makes it current. Plain module, never
collected.
"""

from __future__ import annotations

import struct
from typing import Any, Callable

from kiro_crew.computer_use import keymap

# ``UCKeyTranslate``'s modifier states and the ``uchr`` format, written out rather than
# imported so that collecting this helper does not need the module under test.
STATE_PLAIN = 0x00
STATE_COMMAND = 0x01
STATE_SHIFT = 0x02
UCHR_FORMAT = 0x1002

US_ID = "com.apple.keylayout.US"
#: The heap type the fake input sources carry. Nothing type-checks a source.
TID_INPUT_SOURCE = 402
#: Where the fake ``uchr`` header puts every table: right after itself.
_TABLES_AT = 40


class _Fn:
    """A callable that takes the ``restype`` / ``argtypes`` assignments of a bind."""

    def __init__(self, fn: Callable[..., Any]) -> None:
        self._fn = fn
        self.restype: Any = None
        self.argtypes: Any = None

    def __call__(self, *args: Any) -> Any:
        return self._fn(*args)


def _unowned(heap: Any, type_id: int, payload: object) -> int:
    """An object the caller gets under the Get rule and never releases, so not a leak."""
    handle = heap.new(type_id, payload)
    heap.created.remove(handle)
    return handle


def _addr(value: object) -> int:
    inner = getattr(value, "value", value)
    return inner if isinstance(inner, int) else 0


def us_layout() -> dict[tuple[int, int], str]:
    """``(keycode, modifier state) -> character`` for the US layout's character keys.

    As measured on a real US layout: Shift gives the shifted glyph, and Command,
    with or without Shift, gives the unshifted character.
    """
    shifted = {base: glyph for glyph, base in keymap.SHIFTED_CHARS.items()}
    chars: dict[tuple[int, int], str] = {}
    for name, code in keymap.KEYCODES.items():
        if len(name) != 1 or name.isspace():
            continue
        chars[(code, STATE_PLAIN)] = name
        chars[(code, STATE_SHIFT)] = name.upper() if name.isalpha() else shifted[name]
        chars[(code, STATE_COMMAND)] = name
        chars[(code, STATE_COMMAND | STATE_SHIFT)] = name
    return chars


def layout_data(source_id: str) -> bytes:
    """``uchr`` bytes with a valid header, tagged with *source_id* after it."""
    header = struct.pack("<HHII", UCHR_FORMAT, 0, 0, 1)
    entry = struct.pack("<7I", 0, 0, _TABLES_AT, _TABLES_AT, 0, 0, 0)
    return header + entry + source_id.encode("utf-8")


class FakeCarbon:
    """``TISCopyCurrent*``, ``TISGetInputSourceProperty``, ``LMGetKbdType``, ``UCKeyTranslate``,
    ``IsSecureEventInputEnabled``."""

    def __init__(self, heap: Any, cf: Any) -> None:
        self.heap = heap
        self.cf = cf
        self.calls: list[str] = []
        self.layouts: dict[str, dict[tuple[int, int], str]] = {}
        self._props: dict[str, tuple[int, int]] = {}
        self._by_data: dict[bytes, str] = {}
        self.current: "str | None" = US_ID
        self.ascii_capable: "str | None" = US_ID
        self.kbd_type = 40
        string_type = cf.CFStringGetTypeID()
        self.kTISPropertyInputSourceID = _unowned(heap, string_type, "kTISPropertyInputSourceID")
        self.kTISPropertyUnicodeKeyLayoutData = _unowned(
            heap, string_type, "kTISPropertyUnicodeKeyLayoutData"
        )
        self.TISCopyCurrentKeyboardLayoutInputSource = _Fn(lambda: self._copy("current"))
        self.TISCopyCurrentASCIICapableKeyboardLayoutInputSource = _Fn(
            lambda: self._copy("ascii_capable")
        )
        self.TISGetInputSourceProperty = _Fn(self._get_property)
        self.LMGetKbdType = _Fn(lambda: self.kbd_type)
        self.secure_entry = 0
        self.IsSecureEventInputEnabled = _Fn(lambda: self.secure_entry)
        self.UCKeyTranslate = _Fn(self._translate)
        self.add_layout(US_ID, us_layout())

    def add_layout(
        self, source_id: str, chars: dict[tuple[int, int], str], *, data: "bytes | None" = None
    ) -> None:
        """Install a layout: ``chars`` is ``(keycode, state) -> character``.

        *data* replaces its ``uchr`` bytes, ``b""`` for a source that carries none.
        """
        raw = layout_data(source_id) if data is None else data
        data_ref = 0
        if raw:
            data_ref = _unowned(self.heap, self.cf.CFDataGetTypeID(), raw)
            self.cf._data_buffers[data_ref] = raw
            self._by_data[raw] = source_id
        id_ref = _unowned(self.heap, self.cf.CFStringGetTypeID(), source_id)
        self.layouts[source_id] = chars
        self._props[source_id] = (id_ref, data_ref)

    def _copy(self, which: str) -> int:
        self.calls.append(which)
        source_id = getattr(self, which)
        return 0 if source_id is None else self.heap.new(TID_INPUT_SOURCE, source_id)

    def _get_property(self, source: object, key: object) -> int:
        id_ref, data_ref = self._props.get(str(self.heap.payload(source)), (0, 0))
        if _addr(key) == self.kTISPropertyInputSourceID:
            return id_ref
        if _addr(key) == self.kTISPropertyUnicodeKeyLayoutData:
            return data_ref
        return 0

    def _translate(self, layout, keycode, action, state, kbd, options, dead, size, length, units):
        self.calls.append("UCKeyTranslate")
        source_id = self._by_data.get(bytes(layout), "")
        char = self.layouts.get(source_id, {}).get((_addr(keycode), _addr(state)))
        length._obj.value = 0 if char is None else 1
        if char is not None:
            units[0] = ord(char)
        return 0


def table_of(source_id: str, chars: dict[tuple[int, int], str]) -> Any:
    """The ``LayoutTable`` for *chars*, built straight from the mapping.

    Unshifted keys first, then shifted, and the first key wins, as the module builds
    it from ``UCKeyTranslate``. Imported when called, so collecting this helper does
    not need the module under test.
    """
    from kiro_crew.computer_use.macos_keyboard_layout import CHARACTER_KEYCODES, LayoutTable

    typed: dict[str, tuple[int, bool]] = {}
    for state, shift in ((STATE_PLAIN, False), (STATE_SHIFT, True)):
        for code in CHARACTER_KEYCODES:
            char = chars.get((code, state))
            if char is not None:
                typed.setdefault(char, (code, shift))
    with_command: dict[str, int] = {}
    for code in CHARACTER_KEYCODES:
        char = chars.get((code, STATE_COMMAND))
        if char is not None:
            with_command.setdefault(char, code)
    return LayoutTable(source_id=source_id, typed=typed, with_command=with_command)


def us_table() -> Any:
    """The US layout's ``LayoutTable``."""
    return table_of(US_ID, us_layout())
